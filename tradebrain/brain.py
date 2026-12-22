"""The inventor: proposes strategies, keeps the best of each kind, learns, and sits exams.

This is a quality-diversity search (MAP-Elites): instead of one champion it holds the best
strategy of every kind, so it does not collapse onto a single idea. Two things are learned
from memory and shape every new proposal: which building blocks have earned their place, and
which ways of inventing have been producing improvements lately. Both see development data only.
"""

from __future__ import annotations

from typing import Callable

import numpy as np

from .evaluate import Lab, grid_step, knobs, look_up, turn
from .memory import SHRINK, Memory, now
from .strategy import (BLOCKS, EXIT_BLOCKS, MAX_ENTRY, MAX_EXIT, MAX_HOLD, MODES, STOP_ATR, STOP_KINDS, TAKE_ATR,
                       VOL_TARGET, SpecError, name, niche, normalize, spec_id)

EXPLORE = 0.3  # share of block choices made with no regard to past results
LINEAGE_SIZE = 20
SAME_IDEA = 0.8  # correlation of development returns above which two strategies count as one idea
_when = lambda block, **params: {"block": block, "params": params}
_plain = {"mode": "long", "exit": [], "stop": None, "take_atr": None, "max_hold": None, "vol_target": None}

# Textbook ideas, tried first so the brain starts from what is already common knowledge.
CLASSICS = [normalize({**_plain, **s}) for s in [
    {"entry": [_when("ema_cross", fast=50, slow=200)], "exit": [_when("ema_cross", fast=50, slow=200)]},
    {"entry": [_when("sma_side", n=200)], "exit": [_when("sma_side", n=200)]},
    {"mode": "both", "entry": [_when("donchian", n=20)], "exit": [_when("donchian", n=10)],
     "stop": {"kind": "fixed", "atr": 2.0}},
    {"mode": "both", "entry": [_when("donchian", n=55)], "exit": [_when("donchian", n=20)],
     "stop": {"kind": "fixed", "atr": 2.0}},
    {"entry": [_when("rsi", n=2, level=10), _when("sma_side", n=200)], "exit": [_when("rsi", n=2, level=40)]},
    {"entry": [_when("stretch", n=20, k=2.0)], "exit": [_when("stretch", n=20, k=0.5)], "max_hold": 20},
    {"mode": "both", "entry": [_when("macd", fast=12, slow=26, signal=9)],
     "exit": [_when("macd", fast=12, slow=26, signal=9)]},
    {"entry": [_when("roc", n=250, pct=0)], "exit": [_when("roc", n=250, pct=0)], "vol_target": 0.15},
]]


