import json

import numpy as np
import pytest

from tradebrain import brain as brain_module
from tradebrain.brain import CLASSICS
from tradebrain.data import DataError, synthetic
from tradebrain.luck import Line, LuckLine
from tradebrain.memory import Memory
from tradebrain.strategy import SpecError, compares, normalize, spec_id
from tradebrain.workspace import Workspace


def research(ws, seed=1, universe="sim", **kw):
    return ws.brain(universe, seed).research(**{"generations": 3, "batch": 15, "exams": 1, **kw})


def test_memory_outlives_the_process(market):
    first = research(market)
    lessons, elites = market.memory.lessons("sim"), market.memory.elites("sim")
    market.memory.close()
    reborn = Workspace(market.home)
    assert reborn.memory.lessons("sim") == lessons and reborn.memory.elites("sim") == elites
    assert first["trials"] == len(reborn.memory.specs("sim")) == 45
    second = reborn.brain("sim", 2).research(generations=3, batch=15, exams=0)
    assert second["best_before"] == elites[0]["score"] and second["best_after"] >= second["best_before"]
    assert len(reborn.memory.specs("sim")) == 45 + second["trials"]  # nothing is ever tested twice
    assert len(reborn.memory.journal("sim")) == 2
    reborn.memory.close()


def test_a_seeded_run_is_repeatable(tmp_path):
    outcomes = []
    for i in range(2):
        ws = Workspace(tmp_path / str(i))
        ws.create("sim", [synthetic("S", 1, n=900)], "synthetic", "1d")
        research(ws, seed=9)
        outcomes.append([(e["id"], e["score"]) for e in ws.memory.elites("sim")])
        ws.memory.close()
    assert outcomes[0] == outcomes[1]


def test_the_brain_favours_blocks_that_worked(market):
    good, bad = {"block": "roc", "params": {"n": 60, "pct": 2}}, {"block": "streak", "params": {"n": 3}}
    for hold in (2, 3, 5, 10, 20, 40, 80, 120):
        for block, score in ((good, 1.0), (bad, -1.0)):
            spec = normalize({"mode": "long", "entry": [block], "exit": [], "max_hold": hold})
            market.memory.record(spec, "sim", score, "fresh", False)
    brain = market.brain("sim", 0)
    brain.learn()
    odds = brain.weights["entry"]
    assert odds["roc"] > 2 * odds["donchian"] > 2 * odds["streak"] > 0
    assert sum(odds.values()) == pytest.approx(1)


def test_holdout_opens_once_and_only_after_development_checks(market, monkeypatch):
    lab, calls = market.lab("sim"), []
    monkeypatch.setattr(type(lab), "holdout_exam", lambda self, spec: calls.append(1) or ({"trades": 50, "sharpe": 2.0}, 0.999))
    weak = market.add_strategy("sim", {"mode": "long", "entry": [{"block": "streak", "params": {"n": 5}}], "max_hold": 2})
    brain = market.brain("sim")
    assert brain.examine(weak["id"])["status"] == "rejected" and not calls and market.memory.looks("sim") == 0

    monkeypatch.setattr(type(lab), "dev_gates", lambda self, spec: [{"label": "x", "passed": True, "detail": ""}])
    strong = market.add_strategy("sim", CLASSICS[2])
    assert brain.examine(strong["id"])["status"] == "validated"
    assert brain.examine(strong["id"])["status"] == "validated" and len(calls) == 1
    assert brain.examine(weak["id"])["status"] == "rejected" and len(calls) == 1  # no second chance

    # Every further look at sealed data makes earlier passes less convincing.
    monkeypatch.setattr(type(brain), "twin", lambda self, spec: None)
    for hold in range(2, 60):
        brain.examine(market.add_strategy("sim", {**CLASSICS[1], "max_hold": hold})["id"])
    assert market.memory.strategy(strong["id"], "sim")["status"] == "promising"


def test_near_copies_do_not_use_up_looks(tmp_path, monkeypatch):
    monkeypatch.setattr(LuckLine, "catch_up", lambda self, *a: Line(0.0, 1, 4))  # here, only likeness matters
    monkeypatch.setattr(LuckLine, "line", lambda self: Line(0.0, 1, 4))

    def worst_overlap(folder):
        ws = Workspace(tmp_path / folder)
        ws.create("sim", [synthetic(f"S{i}", 90 + i, n=1500) for i in range(2)], "synthetic", "1d")
        monkeypatch.setattr(type(ws.lab("sim")), "dev_gates", lambda self, spec: [{"label": "x", "passed": True, "detail": ""}])
        for seed in (1, 2, 3, 4):
            research(ws, seed=seed, generations=4, batch=25, exams=3)
        shown = [ws.lab("sim").develop(spec).returns for spec in (o["spec"] for o in ws.memory.opened("sim"))]
        ws.memory.close()
        assert len(shown) >= 3
        return np.max(np.corrcoef(shown) - np.eye(len(shown)))

    assert worst_overlap("careful") <= brain_module.SAME_IDEA
    monkeypatch.setattr(brain_module, "SAME_IDEA", 2.0)
    monkeypatch.setattr(brain_module, "COPY", 2.0)
    assert worst_overlap("careless") > 0.8


