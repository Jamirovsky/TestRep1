import pytest

from tradebrain import autopilot as ap
from tradebrain import data
from tradebrain.assistant import respond, understand
from tradebrain.autopilot import Autopilot, briefing, study
from tradebrain.brain import CLASSICS
from tradebrain.data import DataError, synthetic
from tradebrain.luck import Line, LuckLine
from tradebrain.strategy import BLOCKS, EXIT_BLOCKS, INTRADAY


@pytest.fixture
def small(monkeypatch):
    """Short studies, so whole lives fit in a test."""
    monkeypatch.setattr(ap, "MIN_IDEAS", 60)
    monkeypatch.setattr(ap, "IDEAS_PER_BAR", 0)
    monkeypatch.setattr(ap, "STEP_IDEAS", 40)
    monkeypatch.setattr(ap, "FRONTIER", [])


def drive(ws, most=60, **kw):
    pilot, seen = Autopilot(ws, **kw), []
    for _ in range(most):
        seen.append(pilot.step())
        if seen[-1].kind == "rest":
            return seen
    raise AssertionError(f"never came to rest: {[a.kind for a in seen]}")


def test_it_studies_measures_luck_examines_and_then_leaves_the_market_alone(market, small):
    kinds = [a.kind for a in drive(market)]
    assert kinds[:2] == ["research", "research"] and kinds[-2:] == ["settle", "rest"]
    assert "exam" not in kinds or kinds.index("luck") < kinds.index("exam")
    ideas = market.memory.ideas("sim")
    assert ideas <= study(market, market.universe("sim")).limit == 60
    assert [a.kind for a in drive(market)] == ["rest"]  # nothing new to learn, so it does nothing
    assert market.memory.ideas("sim") == ideas and study(market, market.universe("sim")).stage == "done"
    assert all(a["why"] and a["outcome"] for a in market.memory.activity())


def test_it_never_spends_more_looks_than_it_has(market, small, monkeypatch):
    monkeypatch.setattr(type(market.lab("sim")), "dev_gates", lambda self, spec: [])
    monkeypatch.setattr(LuckLine, "line", lambda self: Line(-9.0, 10**6, 4))
    monkeypatch.setattr("tradebrain.brain.Brain.twin", lambda self, spec: None)
    monkeypatch.setattr("tradebrain.again.Again.likeness", lambda self, spec: 1.0)
    monkeypatch.setattr(ap, "FREE_LOOKS", 2)
    monkeypatch.setattr(ap, "MIN_IDEAS", 5)
    for spec in CLASSICS[:5]:
        market.memory.archive("sim", market.memory.record(spec, "sim", 1.0, "classic", True))
    kinds = [a.kind for a in drive(market)]
    assert kinds == ["exam", "exam", "rest"] and market.memory.looks("sim") == 2
    assert "exames esgotados" in study(market, market.universe("sim")).note


def test_luck_is_only_shown_when_the_comparison_is_fair(market):
    for spec in CLASSICS[:3]:
        market.memory.archive("sim", market.memory.record(spec, "sim", 1.0, "classic", True))
    seen = lambda ideas, best: [market.memory.set_luck("sim", w, ideas, best) for w in range(4)] and study(market, market.universe("sim")).luck
    assert seen(1, 0.4) is None  # one try against three
    assert seen(3, 0.4) == 0.4
    assert seen(1, 1.2) == 1.2  # already ahead, and it can only rise


def test_it_stops_when_nothing_new_comes_to_mind(market, monkeypatch):
    monkeypatch.setattr(ap, "FRONTIER", [])
    monkeypatch.setattr("tradebrain.brain.MAX_SETTINGS", 0)  # every design counts as worn out
    monkeypatch.setattr("tradebrain.brain.CLASSICS", [])
    assert [a.kind for a in drive(market)] == ["research", "settle", "rest"]


