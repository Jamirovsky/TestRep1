"""The inventor: proposes strategies, keeps the best of each kind, learns, and sits exams.

This is a quality-diversity search (MAP-Elites): instead of one champion it holds the best
strategy of every kind. Two things are learned from memory and shape every new proposal: which
building blocks have earned their place, and which ways of inventing have been producing
improvements lately. Both see development data only.

Three rules keep it from going round in circles, or fitting noise ever more closely:
  - a strategy that behaves like one already kept is a copy, whatever its rules say;
  - each design gets a limited number of settings to try, and a gain must be worth having;
  - a strategy whose offspring keep disappointing is chosen as a parent less and less, and when
    all it can think of are repeats, it starts from scratch.
"""

from __future__ import annotations

from collections import Counter
from typing import Callable

import numpy as np

from .again import ALIKE, GIVEN, SEARCHES, Again
from .evaluate import Lab, gate, grid_step, knobs, look_up, turn
from .luck import LuckLine
from .memory import SHRINK, Memory, now
from .strategy import (BLOCKS, EXIT_BLOCKS, EXTRAS, MAX_ENTRY, MAX_EXIT, MAX_HOLD, MODES, STOP_ATR, STOP_KINDS, TAKE_ATR,
                       VOL_TARGET, SpecError, compares, design, families, meaningful, name, niche, normalize, spec_id)
from .words import STATUS, count, num, signed, whole

EXPLORE = 0.3  # share of block choices made with no regard to past results
LINEAGE_SIZE = 20
MIN_GAIN = 0.05  # a smaller improvement in score is noise, not progress
COPY = 0.9  # correlation of development returns above which one strategy is a copy of another
SAME_IDEA = 0.8  # stricter, for exams: above this, two strategies count as one idea
MAX_SETTINGS = 12  # settings tried per design
MAX_SETTINGS_DEVELOPING = 40  # the same, when asked to develop one strategy
TIRED = 10  # repeats in a row after which it starts from scratch instead
PATIENCE = 8  # offspring after which a parent is chosen half as often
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
    {"entry": [_when("strongest", n=120, pct=35)], "exit": [_when("strongest", n=120, pct=50)]},
    {"entry": [_when("strongest", n=250, pct=35), _when("roc", n=250, pct=0)], "exit": [_when("strongest", n=250, pct=50), _when("roc", n=250, pct=0)]},
    {"entry": [_when("laggard", n=5, pct=20), _when("sma_side", n=200)], "exit": [_when("laggard", n=5, pct=50)], "max_hold": 5},
]]

# The same for bars shorter than a day.
CLASSICS_INTRADAY = [normalize({**_plain, **s}) for s in [
    {"mode": "both", "entry": [_when("open_range", bars=4)], "exit": [], "stop": {"kind": "fixed", "atr": 2.0}, "max_hold": 20},
    {"mode": "both", "entry": [_when("day_break", days=1), _when("session", start=8, hours=8)], "exit": [],
     "stop": {"kind": "trail", "atr": 3.0}, "max_hold": 40},
    {"mode": "both", "entry": [_when("squeeze", n=20, pct=20), _when("donchian", n=20)],
     "exit": [_when("donchian", n=10)], "stop": {"kind": "trail", "atr": 3.0}},
    {"mode": "both", "entry": [_when("supertrend", n=10, k=3.0), _when("rsi", n=3, level=20)],
     "exit": [_when("supertrend", n=10, k=3.0)], "stop": {"kind": "fixed", "atr": 3.0}},
    {"mode": "both", "entry": [_when("stretch", n=20, k=2.0), _when("session", start=20, hours=10)],
     "exit": [_when("sma_side", n=20)], "max_hold": 20},
]]


