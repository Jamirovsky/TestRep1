"""Technical indicators. Every value at bar t uses only bars up to and including t."""

from __future__ import annotations

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from .data import Bars

CACHE_LIMIT = 256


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


_TABLE = {
    "sma": _sma, "ema": _ema, "std": _std, "atr": _atr, "rsi": _rsi, "roc": _roc, "macd_hist": _macd_hist,
    "di": _directional, "adx": _adx, "prior_high": _prior_high, "prior_low": _prior_low, "zscore": _zscore,
    "close_location": _close_location, "vol_rank": _vol_rank, "volume_ratio": _volume_ratio,
    "realized_vol": _realized_vol, "place": _place, "breadth": _breadth,
}


def ind(bars: Bars, name: str, *params) -> np.ndarray:
    """An indicator series, computed once per Bars object. Safe to call from several threads."""
    key = (name, *params)
    value = bars.cache.get(key)
    if value is None:
        value = _TABLE[name](bars, *params)
        if len(bars.cache) >= CACHE_LIMIT:
            bars.cache.pop(list(bars.cache)[0], None)
        bars.cache[key] = value
    return value
