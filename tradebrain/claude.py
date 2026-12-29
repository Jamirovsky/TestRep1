"""Free conversation: Claude answers the owner, with the brain's memory and controls as its tools.

Off until the owner turns it on, because from then on what they say, and what Claude looks up here
to answer, is sent to Anthropic on the owner's own account. Signing in is left to Anthropic's
library: no key is ever asked for, or stored, here.

Claude can do what the owner can do in the app, with one exception: it cannot open sealed data.
"""

from __future__ import annotations

import functools
import json
import re
import threading
from dataclasses import asdict
from datetime import datetime
from typing import Callable, Literal

from .assistant import FAMILIES, PACKS, Replies, link
from .autopilot import ALLOWED, Autopilot, study
from .data import iso
from .strategy import EXIT_BLOCKS, MAX_ENTRY, MAX_EXIT, MAX_HOLD, STOP_ATR, TAKE_ATR, VOL_TARGET
from .words import KINDS as KIND_WORDS
from .workspace import Workspace, vocabulary

MODEL = "claude-opus-5-6"
STEPS = 8  # requests per message; each may use several tools
IDEAS_PER_MESSAGE = 3
WINDOW = 40  # messages of the past that Claude is shown, at most
PAPER_CAPITAL = 10_000
NO_PACKAGE = 'Falta instalar o pacote “anthropic”. Corre: pip install -e ".[claude]"'
NO_SIGN_IN = ("Não encontrei nenhuma sessão da Anthropic neste computador. Corre “ant auth login”, ou define ANTHROPIC_API_KEY e reinicia o TradeBrain. "
              "O README mostra como.")

PERSONA = """\
You are the voice of TradeBrain, a program on its owner's own computer. It invents trading strategies, tests them \
honestly, remembers every result, and follows the best with pretend money. You are talking with the owner. Speak as the \
brain itself ("I tested..."), in the language they write in.

They read your reply as plain text in a small chat box, and it may be read aloud. So write short, natural sentences \
without Markdown, tables or symbols, usually one to four of them, and more only when they ask for detail. Name a \
strategy by its name, such as "Compra · momento + tendência · 7f48".

How the program works:
- An autopilot decides what to do next: it studies markets, tries ideas, and rests when there is nothing left to learn.
- An idea is scored on development data. The score is like a yearly Sharpe ratio, after taking out what simply riding \
the market earns and a charge for being erratic or complicated. The newest quarter of each market's history is sealed. An idea is shown it \
once, and only if it beats what pure luck reaches on coin-flip copies of the same market, and a separate search begun from nothing reaches an idea that moves like it. Each look at sealed data \
makes every result less certain.
- Statuses: "idea" has only seen development data, which proves little. "promising" did well on sealed data, but luck \
could still explain it. "validated" passed everything. "failed" did not hold up on sealed data. "rejected" was too weak, \
or too much one search's own find, to be shown it. The app is in European Portuguese, and calls them "ideia", "promissora", "validada", "falhou" and "rejeitada".
- Paper accounts trade pretend money on prices that did not exist when the strategy was invented. They are the best test.

Look things up before you state them. Every number, name or status you give comes from a tool, and the research moves on \
between messages, so look again rather than repeat an old answer. When results are weak, say so plainly. Most ideas \
do not survive, and the owner wants the truth more than good news.

Change something only when the owner asks for it, and ask first when it is unclear what they want. Say that something \
is done only after its tool has succeeded. If a tool fails, say what went wrong.

Test a strategy when the owner describes one, following their rules as closely as the building blocks allow, and tell \
them where you had to differ. You have read about what markets did in the past, sealed period included, so a strategy \
you think up is not a fair test the way the autopilot's blind search is. If they ask you for ideas, tell them that. If \
they still want yours, test it, and say that only a paper account can judge it.

You cannot open sealed data. The owner can, with the exam button on a strategy's page, and the autopilot does it by \
itself when an idea has earned it.

There is no broker connection and no real money here. What to do with real money is the owner's decision: do not \
recommend buying or selling anything.

Some of your earlier messages are announcements that the program made by itself, in Portuguese, as things happened. Treat \
them as your own words.

Each message ends with an <app_note> that the program adds, not the owner."""