def test_new_building_blocks_reopen_a_finished_market(ws, small, monkeypatch):
    """Once, for a fair try, and within the market's limit of ideas."""
    monkeypatch.setattr(ap, "IDEAS_PER_BAR", 1)
    monkeypatch.setattr(ap, "STALE_SHARE", 2.0)  # tired of everything it has had a fair go at
    for name, symbols in (("group", 3), ("lone", 1)):
        ws.create(name, [synthetic(f"S{i}", i, n=900) for i in range(symbols)], "synthetic", "1d")
    new = ["strongest", "laggard", "breadth"]
    known = dict(BLOCKS)
    try:
        with monkeypatch.context() as earlier:  # a version that did not know them
            for block in new:
                del BLOCKS[block]
            earlier.setattr("tradebrain.brain.EXIT_BLOCKS", [k for k in EXIT_BLOCKS if k not in new])
            earlier.setattr("tradebrain.brain.CLASSICS", CLASSICS[:8])
            drive(ws)
    finally:  # back in the same order, which the search depends on
        BLOCKS.clear()
        BLOCKS.update(known)
    before = {n: ws.memory.ideas(n) for n in ("group", "lone")}
    first = Autopilot(ws).decide()
    assert (first.kind, first.universe) == ("research", "group") and "blocos novos (Mais forte do grupo, Atrasado do grupo e Maioria do grupo)" in first.why
    assert "research" in [a.kind for a in drive(ws)] and drive(ws)[0].kind == "rest"
    assert before["group"] + 60 <= ws.memory.ideas("group") <= study(ws, ws.universe("group")).limit
    assert ws.memory.ideas("lone") == before["lone"]  # nobody to compare it with
    assert set(new) <= set(ws.memory.first_used("group")) - set(ws.memory.first_used("lone"))


def test_blocks_that_mean_nothing_here_are_not_waited_for(ws, small, monkeypatch):
    monkeypatch.setattr(ap, "IDEAS_PER_BAR", 1)
    ws.create("days", [synthetic(f"S{i}", i, n=900) for i in range(3)], "synthetic", "1d")
    ws.brain("days", 1).research(generations=10, batch=40, exams=0)
    s = study(ws, ws.universe("days"))
    assert s.ideas == 400 < s.limit and s.untried == [] and not set(INTRADAY) & set(ws.memory.first_used("days"))


def test_a_whole_life_with_a_real_market(ws, small, monkeypatch):
    """Finds a market itself, follows a promising strategy on paper, reviews it, and stops when it breaks."""
    whole, clock = [synthetic(f"S{i}", 90 + i, n=1000) for i in range(2)], [1_000_000.0]
    shown = [900]
    fetch = lambda source, symbols, interval, start: [b.head(shown[0]) for b in whole]
    monkeypatch.setattr(data, "fetch", fetch)
    monkeypatch.setattr(ap, "FRONTIER", [("found", "yahoo", ["S0", "S1"], "2005-01-01", "test funds"), ("gone", "yahoo", ["X"], "2005-01-01", "nothing")])
    first = Autopilot(ws, clock=lambda: clock[0]).step()
    assert (first.kind, first.universe) == ("explore", "found") and "nenhum mercado para estudar" in first.why
    monkeypatch.setattr(data, "fetch", lambda *a: (_ for _ in ()).throw(DataError("no such thing")) if a[1] == ["X"] else fetch(*a))
    drive(ws, clock=lambda: clock[0])
    assert list(ws.memory.setting("unreachable")) == ["gone"]

    sid = ws.memory.record(CLASSICS[2], "found", 0.5, "classic", False)
    ws.memory.record_exam(sid, "found", [], {"trades": 50, "sharpe": 1.0, "alpha_sharpe": 1.0}, 0.9)
    assert "paper-open" in [a.kind for a in drive(ws, clock=lambda: clock[0])]
    account = next(p for p in ws.memory.papers() if p["strategy_id"] == sid)
    assert "paper-open" not in [a.kind for a in drive(ws, clock=lambda: clock[0])]

    clock[0] += 86400
    shown[0] = 1000
    kinds = [a.kind for a in drive(ws, clock=lambda: clock[0])]
    assert kinds[0] == "update" and "paper-review" in kinds
    assert ws.memory.setting(f"reviewed:{account['id']}") == whole[0].ts[999]
    assert "dinheiro fictício" in briefing(ws)