class Brain:
    def __init__(self, memory: Memory, lab: Lab, universe: str, seed: int | None = None, luck: LuckLine | None = None,
                 again: Again | None = None):
        self.memory, self.lab, self.universe, self.luck, self.again = memory, lab, universe, luck, again
        self.seed = int(np.random.SeedSequence().generate_state(1)[0]) if seed is None else seed
        self.rng = np.random.default_rng(self.seed)
        self.weights: dict[str, dict[str, float]] = {}
        self.ops: dict[str, tuple[int, int]] = {}
        self.pool: dict[str, dict] = {}  # niche (or id, when developing one strategy) -> best known
        self.focus: str | None = None
        self.seeds: list[dict] = []  # ideas brought from outside, tried right after the classics
        self.children: Counter = Counter()
        self.settings_tried: Counter = Counter()  # per design
        self.kind_tried: Counter = Counter()  # per niche
        self.alone = len(lab.dev) < 2  # never compare symbols: there is no other, or the workspace does not want it
        self.daily = (memory.universe(universe) or {}).get("interval") == "1d"
        self.taste: dict = memory.setting("taste") or {}

    # -- learning

    def learn(self) -> None:
        """Turn remembered results into the odds used for the next proposals."""
        lift = {(x["role"], x["block"]): x["lift"] for x in self.memory.lessons(self.universe)}
        for role, keys in (("entry", list(BLOCKS)), ("exit", EXIT_BLOCKS)):
            pull = np.exp(np.clip([lift.get((role, k), 0.0) for k in keys], -1, 1) / 0.25)
            odds = (1 - EXPLORE) * pull / pull.sum() + EXPLORE / len(keys)
            if role == "entry":  # the owner's wishes
                favour, avoid = self.taste.get("favour", []), self.taste.get("avoid", [])
                odds *= [0 if BLOCKS[k].family in avoid else 3 if BLOCKS[k].family in favour else 1 for k in keys]
            fit = meaningful(self.daily, self.alone)
            odds *= [k in fit for k in keys]
            self.weights[role] = dict(zip(keys, odds / odds.sum()))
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
        spec = {"mode": str(self.rng.choice(MODES, p=[0.5, 0.2, 0.3])), "entry": entry, "exit": leave,
                "stop": chance(0.5, self._stop), "take_atr": chance(0.25, lambda: self._pick(TAKE_ATR)),
                "max_hold": chance(0.5, lambda: self._pick(MAX_HOLD)),
                "vol_target": chance(0.4, lambda: self._pick(VOL_TARGET)),
                }
        return spec | {k: chance(0.15, lambda: self._pick(EXTRAS[k])) for k in self._extras()}

    def _extras(self) -> list[str]:
        """The optional fields that mean something here."""
        return [k for k in EXTRAS if not self.daily or k not in ("exit_hour", "daily_max")]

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
        parts += [(k, None) for k in EXTRAS if k in spec]
        key, i = self._pick(parts)
        return {**spec, key: None if i is None else [c for k, c in enumerate(spec[key]) if k != i]}

    def _reshape(self, spec: dict) -> dict:
        key = self._pick(["mode", "stop", "take_atr", "max_hold", "vol_target", *self._extras()])
        if key in EXTRAS:
            return {**spec, key: self._pick(EXTRAS[key])}
        value = {"mode": lambda: self._pick(MODES), "stop": self._stop, "take_atr": lambda: self._pick(TAKE_ATR),
                 "max_hold": lambda: self._pick(MAX_HOLD), "vol_target": lambda: self._pick(VOL_TARGET)}[key]()
        return {**spec, key: value}

    def _cross(self, spec: dict, other: dict) -> dict:
        return {**other, "mode": spec["mode"], "entry": spec["entry"]}

    def _welcome(self, spec: dict) -> bool:
        if self.alone and compares(spec):
            return False
        if self.focus:
            return True  # asked for by name, which outranks a general wish
        avoid = self.taste.get("avoid", [])
        return spec["mode"] not in avoid and not set(families(spec)) & set(avoid)

    def _parent(self) -> dict:
        ranked = sorted((e for e in self.pool.values() if self._welcome(e["spec"])), key=lambda e: (-e["score"], e["id"]))
        if not ranked:
            raise SpecError("nobody to breed from")
        odds = 0.88 ** np.arange(len(ranked)) / (1 + np.array([self.children[e["id"]] for e in ranked]) / PATIENCE)
        return ranked[int(self.rng.choice(len(ranked), p=odds / odds.sum()))]

    def propose(self, afresh: bool = False) -> tuple[dict, str, list[str]]:
        """(strategy, how it was invented, parent ids)"""
        changes = {"tune": self._tune, "swap": self._swap, "add": self._add, "drop": self._drop, "reshape": self._reshape}
        choices = [*changes, "cross"] + ([] if self.focus else ["fresh"])
        while True:
            # Thompson sampling: try each method as often as its recent record deserves.
            record = {op: self.ops.get(op, (0, 0)) for op in choices}
            luck = {op: self.rng.beta(1 + won, 1 + tried - won) for op, (won, tried) in record.items()}
            op = "fresh" if afresh or not self.pool else max(luck, key=luck.get)
            try:
                if op == "fresh":  # of a few thoughts, take the least familiar
                    thoughts = [t for t in (normalize(self._fresh()) for _ in range(3)) if self._welcome(t)]
                    if not thoughts:
                        continue
                    return min(thoughts, key=lambda t: self.kind_tried[niche(t)]), op, []
                parent = self._parent()
                other = self._parent() if op == "cross" else None
                spec = normalize(self._cross(parent["spec"], other["spec"]) if other else changes[op](parent["spec"]))
                if self._welcome(spec):
                    return spec, op, [parent["id"]] + ([other["id"]] if other else [])
            except SpecError:
                continue  # an impossible combination; think again

    # -- remembering

    def _admit(self, entry: dict) -> tuple[bool, list[str]]:
        """(keep it?, ids of the weaker copies it replaces)"""
        if self.focus:
            if len(self.pool) >= LINEAGE_SIZE:
                worst = min(self.pool.values(), key=lambda e: e["score"])
                if entry["score"] <= worst["score"]:
                    return False, []
                del self.pool[worst["id"]]
            return True, []
        rival = self.pool.get(niche(entry["spec"]))
        if rival and entry["score"] < rival["score"] + MIN_GAIN:
            return False, []
        others = [e for e in self.pool.values() if e is not rival]
        alike = np.stack([e["shape"] for e in others]) @ entry["shape"] > COPY if others else []
        copies = [e for e, same in zip(others, alike) if same]
        if any(entry["score"] < c["score"] + MIN_GAIN for c in copies):
            return False, []
        for c in copies:
            del self.pool[niche(c["spec"])]
        return True, [c["id"] for c in copies]

    def _try(self, spec: dict, op: str, parents: list[str], run_id: int | None) -> bool:
        score, shape = self.lab.measure(spec)
        entry = {"id": spec_id(spec), "spec": spec, "score": score, "shape": shape}
        kept, replaced = self._admit(entry)
        self.memory.record(spec, self.universe, score, op, kept, parents, run_id)
        if kept:
            self.pool[entry["id"] if self.focus else niche(spec)] = entry
            if not self.focus or self._leads_its_kind(entry):
                self.memory.archive(self.universe, entry["id"], replaced)
        self._count(spec, parents)
        return kept

    def _leads_its_kind(self, entry: dict) -> bool:
        """While developing one strategy: is this also the best of its kind overall?"""
        best = self.kind_best.get(niche(entry["spec"]), -np.inf)
        if entry["score"] < best + MIN_GAIN:
            return False
        self.kind_best[niche(entry["spec"])] = entry["score"]
        return True

    def _count(self, spec: dict, parents: list[str]) -> None:
        self.children.update(parents)
        self.settings_tried[design(spec)] += 1
        self.kind_tried[niche(spec)] += 1

    # -- the research loop

    def research(self, generations: int = 20, batch: int = 40, exams: int = 3, focus: str | None = None,
                 on_progress: Callable[[dict], None] = lambda _: None, should_stop: Callable[[], bool] = lambda: False,
                 journal: bool = True) -> dict:
        """Invent, test and remember; then examine the best on the sealed holdout."""
        memory, elites = self.memory, self.memory.elites(self.universe)
        tried = memory.specs(self.universe)
        self.focus = focus
        self.kind_best = {e["niche"]: e["score"] for e in elites}
        self.children = Counter(memory.children(self.universe))
        self.settings_tried = Counter(design(spec) for spec in tried.values())
        self.kind_tried = Counter(niche(spec) for spec in tried.values())
        most_settings = MAX_SETTINGS_DEVELOPING if focus else MAX_SETTINGS
        before = elites[0]["score"] if elites else None
        if focus:
            spec = memory.spec(focus)
            if spec is None:
                raise KeyError(f"não há nenhuma estratégia {focus!r} na memória")
            before, shape = self.lab.measure(spec)
        run_id = memory.start_run(self.universe, focus, self.seed, before)
        trials = recalled = kept = 0
        opening: list[tuple] = []
        if focus:
            self.pool = {focus: {"id": focus, "spec": spec, "score": before, "shape": shape}}
            if focus not in tried:
                memory.record(spec, self.universe, before, "transfer", False, [], run_id)
                tried[focus] = spec
        else:
            self.pool = {e["niche"]: {**e, "shape": self.lab.measure(e["spec"])[1]} for e in elites}
            opening = [(s, "classic", []) for s in CLASSICS + ([] if self.daily or not CLASSICS else CLASSICS_INTRADAY)]
            opening += [(s, "catalogue", []) for s in self.seeds]
            for teacher in memory.teachers(self.universe)[1:]:
                opening += [(e["spec"], "transfer", []) for e in memory.elites(teacher)[:5]]
            opening = [o for o in opening if spec_id(o[0]) not in tried and self._welcome(o[0])]
        state = "finished"
        try:
            for generation in range(1, generations + 1):
                self.learn()
                for _ in range(batch):
                    if should_stop():
                        state = "stopped"
                        break
                    for repeats in range(50):
                        spec, op, parents = opening.pop(0) if opening else self.propose(afresh=repeats >= TIRED and not focus)
                        if spec_id(spec) not in tried and self.settings_tried[design(spec)] < most_settings:
                            break
                        recalled += 1
                    else:
                        continue  # there is nothing left to think of
                    tried[spec_id(spec)] = spec
                    kept += self._try(spec, op, parents, run_id)
                    trials += 1
                best = max((e["score"] for e in self.pool.values()), default=None)
                memory.update_run(run_id, trials=trials, recalled=recalled, best_after=best)
                on_progress({"stage": "inventing", "run_id": run_id, "generation": generation, "generations": generations,
                             "trials": trials, "recalled": recalled, "best": best, "kinds": len(self.pool)})
                if state == "stopped":
                    break
            examined = [] if state == "stopped" else self.sit_exams(exams, on_progress, should_stop)
        except BaseException:
            memory.update_run(run_id, state="interrupted")
            raise
        looks = sum(c["holdout"] is not None for c in examined)
        memory.update_run(run_id, state=state, looks=looks, finished_at=now())
        summary = {"run_id": run_id, "state": state, "trials": trials, "recalled": recalled, "kept": kept,
                   "best_before": before, "best_after": best, "examined": examined}
        if journal:
            memory.write_journal(self._reflect(summary), self.universe, run_id)
        return summary

    def keep_trying(self, ideas: int) -> None:
        """Only search, for up to `ideas` more ideas."""
        while ideas > 0:
            batch = min(ideas, 40)
            self.research(generations=1, batch=batch, exams=0)
            ideas -= batch

    # -- exams

    def _given(self, card: dict) -> bool:
        """Was this idea, or the one whose settings were tuned to make it, brought from outside?"""
        if card["origin"] == "optimize":
            before = [self.memory.strategy(p, self.universe) for p in card["parents"]]
            return any(self._given(c) for c in before if c and c["id"] != card["id"])
        return card["origin"] in GIVEN

    def twin(self, spec: dict) -> tuple[str, float] | None:
        """(name, likeness) of the strategy most like this one among those shown the holdout, if too alike."""
        shape, sid = self.lab.measure(spec)[1], spec_id(spec)
        alike = [(o["name"], float(self.lab.measure(o["spec"])[1] @ shape)) for o in self.memory.opened(self.universe) if o["id"] != sid]
        closest = max(alike, key=lambda x: x[1], default=None)
        return closest if closest and closest[1] > SAME_IDEA else None

    def candidate(self) -> dict | None:
        """The best strategy that has earned a look at the holdout, as far as is known without paying for one.

        Being passed over depends only on having been examined, never on how the exam went, so
        nothing about the sealed data leaks into the choice.
        """
        line = self.luck.line() if self.luck else None
        if self.focus:
            queue = [e for e in sorted(self.pool.values(), key=lambda e: -e["score"]) if e["id"] != self.focus]
        else:
            queue = [e for e in self.memory.elites(self.universe) if not e["examined"]]
        for e in queue:
            if e["score"] <= max(0, line.best if line else 0):
                return None  # luck did as well with this much searching, and its line only ever rises
            if self.memory.strategy(e["id"], self.universe)["status"] == "idea" and not self.twin(e["spec"]):
                return e
        return None

    def examine(self, sid: str, on_progress=lambda _: None, should_stop=lambda: False) -> dict:
        """Put one remembered strategy through its checks; open the holdout only if it earns that."""
        card = self.memory.strategy(sid, self.universe)
        if card is None:
            raise KeyError(f"a estratégia {sid!r} não foi testada em {self.universe}")
        if card["status"] != "idea":
            return card  # one exam each, no second chances
        twin = self.twin(card["spec"])
        gates = [gate("Ideia nova", twin is None, f"move-se {twin[1]:.0%} como outra que já viu os dados selados ({twin[0]})"
                      if twin else "diferente de tudo o que já viu os dados selados")]
        gates += self.lab.dev_gates(card["spec"])
        if card["origin"] != "user" and all(g["passed"] for g in gates):  # your own idea was not picked from thousands
            line = self.luck.catch_up(self.memory.ideas(self.universe), should_stop, on_progress)
            if line is None:
                return card  # stopped before luck could be measured
            gates.append(gate("Bate a sorte pura", card["score"] > line.best,
                              f"pontuação {num(card['score'])}; a mesma procura em {line.worlds} mercados de cara ou coroa chegou a {num(line.best)}"))
        if not self._given(card) and all(g["passed"] for g in gates):  # last, because it takes the longest
            if not self.again.catch_up(self.memory.ideas(self.universe), should_stop, on_progress):
                return card
            likeness = self.again.likeness(card["spec"])
            gates.append(gate("Outra procura chega ao mesmo", likeness >= ALIKE,
                              f"em {SEARCHES} procuras novas, começadas do zero, a ideia mais parecida move-se {likeness:.0%} como esta; "
                              f"precisa de {ALIKE:.0%}"))
        holdout = raw = None
        if all(g["passed"] for g in gates):
            holdout, raw = self.lab.holdout_exam(card["spec"])
        self.memory.record_exam(sid, self.universe, gates, holdout, raw)
        return self.memory.strategy(sid, self.universe)

    def sit_exams(self, looks: int, on_progress=lambda _: None, should_stop=lambda: False) -> list[dict]:
        """Examine the best candidates until `looks` of them have seen the holdout, or none is left."""
        done, spent = [], 0
        while spent < looks and len(done) < looks * 6 and not should_stop():
            best = self.candidate()
            if best is None:
                break
            card = self.examine(best["id"], on_progress, should_stop)
            if card["status"] == "idea":
                break  # stopped on the way
            done.append(card["id"])
            spent += card["holdout"] is not None
            on_progress({"stage": "examining", "examined": len(done), "looks": spent,
                         "last": f"{card['name']}, " + ("dados selados abertos" if card["holdout"] else "rejeitada no desenvolvimento")})
        return [self.memory.strategy(sid, self.universe) for sid in done]  # re-read: later looks lower earlier confidence

    def _reflect(self, s: dict) -> str:
        """The journal entry: what was tried, what came of it, what seems to work."""
        goal = f"a desenvolver {name(self.memory.spec(self.focus))}" if self.focus else "à procura de estratégias novas"
        lines = [f"Pesquisa {s['run_id']} em {self.universe}, {goal}: testei {count(s['trials'], 'ideia nova', 'ideias novas')} e saltei "
                 f"{whole(s['recalled'])} já tentadas ou gastas."]
        if s["state"] == "stopped":
            lines[0] += " Parou a meio, por isso não houve exames."
        if s["best_after"] is None:
            return lines[0]
        if s["best_before"] is None:
            lines.append(f"Melhor pontuação no desenvolvimento até agora: {num(s['best_after'])}.")
        elif s["best_after"] > s["best_before"]:
            lines.append(f"A melhor pontuação no desenvolvimento subiu de {num(s['best_before'])} para {num(s['best_after'])}.")
        else:
            lines.append(f"A melhor pontuação no desenvolvimento ficou em {num(s['best_before'])}.")
        turned_away = [c for c in s["examined"] if c["status"] == "rejected"]
        if turned_away:
            lines.append("Uma ideia que parecia forte falhou nas verificações e não chegou a ver os dados selados." if len(turned_away) == 1 else
                         f"{len(turned_away)} ideias que pareciam fortes falharam nas verificações e não chegaram a ver os dados selados.")
        for c in s["examined"]:
            if c["status"] == "rejected":
                continue
            broken = next((g for g in c["gates"] if not g["passed"]), None)
            lines.append(f"{c['name']}: {STATUS[c['status']]}" + (f" (não passou em “{broken['label']}”: {broken['detail']})." if broken else "."))
        line = self.luck.line() if self.luck else None
        if not s["examined"] and line and s["best_after"] <= line.best:
            lines.append(f"Nada chegou aos dados selados: a mesma procura em mercados de cara ou coroa chegou a {num(line.best)}, por isso a sorte explica isto.")
        lessons = [x for x in self.memory.lessons(self.universe) if x["role"] == "entry" and x["trials"] >= SHRINK]
        tell = lambda some: ", ".join(f"{x['label']} ({signed(x['lift'])} em {x['trials']})" for x in some)
        helped, hurt = [x for x in lessons if x["lift"] > 0][:3], [x for x in lessons[::-1] if x["lift"] < 0][:3]
        if helped:
            lines.append(f"Blocos de entrada que mais ajudaram: {tell(helped)}.")
        if hurt:
            lines.append(f"Os menos úteis: {tell(hurt)}.")
        return "\n".join(lines)
