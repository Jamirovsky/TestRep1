import copy
import json

import pytest

from tradebrain.brain import CLASSICS
from tradebrain.evaluate import neighbours
from tradebrain.strategy import BLOCKS, SpecError, describe, normalize, spec_id

GOOD = {"mode": "long", "entry": [{"block": "sma_side", "params": {"n": 200}}, {"block": "rsi", "params": {"n": 2, "level": 10}}],
        "exit": [{"block": "rsi", "params": {"n": 2, "level": 40}}], "stop": {"kind": "trail", "atr": 3}, "max_hold": 20}


def change(**kw):
    return {**copy.deepcopy(GOOD), **kw}


def test_same_idea_same_identity():
    other = change(entry=list(reversed(GOOD["entry"])) + [GOOD["entry"][0]], take_atr=None)
    assert spec_id(normalize(other)) == spec_id(normalize(GOOD))
    assert normalize(normalize(GOOD)) == normalize(json.loads(json.dumps(normalize(GOOD))))


@pytest.mark.parametrize("bad, complaint", [
    ("text", "JSON object"),
    (change(mode="sideways"), "mode"),
    (change(entry=[]), "directional"),
    (change(entry=[{"block": "calm", "params": {"pct": 50}}]), "directional"),
    (change(entry=[{"block": "__import__", "params": {}}]), "unknown entry block"),
    (change(entry=[{"block": "sma_side", "params": {"n": 5000}}]), "between"),
    (change(entry=[{"block": "sma_side", "params": {"n": 20.5}}]), "whole number"),
    (change(entry=[{"block": "sma_side", "params": {"n": True}}]), "must be a number"),
    (change(entry=[{"block": "sma_side", "params": {"n": float("nan")}}]), "must be a number"),
    (change(entry=[{"block": "sma_side", "params": {}}]), "exactly these parameters"),
    (change(exit=[{"block": "calm", "params": {"pct": 50}}]), "unknown exit block"),
    (change(exit=[], max_hold=None), "never close"),
    (change(stop={"kind": "magic", "atr": 2}), "stop"),
    (change(leverage=10), "unknown fields"),
])
def test_bad_definitions_are_explained(bad, complaint):
    with pytest.raises(SpecError, match=complaint):
        normalize(bad)


def test_every_block_can_explain_itself():
    for key, block in BLOCKS.items():
        params = {k: grid[0] for k, grid in block.params.items()}
        up, down = block.text(1, **params), block.text(-1, **params)
        assert up and (up != down) == block.directional, key


def test_description_reads_exits_in_the_opposite_direction():
    words = describe(normalize(GOOD))
    assert "RSI(2) is under 10" in words["Enter long"] and "above its 200-bar average" in words["Enter long"]
    assert words["Exit when"] == "RSI(2) is over 60 or 20 bars have passed"


def test_neighbours_are_one_step_away():
    spec = normalize(GOOD)
    near = neighbours(spec)
    assert len(near) >= 8 and spec not in near
    for n in near:
        flat = lambda s: json.dumps(s, sort_keys=True)
        assert flat(n) != flat(spec) and [c["block"] for c in n["entry"]] == [c["block"] for c in spec["entry"]]


def test_classics_are_distinct():
    assert len({spec_id(s) for s in CLASSICS}) == len(CLASSICS)


def test_optional_fields_leave_older_strategies_alone():
    plain = normalize(change())
    assert spec_id(normalize(change(exit_hour=None, breakeven=None))) == spec_id(plain) and "exit_hour" not in plain
    assert "breakeven" not in normalize(change(stop=None, breakeven=1.0))  # there is no stop to move
    clocked = normalize(change(exit=[], max_hold=None, exit_hour=21))
    assert clocked["exit_hour"] == 21 and "21:00" in describe(clocked)["Exit when"]
