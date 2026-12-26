"""Conversation: turns what the owner types or says into an answer or an action.

It understands a fixed set of requests, forgives typos, and runs entirely on this computer.
Nothing said here is sent anywhere, unless the owner has chosen to talk through Claude (claude.py).
"""

from __future__ import annotations

import re
import time
from difflib import get_close_matches
from typing import Callable

from .autopilot import FRONTIER, briefing, study
from .data import DataError
from .memory import now
from .strategy import BLOCKS, MODES, describe
from .workspace import Workspace

FAMILIES = sorted({b.family for b in BLOCKS.values()})
KINDS = {**{f: f for f in FAMILIES}, "volatile": "volatility", "breakouts": "breakout", "trends": "trend", "trending": "trend",
         "reversal": "reversion", "reversals": "reversion", "shorts": "short", "shorting": "short", "short": "short",
         "longs": "long", "long": "long"}
PACKS = {"crypto": "crypto-majors", "coins": "crypto-majors", "cryptocurrencies": "crypto-majors", "sectors": "us-sectors",
         "countries": "countries", "currencies": "currencies", "forex": "currencies", "commodities": "commodities",
         "stocks": "us-assets", "etfs": "us-assets", "bonds": "us-assets", "gold": "us-assets"}
HELP = ("I run the research myself, so you never have to ask for anything. But you can say: "
        "“brief me”, “what are you doing”, “why”, “start” or “pause”, “best strategies”, “explain 7f48”, "
        "“paper accounts”, “is it luck?”, “what have you learned”, “focus on crypto”, “favour momentum”, “avoid shorts”, "
        "“add NVDA, AMD, MSFT”, “paper trade 7f48”, or “remember that …”.")

# Checked in order; the first rule whose words all appear wins. Each word may be a set of synonyms.
RULES: list[tuple[str, list[set[str]]]] = [
    ("no_real_money", [{"broker", "real"}, {"money", "order", "orders", "trade", "account", "buy", "sell"}]),
    ("explain", [{"why", "how", "what", "explain", "show", "tell"}, {"#id"}]),
    ("paper_stop", [{"stop", "close", "quit", "unfollow", "dont", "end"}, {"paper", "follow", "following", "account", "accounts", "#id"}]),
    ("paper_open", [{"follow", "trade", "open", "start"}, {"#id"}]),
    ("explain", [{"#id"}]),
    ("no_real_money", [{"buy", "sell", "invest"}]),
    ("why", [{"why", "reason"}]),
    ("wish_clear", [{"forget", "clear", "reset"}, {"preferences", "preference", "wishes", "focus", "favourites"}]),
    ("stay", [{"stop", "dont", "never", "no"}, {"add", "adding", "more", "new"}, {"markets", "market"}]),
    ("avoid", [{"avoid", "without", "no", "stop", "never", "dont"}, {"#kind"}]),
    ("favour", [{"favour", "favor", "prefer", "focus", "more", "like", "study", "add", "only", "just"}, {"#kind"}]),
    ("focus", [{"focus", "study", "research", "work", "look", "explore", "concentrate"}, {"#market"}]),
    ("pack", [{"focus", "study", "research", "work", "look", "explore", "concentrate", "add", "load", "trade", "try"}, {"#pack"}]),
    ("add", [{"add", "load", "watch", "download"}]),
    ("pause", [{"pause", "stop", "halt", "wait", "sleep", "quiet"}]),
    ("start", [{"start", "resume", "go", "continue", "begin", "wake", "run", "carry"}]),
    ("luck", [{"luck", "lucky", "overfit", "overfitting", "overfitted", "noise", "trust", "honest", "sure",
                "confident", "certain"}]),
    ("lessons", [{"learned", "learnt", "learn", "lessons", "lesson", "works", "worked"}]),
    ("paper", [{"paper", "positions", "position", "orders", "order", "accounts", "account", "profit", "money",
                "trading"}]),
    ("best", [{"best", "top", "strategies", "strategy", "found", "results", "winners", "validated", "promising"}]),
    ("markets", [{"markets", "market", "data", "symbols", "#market"}]),
    ("doing", [{"doing", "status", "busy", "now", "progress", "working"}]),
    ("help", [{"help", "commands", "can", "who"}]),
    ("brief", [{"brief", "briefing", "report", "news", "update", "summary", "hello", "hi", "hey", "morning", "evening", "afternoon", "up", "away",
               "did", "done", "happened", "today", "yesterday", "new"}]),
]
VOCABULARY = sorted({w for _, needs in RULES for group in needs for w in group if not w.startswith("#")} | set(KINDS) | set(PACKS))