class Brain:
    def __init__(self, memory: Memory, lab: Lab, universe: str, seed: int | None = None):
        self.memory, self.lab, self.universe = memory, lab, universe
        self.seed = int(np.random.SeedSequence().generate_state(1)[0]) if seed is None else seed
        self.rng = np.random.default_rng(self.seed)
        self.weights: dict[str, dict[str, float]] = {}
        self.ops: dict[str, tuple[int, int]] = {}
        self.pool: dict[str, dict] = {}  # niche (or id, when developing one strategy) -> best known
        self.focus: str | None = None

    # -- learning

    def learn(self) -> None:
        """Turn remembered results into the odds used for the next proposals."""
        lift = {(x["role"], x["block"]): x["lift"] for x in self.memory.lessons(self.universe)}
        for role, keys in (("entry", list(BLOCKS)), ("exit", EXIT_BLOCKS)):
            pull = np.exp(np.clip([lift.get((role, k), 0.0) for k in keys], -1, 1) / 0.25)
            odds = (1 - EXPLORE) * pull / pull.sum() + EXPLORE / len(keys)
            self.weights[role] = dict(zip(keys, odds))
        self.ops = self.memory.op_record(self.universe)

    # -- proposing

    def _pick(self, options):
        return options[int(self.rng.integers(len(options)))]

    def _block(self, role: str, avoid=()) -> dict:
        keys = [k for k in self.weights[role] if k not in avoid]
        odds = np.array([self.weights[role][k] for k in keys])
        key = keys[int(self.rng.choice(len(keys), p=odds / odds.sum()))]
        return {"block": key, "params": {p: self._pick(grid) for p, grid in BLOCKS[key].params.items()}}

    def _stop(self) -> dict:
        return {"kind": self._pick(STOP_KINDS), "atr": self._pick(STOP_ATR)}

    def _fresh(self) -> dict:
        chance = lambda p, value: value() if self.rng.random() < p else None
        entry, leave = [], []
        for _ in range(int(self.rng.choice([1, 2, 3], p=[0.35, 0.45, 0.2]))):
            entry.append(self._block("entry", [c["block"] for c in entry]))
        for _ in range(int(self.rng.choice([0, 1, 2], p=[0.25, 0.6, 0.15]))):
            leave.append(self._block("exit", [c["block"] for c in leave]))
        return {"mode": str(self.rng.choice(MODES, p=[0.5, 0.2, 0.3])), "entry": entry, "exit": leave,
                "stop": chance(0.5, self._stop), "take_atr": chance(0.25, lambda: self._pick(TAKE_ATR)),
                "max_hold": chance(0.5, lambda: self._pick(MAX_HOLD)),
                "vol_target": chance(0.4, lambda: self._pick(VOL_TARGET))}

    def _tune(self, spec: dict) -> dict:
        for _ in range(int(self.rng.integers(1, 4))):
            path, grid = self._pick(knobs(spec))
            value = grid_step(look_up(spec, path), grid, self._pick([-2, -1, 1, 2]))
            if value is not None:
                spec = turn(spec, path, value)
        return spec

    def _swap(self, spec: dict) -> dict:
        role = self._pick([r for r in ("entry", "exit") if spec[r]])
        i = int(self.rng.integers(len(spec[role])))
        rest = [c for k, c in enumerate(spec[role]) if k != i]
        return {**spec, role: rest + [self._block(role, [c["block"] for c in rest])]}

    def _add(self, spec: dict) -> dict:
        role = self._pick([r for r, most in (("entry", MAX_ENTRY), ("exit", MAX_EXIT)) if len(spec[r]) < most] or ["entry"])
        return {**spec, role: spec[role] + [self._block(role, [c["block"] for c in spec[role]])]}

    def _drop(self, spec: dict) -> dict:
        parts = [(r, i) for r in ("entry", "exit") for i in range(len(spec[r]))]
        parts += [(k, None) for k in ("stop", "take_atr", "max_hold", "vol_target") if spec[k] is not None]
        key, i = self._pick(parts)
        return {**spec, key: None if i is None else [c for k, c in enumerate(spec[key]) if k != i]}

    def _reshape(self, spec: dict) -> dict:
        key = self._pick(["mode", "stop", "take_atr", "max_hold", "vol_target"])
        value = {"mode": lambda: self._pick(MODES), "stop": self._stop, "take_atr": lambda: self._pick(TAKE_ATR),
                 "max_hold": lambda: self._pick(MAX_HOLD), "vol_target": lambda: self._pick(VOL_TARGET)}[key]()
        return {**spec, key: value}

    def _cross(self, spec: dict, other: dict) -> dict:
        return {**other, "mode": spec["mode"], "entry": spec["entry"]}

    def _parent(self) -> dict:
        ranked = sorted(self.pool.values(), key=lambda e: (-e["score"], e["id"]))
        odds = 0.88 ** np.arange(len(ranked))
        return ranked[int(self.rng.choice(len(ranked), p=odds / odds.sum()))]

    def propose(self) -> tuple[dict, str, list[str]]:
        """(strategy, how it was invented, parent ids)"""
        changes = {"tune": self._tune, "swap": self._swap, "add": self._add, "drop": self._drop, "reshape": self._reshape}
        choices = [*changes, "cross"] + ([] if self.focus else ["fresh"])
        while True:
            # Thompson sampling: try each method as often as its recent record deserves.
            record = {op: self.ops.get(op, (0, 0)) for op in choices}
            luck = {op: self.rng.beta(1 + won, 1 + tried - won) for op, (won, tried) in record.items()}
            op = max(luck, key=luck.get) if self.pool else "fresh"
            try:
                if op == "fresh":
                    return normalize(self._fresh()), op, []
                parent = self._parent()
                if op == "cross":
                    other = self._parent()
                    return normalize(self._cross(parent["spec"], other["spec"])), op, [parent["id"], other["id"]]
                return normalize(changes[op](parent["spec"])), op, [parent["id"]]
            except SpecError:
                continue  # an impossible combination; think again

    # -- remembering

    def _try(self, spec: dict, op: str, parents: list[str], run_id: int | None) -> dict:
        entry = {"id": spec_id(spec), "spec": spec, "score": self.lab.dev_score(spec)}
        key = entry["id"] if self.focus else niche(spec)
        rival = self.pool.get(key)
        kept = rival is None or entry["score"] > rival["score"]
        if self.focus and len(self.pool) >= LINEAGE_SIZE:
            worst = min(self.pool.values(), key=lambda e: e["score"])
            kept = entry["score"] > worst["score"]
            if kept:
                del self.pool[worst["id"]]
        if kept:
            self.pool[key] = entry
        self.memory.record(spec, self.universe, entry["score"], op, kept, parents, run_id)
        return entry

    # -- the research loop

    def research(self, generations: int = 20, batch: int = 40, exams: int = 3, focus: str | None = None,
                 on_progress: Callable[[dict], None] = lambda _: None, should_stop: Callable[[], bool] = lambda: False) -> dict:
        """Invent, test and remember; then examine the best on the sealed holdout."""
        memory, elites = self.memory, self.memory.elites(self.universe)
        known = memory.known(self.universe)
        self.focus = focus
        before = elites[0]["score"] if elites else None
        if focus:
            spec = memory.spec(focus)
            if spec is None:
                raise KeyError(f"no strategy {focus!r} in memory")
            before = self.lab.dev_score(spec)
        run_id = memory.start_run(self.universe, focus, self.seed, before)
        trials = recalled = 0
        opening: list[tuple] = []
        if focus:
            self.pool = {focus: {"id": focus, "spec": spec, "score": before}}
            if focus not in known:
                memory.record(spec, self.universe, before, "transfer", True, [], run_id)
                known.add(focus)
        else:
            self.pool = {e["niche"]: e for e in elites}
            opening = [(s, "classic", []) for s in CLASSICS]
            for teacher in memory.teachers(self.universe)[1:]:
                opening += [(e["spec"], "transfer", []) for e in memory.elites(teacher)[:5]]
            opening = [o for o in opening if spec_id(o[0]) not in known]
        state = "finished"
        try:
            for generation in range(1, generations + 1):
                self.learn()
                for _ in range(batch):
                    if should_stop():
                        state = "stopped"
                        break
                    for _ in range(50):
                        spec, op, parents = opening.pop(0) if opening else self.propose()
                        if spec_id(spec) not in known:
                            break
                        recalled += 1
                    else:
                        continue  # this neighbourhood is exhausted
                    known.add(spec_id(spec))
                    self._try(spec, op, parents, run_id)
                    trials += 1
                best = max((e["score"] for e in self.pool.values()), default=None)
                memory.update_run(run_id, trials=trials, recalled=recalled, best_after=best)
                on_progress({"stage": "inventing", "run_id": run_id, "generation": generation, "generations": generations,
                             "trials": trials, "recalled": recalled, "best": best, "kinds": len(self.pool)})
                if state == "stopped":
                    break
            examined = [] if state == "stopped" else self._sit_exams(exams, before, run_id, on_progress)
        except BaseException:
            memory.update_run(run_id, state="interrupted")
            raise
        looks = sum(c["holdout"] is not None for c in examined)
        memory.update_run(run_id, state=state, looks=looks, finished_at=now())
        summary = {"run_id": run_id, "state": state, "trials": trials, "recalled": recalled, "best_before": before,
                   "best_after": best, "examined": examined}
        memory.write_journal(self._reflect(summary), self.universe, run_id)
        return summary

    def examine(self, sid: str) -> dict:
        """Put one remembered strategy through its checks; open the holdout only if it earns that."""
        card = self.memory.strategy(sid, self.universe)
        if card is None:
            raise KeyError(f"strategy {sid!r} has not been tried on {self.universe}")
        if card["status"] != "idea":
            return card  # one exam each, no second chances
        gates = self.lab.dev_gates(card["spec"])
        holdout = raw = None
        if all(g["passed"] for g in gates):
            holdout, raw = self.lab.holdout_exam(card["spec"])
        self.memory.record_exam(sid, self.universe, gates, holdout, raw)
        return self.memory.strategy(sid, self.universe)

    def _sit_exams(self, exams: int, before: float | None, run_id: int, on_progress) -> list[dict]:
        done, looks, passed_over = [], 0, set()
        returns = lambda spec: self.lab.develop(spec).returns
        opened = [] if self.focus else [returns(spec) for spec in self.memory.opened(self.universe)]
        while len(done) < exams * 6:
            if looks >= exams:
                break
            if self.focus:
                seen = {c["id"] for c in done}
                queue = [e for e in sorted(self.pool.values(), key=lambda e: -e["score"])
                         if e["id"] not in seen and e["id"] != self.focus and e["score"] > max(before, 0)]
            else:
                queue = [e for e in self.memory.elites(self.universe)
                         if not e["examined"] and e["score"] > 0 and e["id"] not in passed_over]
            if not queue:
                break
            mine = returns(queue[0]["spec"])
            if any(np.corrcoef(mine, other)[0, 1] > SAME_IDEA for other in opened):
                passed_over.add(queue[0]["id"])  # a look at a near-copy would teach nothing new
                continue
            card = self.examine(queue[0]["id"])
            done.append(card)
            if card["holdout"]:
                looks += 1
                if not self.focus:
                    opened.append(mine)
            on_progress({"stage": "examining", "run_id": run_id, "examined": len(done), "looks": looks,
                         "last": f"{card['name']}, " + ("holdout opened" if card["holdout"] else "rejected in development")})
        final = {c["id"]: self.memory.strategy(c["id"], self.universe) for c in done}
        return list(final.values())  # re-read: later looks lower earlier confidence

    def _reflect(self, s: dict) -> str:
        """The journal entry: what was tried, what came of it, what seems to work."""
        goal = f"developing {name(self.memory.spec(self.focus))}" if self.focus else "looking for new strategies"
        lines = [f"Run {s['run_id']} on {self.universe}, {goal}: tested {s['trials']} new ideas and skipped "
                 f"{s['recalled']} already in memory."]
        if s["state"] == "stopped":
            lines[0] += " Stopped early, so no exams were taken."
        if s["best_after"] is None:
            return lines[0]
        if s["best_before"] is None:
            lines.append(f"Best development score so far: {s['best_after']:.2f}.")
        elif s["best_after"] > s["best_before"]:
            lines.append(f"Best development score rose from {s['best_before']:.2f} to {s['best_after']:.2f}.")
        else:
            lines.append(f"Best development score stayed at {s['best_before']:.2f}.")
        turned_away = [c for c in s["examined"] if c["status"] == "rejected"]
        if turned_away:
            lines.append(f"{len(turned_away)} strong-looking ideas failed development checks and never reached the holdout.")
        for c in s["examined"]:
            if c["status"] == "rejected":
                continue
            broken = next((g for g in c["gates"] if not g["passed"]), None)
            lines.append(f"{c['name']}: {c['status']}" + (f" ({broken['label'].lower()}: {broken['detail']})." if broken else "."))
        lessons = [x for x in self.memory.lessons(self.universe) if x["role"] == "entry" and x["trials"] >= SHRINK]
        tell = lambda some: ", ".join(f"{x['label']} ({x['lift']:+.2f} over {x['trials']})" for x in some)
        helped, hurt = [x for x in lessons if x["lift"] > 0][:3], [x for x in lessons[::-1] if x["lift"] < 0][:3]
        if helped:
            lines.append(f"Entry blocks that have helped most: {tell(helped)}.")
        if hurt:
            lines.append(f"Least useful: {tell(hurt)}.")
        return "\n".join(lines)
