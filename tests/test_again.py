import numpy as np
import pytest

from tradebrain.again import ALIKE, SEARCHES, Again, search
from tradebrain.brain import CLASSICS
from tradebrain.data import synthetic
from tradebrain.luck import Line, LuckLine
from tradebrain.memory import Memory
from tradebrain.strategy import compares, families, spec_id
from tradebrain.workspace import Workspace

LABEL = "Outra procura chega ao mesmo"


def tried(ws, which, name="sim"):
    memory = Memory(ws.home / "again" / f"{name}-{which}.db")
    specs = memory.specs(name)
    memory.close()
    return specs


@pytest.fixture
def ready(market, monkeypatch):
    """Everything but the second search says yes."""
    monkeypatch.setattr(type(market.lab("sim")), "dev_gates", lambda self, spec: [])
    monkeypatch.setattr(LuckLine, "catch_up", lambda self, *a: Line(-9.0, 1, 4))
    monkeypatch.setattr("tradebrain.brain.Brain.twin", lambda self, spec: None)
    return market


def test_the_searches_are_separate_and_resume(market):
    again, news = market.again("sim"), []
    assert again.catch_up(50, on_progress=news.append)
    assert news[-1] == {"stage": "again", "done": 50 * SEARCHES, "of": 50 * SEARCHES}
    first, second = tried(market, 0), tried(market, 1)
    assert len(first) == len(second) == 50 and set(first) != set(second)
    assert again.catch_up(40) and not again.catch_up(500, should_stop=lambda: True)
    assert market.again("sim").catch_up(60) and set(first) < set(tried(market, 0)) and len(tried(market, 0)) == 60
    assert market.memory.ideas("sim") == 0 and market.memory.looks("sim") == 0  # kept out of the real memory


def test_the_searches_never_see_the_sealed_data(tmp_path):
    scores = []
    for i, twist in enumerate((1.0, 5.0)):
        ws = Workspace(tmp_path / str(i))
        b = synthetic("S", 1, n=900)
        for k in ("open", "high", "low", "close"):
            setattr(b, k, getattr(b, k) * np.where(np.arange(900) >= 675, twist, 1.0))
        u = ws.create("u", [b], "synthetic", "1d")
        search(str(ws.home), u | {"comparing": True, "taste": {}, "seeds": []}, 0, 30)
        memory = Memory(ws.home / "again" / "u-0.db")
        scores.append([(e["id"], e["score"]) for e in memory.elites("u")])
        memory.close(), ws.memory.close()
    assert scores[0] and scores[0] == scores[1]


def test_separate_processes_agree_with_one(market):
    here, lab = market.again("sim"), market.lab("sim")
    here.catch_up(20)
    twin = Workspace(market.home / "twin")
    twin.create("sim", lab.full, "synthetic", "1d")
    Again(twin.memory, twin.home, "sim", lab, 2).catch_up(20)
    assert [tried(twin, k) for k in range(SEARCHES)] == [tried(market, k) for k in range(SEARCHES)]
    twin.memory.close()


def test_likeness_is_to_the_best_ideas_of_the_other_searches(market):
    again = market.again("sim")
    again.catch_up(40)
    memory = Memory(market.home / "again" / "sim-1.db")
    best = next(e for e in memory.elites("sim") if e["score"] > 0)
    memory.close()
    assert again.likeness(best["spec"]) == pytest.approx(1, abs=1e-3)
    against = {**best["spec"], "mode": {"long": "short", "short": "long", "both": "both"}[best["spec"]["mode"]]}
    assert 0 <= again.likeness(against) <= 1.001


def test_the_searches_keep_to_the_owners_wishes(market, monkeypatch):
    market.memory.set("taste", {"avoid": ["trend", "short"]})
    monkeypatch.setattr(Workspace, "comparing", False)
    market.again("sim").catch_up(40)
    for spec in [s for k in range(SEARCHES) for s in tried(market, k).values()]:
        assert "trend" not in families(spec) and spec["mode"] != "short" and not compares(spec)


@pytest.mark.parametrize("likeness, opened", [(ALIKE - 0.01, False), (ALIKE, True)])
def test_only_what_another_search_also_finds_sees_the_sealed_data(ready, monkeypatch, likeness, opened):
    asked = []
    monkeypatch.setattr(Again, "catch_up", lambda self, target, *a: asked.append(target) or True)
    monkeypatch.setattr(Again, "likeness", lambda self, spec: likeness)
    ready.memory.record(CLASSICS[2], "sim", 0.5, "fresh", True)
    card = ready.brain("sim").examine(spec_id(CLASSICS[2]))
    assert asked == [1] and [g["passed"] for g in card["gates"] if g["label"] == LABEL] == [opened]
    assert (card["holdout"] is not None) == opened == (ready.memory.looks("sim") == 1)
    assert opened or card["status"] == "rejected"


def test_an_idea_brought_from_outside_needs_no_second_search(ready, monkeypatch):
    monkeypatch.setattr(Again, "catch_up", lambda self, *a: pytest.fail("searched again"))
    memory, brain = ready.memory, ready.brain("sim")
    mine = ready.add_strategy("sim", CLASSICS[4])["id"]
    listed = memory.record(CLASSICS[2], "sim", 0.5, "catalogue", True)
    tuned = memory.record(CLASSICS[1], "sim", 0.6, "optimize", True, [listed])
    for sid in (mine, listed, tuned):
        card = brain.examine(sid)
        assert card["holdout"] and LABEL not in [g["label"] for g in card["gates"]]
    found = memory.record(CLASSICS[0], "sim", 0.5, "fresh", True)
    polished = memory.record(CLASSICS[3], "sim", 0.6, "optimize", True, [found])
    monkeypatch.setattr(Again, "catch_up", lambda self, *a: False)  # stopped while searching
    assert brain.examine(polished)["status"] == "idea" and memory.looks("sim") == 3