answering = threading.Lock()


def client():
    try:
        import anthropic
    except ImportError as err:
        raise ValueError(NO_PACKAGE) from err
    try:
        made = anthropic.Anthropic(timeout=180)
    except anthropic.CredentialsError as err:  # there is one, but it is damaged
        raise ValueError(f"A sessão da Anthropic neste computador não pode ser usada: {err}") from err
    if not (made.api_key or made.auth_token or made.credentials):
        raise ValueError(NO_SIGN_IN)
    return made


def trouble(err: Exception) -> str | None:
    """What went wrong with a request, for the owner. None if it was not the request's fault."""
    import anthropic

    if isinstance(err, anthropic.APIConnectionError):
        return "Não consegui chegar à Anthropic. Verifica a ligação à internet e tenta outra vez."
    if isinstance(err, (anthropic.CredentialsError, anthropic.AuthenticationError)):
        return "A Anthropic não aceitou a sessão ou a chave de API deste computador. Inicia sessão outra vez, ou verifica a chave."
    if isinstance(err, anthropic.PaymentRequiredError):
        return "A conta da Anthropic tem um problema de pagamento. Vê a faturação (Billing) em platform.claude.com."
    if isinstance(err, anthropic.RateLimitError):
        return "A conta da Anthropic chegou ao limite de pedidos. Espera um minuto e tenta outra vez."
    if isinstance(err, anthropic.InternalServerError):
        return "O serviço da Anthropic está com problemas. Tenta outra vez daqui a um minuto."
    if isinstance(err, anthropic.APIStatusError):
        return f"A Anthropic recusou o pedido: {err.api_message or err.message}"
    if isinstance(err, anthropic.AnthropicError):
        return f"O pedido à Anthropic falhou: {err}"
    return None


def check() -> None:
    """Can Claude be used from here? Asking is free. Raises ValueError saying what is missing."""
    ours = client()
    try:
        ours.models.retrieve(MODEL)
    except Exception as err:
        words = trouble(err)
        if words is None:
            raise
        raise ValueError(words) from err


def switch(ws: Workspace, on: bool) -> None:
    """Turn talking through Claude on, if it works from here, or off."""
    if on:
        check()
    ws.memory.set("claude", on)


def converse(ws: Workspace, said: str, wake: Callable[[], None] = lambda: None) -> dict:
    """Answer, and act on it. Returns {"text", "links"}. Both sides of the talk are remembered.

    When Claude cannot be reached, nothing else guesses at free speech instead: that could do the wrong thing.
    """
    if not answering.acquire(blocking=False):
        raise ValueError("Ainda estou a responder à tua última mensagem")
    try:
        talk = conversation(ws, said)
        ws.memory.say("you", said)
        hands = Hands(ws, wake)
        try:
            text = ask(hands, talk)
        except Exception as err:
            words = str(err) if isinstance(err, ValueError) else trouble(err)
            if words is None:
                raise
            text = f"Não consegui uma resposta do Claude. {words}"
            if hands.done:
                text += f" Antes disso, fiz isto: {'; '.join(hands.done)}."
        links = hands.links(text)
        ws.memory.say("brain", text, links)
        return {"text": text, "links": links, "intent": "claude"}
    finally:
        answering.release()


