import numpy as np
import pytest

from tradebrain.brain import CLASSICS
from tradebrain.data import synthetic
from tradebrain.luck import WORLDS, Line, LuckLine, coin_flip, explore
from tradebrain.strategy import spec_id
from tradebrain.workspace import Workspace


def moves(b):
    return np.diff(np.log(b.close))


def test_coin_flip_keeps_everything_but_direction():
    bars = [synthetic(f"S{i}", i, n=3000) for i in range(2)]
    flipped = coin_flip(bars, 1)
    for a, b in zip(bars, flipped):
        gap, twin = moves(a) - moves(a).mean(), moves(b) - moves(a).mean()
        np.testing.assert_allclose(np.abs(twin), np.abs(gap), atol=1e-4)  # the same sizes, in the same order
        assert 0.4 < np.mean(np.sign(gap) == np.sign(twin)) < 0.6
        np.testing.assert_array_equal(a.volume, b.volume)
        np.testing.assert_array_equal(a.ts, b.ts)
        np.testing.assert_allclose(np.sort(np.log(b.high / b.low)), np.sort(np.log(a.high / a.low)), atol=1e-9)
    turned = [np.sign(moves(a) - moves(a).mean()) == np.sign(moves(b) - moves(a).mean()) for a, b in zip(bars, flipped)]
    assert np.mean(turned[0] == turned[1]) > 0.99  # one coin for all symbols, so they still move together


def test_coin_flip_destroys_a_planted_trend():
    bars = [synthetic(f"S{i}", i, n=3000) for i in range(6)]
    trend = lambda b: np.corrcoef(b.close[60:] / b.close[30:-30] - 1 > 0, np.concatenate([b.close[90:] / b.close[60:-30] - 1, np.zeros(30)]))[0, 1]
    assert np.mean([trend(b) for b in bars]) > 0.1
    assert abs(np.mean([trend(b) for seed in range(5) for b in coin_flip(bars, seed)])) < 0.05


def test_worlds_are_built_from_development_data_only(tmp_path):
    """Changing the sealed data must not change what luck looks like."""
    results = []
    for i, twist in enumerate((1.0, 5.0)):
        ws = Workspace(tmp_path / str(i))
        b = synthetic("S", 1, n=900)
        sealed = np.arange(900) >= 675
        for k in ("open", "high", "low", "close"):
            setattr(b, k, getattr(b, k) * np.where(sealed, twist, 1.0))
        u = ws.create("u", [b], "synthetic", "1d")
        assert u["holdout_start"] == b.ts[675]
        results.append(explore(str(ws.home), u, 0, 30))
        ws.memory.close()
    assert results[0] == results[1]


def test_luck_gets_the_same_effort_and_resumes(market):
    line = LuckLine(market.memory, market.home, "sim", 0)
    assert line.line() is None
    first = line.catch_up(30)
    assert (first.ideas, first.worlds) == (30, WORLDS)
    assert line.catch_up(20) == first  # already enough
    second = line.catch_up(50)
    assert second.ideas == 50 and second.best >= first.best
    assert line.catch_up(500, should_stop=lambda: True) is None
    assert market.memory.ideas("sim") == 0 and [u["name"] for u in market.memory.universes()] == ["sim"]  # kept out of the real memory


def test_a_copy_that_runs_out_of_ideas_does_not_stall(market, monkeypatch):
    monkeypatch.setattr("tradebrain.luck.explore", lambda home, u, world, ideas: (world, 2, 0.4))  # hardly a new thought
    line = LuckLine(market.memory, market.home, "sim", 0).catch_up(50)
    assert (line.best, line.ideas) == (0.4, 50)


def test_a_worn_out_copy_gets_its_full_share_of_later_tries(market, monkeypatch):
    """New building blocks give a finished copy something to think about again, as they do the real search."""
    asked = []
    monkeypatch.setattr("tradebrain.luck.explore", lambda home, u, world, ideas: (world, asked.append(ideas) or ideas, 0.4))
    for world in range(WORLDS):
        market.memory.set_luck("sim", world, 1000, 0.3)  # what it was credited with when it wore out
    assert LuckLine(market.memory, market.home, "sim", 0).catch_up(1150).ideas == 1150
    assert asked == [150] * WORLDS


def test_separate_processes_agree_with_one(market):
    here = LuckLine(market.memory, market.home, "sim", 0).catch_up(20)
    twin = Workspace(market.home / "twin")
    twin.create("sim", market.lab("sim").full, "synthetic", "1d")
    assert LuckLine(twin.memory, twin.home, "sim", 2).catch_up(20) == here
    twin.memory.close()


@pytest.mark.parametrize("lucky, opened", [(9.0, False), (-9.0, True)])
def test_an_idea_must_beat_luck_to_see_the_holdout(market, monkeypatch, lucky, opened):
    monkeypatch.setattr(type(market.lab("sim")), "dev_gates", lambda self, spec: [])
    monkeypatch.setattr(LuckLine, "catch_up", lambda self, *a: Line(lucky, 1, 4))
    monkeypatch.setattr("tradebrain.again.Again.likeness", lambda self, spec: 1.0)
    market.memory.record(CLASSICS[2], "sim", 0.5, "classic", True)
    card = market.brain("sim").examine(spec_id(CLASSICS[2]))
    assert (card["holdout"] is not None) == opened == (market.memory.looks("sim") == 1)
    assert [g["passed"] for g in card["gates"] if g["label"] == "Bate a sorte pura"] == [opened]
    mine = market.add_strategy("sim", CLASSICS[4])  # built by hand, so not the best of thousands
    assert "Bate a sorte pura" not in [g["label"] for g in market.brain("sim").examine(mine["id"])["gates"]]


def test_an_exam_is_not_taken_when_stopped_while_measuring_luck(market, monkeypatch):
    monkeypatch.setattr(type(market.lab("sim")), "dev_gates", lambda self, spec: [])
    market.memory.record(CLASSICS[2], "sim", 0.5, "classic", True)
    card = market.brain("sim").examine(spec_id(CLASSICS[2]), should_stop=lambda: True)
    assert card["status"] == "idea" and market.memory.looks("sim") == 0


def test_noise_does_not_reach_the_holdout_but_a_real_edge_does(tmp_path):
    for kind, seeds in (("noise", (21, 23)), ("trend", (22,))):
        for seed in seeds:
            ws = Workspace(tmp_path / f"{kind}{seed}")
            ws.create("u", [synthetic(f"S{i}", seed * 1000 + i, trending=kind == "trend") for i in range(4)], "synthetic", "1d")
            ws.brain("u", seed).research(generations=5, batch=40, exams=3)
            assert (ws.memory.looks("u") > 0) == (kind == "trend")
            ws.memory.close()
