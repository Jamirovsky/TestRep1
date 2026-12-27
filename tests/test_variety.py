"""The brain must not go round in circles."""

import sqlite3
from collections import Counter

import numpy as np
import pytest

from tradebrain import brain as brain_module
from tradebrain.brain import CLASSICS, COPY, MIN_GAIN
from tradebrain.data import synthetic
from tradebrain.memory import Memory
from tradebrain.strategy import design, families, niche, normalize, spec_id
from tradebrain.workspace import Workspace


def spec(block="roc", mode="long", hold=5, **params):
    return normalize({"mode": mode, "entry": [{"block": block, "params": params or {"n": 60, "pct": 2}}], "max_hold": hold})


def entry(s, score, shape):
    shape = np.array(shape, dtype=np.float32)
    return {"id": spec_id(s), "spec": s, "score": score, "shape": shape / np.linalg.norm(shape)}


@pytest.fixture
def judge(market):
    b = market.brain("sim", 0)
    old = entry(spec(), 1.0, [1, 0, 0])
    b.pool = {niche(old["spec"]): old}
    return b, old


def test_a_copy_under_another_name_is_refused(judge):
    b, old = judge
    other = spec("donchian", n=20)
    assert niche(other) != niche(old["spec"])
    assert b._admit(entry(other, 1.0, [1, 0.1, 0])) == (False, [])  # moves the same, scores the same
    assert b._admit(entry(other, 0.2, [0, 1, 0])) == (True, [])  # weaker, but something new
    assert b._admit(entry(other, 1.5, [1, 0.1, 0])) == (True, [old["id"]])  # clearly better: takes the old one's place
    assert b.pool == {}


def test_a_tiny_gain_is_noise(judge):
    b, old = judge
    assert not b._admit(entry(spec(hold=10), 1.0 + MIN_GAIN / 2, [0, 1, 0]))[0]
    assert b._admit(entry(spec(hold=10), 1.0 + MIN_GAIN * 2, [0, 1, 0]))[0]


def test_a_long_search_stays_varied(market):
    out = market.brain("sim", 1).research(generations=10, batch=40, exams=0)
    specs = market.memory.specs("sim")
    assert out["trials"] == len(specs)
    assert max(Counter(design(s) for s in specs.values()).values()) <= brain_module.MAX_SETTINGS
    elites = market.memory.elites("sim")
    assert len({e["niche"] for e in elites}) == len(elites) > 20
    shapes = np.stack([market.lab("sim").measure(e["spec"])[1] for e in elites])
    assert np.max(shapes @ shapes.T - 2 * np.eye(len(elites))) <= COPY + 1e-5
    assert out["best_after"] == elites[0]["score"] == market.memory.best("sim")


def test_worn_out_ideas_make_it_start_from_scratch(market, monkeypatch):
    monkeypatch.setattr(brain_module, "MAX_SETTINGS", 1)  # adjusting numbers can never give anything new
    out = market.brain("sim", 1).research(generations=10, batch=40, exams=0)
    assert out["trials"] == 400 and out["recalled"] < 10 * out["trials"]
    assert len({design(s) for s in market.memory.specs("sim").values()}) == 400


def test_disappointing_parents_are_chosen_less(judge):
    b, old = judge
    rival = entry(spec("donchian", n=20), 1.0, [0, 1, 0])
    b.pool[niche(rival["spec"])] = rival
    b.children[old["id"]] = 80
    chosen = Counter(b._parent()["id"] for _ in range(500))
    assert chosen[rival["id"]] > 5 * chosen[old["id"]] > 0


def test_a_copy_cannot_sit_the_same_exam(market, monkeypatch):
    monkeypatch.setattr(type(market.lab("sim")), "dev_gates", lambda self, spec: [])
    first = market.add_strategy("sim", CLASSICS[2])
    b = market.brain("sim")
    assert b.examine(first["id"])["holdout"]
    copy = market.add_strategy("sim", {**CLASSICS[2], "vol_target": 0.3})
    assert float(market.lab("sim").measure(copy["spec"])[1] @ market.lab("sim").measure(first["spec"])[1]) > brain_module.SAME_IDEA
    card = b.examine(copy["id"])
    assert card["status"] == "rejected" and card["gates"][0]["label"] == "Ideia nova" and market.memory.looks("sim") == 1


def test_wishes_are_respected(market):
    market.memory.set("taste", {"avoid": ["short", "both", "reversion"], "favour": ["momentum"]})
    market.brain("sim", 1).research(generations=5, batch=30, exams=0)
    specs = list(market.memory.specs("sim").values())
    assert len(specs) == 150 and all(s["mode"] == "long" and "reversion" not in families(s) for s in specs)


def test_a_favourite_kind_is_tried_more_often(ws):
    share = {}
    for wish in ("none", "momentum"):
        ws.memory.set("taste", {"favour": [wish]})
        found = []
        for seed in range(4):  # one search alone says little
            ws.create(f"{wish}{seed}", [synthetic(f"S{i}", 11 + i, n=900) for i in range(2)], "synthetic", "1d")
            ws.brain(f"{wish}{seed}", seed).research(generations=5, batch=30, exams=0)
            found += ws.memory.specs(f"{wish}{seed}").values()
        share[wish] = np.mean(["momentum" in families(s) for s in found])
    assert share["momentum"] > 1.15 * share["none"]


def test_developing_a_strategy_outranks_a_general_wish(market):
    sid = market.add_strategy("sim", {**CLASSICS[2], "mode": "short"})["id"]
    market.memory.set("taste", {"avoid": ["short", "both"]})
    assert market.brain("sim", 1).research(generations=1, batch=10, exams=0, focus=sid)["trials"] == 10


def test_looks_add_up_across_real_markets(ws):
    for name, source in (("a", "csv"), ("b", "csv"), ("toy", "synthetic")):
        ws.create(name, [synthetic("S", 1, n=900)], source, "1d")
        sid = ws.memory.record(CLASSICS[0], name, 0.5, "user", False)
        ws.memory.record_exam(sid, name, [], {"trades": 50, "sharpe": 1.0, "alpha_sharpe": 1.0}, 0.96)
    assert [ws.memory.chances(n)[0] for n in ("a", "b", "toy")] == [2, 2, 1]
    assert ws.memory.strategy(sid, "a")["status"] == "promising" and ws.memory.strategy(sid, "toy")["status"] == "validated"
    assert "de todos os mercados" in ws.memory.strategy(sid, "a")["gates"][-1]["detail"]


def test_a_memory_from_the_first_version_still_works(market):
    market.brain("sim", 1).research(generations=3, batch=20, exams=0)
    path = market.home / "brain.db"
    old = sqlite3.connect(path)
    for t in ("archive", "luck", "settings", "activity", "messages"):
        old.execute(f"DROP TABLE {t}")
    old.execute("PRAGMA user_version = 0")
    old.commit()
    old.close()
    memory = Memory(path)
    elites = memory.elites("sim")
    assert len(elites) == len({niche(s) for s in memory.specs("sim").values()}) and memory.best("sim") == elites[0]["score"]
    memory.close()
    again = Workspace(market.home)
    assert again.brain("sim", 2).research(generations=1, batch=20, exams=0)["trials"] == 20
    again.memory.close()