def test_a_lone_symbol_is_never_compared(ws):
    ws.create("one", [synthetic("S", 1, n=900)], "synthetic", "1d")
    ws.memory.set("taste", {"favour": ["relative"]})
    ws.brain("one", 1).research(generations=2, batch=40, exams=0)
    assert ws.memory.ideas("one") == 80 and not any(compares(s) for s in ws.memory.specs("one").values())
    with pytest.raises(SpecError, match="só tem um símbolo"):
        ws.add_strategy("one", next(s for s in CLASSICS if compares(s)))


def test_failures_are_always_listed(market):
    failed = market.add_strategy("sim", CLASSICS[0])["id"]
    market.memory.record_exam(failed, "sim", [], {"trades": 50, "sharpe": 0.1}, 0.3)
    for kind in range(150):  # plenty of better-looking kinds
        spec = normalize({"mode": "long", "entry": [{"block": "roc", "params": {"n": 10 + kind, "pct": 1}}], "max_hold": 5})
        sid = market.memory.record(spec, "sim", 2.0, "fresh", True)
        market.memory.db.execute("UPDATE strategies SET niche = id WHERE id = ?", (sid,))
        market.memory.archive("sim", sid)
    listed = market.memory.strategies("sim")
    assert len(listed) == 151 and [c["id"] for c in listed if c["status"] == "failed"] == [failed]


def test_inspect_hides_the_holdout_until_the_exam(market):
    card = market.add_strategy("sim", CLASSICS[0])
    seen = market.inspect(card["id"], "sim")
    assert seen["holdout"] is None and seen["holdout_curve"] is None
    assert max(seen["curve"]["dates"]) < seen["holdout_start"]
    assert all(t["entered"] < seen["holdout_start"] for t in seen["trades"])


def test_developing_one_strategy_stays_in_its_family_tree(market):
    seed = market.add_strategy("sim", CLASSICS[2])
    out = research(market, focus=seed["id"], exams=1)
    tree = {seed["id"]}
    for r in market.memory._rows("SELECT id, parents FROM strategies WHERE id != ? ORDER BY rowid", seed["id"]):
        assert set(json.loads(r["parents"])) <= tree and json.loads(r["parents"])
        tree.add(r["id"])
    assert out["best_after"] >= out["best_before"] == seed["score"]


def test_interrupted_run_keeps_its_results(market):
    def bail(p):
        if p["generation"] == 2:
            raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        research(market, on_progress=bail)
    assert len(market.memory.specs("sim")) == 30
    assert market.memory.runs("sim")[0]["state"] == "interrupted"


def test_lessons_never_come_from_a_period_this_holdout_covers(ws):
    day = 86400
    old, new = synthetic("OLD", 1, n=900, end=1500000000), synthetic("NEW", 2, n=900, end=1500000000 + 900 * day)
    ws.create("old", [old], "csv", "1d")
    ws.create("new", [new], "csv", "1d")
    ws.create("fake", [synthetic("F", 3, n=900, end=1400000000)], "synthetic", "1d")
    ws.create("hourly", [synthetic("H", 3, n=900, end=1400000000)], "csv", "1h")
    assert ws.memory.teachers("new") == ["new", "old"]
    assert ws.memory.teachers("old") == ["old"]
    assert ws.memory.teachers("fake") == ["fake"]


def test_sealed_date_and_history_are_protected(tmp_path):
    ws = Workspace(tmp_path)
    whole = synthetic("S", 1, n=1000)
    ws.create("u", [whole.head(900)], "csv", "1d")
    cut = ws.universe("u")["holdout_start"]
    before = ws.lab("u").dev_score(CLASSICS[2])
    assert ws.append("u", [whole]) == {"S": 100}
    assert ws.universe("u")["holdout_start"] == cut and ws.lab("u").dev_score(CLASSICS[2]) == before
    with pytest.raises(DataError, match="perdiam histórico"):
        ws.append("u", [whole.head(800)])
    with pytest.raises(DataError, match="já existe"):
        ws.create("u", [whole], "csv", "1d")
    with pytest.raises(DataError, match="histórico insuficiente"):
        ws.create("tiny", [whole.head(300)], "csv", "1d")
    with pytest.raises(DataError, match="nome"):
        ws.create("../evil", [whole], "csv", "1d")
    ws.memory.close()


def test_paper_account_trades_only_new_bars(tmp_path):
    ws = Workspace(tmp_path)
    whole = synthetic("S", 4, n=1000)
    ws.create("u", [whole.head(900)], "csv", "1d")
    sid = ws.add_strategy("u", CLASSICS[2])["id"]
    account = ws.open_paper(sid, "u", 5000)
    fresh = ws.paper_report()[0]
    assert (fresh["bars"], fresh["equity"], fresh["trades"]) == (0, 5000, []) and fresh["positions"][0]["holding"] == "flat"

    ws.append("u", [whole.head(960)])
    later = ws.paper_report()[0]
    assert later["bars"] == 60 and later["trades"] and all(t["entered"] > later["since"] for t in later["trades"])
    assert ws.paper_report()[0] == later  # refreshing changes nothing

    ws.stop_paper(account)
    ws.append("u", [whole])
    assert ws.paper_report()[0]["equity"] == later["equity"]
    with pytest.raises(KeyError):
        ws.stop_paper(account)
    ws.memory.close()


def test_two_connections_can_share_the_memory(market):
    other = Memory(market.home / "brain.db")
    market.add_strategy("sim", CLASSICS[0])
    assert other.strategy(spec_id(CLASSICS[0]), "sim")["origin"] == "user"
    other.write_journal("hello", "sim", author="you")
    assert market.memory.journal("sim")[0]["text"] == "hello"
    other.close()