def test_a_broken_paper_account_is_closed(market, monkeypatch):
    sid = market.add_strategy("sim", CLASSICS[2])["id"]
    pid = market.open_paper(sid, "sim", 1000)
    row = {**market.paper_report()[0], "bars": 40, "return": -0.6, "max_drawdown": -0.6}
    monkeypatch.setattr(type(market), "paper_report", lambda self: [row])
    said = Autopilot(market)._do_paper_review(ap.Action("paper-review", "", "sim", {"paper": pid, "last": 1}))
    assert "deixei de a seguir" in said and market.memory.papers()[0]["stop_ts"]


def news(ws):
    return [m["text"] for m in ws.memory.messages(100) if m["who"] == "news"]


def test_it_speaks_up_when_something_matters(market, small, monkeypatch):
    """The owner is told by itself: of exams, finished markets, and everything that happens to a paper account."""
    drive(market)
    assert news(market)[-1].startswith("Terminei sim, com 60 ideias") and not any("ao todo" in n for n in news(market))
    drive(market)
    count = len(news(market))
    assert count == len(set(news(market)))  # resting again is no news

    card = market.add_strategy("sim", CLASSICS[2])
    pilot = Autopilot(market)
    exam = ap.Action("exam", "", "sim", {"strategy": card["id"]})
    for came_out, words in (({"status": "rejected", "holdout": None}, None), ({"status": "failed", "holdout": {"trades": 40}}, "Não se aguentou"),
                            ({"status": "validated", "holdout": {"trades": 40}}, "Passou todas as verificações")):
        monkeypatch.setattr("tradebrain.brain.Brain.examine", lambda self, *a, out=came_out: {**card, "gates": [], **out})
        pilot._do_exam(exam)
        assert (words in news(market)[-1]) if words else len(news(market)) == count
    assert market.memory.messages(1)[0]["links"] == [{"label": card["name"], "strategy": card["id"], "universe": "sim"}]

    pilot._do_paper_open(ap.Action("paper-open", "", "sim", {"strategy": card["id"]}))
    assert "dinheiro fictício" in news(market)[-1]
    row, holds = market.paper_report()[0], lambda order: [{"symbol": "S0", "next_open": order}, {"symbol": "S1", "next_open": "wait"}]
    review = ap.Action("paper-review", "", "sim", {"paper": row["id"], "last": 1})
    for change, words in (({"positions": holds("hold")}, None), ({"positions": holds("sell short")}, "vai vender a descoberto S0 na próxima abertura"),
                          ({"positions": [], "bars": 90, "confidence": 0.9993}, "mais de 99% de confiança"),
                          ({"positions": holds("buy"), "bars": 90, "max_drawdown": -0.9}, "deixei de a seguir")):
        before = len(news(market))
        monkeypatch.setattr(type(market), "paper_report", lambda self, row={**row, **change}: [row])
        pilot._do_paper_review(review)
        assert len(news(market)) == before + bool(words) and (not words or words in news(market)[-1])


def test_being_offline_is_not_held_against_a_market(ws, small, monkeypatch):
    clock = [1_000_000.0]
    monkeypatch.setattr(ap, "FRONTIER", [(n, "yahoo", ["S0"], "2005-01-01", n) for n in ("one", "two")])
    monkeypatch.setattr(data, "fetch", lambda *a: (_ for _ in ()).throw(DataError("no connection")))
    seen = drive(ws, clock=lambda: clock[0])
    assert [a.kind for a in seen] == ["explore", "explore", "rest"] and "Tento outra vez" in seen[-1].why
    assert [a.kind for a in drive(ws, clock=lambda: clock[0])] == ["rest"]  # no hammering
    clock[0] = seen[-1].detail["until"] + 1
    monkeypatch.setattr(data, "fetch", lambda source, symbols, *a: [synthetic(s, 1, n=900) for s in symbols])
    assert Autopilot(ws, clock=lambda: clock[0]).step().universe == "one" and ws.memory.universe("one")


