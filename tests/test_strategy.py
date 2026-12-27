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
    ("text", "objeto JSON"),
    (change(mode="sideways"), "mode"),
    (change(entry=[]), "com direção"),
    (change(entry=[{"block": "calm", "params": {"pct": 50}}]), "com direção"),
    (change(entry=[{"block": "__import__", "params": {}}]), "desconhecido em entry"),
    (change(entry=[{"block": "sma_side", "params": {"n": 5000}}]), "entre"),
    (change(entry=[{"block": "sma_side", "params": {"n": 20.5}}]), "número inteiro"),
    (change(entry=[{"block": "sma_side", "params": {"n": True}}]), "tem de ser um número"),
    (change(entry=[{"block": "sma_side", "params": {"n": float("nan")}}]), "tem de ser um número"),
    (change(entry=[{"block": "sma_side", "params": {}}]), "exatamente destes parâmetros"),
    (change(exit=[{"block": "calm", "params": {"pct": 50}}]), "desconhecido em exit"),
    (change(exit=[], max_hold=None), "nunca fechar"),
    (change(stop={"kind": "magic", "atr": 2}), "stop"),
    (change(leverage=10), "campos desconhecidos"),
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
    assert "o RSI(2) está abaixo de 10" in words["Compra quando"] and "acima da média de 200 barras" in words["Compra quando"]
    assert words["Sai quando"] == "o RSI(2) está acima de 60 ou passaram 20 barras"


def test_neighbours_are_one_step_away():
    spec = normalize(GOOD)
    near = neighbours(spec)
    assert len(near) >= 8 and spec not in near
    for n in near:
        flat = lambda s: json.dumps(s, sort_keys=True)
        assert flat(n) != flat(spec) and [c["block"] for c in n["entry"]] == [c["block"] for c in spec["entry"]]


def test_classics_are_distinct():
    assert len({spec_id(s) for s in CLASSICS}) == len(CLASSICS)
