"""Backtest engine for one symbol.

Fill rules, chosen to be pessimistic wherever daily bars are ambiguous:
  - a decision made on bar t's close fills at bar t+1's open;
  - stops and targets work inside the bar; a gap through the level fills at the open;
  - if a bar touches both the stop and the target, the stop is assumed to come first;
  - every fill pays `cost` (commission + slippage) on its notional; shorts also pay borrow, and
    longs pay `carry_long` where holding is financed (CFDs);
  - with `spread`, prices are bids: longs buy at the ask, shorts buy back at the ask, and a short's
    stop is set off by the ask, all at the spread of that time of day;
  - with a closing hour, an order still waiting when that hour comes is dropped, not left for the next day.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .data import Bars
from .strategy import Signals

RUIN = 1e-6  # equity floor: a wiped-out account stays wiped out


@dataclass
class Trade:
    side: int
    entry: int  # bar index of the entry fill
    exit: int | None  # None while the trade is open
    entry_price: float
    exit_price: float  # last close while open
    size: float
    pnl: float  # net profit as a fraction of equity at entry
    reason: str
    planned: int | None = None  # bar whose open closes it if no stop or target does first; None if not known yet
    risk: float | None = None  # distance from the entry to the first stop
    target: float | None = None
    safe: float | None = None  # gain that moves the stop to the entry


@dataclass
class Result:
    equity: np.ndarray  # marked at each close, starts from 1
    exposure: np.ndarray  # signed share of equity held at each close
    trades: list[Trade]
    pending: str | None  # order waiting for the next open

    def returns(self) -> np.ndarray:
        return np.diff(self.equity, prepend=1.0) / np.concatenate([[1.0], self.equity[:-1]])


def run(bars: Bars, sig: Signals, spec: dict, cost: float, borrow_per_bar: float = 0.0, start: int = 1,
        carry_long: float = 0.0, spread: tuple[np.ndarray, np.ndarray] | None = None) -> Result:
    """Trade `sig` with no fill before bar index `start`.

    `spread` is each bar's spread as a fraction of price: (at its open, on average inside it).
    """
    n = len(bars)
    start = max(start, 1)
    opens, highs, lows, closes = bars.open, bars.high, bars.low, bars.close
    ask_open, ask_high, ask_low, ask_close = opens, highs, lows, closes
    if spread is not None:
        ask_open, ask_low, ask_close = opens * (1 + spread[0]), lows * (1 + spread[1]), closes * (1 + spread[1])
        ask_high = np.maximum(highs * (1 + spread[1]), ask_open)
    equity, exposure = np.ones(n), np.zeros(n)
    trades: list[Trade] = []
    entries = np.flatnonzero(sig.entry)
    exits = {1: np.flatnonzero(sig.exit_long), -1: np.flatnonzero(sig.exit_short)}
    stop, take, max_hold = spec["stop"], spec["take_atr"], spec["max_hold"]
    exit_hour, breakeven, daily_max = spec.get("exit_hour"), spec.get("breakeven"), spec.get("daily_max")
    today, opened = None, 0  # trades opened on the latest day
    closing = np.zeros(0, dtype=int) if exit_hour is None else np.flatnonzero(np.diff((bars.ts - exit_hour * 3600) // 86400)) + 1
    shut = np.zeros(n + 1, dtype=bool)  # the closing hour came before this bar opened: too late to act on the last one
    shut[closing] = True
    needs_atr = stop is not None or take is not None
    cash, cursor, filled = 1.0, start - 1, 0

    while True:
        k = np.searchsorted(entries, cursor)
        if k == len(entries) or entries[k] >= n - 1:
            break
        decided = entries[k]
        i, side, size, atr = decided + 1, int(sig.entry[decided]), sig.size[decided], sig.atr[decided]
        if shut[i] or not np.isfinite(size) or (needs_atr and not np.isfinite(atr)):
            cursor = decided + 1
            continue
        price = ask_open[i] if side > 0 else opens[i]
        risk = stop["atr"] * atr if stop is not None else None
        if stop is not None and stop["kind"] == "range":
            risk = min(risk, side * (price - sig.far[side][decided]))
        day = bars.ts[i] // 86400
        if (risk is not None and risk <= 0) or (daily_max and day == today and opened >= daily_max):
            cursor = decided + 1
            continue
        today, opened = day, opened + 1 if day == today else 1
        goal = take * atr if take is not None else spec["take_r"] * risk if "take_r" in spec else None
        safe = breakeven * atr if breakeven is not None else spec["breakeven_r"] * risk if "breakeven_r" in spec else None
        equity[filled:i] = cash
        out_open, out_high, out_low = (opens, highs, lows) if side > 0 else (ask_open, ask_high, ask_low)  # what an exit gets
        out_close = closes if side > 0 else ask_close
        units = cash * size / price

        # The planned exit: first exit signal while holding, the time limit, or the closing hour.
        after = exits[side]
        k = np.searchsorted(after, i)
        planned, reason = (after[k] + 1, "signal") if k < len(after) else (n, "")
        if max_hold and i + max_hold <= planned:
            planned, reason = i + max_hold, "time"
        k = np.searchsorted(closing, i, "right")
        if k < len(closing) and closing[k] < planned:
            planned, reason = closing[k], "hour"
        last = min(planned, n)

        # An earlier stop or target inside bars i..last-1.
        out, out_price = planned, out_open[planned] if planned < n else out_close[-1]
        hit_stop = hit_take = n
        if stop is not None:
            best = highs[i:last] if side > 0 else -lows[i:last]  # the best price before each bar, times side
            best = np.maximum.accumulate(np.concatenate([[side * price], best[:-1]]))
            if stop["kind"] == "trail":
                level = side * best - side * risk
            else:
                level = np.full(last - i, price - side * risk)
            if safe is not None:
                level = np.where(best >= side * price + safe, side * np.maximum(side * level, side * price), level)
            touched = np.flatnonzero(lows[i:last] <= level if side > 0 else out_high[i:last] >= level)
            if len(touched):
                hit_stop = i + touched[0]
        if goal is not None:
            target = price + side * goal
            touched = np.flatnonzero(highs[i:last] >= target if side > 0 else out_low[i:last] <= target)
            if len(touched):
                hit_take = i + touched[0]
        inside = min(hit_stop, hit_take) < last
        if inside and hit_stop <= hit_take:
            out, reason = hit_stop, "stop"
            out_price = side * min(side * out_open[out], side * level[out - i])
            out_price = max(out_price, 0.0)
        elif inside:
            out, reason = hit_take, "target"
            out_price = max(side * out_open[out], side * target) * side

        plan = (int(planned) if planned < n else None, risk, goal, safe)

        # Mark to market at each close, then settle.
        held = np.arange(1, min(out, n) - i + 1)
        carry = cash * size * (borrow_per_bar if side < 0 else carry_long)
        base = cash - cash * size * cost
        marks = base + side * units * (out_close[i:min(out, n)] - price) - carry * held
        broke = np.flatnonzero(marks <= RUIN)
        if len(broke):  # a short lost everything: the position is liquidated and trading ends
            out = i + broke[0]
            equity[i:out], equity[out:] = marks[:broke[0]], RUIN
            exposure[i:out] = side * units * out_close[i:out] / marks[:broke[0]]
            trades.append(Trade(side, int(i), int(out), float(price), float(out_close[out]), float(size), RUIN / cash - 1, "ruin", *plan))
            return Result(equity, exposure, trades, None)
        equity[i:min(out, n)] = marks
        exposure[i:min(out, n)] = side * units * out_close[i:min(out, n)] / marks
        if out >= n:  # still open when the data ends
            trades.append(Trade(side, int(i), None, float(price), float(out_close[-1]), float(size), float(marks[-1] / cash - 1), "open", *plan))
            pending = "exit" if planned == n and reason else None
            return Result(equity, exposure, trades, pending)
        days = out - i + (1 if inside else 0)
        final = max(base + side * units * (out_price - price) - units * out_price * cost - carry * days, RUIN)
        trades.append(Trade(side, int(i), int(out), float(price), float(out_price), float(size), float(final / cash - 1), reason, *plan))
        cash = final
        equity[out] = cash
        # After an exit at the open, that same open may fill a new order; after an intrabar exit, the next open.
        filled, cursor = (out + 1, out) if inside else (out, out - 1)
        if cash <= RUIN:
            break

    equity[filled:] = cash
    waiting = sig.entry[-1] if cash > RUIN else 0
    if waiting and (not np.isfinite(sig.size[-1]) or (needs_atr and not np.isfinite(sig.atr[-1]))):
        waiting = 0
    return Result(equity, exposure, trades, {1: "buy", -1: "sell short"}.get(int(waiting)))