def understand(ws: Workspace, said: str) -> tuple[str, dict]:
    """(intent, what it is about)"""
    note = re.match(r"\s*(?:please\s+)?(?:remember|note)(?:\s+that)?[\s:,]+(.+)", said, re.I | re.S)
    if note:
        return "remember", {"text": note[1].strip()}
    raw = re.findall(r"[A-Za-z0-9^][A-Za-z0-9.^=_-]*", re.sub("['\u2019]", "", said))
    words = [w.lower().strip(".") for w in raw]
    names = {u["name"].lower(): u["name"] for u in ws.memory.universes()}
    found: dict = {"words": raw}
    heard = set()
    for w in words:
        if w in names:
            found["market"] = names[w]
            continue
        partial = [n for n in names if len(w) > 3 and w in n]
        if partial and (w in PACKS or w not in VOCABULARY):
            found["market"] = names[partial[0]]
            continue
        if re.fullmatch(r"[0-9a-f]{4,10}", w) and w not in VOCABULARY:
            try:
                found["id"] = ws.memory.find(w)
                continue
            except KeyError:
                pass
        close = [w] if w in VOCABULARY else get_close_matches(w, VOCABULARY, 1, 0.8) if len(w) > 3 else []
        heard.update(close)
        if close and close[0] in PACKS:
            found["pack"] = PACKS[close[0]]
        if close and close[0] in KINDS:
            found["kind"] = KINDS[close[0]]
    if found.get("pack") in names:
        found.setdefault("market", found["pack"])
    present = heard | {"#" + k for k in ("market", "id", "kind", "pack") if k in found}
    for intent, needs in RULES:
        if all(group & present for group in needs):
            return intent, found
    return "unknown", found


def respond(ws: Workspace, said: str, wake: Callable[[], None] = lambda: None) -> dict:
    """Answer, and act on it. Returns {"text", "links"}. Both sides of the talk are remembered."""
    if ws.memory.setting("claude", False):
        from .claude import converse  # needs this module, and an optional package
        return converse(ws, said, wake)
    ws.memory.say("you", said)
    intent, about = understand(ws, said)
    try:
        text, links = getattr(Replies(ws, wake), intent)(about)
    except (DataError, KeyError, ValueError) as err:
        text, links = f"I could not do that: {err.args[0] if err.args else err}", []
    ws.memory.say("brain", text, links)
    return {"text": text, "links": links, "intent": intent}


def link(card: dict) -> dict:
    return {"label": card["name"], "strategy": card["id"], "universe": card["universe"]}


