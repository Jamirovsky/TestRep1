"""The autopilot: looks at everything, decides what is most worth doing, does it, and says why.

Each market goes through the same life:

    study it  ->  see what luck could do  ->  examine the best  ->  leave it alone

and then waits for new data. Leaving it alone matters as much as the rest: a market's history can
only answer so many questions honestly, and asking more is how a search starts to fit noise.

`decide` only reads, so a decision can always be explained before it is carried out.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

import numpy as np

from .data import FETCHERS, DataError, iso
from .luck import WORN_OUT
from .workspace import Workspace

STEP_IDEAS = 200  # ideas per step, so it can be interrupted every few seconds
IDEAS_PER_BAR = 1  # a history of n bars gets at most n ideas
MIN_IDEAS = 800  # before a market can be called studied out
STALE_WINDOW, STALE_SHARE = 300, 0.04  # studied out when fewer than this share of recent ideas were worth keeping
FREE_LOOKS = 3  # looks at a market's holdout before more must be earned
BARS_PER_LOOK = 60  # new bars that earn one more look
REFRESH = {"1d": 6 * 3600, "4h": 3600, "1h": 1800}  # seconds between checks for new bars
TRY_AGAIN = 6 * 3600  # seconds before asking again for a market that would not load
PAPER_CAPITAL = 10_000
PAPER_MIN_BARS = 20  # before a paper account can be judged
PAPER_PROVEN = 0.95

ALLOWED = {"update_data": True, "add_markets": True, "open_paper": True}

# Where to look next once every loaded market has been studied out. Each is a set of related but
# different symbols, because an idea that only works on one of them is probably luck.
FRONTIER = [
    ("us-assets", "yahoo", ["SPY", "QQQ", "IWM", "EFA", "TLT", "GLD"], "2005-01-01", "US stocks, bonds and gold"),
    ("us-sectors", "yahoo", ["XLK", "XLF", "XLE", "XLV", "XLI", "XLP", "XLU", "XLY", "XLB"], "2002-01-01", "US stock sectors"),
    ("crypto-majors", "binance", ["BTCUSDT", "ETHUSDT", "BNBUSDT", "LTCUSDT"], "2017-08-01", "large cryptocurrencies"),
    ("countries", "yahoo", ["EWJ", "EWG", "EWU", "EWC", "EWA", "EWZ", "EWH", "EWW"], "2002-01-01", "country stock funds"),
    # Funds, because Yahoo's own exchange rates contain jumps that never happened.
    ("currencies", "yahoo", ["FXE", "FXB", "FXY", "FXA", "FXC", "FXF"], "2007-03-01", "currency funds"),
    ("commodities", "yahoo", ["GLD", "SLV", "USO", "DBA", "DBB", "UNG"], "2007-06-01", "commodity funds"),
]


@dataclass
class Action:
    kind: str  # update | paper-review | paper-open | research | luck | exam | settle | explore | rest
    why: str
    universe: str | None = None
    detail: dict = field(default_factory=dict)


@dataclass
class Study:
    """How far the brain has got with one market."""

    universe: str
    synthetic: bool
    ideas: int
    limit: int
    best: float | None
    luck: float | None
    luck_ideas: int
    looks: int
    allowance: int
    bars_to_next_look: int
    stage: str  # studying | choosing | done
    note: str


def link(card: dict) -> dict:
    """Points from a message to a strategy."""
    return {"label": card["name"], "strategy": card["id"], "universe": card["universe"]}


def study(ws: Workspace, u: dict) -> Study:
    memory, name, lab = ws.memory, u["name"], ws.lab(u["name"])
    ideas, limit = memory.ideas(name), max(MIN_IDEAS, lab.dev_bars * IDEAS_PER_BAR)
    kept, window = memory.recent_keepers(name, STALE_WINDOW)
    stale = (ideas >= MIN_IDEAS and kept < STALE_SHARE * window) or memory.setting(f"exhausted:{name}") == ideas
    looks = memory.looks(name)
    created = datetime.fromisoformat(u["created_at"].replace("Z", "+00:00")).timestamp()
    fresh = max(int(np.sum(b.ts > created)) for b in lab.full)
    allowance = FREE_LOOKS + fresh // BARS_PER_LOOK
    line = ws.luck(name).line()
    best = memory.best(name)
    settled = memory.setting(f"settled:{name}") == [ideas, looks, allowance]
    waiting = (looks - allowance + 1) * BARS_PER_LOOK - fresh % BARS_PER_LOOK
    if looks >= allowance:  # without an exam to sit, more ideas could only fit noise
        stage, note = "done", f"exams used up; {waiting} new bars earn another"
    elif ideas < limit and not stale:
        stage, note = "studying", f"{ideas:,} of at most {limit:,} ideas tried"
    elif settled:
        stage = "done"
        note = "nothing left that beats luck" if line and (best is None or best <= line.best) else "nothing new left to examine"
    else:
        stage, note = "choosing", "studied out; checking the best ideas"
    # Luck that has had fewer tries is no fair comparison, unless it is already ahead.
    fair = line and (line.ideas >= ideas or (best is not None and best <= line.best))
    return Study(name, u["source"] == "synthetic", ideas, limit, best, line.best if fair else None,
                 line.ideas if line else 0, looks, allowance, waiting, stage, note)


class Autopilot:
    def __init__(self, ws: Workspace, should_stop: Callable[[], bool] = lambda: False,
                 on_progress: Callable[[dict], None] = lambda _: None, clock: Callable[[], float] = time.time):
        self.ws, self.memory, self.should_stop, self.on_progress, self.clock = ws, ws.memory, should_stop, on_progress, clock

    def allowed(self, what: str) -> bool:
        return (self.memory.setting("allowed") or {}).get(what, ALLOWED[what])

    # -- deciding

    def decide(self) -> Action:
        """The most useful thing to do right now, most urgent first."""
        universes = self.memory.universes()
        return (self._stale_data(universes) or self._paper_news() or self._worth_following(universes)
                or self._research(universes) or self._new_ground(universes) or self._rest(universes))

    def _due(self, u: dict) -> float:
        """When this market should next be checked for new bars."""
        return self.memory.setting(f"checked:{u['name']}", 0) + REFRESH.get(u["interval"], 6 * 3600)

    def _stale_data(self, universes) -> Action | None:
        if self.allowed("update_data"):
            for u in universes:
                if u["source"] in FETCHERS and self._due(u) <= self.clock():
                    return Action("update", "Prices may have moved on since I last looked.", u["name"])
        return None

    def _paper_news(self) -> Action | None:
        for p in self.memory.papers():
            if p["stop_ts"] is None:
                last = max(int(b.ts[-1]) for b in self.ws.lab(p["universe"]).full)
                if last > max(p["start_ts"], self.memory.setting(f"reviewed:{p['id']}", 0)):
                    return Action("paper-review", "New prices arrived for a strategy I am following on paper.", p["universe"],
                                  {"paper": p["id"], "last": last})
        return None

    def _worth_following(self, universes) -> Action | None:
        if self.allowed("open_paper"):
            followed = {(p["strategy_id"], p["universe"]) for p in self.memory.papers()}
            for u in universes:
                for status in ("validated", "promising"):
                    for c in self.memory.strategies(u["name"], status):
                        if u["source"] != "synthetic" and (c["id"], u["name"]) not in followed:
                            return Action("paper-open", f"{c['name']} is {status}. Only prices nobody has seen yet can settle it.",
                                          u["name"], {"strategy": c["id"]})
        return None

    def _research(self, universes) -> Action | None:
        focus = self.memory.setting("focus")
        open_studies = [s for s in (study(self.ws, u) for u in universes) if s.stage != "done"]
        # Finish what is furthest along; real markets before made-up ones; the owner's choice before all.
        open_studies.sort(key=lambda s: (s.universe != focus, s.synthetic, s.stage != "choosing", -s.ideas / s.limit, s.universe))
        for s in open_studies:
            if s.stage == "studying":
                return Action("research", f"{s.universe} still has questions worth asking: {s.note}.", s.universe, {"left": s.limit - s.ideas})
            best = self.ws.brain(s.universe).candidate()
            if best is None:
                return Action("settle", f"No idea on {s.universe} has earned a look at the sealed data.", s.universe)
            if s.luck_ideas < s.ideas:
                return Action("luck", f"The best idea on {s.universe} scores {best['score']:.2f}. Before I believe it, I want to know "
                                      "what the same search finds where there is nothing to find.", s.universe)
            return Action("exam", f"It scores {best['score']:.2f} and luck only managed {s.luck:.2f}, so it has earned one look at the "
                                  "sealed data.", s.universe, {"strategy": best["id"]})
        return None

    def _unreachable(self) -> dict[str, float]:
        """Markets that would not load, and when that was tried."""
        return self.memory.setting("unreachable") or {}

    def _new_ground(self, universes) -> Action | None:
        if not self.allowed("add_markets"):
            return None
        have = {u["name"] for u in universes} | {name for name, at in self._unreachable().items() if at + TRY_AGAIN > self.clock()}
        owned = [set(u["symbols"]) for u in universes]
        for name, source, symbols, start, words in FRONTIER:
            if name not in have and not any(len(set(symbols) & o) > len(symbols) / 2 for o in owned):
                why = "I have no market to study yet" if not universes else "Everything loaded is studied out, and going over it again would only fit noise"
                return Action("explore", f"{why}, so I am turning to {words}.", name, {"source": source, "symbols": symbols, "start": start})
        return None

    def _rest(self, universes) -> Action:
        due = [self._due(u) for u in universes if u["source"] in FETCHERS] if self.allowed("update_data") else []
        lost = self._unreachable() if self.allowed("add_markets") else {}
        due += [at + TRY_AGAIN for name, at in lost.items() if name not in {u["name"] for u in universes}]
        until = max(min(due), self.clock() + 60) if due else self.clock() + 3600
        why = ("I have asked this data every question it can honestly answer. The next useful thing is new prices." if universes else
               "I could not load any market. I will try again later." if lost else "I have no market to study, and I am not allowed to add one.")
        return Action("rest", why, None, {"until": until})

    # -- doing

    def step(self) -> Action:
        """Decide, act, and note what came of it."""
        action = self.decide()
        self.on_progress({"stage": action.kind, "why": action.why, "universe": action.universe, "until": action.detail.get("until")})
        outcome = getattr(self, "_do_" + action.kind.replace("-", "_"))(action)
        if outcome:
            self.memory.log(action.kind, action.universe, action.why, outcome)
        return action

    def _do_update(self, a: Action) -> str | None:
        self.memory.set(f"checked:{a.universe}", self.clock())
        try:
            added = max(self.ws.update(a.universe).values())
        except DataError as err:
            return f"I could not refresh it, and will try again later: {err}"
        return f"{added} new {'bar' if added == 1 else 'bars'}." if added else None

    def _do_paper_review(self, a: Action) -> str:
        row = next(p for p in self.ws.paper_report() if p["id"] == a.detail["paper"])
        self.memory.set(f"reviewed:{row['id']}", a.detail["last"])
        worst = self.ws.lab(a.universe).develop(self.memory.spec(row["strategy_id"])).metrics()["max_drawdown"]
        about = [{"label": row["name"], "strategy": row["strategy_id"], "universe": a.universe}]
        known = f"{row['name']} is at {row['return']:+.1%} after {row['bars']} {'bar' if row['bars'] == 1 else 'bars'}"
        if row["bars"] >= PAPER_MIN_BARS and row["max_drawdown"] < 1.5 * worst:
            self.ws.stop_paper(row["id"])
            text = f"{known}. It fell {-row['max_drawdown']:.1%}, far beyond the {-worst:.1%} in its history, so I stopped following it."
            self.memory.write_journal(text, a.universe)
            self.memory.say("news", text, about)
            return text
        orders = [f"{x['next_open']} {x['symbol']}" for x in row["positions"] if x["next_open"] in ("buy", "sell short", "exit")]
        if orders:
            self.memory.say("news", f"On paper, {row['name']} will {', '.join(orders)} at the next open.", about)
        if (row["confidence"] or 0) >= PAPER_PROVEN and not self.memory.setting(f"proven:{row['id']}"):
            self.memory.set(f"proven:{row['id']}", True)
            text = f"{known}. That is {row['confidence']:.0%} confidence on prices that did not exist when it was invented."
            self.memory.write_journal(text, a.universe)
            self.memory.say("news", text, about)
            return text
        return known + "."

    def _do_paper_open(self, a: Action) -> str:
        self.ws.open_paper(a.detail["strategy"], a.universe, PAPER_CAPITAL)
        card = self.memory.strategy(a.detail["strategy"], a.universe)
        self.memory.say("news", f"{card['name']} on {a.universe} is {card['status']}, so I am following it with {PAPER_CAPITAL:,} of pretend money.", [link(card)])
        return f"Opened a paper account with {PAPER_CAPITAL:,} of pretend money. It trades from the next new bar."

    def _do_research(self, a: Action) -> str:
        before = self.memory.ideas(a.universe)
        wanted = min(STEP_IDEAS, a.detail["left"])  # never past the limit
        batch = min(40, wanted)
        s = self.ws.brain(a.universe).research(generations=wanted // batch, batch=batch, exams=0, journal=False,
                                               should_stop=self.should_stop, on_progress=self.on_progress)
        if s["state"] == "finished" and s["trials"] <= WORN_OUT * wanted:  # hardly anything new comes to mind
            self.memory.set(f"exhausted:{a.universe}", before + s["trials"])
        best = "nothing worth keeping yet" if s["best_after"] is None else f"the best scores {s['best_after']:.2f}"
        return f"{before + s['trials']:,} ideas tried in all; {best}."

    def _do_luck(self, a: Action) -> str | None:
        line = self.ws.luck(a.universe).catch_up(self.memory.ideas(a.universe), self.should_stop, self.on_progress)
        if line is None:
            return None
        return f"With {line.ideas:,} ideas on each of {line.worlds} coin-flip markets, pure luck reached {line.best:.2f}."

    def _do_exam(self, a: Action) -> str | None:
        card = self.ws.brain(a.universe).examine(a.detail["strategy"], self.on_progress, self.should_stop)
        if card["status"] == "idea":
            return None
        broken = next((g for g in card["gates"] if not g["passed"]), None)
        text = f"{card['name']}: {card['status']}" + (f" ({broken['label'].lower()}: {broken['detail']})." if broken else ", every check passed.")
        self.memory.write_journal(text, a.universe)
        if card["holdout"]:  # being too weak for the exam is everyday work, not news
            came_out = {"validated": "It passed every check.", "promising": "It did well, but luck could still explain that.",
                        "failed": "It did not hold up."}[card["status"]]
            self.memory.say("news", f"I tested {card['name']} on prices of {a.universe} it had never seen. {came_out}", [link(card)])
        return text

    def _do_settle(self, a: Action) -> str:
        s = study(self.ws, self.ws.universe(a.universe))
        self.memory.set(f"settled:{a.universe}", [s.ideas, s.looks, s.allowance])
        line = self.ws.luck(a.universe).line()
        text = f"Finished with {a.universe} after {s.ideas:,} ideas and {s.looks} {'exam' if s.looks == 1 else 'exams'}."
        if line and s.best is not None:
            text += f" The best left scores {s.best:.2f}; luck reached {line.best:.2f}."
        self.memory.write_journal(text, a.universe)
        self.memory.say("news", text + (" Nothing there beats luck." if line and s.best is not None and s.best <= line.best else ""))
        return text

    def _do_explore(self, a: Action) -> str:
        try:
            u = self.ws.fetch(a.universe, a.detail["source"], a.detail["symbols"], "1d", a.detail["start"])
        except DataError as err:
            self.memory.set("unreachable", {**self._unreachable(), a.universe: self.clock()})
            return f"I could not load it, and will try again later: {err}"
        self.memory.set(f"checked:{a.universe}", self.clock())
        return f"Loaded {', '.join(u['symbols'])}. Everything from {iso(u['holdout_start'])} on is sealed."

    def _do_rest(self, a: Action) -> str:
        return "Resting until " + datetime.fromtimestamp(a.detail["until"], timezone.utc).strftime("%Y-%m-%d %H:%M UTC") + "."


def briefing(ws: Workspace, since: str | None = None) -> str:
    """What the owner should know, in a few spoken sentences."""
    memory, universes = ws.memory, ws.memory.universes()
    if not universes:
        return "I have no market to study yet. Start the autopilot and I will load one, or name some symbols for me."
    lines = []
    news = memory.since(since or "")
    ideas = sum(news["ideas"].values())
    when = "Since we last spoke" if since else "So far"
    if ideas:
        lines.append(f"{when} I have tried {ideas:,} ideas on {', '.join(news['ideas'])}.")
    for c in [c for c in news["exams"] if c["holdout"]][-3:]:
        came_out = {"validated": "passed", "promising": "did well, but not beyond luck", "failed": "failed"}[c["status"]]
        lines.append(f"{c['name']} on {c['universe']} was tested on unseen data and {came_out}.")
    real = [u["name"] for u in universes if u["source"] != "synthetic"]
    sound = [c for name in real for c in memory.strategies(name) if c["status"] in ("validated", "promising")]
    validated = [c for c in sound if c["status"] == "validated"]
    if validated:
        lines.append(f"{len(validated)} {'strategy has' if len(validated) == 1 else 'strategies have'} passed every check on real markets: {', '.join(c['name'] for c in validated[:3])}.")
    elif sound:
        lines.append(f"Nothing has passed every check on a real market. {sound[0]['name']} is the most promising, but luck could still explain it.")
    elif real:
        lines.append("Nothing on a real market has held up yet, so I would not risk money on any of this.")
    accounts = [p for p in ws.paper_report() if not p["stopped"]]
    for p in accounts[:3]:
        lines.append(f"On paper, {p['name']} is at {p['return']:+.1%} after {p['bars']} {'bar' if p['bars'] == 1 else 'bars'}." if p["bars"] else
                     f"I am following {p['name']} on paper; it is waiting for its first new price.")
    orders = [f"{x['next_open']} {x['symbol']}" for p in accounts for x in p["positions"] if x["next_open"] in ("buy", "sell short", "exit")]
    if orders:
        lines.append(f"Paper orders for the next open: {', '.join(dict.fromkeys(orders))}.")
    return " ".join(lines) or "Nothing new to report."