def test_permissions_are_obeyed(ws, monkeypatch):
    monkeypatch.setattr(data, "fetch", lambda *a: pytest.fail("should not download"))
    ws.memory.set("allowed", {"add_markets": False, "update_data": False})
    assert Autopilot(ws).step().kind == "rest"


def test_deciding_changes_nothing(market):
    before = market.memory.ideas("sim"), market.memory.activity(), market.memory.looks("sim")
    assert Autopilot(market).decide().kind == "research"
    assert (market.memory.ideas("sim"), market.memory.activity(), market.memory.looks("sim")) == before


# ---------------------------------------------------------------- conversation


@pytest.mark.parametrize("said, intent", [
    ("Good morning", "brief"), ("what's up?", "brief"), ("What happened while I was away?", "brief"),
    ("what are you doing right now", "doing"), ("why?", "why"), ("why are you doing that", "why"),
    ("start", "start"), ("please resume", "start"), ("pause", "pause"), ("stop", "pause"), ("take a break and stop", "pause"),
    ("is it just luck?", "luck"), ("are you overfiting", "luck"), ("what have you learned", "lessons"),
    ("show me the best stratgies", "best"), ("how are my paper accounts doing", "paper"), ("what orders are next", "paper"),
    ("focus on momentum", "favour"), ("I prefer breakouts", "favour"), ("avoid shorts", "avoid"), ("no more reversals", "avoid"),
    ("forget my preferences", "wish_clear"), ("focus on sim", "focus"), ("study crypto", "pack"), ("add NVDA, AMD", "add"),
    ("buy bitcoin", "no_real_money"), ("trade with real money", "no_real_money"), ("connect my broker account", "no_real_money"),
    ("don't trade shorts", "avoid"), ("only longs please", "favour"), ("stop adding markets", "stay"), ("what's new", "brief"),
    ("are you sure?", "luck"), ("tell me about sim", "markets"), ("carry on", "start"), ("stop trading", "pause"), ("close my paper accounts", "paper_stop"),
    ("add more momentum", "favour"), ("remember that rates fell", "remember"), ("help", "help"), ("colourless green dreams", "unknown"),
])
def test_understands_english(market, said, intent):
    assert understand(market, said)[0] == intent


@pytest.mark.parametrize("intent, sayings", [
    ("brief", ["Bom dia", "Resumo", "resume-me o dia", "conta-me as novidades", "conta me novidades", "O que aconteceu ontem à noite?", "há novidades?"]),
    ("doing", ["o que estás a fazer?", "que andas a fazer neste momento", "estás ligado?", "há quanto tempo estás a trabalhar?"]),
    ("why", ["Porquê?", "por que estás a fazer isso", "diz-me porque fizeste isso"]),
    ("start", ["começa", "Continua", "liga o piloto automático", "retoma"]),
    ("pause", ["pausa", "para", "pára", "por favor para", "para tudo", "podes parar"]),
    ("luck", ["É sorte?", "posso confiar nisto?", "tens a certeza?"]),
    ("lessons", ["o que aprendeste?", "o que funciona melhor"]),
    ("best", ["Melhores estratégias", "mostra-me as melhores estrategias", "qual é a melhor?"]),
    ("paper", ["Contas fictícias", "como estão as minhas contas?", "como fecho as contas?", "quais são as próximas ordens", "quando fechas as contas?"]),
    ("favour", ["foca-te no momentum", "favorece a comparação", "prefiro rotação", "prefiro ruturas", "só compras", "quero mais reversões"]),
    ("avoid", ["evita vendas", "sem vendas a descoberto", "não quero mais ruturas", "para de tentar ruturas", "evita vendas porque são arriscadas"]),
    ("wish_clear", ["esquece as minhas preferências"]), ("focus", ["foca-te no sim", "trabalha para o sim"]),
    ("pack", ["estuda cripto", "adiciona ouro", "junta as matérias-primas"]), ("add", ["adiciona-me a TSLA", "podes adicionar NVDA e AMD"]),
    ("stay", ["não adiciones mais mercados", "chega de mercados novos"]), ("paper_stop", ["fecha as minhas contas fictícias"]),
    ("no_real_money", ["compra bitcoin", "liga a minha corretora", "negoceia com dinheiro real"]),
    ("markets", ["que mercados tens", "fala-me do sim"]), ("remember", ["toma nota que os juros desceram", "Lembra-te: nada de petróleo"]),
    ("help", ["Ajuda", "quem és tu"]),
    ("unknown", ["sonhos verdes sem cor", "o que estás a estudar em cripto?", "foca-te no longo prazo", "a que horas abre a bolsa", "obrigado"]),
])
def test_understands_portuguese(market, intent, sayings):
    assert {said: understand(market, said)[0] for said in sayings} == dict.fromkeys(sayings, intent)


