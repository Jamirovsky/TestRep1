import numpy as np
import pytest

from tradebrain.brain import CLASSICS
from tradebrain.data import Bars, synthetic
from tradebrain.evaluate import Lab, confidence, edge, luck_adjusted, verdict
from tradebrain.strategy import normalize
from tradebrain.words import sure

TREND = CLASSICS[2]


def lab_of(bars, cut=650, cost=5.0):
    return Lab(bars, int(bars[0].ts[cut]), cost, 0.0)


def test_development_never_touches_the_holdout():
    """Rewriting everything after the cut must leave every development number unchanged."""
    bars = [synthetic(f"S{i}", i, n=900) for i in range(2)]
    changed = []
    for b in bars:
        twist = np.where(np.arange(900) >= 650, 3.0, 1.0)
        changed.append(Bars(b.symbol, b.ts, *(getattr(b, k) * twist for k in ("open", "high", "low", "close", "volume"))))
    a, b = lab_of(bars), lab_of(changed)
    for spec in CLASSICS:
        assert a.dev_score(spec) == b.dev_score(spec)
        assert a.dev_gates(spec) == b.dev_gates(spec)
    assert a.develop(TREND).ts[-1] < a.holdout_start <= a.holdout(TREND).ts[0]
    assert any(a.holdout(s).metrics() != b.holdout(s).metrics() for s in CLASSICS)


def test_riding_the_market_is_not_an_edge():
    rng = np.random.default_rng(0)
    market = 0.001 + 0.01 * rng.standard_normal(2000)
    assert edge(market, market, 252) == 0.0  # pure buy and hold
    assert edge(0.5 * market, market, 252) == 0.0  # the same, half invested
    skill = 0.0006 + 0.006 * rng.standard_normal(2000)
    assert edge(skill, market, 252) > 0.5


def test_confidence_behaves():
    rng = np.random.default_rng(1)
    noise = [confidence(0.01 * rng.standard_normal(750)) for _ in range(400)]
    assert 0.40 < np.mean(noise) < 0.60 and 0.02 < np.mean(np.array(noise) > 0.95) < 0.09
    assert confidence(np.zeros(500)) == 0.0
    assert luck_adjusted(0.96, 1) == 0.96 and luck_adjusted(0.96, 20) < 0.5


def test_verdict_weakens_with_every_look():
    assert verdict(40, 0.99, 1)[0] == "validated"
    assert verdict(40, 0.99, 10)[0] == "promising"
    assert verdict(40, 0.85, 1)[0] == "promising" and verdict(40, 0.85, 14)[0] == "failed"  # one in 14 tries does that by luck
    assert verdict(40, 0.70, 1)[0] == "failed"
    assert verdict(3, 0.99, 1)[0] == "failed"


def test_costs_hurt():
    bars = [synthetic("S", 1, n=900)]
    returns = [lab_of(bars, cost=c).develop(TREND).metrics()["total_return"] for c in (0, 5, 50)]
    assert returns[0] > returns[1] > returns[2]


def test_symbols_with_different_histories_share_the_timeline():
    long, short = synthetic("A", 1, n=900), synthetic("B", 2, n=900)
    young = Bars("B", *(getattr(short, k)[300:] for k in ("ts", "open", "high", "low", "close", "volume")))
    track = lab_of([long, young]).develop(TREND)
    alone = lab_of([long]).develop(TREND)
    early = np.searchsorted(track.ts, young.ts[252])
    np.testing.assert_allclose(track.returns[:early], alone.returns[:early])
    assert np.all(np.isfinite(track.returns)) and len(track.ts) == len(alone.ts)


def test_buy_and_hold_benchmark_is_the_price_change():
    bars = synthetic("S", 3, n=900)
    track = lab_of([bars]).holdout(normalize(TREND))
    assert np.prod(1 + track.market) == pytest.approx(bars.close[-1] / bars.open[650])


def test_confidence_is_never_called_certain():
    assert [sure(x) for x in (0.9993, 0.99, 0.9496, 0.57, 0.0)] == ["mais de 99%", "99%", "94%", "57%", "0%"]


def test_spread_belongs_to_its_own_bars():
    """Bars cut short for a moment, as a stopped paper account does, must not leave their costs to the next ones."""
    whole, day = synthetic("X", 1, n=900), [float(k % 7) for k in range(96)]
    lab = Lab([whole], int(whole.ts[700]), 5, 0.01, {"X": {"fill_bps": 3.0, "other_bps": 1.0, "spread_day": day}})
    for cut in range(400, 450):
        cut_short = whole.head(cut)
        at_open, inside = lab._spread(cut_short, day)
        assert len(at_open) == len(inside) == cut and lab.run(normalize(CLASSICS[0]), cut_short).equity.shape == (cut,)