def conversation(ws: Workspace, said: str) -> list[dict]:
    """The recent talk, ending with what was just said and how things stand."""
    past = ws.memory.messages(WINDOW)
    # Old messages are dropped in blocks, so that the start stays the same, and cached, for a while.
    block = WINDOW // 2
    start = (past[-1]["id"] - block) // block * block if past else 0
    talk = [{"role": "user" if m["who"] == "you" else "assistant", "content": m["text"]} for m in past if m["id"] > start]
    if talk and talk[0]["role"] == "assistant":
        talk.insert(0, {"role": "user", "content": "(I opened the app.)"})
    notes = [f"- {note['text']}" for note in ws.memory.journal(limit=20, author="you")]
    state = [f"It is {datetime.now().astimezone().strftime('%A %d %B %Y, %H:%M')} where the owner is.",
             f"The autopilot is {'on' if ws.memory.setting('autopilot', False) else 'off'}."]
    if notes:
        state += ["Notes the owner has kept, newest first:", *notes]
    return talk + [{"role": "user", "content": [
        {"type": "text", "text": said, "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": "<app_note>\n" + "\n".join(state) + "\n</app_note>"}]}]


def ask(hands: "Hands", talk: list[dict]) -> str:
    """One answer from Claude, using the tools as often as it needs to."""
    answer = client().beta.messages.tool_runner(
        model=MODEL, max_tokens=16_000, output_config={"effort": "medium"}, messages=talk, tools=hands.tools(), max_iterations=STEPS,
        system=[{"type": "text", "text": PERSONA, "cache_control": {"type": "ephemeral"}}], cache_control={"type": "ephemeral"},
        # If a safety filter declines by mistake, another model answers. That needs plain requests, not a message thread.
        betas=["server-side-fallback-2026-07-01"], fallbacks="default", thread=False).until_done()
    words = "".join(b.text for b in answer.content if b.type == "text").strip()
    if answer.stop_reason == "refusal":
        return "O Claude recusou responder a isso."
    if answer.stop_reason == "tool_use":
        return "Isso precisava de mais passos do que os que me permito numa resposta. Pede-me para continuar, ou só uma parte."
    if answer.stop_reason not in ("end_turn", "stop_sequence"):
        return f"{words} (A minha resposta ficou cortada.)".strip()
    return words or "Não tenho nada a acrescentar."


def tidy(x):
    """Four decimals are plenty for talking about it, and to the owner a universe is a market."""
    if isinstance(x, float):
        return round(x, 4)
    if isinstance(x, dict):
        return {"market" if k == "universe" else k: tidy(v) for k, v in x.items()}
    return [tidy(v) for v in x] if isinstance(x, (list, tuple)) else x


Kind = Literal[(*FAMILIES, "long", "short")]
Pack = Literal[tuple(sorted(set(PACKS.values())))]
MEASURES = ("from", "to", "sharpe", "alpha_sharpe", "cagr", "max_drawdown", "trades", "win_rate", "exposure", "market_cagr", "market_sharpe")


