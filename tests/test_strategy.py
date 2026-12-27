import copy
import json

import numpy as np
import pytest

from tradebrain.brain import CLASSICS
from tradebrain.evaluate import neighbours
from tradebrain.data import Bars, introduce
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


def drifting(symbol, daily, days=range(300)):
    close = 100 * (1 + daily) ** np.arange(len(days))
    return Bars(symbol, np.array(days) * 86400, close, close * 1.001, close * 0.999, close, np.ones(len(days)))


def test_symbols_are_compared_with_their_own_market():
    group = introduce([drifting(s, d) for s, d in (("A", 0.003), ("B", 0.002), ("C", -0.001), ("D", -0.002))])
    fires = lambda block, side, **params: "".join(b.symbol for b in group if BLOCKS[block].test(b, side, **params)[-1])
    assert fires("strongest", 1, n=60, pct=20) == "A" and fires("strongest", -1, n=60, pct=20) == "D"  # one at least
    assert fires("strongest", 1, n=60, pct=50) == "AB" and fires("laggard", 1, n=5, pct=50) == "CD"
    assert fires("laggard", -1, n=5, pct=35) == "A"
    assert fires("breadth", 1, n=20, pct=50) == fires("breadth", -1, n=20, pct=50) == ""  # two up and two down is no majority
    group[2].close[-1] = 1000.0
    for b in group:
        b.cache.clear()
    assert fires("breadth", 1, n=20, pct=65) == "ABCD" and fires("strongest", 1, n=60, pct=20) == "C"


def test_comparing_needs_company_and_uses_what_was_known():
    alone = introduce([drifting("A", 0.001)])[0]
    for block, params in (("strongest", {"n": 20, "pct": 50}), ("laggard", {"n": 5, "pct": 50}), ("breadth", {"n": 20, "pct": 50})):
        assert not BLOCKS[block].test(alone, 1, **params).any() and not BLOCKS[block].test(alone, -1, **params).any()
    early, late = introduce([drifting("A", 0.001), drifting("B", 0.002, range(200, 500))])
    leads = BLOCKS["strongest"].test(early, -1, n=20, pct=50)
    assert not leads[:220].any() and leads[220:].all()  # nobody to compare with until B has its own 20 bars
    gappy, steady = introduce([drifting("A", 0.001, range(0, 300, 3)), drifting("B", 0.002)])
    assert BLOCKS["strongest"].test(steady, 1, n=20, pct=50)[100:].any()  # days on which A did not trade use its last close