class Replies:
    def __init__(self, ws: Workspace, wake: Callable[[], None]):
        self.ws, self.memory, self.wake = ws, ws.memory, wake

    def _real(self) -> list[dict]:
        found = [c for u in self.memory.universes() if u["source"] != "synthetic" for c in self.memory.strategies(u["name"])]
        return found or [c for u in self.memory.universes() for c in self.memory.strategies(u["name"])]

    def unknown(self, about):
        return "I did not follow that. " + HELP, []

    def help(self, about):
        return HELP, []

    def no_real_money(self, about):
        return ("I only trade pretend money. I have no connection to a broker, on purpose: "
                "what to do with real money is your decision, not mine."), []

    def brief(self, about):
        since = self.memory.setting("seen_at")
        text = briefing(self.ws, since)
        self.memory.set("seen_at", now())
        return text, []

    def doing(self, about):
        if not self.memory.setting("autopilot", False):
            return "I am paused. Say “start” and I will carry on by myself.", []
        last = self.memory.activity(1)
        return (f"{last[0]['why']} {last[0]['outcome']}" if last else "I am just getting started."), []

    def why(self, about):
        if "id" in about:
            return self.explain(about)
        last = self.memory.activity(1)
        return (last[0]["why"] if last else "I have not decided anything yet."), []

    def start(self, about):
        self.memory.set("autopilot", True)
        self.wake()
        return "Autopilot is on. I will study, test and follow strategies by myself, and tell you when something matters.", []

    def pause(self, about):
        self.memory.set("autopilot", False)
        self.wake()
        return "Paused. Everything so far is remembered, so I can pick up exactly here.", []

    def remember(self, about):
        self.memory.write_journal(about["text"], None, author="you")
        return "Noted in my journal.", []

    def explain(self, about):
        homes = self.memory.homes(about["id"])
        card = self.memory.strategy(about["id"], homes[0])
        rules = ". ".join(f"{k}: {v}" for k, v in describe(card["spec"]).items())
        verdict = {"validated": "It passed every check, including on data it had never seen.",
                   "promising": "It did well on unseen data, but luck could still explain that.",
                   "failed": "It did not hold up on unseen data.", "rejected": "It was too weak to be shown the sealed data.",
                   "idea": "It has only seen development data, which proves little."}[card["status"]]
        broken = next((g for g in card["gates"] if not g["passed"]), None)
        return f"{card['name']}. {rules}. {verdict}" + (f" {broken['label']}: {broken['detail']}." if broken else ""), [link(card)]

    def best(self, about):
        cards = [c for c in self._real() if c["status"] in ("validated", "promising")][:3]
        if cards:
            return "The ones that did best on unseen data: " + ", ".join(f"{c['name']} ({c['status']}, {c['confidence']:.0%} confidence)" for c in cards) + ".", [link(c) for c in cards]
        ideas = sorted((c for c in self._real() if c["status"] == "idea"), key=lambda c: -c["score"])[:3]
        if not ideas:
            return "I have nothing worth showing yet.", []
        return "Nothing has held up on unseen data yet. These look best in development, which proves little.", [link(c) for c in ideas]

    def paper(self, about):
        rows = [p for p in self.ws.paper_report() if not p["stopped"]]
        if not rows:
            return "No paper accounts are open. I open one when a strategy does well on unseen data.", []
        orders = [f"{x['next_open']} {x['symbol']}" for p in rows for x in p["positions"] if x["next_open"] in ("buy", "sell short", "exit")]
        text = " ".join(f"{p['name']} on {p['universe']}: {p['return']:+.1%} after {p['bars']} bars, buy and hold {p['market_return']:+.1%}." for p in rows[:5])
        return text + (f" At the next open: {', '.join(dict.fromkeys(orders))}." if orders else " No orders for the next open."), [
            {"label": p["name"], "strategy": p["strategy_id"], "universe": p["universe"]} for p in rows[:5]]

    def paper_open(self, about):
        universe = about.get("market") or self.memory.homes(about["id"])[0]
        self.ws.open_paper(about["id"], universe, 10_000)
        return "Done. I will follow it with 10,000 of pretend money from the next new bar.", [link(self.memory.strategy(about["id"], universe))]

    def paper_stop(self, about):
        rows = [p for p in self.ws.paper_report() if not p["stopped"] and about.get("id") in (None, p["strategy_id"])]
        if not rows:
            return "I am not following that on paper.", []
        if "id" not in about and len(rows) > 1:
            return ("Which one? Say “stop following” and its code: " + ", ".join(p["name"] for p in rows) + "."), []
        for p in rows:
            self.ws.stop_paper(p["id"])
        return f"I stopped following {rows[0]['name']}, at {rows[0]['return']:+.1%} after {rows[0]['bars']} bars. Its record is kept.", []

    def stay(self, about):
        self.memory.set("allowed", {**(self.memory.setting("allowed") or {}), "add_markets": False})
        self.wake()
        return "I will stay with the markets I have. The “Add markets” switch turns that back on.", []

    def lessons(self, about):
        universes = self.memory.universes()
        name = about.get("market") or (max(universes, key=lambda u: (u["source"] != "synthetic", u["trials"]))["name"] if universes else None)
        lessons = [x for x in self.memory.lessons(name) if x["role"] == "entry" and x["trials"] >= 20] if name else []
        if not lessons:
            return "Not enough yet to call a lesson.", []
        tell = lambda some: ", ".join(x["label"] if x["label"][1].isupper() else x["label"].lower() for x in some)
        return (f"On {name}, entries built on {tell(lessons[:3])} have scored best, and {tell(lessons[:-4:-1])} worst. "
                "That is from development data only, and it steers what I try next."), []

    def luck(self, about):
        parts = []
        reality = self.memory.reality()
        if reality:
            score, unseen, n = reality
            parts.append(f"Across {n} exams on real markets, ideas that typically scored {score:.2f} in development managed {unseen:.2f} on unseen data. That gap is overfitting, and why I trust only the second number.")
        for u in self.memory.universes():
            s = study(self.ws, u)
            if s.luck is not None and s.best is not None:
                parts.append(f"On {s.universe}, pure luck reached {s.luck:.2f} and my best idea {s.best:.2f}.")
        parts.append("I stop studying a market when it has nothing new to teach, and count every look at sealed data against all results.")
        return " ".join(parts), []

    def markets(self, about):
        studies = [study(self.ws, u) for u in self.memory.universes() if about.get("market") in (None, u["name"])]
        return " ".join(f"{s.universe}: {s.note}." for s in studies) or "No markets loaded yet.", []

    def focus(self, about):
        self.memory.set("focus", about["market"])
        self.wake()
        s = study(self.ws, self.ws.universe(about["market"]))
        return f"{s.universe} goes first from now on." + (f" It is already studied out, though: {s.note}." if s.stage == "done" else ""), []

    def pack(self, about):
        name, source, symbols, start, words = next(p for p in FRONTIER if p[0] == about["pack"])
        self.ws.fetch(name, source, symbols, "1d", start)
        self.memory.set(f"checked:{name}", time.time())
        return self._next(name, f"Loaded {words} as {name}: {', '.join(symbols)}. I will study them next.")

    def _next(self, name: str, text: str):
        self.memory.set("focus", name)
        self.wake()
        return text, []

    def _wish(self, kinds: set[str], add: str, other: str):
        taste = self.memory.setting("taste") or {}
        taste = {add: sorted({*taste.get(add, []), *kinds}), other: [k for k in taste.get(other, []) if k not in kinds]}
        avoid = set(taste.get("avoid", []))
        directional = {b.family for b in BLOCKS.values() if b.directional}
        if directional <= avoid or set(MODES) - {"both"} <= avoid:
            raise ValueError("that would leave me nothing to build with")
        self.memory.set("taste", taste)
        self.wake()

    def avoid(self, about):
        self._wish({about["kind"]} | ({"both"} if about["kind"] in MODES else set()), "avoid", "favour")
        return f"Understood. No more {about['kind']} ideas.", []

    def favour(self, about):
        if about["kind"] in ("long", "short"):
            return self.avoid({"kind": "short" if about["kind"] == "long" else "long"})
        self._wish({about["kind"]}, "favour", "avoid")
        return f"I will lean towards {about['kind']} ideas, and judge them just as hard.", []

    def wish_clear(self, about):
        self.memory.set("taste", {})
        self.memory.set("focus", None)
        self.wake()
        return "Back to my own judgement.", []

    def add(self, about):
        skip = {"and", "please", "the", "market", "markets", "data", "for", "to", "symbols", "symbol", "me", "also", "some", "a", "too", "now"}
        words = [w.lower() for w in about["words"]]
        start = next((i + 1 for i, w in enumerate(words) if w in ("add", "load", "watch", "download")), 0)
        symbols = [w.strip(".") for w in words[start:] if w not in skip]
        if not symbols:
            return "Tell me which symbols, for example “add NVDA, AMD, MSFT”.", []
        return self.load(symbols)

    def load(self, symbols: list[str]):
        symbols = list(dict.fromkeys(s.upper() for s in symbols))
        crypto = all(s.endswith("USDT") for s in symbols)
        name = "-".join(s.lower().replace("usdt", "") for s in symbols[:3]) + (f"-{len(symbols) - 3}more" if len(symbols) > 3 else "")
        name = re.sub(r"[^a-z0-9-]", "", name)[:40].strip("-")
        u = self.ws.fetch(name, "binance" if crypto else "yahoo", symbols, "1d", "2017-08-01" if crypto else "2005-01-01")
        self.memory.set(f"checked:{name}", time.time())
        alone = " One symbol is thin evidence, so expect little." if len(symbols) == 1 else ""
        return self._next(name, f"Loaded {', '.join(u['symbols'])} as {name}. I will study it next.{alone}")