def test_conversation_acts_and_is_remembered(market, monkeypatch):
    woken = []
    ask = lambda said: respond(market, said, lambda: woken.append(said))["text"]
    assert "ligado" in ask("começa") and market.memory.setting("autopilot") is True
    assert "Em pausa" in ask("pausa") and market.memory.setting("autopilot") is False
    ask("evita vendas")
    ask("favorece ruturas")
    assert market.memory.setting("taste") == {"favour": ["breakout"], "avoid": ["both", "short"]}
    assert "não me sobrava nada" in ask("evita compras")
    ask("foca-te no sim")
    assert market.memory.setting("focus") == "sim"
    ask("esquece as minhas preferências")
    assert not market.memory.setting("taste") and market.memory.setting("focus") is None
    assert woken == ["começa", "pausa", "evita vendas", "favorece ruturas", "foca-te no sim", "esquece as minhas preferências"]
    ask("Lembra-te que os juros desceram")
    assert market.memory.journal()[0]["text"] == "os juros desceram"

    sid = market.add_strategy("sim", CLASSICS[2])["id"]
    reply = respond(market, f"explica {sid[:5]}")
    assert "máximo das 20 barras" in reply["text"] and reply["links"][0]["strategy"] == sid
    assert "dinheiro fictício" in ask(f"segue {sid[:5]}") and len(market.memory.papers()) == 1
    for question in (f"como vai a {sid[:5]}", f"porque abriste a {sid[:5]}", f"quando é que segues a {sid[:5]}?", f"show the trades of {sid[:5]}"):
        assert "máximo das 20 barras" in ask(question) and len(market.memory.papers()) == 1  # a question changes nothing
    assert "Deixei de seguir" in ask(f"deixa de seguir {sid[:5]}") and market.memory.papers()[0]["stop_ts"]
    assert "Não sigo" in ask(f"deixa de seguir {sid[:5]}") and len(market.memory.papers()) == 1
    said = market.memory.messages(100)
    assert [m["who"] for m in said] == ["you", "brain"] * 16

    monkeypatch.setattr(data, "fetch", lambda source, symbols, *a: [synthetic(s, 1, n=900) for s in symbols])
    assert "nvda-amd" in ask("podes adicionar a NVDA e a AMD, se faz favor") and market.memory.setting("focus") == "nvda-amd"
    monkeypatch.setattr(data, "fetch", lambda *a: (_ for _ in ()).throw(DataError("Yahoo has never heard of it")))
    assert "never heard of it" in ask("adiciona ZZZZ")


def test_every_question_has_an_answer(market):
    for said in ("resumo", "o que estás a fazer", "porquê", "melhores estratégias", "contas", "é sorte", "lições", "mercados", "ajuda", "hmm"):
        assert respond(market, said)["text"], said
    market.brain("sim", 1).research(generations=3, batch=20, exams=0)
    for said in ("resumo", "melhores estratégias", "é sorte?", "o que aprendeste", "mercados"):
        assert respond(market, said)["text"], said
