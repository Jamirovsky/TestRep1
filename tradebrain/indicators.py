"""Technical indicators. Every value at bar t uses only bars up to and including t."""

from __future__ import annotations

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from .data import Bars

CACHE_LIMIT = 256
CACHE_BYTES = 24e6  # per symbol: long intraday histories keep fewer series at hand
DAY = 86400


def _windowed(x: np.ndarray, n: int, fn) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        out[n - 1:] = fn(sliding_window_view(x, n))
    return out


def _smooth(x: np.ndarray, alpha: float, warmup: int) -> np.ndarray:
    """Exponential smoothing, blank until `warmup` valid inputs have been seen."""
    out = np.full(len(x), np.nan)
    valid = np.flatnonzero(~np.isnan(x))
    if len(valid) < warmup:
        return out
    first = valid[0]
    level, smoothed = x[first], []
    for value in x[first:].tolist():
        level += alpha * (value - level)
        smoothed.append(level)
    out[first + warmup - 1:] = smoothed[warmup - 1:]
    return out


def _ratio(a: np.ndarray, b: np.ndarray, empty: float) -> np.ndarray:
    return np.divide(a, b, out=np.full(len(a), empty), where=b != 0)


def _shift(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if n < len(x):
        out[n:] = x[:-n]
    return out


def _true_range(b: Bars) -> np.ndarray:
    prev = np.concatenate([[b.close[0]], b.close[:-1]])
    return np.maximum(b.high, prev) - np.minimum(b.low, prev)


def _sma(b, n):
    return _windowed(b.close, n, lambda w: w.mean(axis=1))


def _ema(b, n):
    return _smooth(b.close, 2 / (n + 1), n)


def _std(b, n):
    return _windowed(b.close, n, lambda w: w.std(axis=1))


def _atr(b, n):
    return _smooth(_true_range(b), 1 / n, n)


def _rsi(b, n):
    change = b.close - _shift(b.close, 1)
    gain = _smooth(np.where(np.isnan(change), np.nan, np.maximum(change, 0)), 1 / n, n)
    loss = _smooth(np.where(np.isnan(change), np.nan, np.maximum(-change, 0)), 1 / n, n)
    return 100 * _ratio(gain, gain + loss, 0.5)


def _roc(b, n):
    return b.close / _shift(b.close, n) - 1


def _macd_hist(b, fast, slow, signal):
    line = ind(b, "ema", fast) - ind(b, "ema", slow)
    return line - _smooth(line, 2 / (signal + 1), signal)


def _directional(b, n, side):
    """Wilder's +DI (side=1) or -DI (side=-1)."""
    up, down = b.high - _shift(b.high, 1), _shift(b.low, 1) - b.low
    move, other = (up, down) if side > 0 else (down, up)
    moved = np.where(np.isnan(move), np.nan, np.where((move > other) & (move > 0), move, 0.0))
    return 100 * _ratio(_smooth(moved, 1 / n, n), ind(b, "atr", n), 0.0)


def _adx(b, n):
    plus, minus = ind(b, "di", n, 1), ind(b, "di", n, -1)
    return _smooth(100 * _ratio(np.abs(plus - minus), plus + minus, 0.0), 1 / n, n)


def _prior_high(b, n):
    return _shift(_windowed(b.high, n, lambda w: w.max(axis=1)), 1)


def _prior_low(b, n):
    return _shift(_windowed(b.low, n, lambda w: w.min(axis=1)), 1)


def _zscore(b, n):
    return _ratio(b.close - ind(b, "sma", n), ind(b, "std", n), 0.0)


def _close_location(b):
    """Where the close sits in the bar's range: 0 at the low, 1 at the high."""
    return _ratio(b.close - b.low, b.high - b.low, 0.5)


def _vol_rank(b, n, window):
    """Share of the last `window` bars whose ATR% was at or below today's."""
    atr_pct = ind(b, "atr", n) / b.close
    return _windowed(atr_pct, window, lambda w: np.where(np.isnan(w[:, 0]), np.nan, (w <= w[:, -1:]).mean(axis=1)))


def _volume_ratio(b, n):
    return _ratio(b.volume, _shift(_windowed(b.volume, n, lambda w: w.mean(axis=1)), 1), 0.0)


def _of_peers(b, name, n):
    """An indicator of every symbol in the market, one row each, as last known when each of b's bars closed."""
    out = np.full((len(b.peers), len(b)), np.nan)
    for row, peer in zip(out, b.peers):
        at = np.searchsorted(peer.ts, b.ts, "right") - 1
        known = at >= 0
        row[known] = ind(peer, name, n)[at[known]]
    return out


def _place(b, n):
    """Where the symbol stands in its market by return over n bars, and how many could be compared.

    Three rows: how many did better, how many did worse, and how many were compared. Blank with nobody to compare to.
    """
    if len(b.peers) < 2:
        return np.full((3, len(b)), np.nan)
    mine, all_ = ind(b, "roc", n), _of_peers(b, "roc", n)
    known = (~np.isnan(all_)).sum(axis=0).astype(float)
    known[np.isnan(mine) | (known < 2)] = np.nan
    return np.stack([(all_ > mine).sum(axis=0), (all_ < mine).sum(axis=0), known])


def _breadth(b, n):
    """Share of the market's symbols that closed above their own n-bar average."""
    if len(b.peers) < 2:
        return np.full(len(b), np.nan)
    gap = _of_peers(b, "zscore", n)
    known = (~np.isnan(gap)).sum(axis=0)
    return np.where(known > 1, (gap > 0).sum(axis=0) / np.maximum(known, 1), np.nan)


def _realized_vol(b, n):
    """Per-bar standard deviation of log returns."""
    returns = np.log(b.close / _shift(b.close, 1))
    return _windowed(returns, n, lambda w: w.std(axis=1))


def _day_starts(b):
    """Index of the first bar of each day, and which day each bar belongs to."""
    day = b.ts // DAY
    first = np.flatnonzero(np.concatenate([[True], day[1:] != day[:-1]]))
    return first, np.cumsum(np.concatenate([[False], day[1:] != day[:-1]]))


def _day_extreme(b, days, side):
    """Highest high (side=1) or lowest low (side=-1) of the last `days` finished trading days."""
    first, which = _day_starts(b)
    daily = np.maximum.reduceat(b.high, first) if side > 0 else np.minimum.reduceat(b.low, first)
    past = _shift(_windowed(daily, days, lambda w: w.max(axis=1) if side > 0 else w.min(axis=1)), 1)
    return past[which]


def _open_range(b, bars, side):
    """High (side=1) or low (side=-1) of the day's first `bars` bars, once they are complete."""
    first, which = _day_starts(b)
    place = np.arange(len(b)) - first[which]
    out = np.full(len(b), np.nan)
    ends = np.append(first[1:], len(b))
    for start, end in zip(first, ends):
        if end - start > bars:
            edge = b.high[start:start + bars].max() if side > 0 else b.low[start:start + bars].min()
            out[start + bars:end] = edge
    return np.where(place >= bars, out, np.nan)


def _utc(b):
    """Bar times in UTC. The broker's clock is New York plus 7 hours, so it is 2 hours ahead, or 3 in the American summer."""
    date = (b.ts // DAY).astype("datetime64[D]")
    month = date.astype("datetime64[M]")
    sunday = (date - month).astype(int) + 1 - (b.ts // DAY + 4) % 7  # day of the month of the latest Sunday, below 1 if none yet
    m = month.astype(int) % 12 + 1
    summer = ((m > 3) & (m < 11)) | ((m == 3) & (sunday >= 8)) | ((m == 11) & (sunday < 1))
    return b.ts - (2 + summer) * 3600


def _utc_range(b, start, hours, within, side):
    """High (side=1) or low (side=-1) between two UTC hours, for the `within` hours that follow, on the same UTC day."""
    ts = _utc(b)
    out, day, hour = np.full(len(b), np.nan), ts // DAY, ts // 3600 % 24
    inside, after = (hour >= start) & (hour < start + hours), (hour >= start + hours) & (hour < start + hours + within)
    if not inside.any():
        return out
    days, first = np.unique(day[inside], return_index=True)
    edge = np.maximum.reduceat(b.high[inside], first) if side > 0 else np.minimum.reduceat(b.low[inside], first)
    k = np.minimum(np.searchsorted(days, day), len(days) - 1)
    return np.where(after & (days[k] == day), edge[k], np.nan)


def _hour_range(b, start, hours, side):
    """High (side=1) or low (side=-1) between two hours of the day, once that stretch is over."""
    first, which = _day_starts(b)
    hour = b.ts // 3600 % 24
    inside = (hour >= start) & (hour < start + hours)
    if side > 0:
        edge = np.maximum.reduceat(np.where(inside, b.high, -np.inf), first)
    else:
        edge = np.minimum.reduceat(np.where(inside, b.low, np.inf), first)
    edge = np.where(np.isfinite(edge), edge, np.nan)
    return np.where(hour >= start + hours, edge[which], np.nan)


def _vwap(b):
    """Volume-weighted average price since the day began (a plain average while there is no volume)."""
    first, which = _day_starts(b)
    typical, weight = (b.high + b.low + b.close) / 3, np.where(b.volume > 0, b.volume, 1e-9)

    def since_open(x):
        total = np.cumsum(x)
        return total - (total[first] - x[first])[which]

    return since_open(typical * weight) / since_open(weight)


US_OPEN, US_CLOSE = 16 * 60 + 30, 23 * 60  # New York's 9:30 and 16:00 on a broker clock that runs 7 hours ahead all year


def _us_session(b):
    """(bars inside the New York cash session, first of them each day, which session each belongs to, minute of the day)"""
    minute = b.ts // 60 % 1440
    bars = np.flatnonzero((minute >= US_OPEN) & (minute < US_CLOSE))
    day = b.ts[bars] // DAY
    new = np.concatenate([[True], day[1:] != day[:-1]])[:len(bars)]
    return bars, np.flatnonzero(new), np.cumsum(new) - 1, minute[bars]


def _noise_band(b, days, k, side):
    """How far price usually strays from the New York open by this time of day, above (side=1) or below (side=-1).

    The band starts from the open or yesterday's close, whichever is further out, so a gap counts as noise.
    """
    out = np.full(len(b), np.nan)
    bars, first, which, minute = _us_session(b)
    if not len(bars):
        return out
    opened, close = b.open[bars][first], b.close[bars]
    before = np.concatenate([[np.nan], close[first[1:] - 1]])
    start = np.maximum(opened, before) if side > 0 else np.minimum(opened, before)
    strayed, usual = np.abs(close / opened[which] - 1), np.full(len(bars), np.nan)
    for m in np.unique(minute):  # the same time of day, on the sessions before this one
        at = np.flatnonzero(minute == m)
        if len(at) > days:
            usual[at] = _shift(_windowed(strayed[at], days, lambda w: w.mean(axis=1)), 1)
    out[bars] = start[which] * (1 + side * k * usual)
    return out


def _us_vwap(b):
    """Volume-weighted average price since the New York open."""
    out = np.full(len(b), np.nan)
    bars, first, which, _ = _us_session(b)
    if len(bars):
        weight = np.where(b.volume > 0, b.volume, 1e-9)[bars]
        worth, total = np.cumsum(((b.high + b.low + b.close) / 3)[bars] * weight), np.cumsum(weight)
        out[bars] = (worth - np.concatenate([[0.0], worth])[first][which]) / (total - np.concatenate([[0.0], total])[first][which])
    return out


def _supertrend(b, n, k):
    """1 while the trailing ATR band says up, -1 while it says down."""
    atr, middle = ind(b, "atr", n), (b.high + b.low) / 2
    out = np.full(len(b), np.nan)
    valid = np.flatnonzero(~np.isnan(atr))
    if not len(valid):
        return out
    side, upper, lower, before = 1.0, np.inf, -np.inf, b.close[valid[0]]
    result = []
    tops, bottoms = (middle + k * atr)[valid].tolist(), (middle - k * atr)[valid].tolist()
    for top, bottom, close in zip(tops, bottoms, b.close[valid].tolist()):
        upper = top if top < upper or before > upper else upper
        lower = bottom if bottom > lower or before < lower else lower
        side = 1.0 if close > upper else -1.0 if close < lower else side
        result.append(side)
        before = close
    out[valid] = result
    return out


def _stoch(b, n):
    """Where the close sits in the range of the last n bars, 0 to 100."""
    low = _windowed(b.low, n, lambda w: w.min(axis=1))
    return 100 * _ratio(b.close - low, _windowed(b.high, n, lambda w: w.max(axis=1)) - low, 0.5)


def _width_rank(b, n, window):
    """Share of the last `window` bars whose Bollinger width was at or below this one's."""
    width = ind(b, "std", n) / ind(b, "sma", n)
    return _windowed(width, window, lambda w: np.where(np.isnan(w[:, 0]), np.nan, (w <= w[:, -1:]).mean(axis=1)))


_TABLE = {
    "sma": _sma, "ema": _ema, "std": _std, "atr": _atr, "rsi": _rsi, "roc": _roc, "macd_hist": _macd_hist,
    "di": _directional, "adx": _adx, "prior_high": _prior_high, "prior_low": _prior_low, "zscore": _zscore,
    "close_location": _close_location, "vol_rank": _vol_rank, "volume_ratio": _volume_ratio,
    "realized_vol": _realized_vol, "day_extreme": _day_extreme, "open_range": _open_range, "hour_range": _hour_range, "utc_range": _utc_range, "supertrend": _supertrend,
    "stoch": _stoch, "vwap": _vwap, "width_rank": _width_rank, "noise_band": _noise_band, "us_vwap": _us_vwap, "place": _place, "breadth": _breadth,
}


def ind(bars: Bars, name: str, *params) -> np.ndarray:
    """An indicator series, computed once per Bars object. Safe to call from several threads."""
    key = (name, *params)
    value = bars.cache.get(key)
    if value is None:
        value = _TABLE[name](bars, *params)
        while bars.cache and len(bars.cache) >= max(24, min(CACHE_LIMIT, CACHE_BYTES / (8 * len(bars)))):
            bars.cache.pop(list(bars.cache)[0], None)
        bars.cache[key] = value
    return value
