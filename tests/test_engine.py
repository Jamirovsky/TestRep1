"""The engine must match a slow, obvious re-implementation, and must never see the future."""

import numpy as np
import pytest

from tradebrain import backtest
from tradebrain.brain import CLASSICS, Brain
from tradebrain.data import Bars, introduce, synthetic
from tradebrain.strategy import BLOCKS, Signals, normalize, signals

COST, BORROW = 0.0007, 0.00002


def slow_engine(bars, sig, spec, cost, borrow, start):
    """One bar at a time, with nothing clever. Returns (equity, trades)."""
    cash, equity, trades, held, began = 1.0, [], [], None, []
    stop, take = spec["stop"], spec["take_atr"]
    for t in range(len(bars)):
        o, h, l, c = bars.open[t], bars.high[t], bars.low[t], bars.close[t]
        if held and t > held["i"]:
            side = held["side"]
            signalled = (sig.exit_long if side > 0 else sig.exit_short)[t - 1]
            timed = spec["max_hold"] and t - held["i"] >= spec["max_hold"]
            hour = spec.get("exit_hour")
            clock = hour is not None and any(  # did the clock pass the closing hour since the entry bar opened?
                x % 86400 == hour * 3600 for x in range(int(bars.ts[held["i"]]) + 3600, int(bars.ts[t]) + 1, 3600))
            if signalled or timed or clock:
                cash = held["value"](o, t - held["i"]) - held["units"] * o * cost
                trades.append((held["i"], t, side, o))
                held = None
        if held is None and t >= max(start, 1) and sig.entry[t - 1] and cash > backtest.RUIN:
            size, atr = sig.size[t - 1], sig.atr[t - 1]
            late = spec.get("exit_hour") is not None and any(
                x % 86400 == spec["exit_hour"] * 3600 for x in range(int(bars.ts[t - 1]) + 3600, int(bars.ts[t]) + 1, 3600))
            room = np.inf  # to the far side of the range
            if stop and stop["kind"] == "range":
                room = sig.entry[t - 1] * (o - sig.far[int(sig.entry[t - 1])][t - 1])
            day = bars.ts[t] // 86400
            full = spec.get("daily_max") and sum(bars.ts[i] // 86400 == day for i in began) >= spec["daily_max"]
            if not late and room > 0 and not full and np.isfinite(size) and (np.isfinite(atr) or not (stop or take)):
                side, units, before = int(sig.entry[t - 1]), cash * size / o, cash
                value = lambda p, days, side=side, units=units, before=before, size=size, o=o: (
                    before - before * size * cost + side * units * (p - o) - (before * size * borrow * days if side < 0 else 0))
                held = {"i": t, "side": side, "units": units, "value": value, "atr": atr, "entry": o, "best": o, "risk": min(room, stop["atr"] * atr) if stop else None}
                began.append(t)
        if held:
            side, atr, price = held["side"], held["atr"], None
            if stop:
                anchor = held["best"] if stop["kind"] == "trail" else held["entry"]
                level = anchor - side * held["risk"]
                safe = spec["breakeven"] * atr if spec.get("breakeven") else spec["breakeven_r"] * held["risk"] if spec.get("breakeven_r") else np.inf
                if side * (held["best"] - held["entry"]) >= safe:
                    level = max(level, held["entry"]) if side > 0 else min(level, held["entry"])
                if side > 0 and l <= level:
                    price = min(o, level)
                if side < 0 and h >= level:
                    price = max(o, level)
            goal = take * atr if take else spec["take_r"] * held["risk"] if spec.get("take_r") else None
            if goal and price is None:
                target = held["entry"] + side * goal
                if side > 0 and h >= target:
                    price = max(o, target)
                if side < 0 and l <= target:
                    price = min(o, target)
            if price is not None:
                cash = held["value"](price, t - held["i"] + 1) - held["units"] * price * cost
                trades.append((held["i"], t, side, price))
                held = None
            else:
                held["best"] = max(held["best"], h) if side > 0 else min(held["best"], l)
        worth = held["value"](c, t - held["i"] + 1) if held else cash
        if worth <= backtest.RUIN:  # a short can lose everything, and that is for good
            trades += [(held["i"], t, held["side"], c)] if held else []
            return np.array(equity + [backtest.RUIN] * (len(bars) - len(equity))), trades
        equity.append(worth)
    return np.array(equity), trades


def random_specs(count, seed):
    brain = Brain.__new__(Brain)
    brain.rng = np.random.default_rng(seed)
    brain.daily = False
    brain.weights = {role: {k: 1.0 for k, b in BLOCKS.items() if role == "entry" or b.directional} for role in ("entry", "exit")}
    out = list(CLASSICS)
    while len(out) < count:
        try:
            out.append(normalize(brain._fresh()))
        except ValueError:
            pass
    return out


SPECS = random_specs(180, 3)


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_matches_slow_engine(seed):
    bars = introduce([synthetic(s, seed + 10 * i, n=700) for i, s in enumerate("XYZ")])[0]  # with others to compare it to
    traded, reasons = 0, set()
    for spec in SPECS:
        sig = signals(spec, bars, 365.25)
        for start in (1, 400):
            fast = backtest.run(bars, sig, spec, COST, BORROW, start)
            equity, trades = slow_engine(bars, sig, spec, COST, BORROW, start)
            np.testing.assert_allclose(fast.equity, equity, rtol=1e-9, err_msg=str(spec))
            closed = [(t.entry, t.exit, t.side, t.exit_price) for t in fast.trades if t.exit is not None]
            assert [c[:3] for c in closed] == [t[:3] for t in trades], spec
            np.testing.assert_allclose([c[3] for c in closed], [t[3] for t in trades])
            traded += len(closed)
            reasons |= {t.reason for t in fast.trades}
    assert traded > 2000
    assert reasons - {"ruin"} == {"signal", "time", "stop", "target", "open"}


@pytest.mark.parametrize("seed", [1, 2])
def test_matches_slow_engine_on_hourly_bars(seed):
    """Closing hours and hourly ranges need a clock, and markets that shut at night and at weekends."""
    raw, reasons, ranged = synthetic("X", seed, n=900), set(), 0
    hours = np.array([h for h in range(3 * len(raw)) if h // 24 % 7 < 5 and h % 24 not in (22, 23, 0)][:len(raw)])
    bars = Bars("X", hours * 3600, raw.open, raw.high, raw.low, raw.close, raw.volume)
    ranges = [normalize({"mode": "both", "entry": [{"block": "hour_range", "params": {"start": 3, "hours": 5}}],
                         "stop": {"kind": kind, "atr": 2}, "breakeven": 1, "exit_hour": hour}) for kind in ("fixed", "trail") for hour in (0, 21)]
    ranges.append(normalize({"mode": "both", "entry": ranges[0]["entry"], "stop": {"kind": "range", "atr": 5}, "take_r": 2, "breakeven_r": 1,
                             "exit_hour": 21, "daily_max": 1}))
    clocked = [s for s in SPECS if s.get("exit_hour") is not None or s.get("breakeven")]
    assert len(clocked) > 20
    for spec in ranges + clocked:
        sig = signals(spec, bars, 6000)
        fast, (equity, trades) = backtest.run(bars, sig, spec, COST, BORROW), slow_engine(bars, sig, spec, COST, BORROW, 1)
        np.testing.assert_allclose(fast.equity, equity, rtol=1e-9, err_msg=str(spec))
        assert [(t.entry, t.exit, t.side) for t in fast.trades if t.exit is not None] == [t[:3] for t in trades], spec
        reasons |= {t.reason for t in fast.trades}
        ranged += len(trades) if spec in ranges else 0
    assert "hour" in reasons and ranged > 50


def test_never_sees_the_future():
    """Cutting off later bars, of every symbol, must not change any earlier decision or result."""
    group = introduce([synthetic("X", 5, n=800), synthetic("Y", 6, n=700), synthetic("Z", 7, n=800)])  # one starts late
    full = group[0]
    assert sum(any(BLOCKS[c["block"]].compares for c in s["entry"]) and signals(s, full, 365.25).entry.any() for s in SPECS) > 10
    for cut in (500, 651):
        short = introduce([b.head(int(np.searchsorted(b.ts, full.ts[cut]))) for b in group])[0]
        for spec in SPECS:
            a, b = signals(spec, full, 365.25), signals(spec, short, 365.25)
            for field in ("entry", "exit_long", "exit_short", "size", "atr"):
                np.testing.assert_allclose(getattr(a, field)[:cut], getattr(b, field), rtol=1e-9, err_msg=f"{field} {spec}")
            ra, rb = (backtest.run(x, s, spec, COST, BORROW) for x, s in ((full, a), (short, b)))
            np.testing.assert_allclose(ra.equity[:cut], rb.equity, rtol=1e-9, err_msg=str(spec))


def test_pending_order_is_what_happens_next():
    """What the engine says it will do at the next open is what it does once that bar exists."""
    full, seen = synthetic("X", 6, n=600), set()
    for spec in [s for s in SPECS if "exit_hour" not in s][:60]:  # the clock closes those, not a waiting order
        sig = signals(spec, full, 365.25)
        whole = backtest.run(full, sig, spec, COST, BORROW)
        opened = {t.entry: t.side for t in whole.trades}
        closed = {t.exit for t in whole.trades if t.reason in ("signal", "time")}
        for cut in range(400, 600, 7):
            short = full.head(cut)
            pending = backtest.run(short, signals(spec, short, 365.25), spec, COST, BORROW).pending
            seen.add(pending)
            if pending == "exit":
                assert cut in closed, spec
            elif pending:
                assert opened.get(cut) == {"buy": 1, "sell short": -1}[pending], spec
            else:  # a closing hour is not a decision made at a bar's close, so nothing is waiting
                assert cut not in closed and cut not in opened, spec
    assert seen == {None, "buy", "sell short", "exit"}


def hand_made(rows):
    o, h, l, c = map(np.array, zip(*rows))
    n = len(rows)
    bars = Bars("H", np.arange(n) * 86400, o, h, l, c, np.ones(n))
    entry = np.zeros(n, dtype=int)
    entry[0] = 1
    never = np.zeros(n, dtype=bool)
    return bars, Signals(entry, never, never, np.ones(n), np.full(n, 10.0))


def test_gap_through_stop_fills_at_the_open():
    spec = {"stop": {"kind": "fixed", "atr": 1.0}, "take_atr": None, "max_hold": None}
    bars, sig = hand_made([(100.0, 101.0, 99.0, 100.0), (100.0, 101.0, 99.0, 100.0), (80.0, 81.0, 79.0, 80.0)])
    trade = backtest.run(bars, sig, spec, 0.0).trades[0]
    assert (trade.exit, trade.exit_price, trade.reason) == (2, 80.0, "stop")


def test_stop_wins_when_a_bar_touches_both_levels():
    spec = {"stop": {"kind": "fixed", "atr": 1.0}, "take_atr": 1.0, "max_hold": None}
    bars, sig = hand_made([(100.0, 101.0, 99.0, 100.0), (100.0, 115.0, 85.0, 100.0), (100.0, 101.0, 99.0, 100.0)])
    trade = backtest.run(bars, sig, spec, 0.0).trades[0]
    assert (trade.exit, trade.exit_price, trade.reason) == (1, 90.0, "stop")


def test_a_short_can_be_wiped_out_but_not_resurrected():
    spec = {"stop": None, "take_atr": None, "max_hold": 2}
    bars, sig = hand_made([(100.0, 101.0, 99.0, 100.0), (100.0, 400.0, 99.0, 390.0), (390.0, 400.0, 380.0, 390.0),
                           (50.0, 51.0, 49.0, 50.0), (50.0, 51.0, 49.0, 50.0)])
    sig.entry[:] = -1
    result = backtest.run(bars, sig, spec, 0.0)
    assert len(result.trades) == 1 and result.equity[-1] == pytest.approx(backtest.RUIN) and result.pending is None


def test_indicator_cache_survives_threads(monkeypatch):
    """The web app reads charts while research runs on the same bars."""
    from concurrent.futures import ThreadPoolExecutor

    from tradebrain import indicators
    monkeypatch.setattr(indicators, "CACHE_LIMIT", 3)
    bars = synthetic("X", 1, n=400)
    want = {n: indicators.ind(synthetic("X", 1, n=400), "sma", n) for n in range(5, 25)}
    with ThreadPoolExecutor(8) as pool:
        for n, got in pool.map(lambda i: (5 + i % 20, indicators.ind(bars, "sma", 5 + i % 20)), range(4000)):
            np.testing.assert_array_equal(got, want[n])


def test_spread_by_time_of_day():
    """Longs pay the spread going in, shorts coming out, and a wide ask alone can stop a short."""
    n = 8
    flat = np.full(n, 100.0)
    bars = Bars("X", np.arange(n, dtype=np.int64) * 3600, flat, flat + 0.1, flat - 0.1, flat, flat)
    spec = {"mode": "both", "entry": [], "exit": [], "stop": None, "take_atr": None, "max_hold": 2, "vol_target": None}

    def go(side, wide_bar, stop=None):
        entry = np.zeros(n, dtype=int)
        entry[1] = side  # filled at the open of bar 2, out at the open of bar 4
        never, wide = np.zeros(n, dtype=bool), np.where(np.arange(n) == wide_bar, 0.01, 0.0)
        return backtest.run(bars, Signals(entry, never, never, np.ones(n), np.ones(n)), spec | {"stop": stop}, 0.0, spread=(wide, wide)).trades[0]

    assert go(1, 2).pnl == pytest.approx(-0.01 / 1.01) and go(1, 4).pnl == 0
    assert go(-1, 2).pnl == 0 and go(-1, 4).pnl == pytest.approx(-0.01)
    stopped = go(-1, 3, {"kind": "fixed", "atr": 0.5})
    assert (stopped.reason, stopped.exit) == ("stop", 3) and stopped.pnl == pytest.approx(-0.01)


def test_open_shorts_are_marked_at_the_ask():
    flat, n = np.full(5, 100.0), 5
    bars = Bars("X", np.arange(n, dtype=np.int64) * 3600, flat, flat, flat, flat, flat)
    never, wide = np.zeros(n, dtype=bool), np.full(n, 0.01)
    spec = {"stop": None, "take_atr": None, "max_hold": None}
    result = backtest.run(bars, Signals(np.array([0, -1, 0, 0, 0]), never, never, np.ones(n), np.ones(n)), spec, 0.0, spread=(wide, wide))
    assert result.trades[0].reason == "open" and result.trades[0].exit_price == pytest.approx(101)
    assert result.equity[-1] == pytest.approx(0.99) and result.trades[0].pnl == pytest.approx(-0.01)


def test_breakeven_moves_the_stop_to_the_entry_price():
    spec = {"stop": {"kind": "fixed", "atr": 1.0}, "take_atr": None, "max_hold": None, "breakeven": 1.0}
    bars, sig = hand_made([(100.0, 101.0, 99.0, 100.0), (100.0, 111.0, 95.0, 108.0), (108.0, 109.0, 97.0, 98.0)])
    trade = backtest.run(bars, sig, spec, 0.0).trades[0]
    assert (trade.exit, trade.exit_price, trade.reason) == (2, 100.0, "stop")
