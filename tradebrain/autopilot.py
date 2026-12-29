"""The autopilot: looks at everything, decides what is most worth doing, does it, and says why.

Each market goes through the same life:

    study it  ->  see what luck could do  ->  search again and examine the best  ->  leave it alone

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
from .strategy import BLOCKS, meaningful
from .words import STATUS, change, count, listed, num, orders, pct, sure, whole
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
    ("us-assets", "yahoo", ["SPY", "QQQ", "IWM", "EFA", "TLT", "GLD"], "2005-01-01", "ações, obrigações e ouro dos EUA"),
    ("us-sectors", "yahoo", ["XLK", "XLF", "XLE", "XLV", "XLI", "XLP", "XLU", "XLY", "XLB"], "2002-01-01", "setores da bolsa dos EUA"),
    ("crypto-majors", "binance", ["BTCUSDT", "ETHUSDT", "BNBUSDT", "LTCUSDT"], "2017-08-01", "grandes criptomoedas"),
    ("countries", "yahoo", ["EWJ", "EWG", "EWU", "EWC", "EWA", "EWZ", "EWH", "EWW"], "2002-01-01", "fundos de ações de vários países"),
    # Funds, because Yahoo's own exchange rates contain jumps that never happened.
    ("currencies", "yahoo", ["FXE", "FXB", "FXY", "FXA", "FXC", "FXF"], "2007-03-01", "fundos de moedas"),
    ("commodities", "yahoo", ["GLD", "SLV", "USO", "DBA", "DBB", "UNG"], "2007-06-01", "fundos de matérias-primas"),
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
    untried: list[str]  # building blocks it has learned since it last studied this market


def link(card: dict) -> dict:
    """Points from a message to a strategy."""
    return {"label": card["name"], "strategy": card["id"], "universe": card["universe"]}


def study(ws: Workspace, u: dict) -> Study:
    memory, name, lab = ws.memory, u["name"], ws.lab(u["name"])
    ideas, limit = memory.ideas(name), max(MIN_IDEAS, lab.dev_bars * IDEAS_PER_BAR)
    kept, window = memory.recent_keepers(name, STALE_WINDOW)
    # New building blocks reopen a market that was studied out, for as long as they deserve but never past its limit.
    used, avoid = memory.first_used(name), (memory.setting("taste") or {}).get("avoid", [])
    untried = [BLOCKS[k].label for k in meaningful(u["interval"] == "1d", len(lab.dev) < 2) if k not in used and BLOCKS[k].family not in avoid]
    fair_try = not untried and ideas - max(used.values(), default=0) >= min(STALE_WINDOW, MIN_IDEAS)
    stale = (ideas >= MIN_IDEAS and fair_try and kept < STALE_SHARE * window) or memory.setting(f"exhausted:{name}") == [ideas, len(BLOCKS)]
    looks = memory.looks(name)
    created = datetime.fromisoformat(u["created_at"].replace("Z", "+00:00")).timestamp()
    fresh = max(int(np.sum(b.ts > created)) for b in lab.full)
    allowance = FREE_LOOKS + fresh // BARS_PER_LOOK
    line = ws.luck(name).line()
    best = memory.best(name)
    settled = memory.setting(f"settled:{name}") == [ideas, looks, allowance]
    waiting = (looks - allowance + 1) * BARS_PER_LOOK - fresh % BARS_PER_LOOK
    if looks >= allowance:  # without an exam to sit, more ideas could only fit noise
        stage, note = "done", f"exames esgotados; {count(waiting, 'barra nova dá', 'barras novas dão')} direito a outro"
    elif ideas < limit and not stale:
        stage, note = "studying", f"{whole(ideas)} de {whole(limit)} ideias tentadas, no máximo"
    elif settled:
        stage = "done"
        note = "nada que bata a sorte" if line and (best is None or best <= line.best) else "nada de novo para examinar"
    else:
        stage, note = "choosing", "estudado; a verificar as melhores ideias"
    # Luck that has had fewer tries is no fair comparison, unless it is already ahead.
    fair = line and (line.ideas >= ideas or (best is not None and best <= line.best))
    return Study(name, u["source"] == "synthetic", ideas, limit, best, line.best if fair else None,
                 line.ideas if line else 0, looks, allowance, waiting, stage, note, untried if ideas >= MIN_IDEAS else [])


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
                    return Action("update", "Os preços podem ter mudado desde a última vez que vi.", u["name"])
        return None

    def _paper_news(self) -> Action | None:
        for p in self.memory.papers():
            if p["stop_ts"] is None:
                last = max(int(b.ts[-1]) for b in self.ws.lab(p["universe"]).full)
                if last > max(p["start_ts"], self.memory.setting(f"reviewed:{p['id']}", 0)):
                    return Action("paper-review", "Chegaram preços novos para uma estratégia que sigo com dinheiro fictício.", p["universe"],
                                  {"paper": p["id"], "last": last})
        return None

    def _worth_following(self, universes) -> Action | None:
        if self.allowed("open_paper"):
            followed = {(p["strategy_id"], p["universe"]) for p in self.memory.papers()}
            for u in universes:
                for status in ("validated", "promising"):
                    for c in self.memory.strategies(u["name"], status):
                        if u["source"] != "synthetic" and (c["id"], u["name"]) not in followed:
                            return Action("paper-open", f"{c['name']} está {STATUS[status]}. Só preços que ninguém viu ainda podem tirar as dúvidas.",
                                          u["name"], {"strategy": c["id"]})
        return None

    def _research(self, universes) -> Action | None:
        focus = self.memory.setting("focus")
        open_studies = [s for s in (study(self.ws, u) for u in universes) if s.stage != "done"]
        # Finish what is furthest along; real markets before made-up ones; the owner's choice before all.
        open_studies.sort(key=lambda s: (s.universe != focus, s.synthetic, s.stage != "choosing", -s.ideas / s.limit, s.universe))
        for s in open_studies:
            if s.stage == "studying":
                if s.untried:
                    return Action("research", f"Aprendi a usar blocos novos ({listed(s.untried)}) e ainda não os experimentei em {s.universe}.",
                                  s.universe, {"left": s.limit - s.ideas})
                return Action("research", f"Ainda vale a pena estudar {s.universe}: {s.note}.", s.universe, {"left": s.limit - s.ideas})
            best = self.ws.brain(s.universe).candidate()
            if best is None:
                return Action("settle", f"Nenhuma ideia em {s.universe} mereceu ver os dados selados.", s.universe)
            if s.luck_ideas < s.ideas:
                return Action("luck", f"A melhor ideia em {s.universe} pontua {num(best['score'])}. Antes de acreditar, quero saber "
                                      "o que a mesma procura encontra onde não há nada para encontrar.", s.universe)
            return Action("exam", f"Pontua {num(best['score'])} e a sorte só chegou a {num(s.luck)}. Se aguentar as verificações, e outra procura "
                                  "começada do zero chegar ao mesmo, vê uma vez os dados selados.", s.universe, {"strategy": best["id"]})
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
                why = "Ainda não tenho nenhum mercado para estudar" if not universes else "Já estudei tudo o que tenho, e repetir só ajustava as ideias ao ruído"
                return Action("explore", f"{why}. Por isso passo para {words}.", name, {"source": source, "symbols": symbols, "start": start})
        return None

    def _rest(self, universes) -> Action:
        due = [self._due(u) for u in universes if u["source"] in FETCHERS] if self.allowed("update_data") else []
        lost = self._unreachable() if self.allowed("add_markets") else {}
        due += [at + TRY_AGAIN for name, at in lost.items() if name not in {u["name"] for u in universes}]
        until = max(min(due), self.clock() + 60) if due else self.clock() + 3600
        why = ("Já fiz a estes dados todas as perguntas a que podem responder com honestidade. Agora só preços novos ajudam." if universes else
               "Não consegui carregar nenhum mercado. Tento outra vez mais tarde." if lost else "Não tenho nenhum mercado para estudar, e não tenho licença para juntar um.")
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
            return f"Não consegui atualizar, e tento outra vez mais tarde: {err}"
        return f"{count(added, 'barra nova', 'barras novas')}." if added else None

    def _do_paper_review(self, a: Action) -> str:
        row = next(p for p in self.ws.paper_report() if p["id"] == a.detail["paper"])
        self.memory.set(f"reviewed:{row['id']}", a.detail["last"])
        worst = self.ws.lab(a.universe).develop(self.memory.spec(row["strategy_id"])).metrics()["max_drawdown"]
        about = [{"label": row["name"], "strategy": row["strategy_id"], "universe": a.universe}]
        known = f"{row['name']} vai em {change(row['return'])} ao fim de {count(row['bars'], 'barra', 'barras')}"
        if row["bars"] >= PAPER_MIN_BARS and row["max_drawdown"] < 1.5 * worst:
            self.ws.stop_paper(row["id"])
            text = f"{known}. Caiu {pct(-row['max_drawdown'], 1)}, muito mais do que os {pct(-worst, 1)} do seu histórico, por isso deixei de a seguir."
            self.memory.write_journal(text, a.universe)
            self.memory.say("news", text, about)
            return text
        if orders(row["positions"]):
            self.memory.say("news", f"Com dinheiro fictício, {row['name']} vai {listed(orders(row['positions']))} na próxima abertura.", about)
        if (row["confidence"] or 0) >= PAPER_PROVEN and not self.memory.setting(f"proven:{row['id']}"):
            self.memory.set(f"proven:{row['id']}", True)
            text = f"{known}. São {sure(row['confidence'])} de confiança, em preços que não existiam quando foi inventada."
            self.memory.write_journal(text, a.universe)
            self.memory.say("news", text, about)
            return text
        return known + "."

    def _do_paper_open(self, a: Action) -> str:
        self.ws.open_paper(a.detail["strategy"], a.universe, PAPER_CAPITAL)
        card = self.memory.strategy(a.detail["strategy"], a.universe)
        self.memory.say("news", f"{card['name']}, em {a.universe}, está {STATUS[card['status']]}. Por isso vou segui-la com {whole(PAPER_CAPITAL)} de dinheiro fictício.", [link(card)])
        return f"Abri uma conta fictícia com {whole(PAPER_CAPITAL)}. Negoceia a partir da próxima barra nova."

    def _do_research(self, a: Action) -> str:
        before = self.memory.ideas(a.universe)
        wanted = min(STEP_IDEAS, a.detail["left"])  # never past the limit
        batch = min(40, wanted)
        s = self.ws.brain(a.universe).research(generations=wanted // batch, batch=batch, exams=0, journal=False,
                                               should_stop=self.should_stop, on_progress=self.on_progress)
        if s["state"] == "finished" and s["trials"] <= WORN_OUT * wanted:  # hardly anything new comes to mind
            self.memory.set(f"exhausted:{a.universe}", [before + s["trials"], len(BLOCKS)])
        best = "nada que valha a pena guardar, por enquanto" if s["best_after"] is None else f"a melhor pontua {num(s['best_after'])}"
        return f"{count(before + s['trials'], 'ideia tentada', 'ideias tentadas')} ao todo; {best}."

    def _do_luck(self, a: Action) -> str | None:
        line = self.ws.luck(a.universe).catch_up(self.memory.ideas(a.universe), self.should_stop, self.on_progress)
        if line is None:
            return None
        return f"Com {whole(line.ideas)} ideias em cada um de {line.worlds} mercados de cara ou coroa, a sorte pura chegou a {num(line.best)}."

    def _do_exam(self, a: Action) -> str | None:
        card = self.ws.brain(a.universe).examine(a.detail["strategy"], self.on_progress, self.should_stop)
        if card["status"] == "idea":
            return None
        broken = next((g for g in card["gates"] if not g["passed"]), None)
        text = f"{card['name']}: {STATUS[card['status']]}" + (f" (não passou em “{broken['label']}”: {broken['detail']})." if broken else ", passou todas as verificações.")
        self.memory.write_journal(text, a.universe)
        if card["holdout"]:  # being too weak for the exam is everyday work, not news
            came_out = {"validated": "Passou todas as verificações.", "promising": "Portou-se bem, mas ainda pode ter sido sorte.",
                        "failed": "Não se aguentou."}[card["status"]]
            self.memory.say("news", f"Testei {card['name']} em preços de {a.universe} que nunca tinha visto. {came_out}", [link(card)])
        return text

    def _do_settle(self, a: Action) -> str:
        s = study(self.ws, self.ws.universe(a.universe))
        self.memory.set(f"settled:{a.universe}", [s.ideas, s.looks, s.allowance])
        line = self.ws.luck(a.universe).line()
        text = f"Terminei {a.universe}, com {count(s.ideas, 'ideia', 'ideias')} e {count(s.looks, 'exame', 'exames')}."
        if line and s.best is not None:
            text += f" A melhor que resta pontua {num(s.best)}; a sorte chegou a {num(line.best)}."
        self.memory.write_journal(text, a.universe)
        self.memory.say("news", text + (" Nada ali bate a sorte." if line and s.best is not None and s.best <= line.best else ""))
        return text

    def _do_explore(self, a: Action) -> str:
        try:
            u = self.ws.fetch(a.universe, a.detail["source"], a.detail["symbols"], "1d", a.detail["start"])
        except DataError as err:
            self.memory.set("unreachable", {**self._unreachable(), a.universe: self.clock()})
            return f"Não consegui carregar, e tento outra vez mais tarde: {err}"
        self.memory.set(f"checked:{a.universe}", self.clock())
        return f"Carreguei {', '.join(u['symbols'])}. Tudo a partir de {iso(u['holdout_start'])} fica selado."

    def _do_rest(self, a: Action) -> str:
        return "A descansar até " + datetime.fromtimestamp(a.detail["until"], timezone.utc).strftime("%Y-%m-%d %H:%M UTC") + "."


def briefing(ws: Workspace, since: str | None = None) -> str:
    """What the owner should know, in a few spoken sentences."""
    memory, universes = ws.memory, ws.memory.universes()
    if not universes:
        return "Ainda não tenho nenhum mercado para estudar. Liga o piloto automático e eu carrego um, ou diz-me alguns símbolos."
    lines = []
    news = memory.since(since or "")
    ideas = sum(news["ideas"].values())
    when = "Desde a nossa última conversa" if since else "Até agora"
    if ideas:
        lines.append(f"{when}, testei {count(ideas, 'ideia', 'ideias')} em {listed(list(news['ideas']))}.")
    for c in [c for c in news["exams"] if c["holdout"]][-3:]:
        came_out = {"validated": "passou", "promising": "portou-se bem, mas pode ter sido sorte", "failed": "falhou"}[c["status"]]
        lines.append(f"{c['name']}, em {c['universe']}, foi testada em dados que nunca tinha visto e {came_out}.")
    real = [u["name"] for u in universes if u["source"] != "synthetic"]
    sound = [c for name in real for c in memory.strategies(name) if c["status"] in ("validated", "promising")]
    validated = [c for c in sound if c["status"] == "validated"]
    if validated:
        lines.append(f"{count(len(validated), 'estratégia passou', 'estratégias passaram')} todas as verificações em mercados reais: {', '.join(c['name'] for c in validated[:3])}.")
    elif sound:
        lines.append(f"Nada passou todas as verificações num mercado real. {sound[0]['name']} é a mais promissora, mas ainda pode ser sorte.")
    elif real:
        lines.append("Nada se aguentou ainda num mercado real, por isso eu não arriscava dinheiro em nada disto.")
    accounts = [p for p in ws.paper_report() if not p["stopped"]]
    for p in accounts[:3]:
        lines.append(f"Com dinheiro fictício, {p['name']} vai em {change(p['return'])} ao fim de {count(p['bars'], 'barra', 'barras')}." if p["bars"] else
                     f"Sigo {p['name']} com dinheiro fictício; está à espera do primeiro preço novo.")
    coming = list(dict.fromkeys(orders([x for p in accounts for x in p["positions"]])))
    if coming:
        lines.append(f"Ordens fictícias para a próxima abertura: {', '.join(coming)}.")
    return " ".join(lines) or "Nada de novo."