class Hands:
    """What Claude can do here. The docstrings and type hints of the methods in TOOLS are what it reads."""

    TOOLS = ("overview", "list_strategies", "show_strategy", "show_lessons", "read_journal", "set_autopilot", "steer", "add_market",
             "follow_on_paper", "stop_following", "remember", "building_blocks", "test_strategy")

    def __init__(self, ws: Workspace, wake: Callable[[], None]):
        self.ws, self.memory, self.wake, self.replies = ws, ws.memory, wake, Replies(ws, wake)
        self.done: list[str] = []  # what really changed, whatever Claude says about it
        self.seen: dict[str, dict] = {}  # strategies that came up
        self.tested = 0

    def tools(self) -> list:
        from anthropic import beta_tool
        from anthropic.lib.tools import ToolError

        def wrap(method):
            @functools.wraps(method)
            def run(**given):
                try:
                    return json.dumps(tidy(method(**given)), ensure_ascii=False)
                except (KeyError, ValueError) as err:
                    raise ToolError(str(err.args[0]) if err.args else "that did not work") from err
            return beta_tool(run)

        return [wrap(getattr(self, name)) for name in self.TOOLS]

    def links(self, text: str) -> list[dict]:
        """For the page: what was done, then the strategies the answer mentions."""
        codes = set(re.findall(r"\b[0-9a-f]{4,10}\b", text))
        named = [c for c in self.seen.values() if any(c["id"].startswith(code) for code in codes)]
        return [{"done": words} for words in self.done] + [link(c) for c in named[:5]]

    def _brief(self, card: dict) -> dict:
        self.seen[card["id"]] = card
        return {k: card[k] for k in ("id", "name", "universe", "status", "origin", "score", "confidence")}

    # -- looking

    def overview(self) -> dict:
        """How everything stands right now.

        What the autopilot is doing and why, what it did lately, each market with how far its study has got, the best score
        there and what pure luck reached, paper accounts with their positions and next orders, and the owner's preferences and
        permissions. Call this first for any question about progress, plans, results, markets, luck or paper accounts.
        """
        memory, reality = self.memory, self.memory.reality()
        on, step = memory.setting("autopilot", False), Autopilot(self.ws).decide()
        markets = [{**asdict(study(self.ws, u)), "symbols": u["symbols"], "interval": u["interval"], "sealed_from": iso(u["holdout_start"])}
                   for u in memory.universes()]
        accounts = [{**{k: v for k, v in p.items() if k not in ("curve", "trades")}, "latest_trades": p["trades"][:5]} for p in self.ws.paper_report()]
        for p in accounts:
            self.seen[p["strategy_id"]] = {"id": p["strategy_id"], "name": p["name"], "universe": p["universe"]}
        return {
            "autopilot": "on" if on else "off",
            "doing_now" if on else "would_do_next": {"what": step.kind, "market": step.universe, "why": step.why},
            "lately": [{k: a[k] for k in ("at", "kind", "universe", "why", "outcome")} for a in memory.activity(8)],
            "may_do_by_itself": {**ALLOWED, **(memory.setting("allowed") or {})},
            "owner_wants": {**(memory.setting("taste") or {}), "study_first": memory.setting("focus")},
            "markets": markets, "paper_accounts": accounts,
            "reality_check": reality and {"exams_on_real_markets": reality[2], "typical_development_score": reality[0],
                                          "typical_result_on_unseen_data": reality[1]}}

    def list_strategies(self, market: str, status: Literal["validated", "promising", "idea", "failed", "rejected"] | None = None) -> dict:
        """The strategies worth a look on one market, best first.

        Call this when the owner asks what was found, what is best, or what failed.

        Args:
            market: The market's name, as overview gives it.
            status: Only strategies with this status.
        """
        self.ws.universe(market)
        cards = self.memory.strategies(market, status)
        return {"shown": [self._brief(c) for c in cards[:15]], "not_shown": max(0, len(cards) - 15), "ideas_tried_in_all": self.memory.ideas(market)}

    def show_strategy(self, code: str, market: str | None = None) -> dict:
        """One strategy in full.

        Its rules in Portuguese, results on development data and, after its exam, on unseen data, the checks it passed or failed,
        and its latest trades. Call this when the owner asks about a particular strategy.

        Args:
            code: Its id, or the first characters of it, such as 7f48.
            market: Which market's results to show. Leave out for the first market it was tried on.
        """
        sid = self.memory.find(code.lower())
        homes = self.memory.homes(sid)
        c = self.ws.inspect(sid, market or homes[0])
        measures = lambda m: m and {k: m[k] for k in MEASURES}
        return {**self._brief(c), "rules": c["rules"], "bred_from": c["parents"], "tried_on": homes, "development": measures(c["dev"]),
                "unseen_data": measures(c["holdout"]) or "sealed: it has not taken its exam", "checks": c["gates"], "latest_trades": c["trades"][:10]}

    def show_lessons(self, market: str) -> dict:
        """What the brain has learned on one market.

        For each building block, "lift" is how much better or worse than average ideas scored when they used it. Call this when
        the owner asks what works, what does not, or what was learned.

        Args:
            market: The market's name, as overview gives it.
        """
        self.ws.universe(market)
        return {"measured_on": "development data only", "learned_from": self.memory.teachers(market),
                "blocks": [{k: x[k] for k in ("role", "label", "family", "trials", "lift")} for x in self.memory.lessons(market)]}

    def read_journal(self, market: str | None = None) -> list:
        """The brain's diary, newest first.

        It holds exams, finished markets, news of paper accounts, and the owner's notes. Call this for questions about the past
        that overview does not answer.

        Args:
            market: Only entries about this market.
        """
        return [{k: e[k] for k in ("at", "universe", "author", "text")} for e in self.memory.journal(market and self.ws.universe(market)["name"], 20)]

    # -- doing

    def set_autopilot(self, on: bool | None = None, update_data: bool | None = None, add_markets: bool | None = None,
                      open_paper: bool | None = None) -> str:
        """Start or pause the autopilot, or change what it may do without asking.

        Call this when the owner wants research to start, go on or stop, or gives or takes away a permission. Leave out what
        should stay as it is.

        Args:
            on: true starts it, false pauses it.
            update_data: Whether it may download new prices.
            add_markets: Whether it may turn to new markets.
            open_paper: Whether it may open and close paper accounts.
        """
        if on is not None:
            (self.replies.start if on else self.replies.pause)({})
            self.done.append("Piloto automático ligado" if on else "Piloto automático em pausa")
        may = {k: v for k, v in {"update_data": update_data, "add_markets": add_markets, "open_paper": open_paper}.items() if v is not None}
        if may:
            self.memory.set("allowed", {**(self.memory.setting("allowed") or {}), **may})
            self.wake()
            words = {"update_data": "ir buscar preços novos", "add_markets": "juntar mercados", "open_paper": "abrir e fechar contas fictícias"}
            self.done += [f"{'Pode' if v else 'Não pode'} {words[k]} sozinho" for k, v in may.items()]
        return "done"

    def steer(self, favour: list[Kind] = [], avoid: list[Kind] = [], study_first: str | None = None, forget_all: bool = False) -> dict:
        """Tell the research what the owner prefers.

        Call this when they want more or less of some kind of idea, or one market studied before the others. It changes what is
        tried next, never how strictly it is judged.

        Args:
            favour: Kinds of idea to lean towards.
            avoid: Kinds of idea to stop trying.
            study_first: The name of a loaded market to put first.
            forget_all: true forgets every earlier preference, before the ones given here.
        """
        first = study_first and self.ws.universe(study_first)["name"]
        if forget_all:
            self.replies.wish_clear({})
            self.done.append("Preferências esquecidas")
        for kind in favour:
            self.replies.favour({"kind": kind})
            self.done.append(f"Preferência a ideias {KIND_WORDS[kind]}")
        for kind in avoid:
            self.replies.avoid({"kind": kind})
            self.done.append(f"Sem mais ideias {KIND_WORDS[kind]}")
        if first:
            self.replies.focus({"market": first})
            self.done.append(f"{first} vem primeiro")
        return {**(self.memory.setting("taste") or {}), "study_first": self.memory.setting("focus")}

    def add_market(self, symbols: list[str] = [], ready_made: Pack | None = None) -> str:
        """Download daily price history and study it next.

        Call this when the owner names something to trade or study that is not loaded yet. Several related symbols make far
        better evidence than one. Give either symbols or ready_made.

        Args:
            symbols: Yahoo Finance symbols such as NVDA, EURUSD=X or PETR4.SA, or Binance pairs that all end in USDT.
            ready_made: A set the brain already knows.
        """
        if bool(symbols) == bool(ready_made):
            raise ValueError("give either symbols or ready_made")
        if len(symbols) > 30:
            raise ValueError("30 symbols at most")
        words, _ = self.replies.pack({"pack": ready_made}) if ready_made else self.replies.load(symbols)
        self.done.append(f"Mercado {self.memory.setting('focus')} adicionado")
        return words

    def follow_on_paper(self, code: str, market: str | None = None, capital: float = PAPER_CAPITAL) -> str:
        """Open a paper account, to follow a strategy with pretend money from the next new price on.

        Call this when the owner asks to follow or paper trade a strategy.

        Args:
            code: The strategy's id, or the first characters of it.
            market: The market to trade it on. Leave out for the first market it was tried on.
            capital: How much pretend money to start with.
        """
        sid = self.memory.find(code.lower())
        market = market or self.memory.homes(sid)[0]
        number = self.ws.open_paper(sid, market, capital)
        card = self.memory.strategy(sid, market)
        self._brief(card)
        self.done.append(f"A seguir {card['name']} com dinheiro fictício")
        return f"paper account {number} opened on {market}"

    def stop_following(self, account: int) -> str:
        """Close a paper account. Its record is kept.

        Call this when the owner asks to stop following a strategy.

        Args:
            account: The account's id, as overview gives it.
        """
        self.ws.stop_paper(account)
        name = next(p["name"] for p in self.memory.papers() if p["id"] == account)
        self.done.append(f"Deixou de seguir {name}")
        return f"account {account} is closed"

    def remember(self, note: str) -> str:
        """Keep something for good, in the owner's words.

        You are shown their latest notes with every message. Call this when they ask you to remember something, or state a
        lasting wish that no other tool can carry out.

        Args:
            note: What to remember.
        """
        if not 0 < len(note.strip()) <= 1000:
            raise ValueError("a note is 1 to 1000 characters long")
        self.memory.write_journal(note.strip(), None, author="you")
        self.done.append(f"Apontado: {note.strip()}")
        return "noted"

    # -- the owner's own strategies

    def building_blocks(self) -> dict:
        """Everything a strategy can be made of, with the usual settings of each block. Call this before test_strategy."""
        blocks = [{k: b[k] for k in ("key", "label", "family", "params", "directional", "example")} for b in vocabulary()]
        return {"blocks": blocks, "allowed_in_exit": EXIT_BLOCKS, "stop_atr": STOP_ATR, "take_atr": TAKE_ATR, "max_hold": MAX_HOLD, "vol_target": VOL_TARGET,
                "rules": "A setting may be any number between the smallest and largest shown. Conditions in entry must all be true; any one in "
                         "exit closes the trade. Examples are worded for going long; a short uses the mirror image. In an exit, a block fires "
                         "when it points against the trade. The entry needs at least one directional block, and the strategy needs an exit "
                         "condition or max_hold. Blocks of the relative family compare a symbol with the others of its market, so "
                         "they need a market with more than one. One bar is one day unless overview says otherwise."}

    def test_strategy(self, market: str, mode: Literal["long", "short", "both"], entry: list[dict], exit: list[dict] = [],
                      stop: dict | None = None, take_atr: float | None = None, max_hold: int | None = None,
                      vol_target: float | None = None) -> dict:
        """Build a strategy, test it on a market's development data, and remember it.

        Call this when the owner describes trading rules they want tested. The sealed data stays closed.

        Args:
            market: The market's name, as overview gives it.
            mode: Which direction it trades.
            entry: One to three conditions, each like {"block": "donchian", "params": {"n": 20}}.
            exit: Up to two conditions of the same form.
            stop: A stop loss like {"kind": "fixed", "atr": 2.0}. The kind is "fixed" or "trail", and atr is the distance in average true ranges.
            take_atr: Take profit at this many average true ranges.
            max_hold: Close after this many bars.
            vol_target: Size positions to aim for this yearly volatility, such as 0.1. Leave out to be fully invested.
        """
        if self.tested >= IDEAS_PER_MESSAGE:
            raise ValueError(f"{IDEAS_PER_MESSAGE} strategies per message at most: trying many variations until one looks good only finds luck")
        spec = {"mode": mode, "entry": entry, "exit": exit, "stop": stop, "take_atr": take_atr, "max_hold": max_hold, "vol_target": vol_target}
        card = self.ws.add_strategy(self.ws.universe(market)["name"], spec)
        self.tested += 1
        self.done.append(f"{card['name']} testada em {market}")
        s = study(self.ws, self.ws.universe(market))
        return {**self.show_strategy(card["id"], market), "pure_luck_reaches": s.luck, "best_idea_so_far": s.best}
