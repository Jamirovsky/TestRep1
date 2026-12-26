"""The strategy language.

A strategy is plain JSON built from a fixed vocabulary of blocks, so the brain can invent
it, mutate it, store it, compare it, and explain it in English. No code is ever executed.

    {"mode": "long",                                      long | short | both
     "entry": [{"block": "donchian", "params": {"n": 50}}],   all must agree
     "exit":  [{"block": "sma_side", "params": {"n": 20}}],   any one, read in the opposite direction
     "stop": {"kind": "trail", "atr": 3.0},               or null
     "take_atr": null, "max_hold": 40, "vol_target": 0.15}

Two more fields are optional and left out when unused: "exit_hour" closes at the first bar that opens
at or after that hour of the broker's day, and "breakeven" moves the stop to the entry price once the
trade has gone that many ATR the right way.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Callable

import numpy as np

from .data import Bars
from .indicators import ind

MODES = ("long", "short", "both")
STOP_KINDS = ("fixed", "trail")
STOP_ATR = [1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0]
TAKE_ATR = [1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 8.0]
MAX_HOLD = [1, 2, 3, 5, 10, 20, 40, 80, 120]
VOL_TARGET = [0.05, 0.10, 0.15, 0.20, 0.30]
EXIT_HOUR = list(range(24))
BREAKEVEN = [0.5, 1.0, 1.5, 2.0, 3.0, 4.0]
EXTRAS = {"exit_hour": EXIT_HOUR, "breakeven": BREAKEVEN}  # absent unless used, so older strategies keep their ids
MAX_ENTRY, MAX_EXIT = 3, 2
ATR_N = 14
VOL_N = 20


class SpecError(ValueError):
    """Raised when a strategy definition is not valid."""


@dataclass(frozen=True)
class Block:
    key: str
    family: str
    label: str
    params: dict[str, list]
    test: Callable[..., np.ndarray]  # (bars, side, **params) -> bool array
    text: Callable[..., str]  # (side, **params) -> English
    directional: bool = True  # has a bullish and a bearish reading


def _above(a, b, side):
    return (a > b) if side > 0 else (a < b)


def _word(side, up, down):
    return up if side > 0 else down


def _streak(bars: Bars, side: int, n: int) -> np.ndarray:
    move = np.zeros(len(bars), dtype=bool)
    move[1:] = (bars.close[1:] < bars.close[:-1]) if side > 0 else (bars.close[1:] > bars.close[:-1])
    run = np.concatenate([[0], np.cumsum(move)])
    out = np.zeros(len(bars), dtype=bool)
    out[n:] = (run[n + 1:] - run[1:-n]) == n
    return out


def _engulf(bars: Bars, side: int, body: float) -> np.ndarray:
    move = side * (bars.close - bars.open)
    out = np.zeros(len(bars), dtype=bool)
    out[1:] = (move[1:] > 0) & (move[:-1] < 0) & (move[1:] >= body * -move[:-1]) & (
        side * bars.close[1:] >= side * bars.open[:-1])
    return out


def _session(bars: Bars, side: int, start: int, hours: int) -> np.ndarray:
    return (bars.ts // 3600 % 24 - start) % 24 < hours


def _noise_over(bars: Bars, side: int, days: int, k: float) -> np.ndarray:
    """An exit for trades opened by noise_area. Side is the way price must have come back."""
    band, vwap = ind(bars, "noise_band", days, k, -side), ind(bars, "us_vwap")
    return side * bars.close > side * (np.maximum(band, vwap) if side < 0 else np.minimum(band, vwap))


BLOCKS: dict[str, Block] = {b.key: b for b in [
    Block("sma_side", "trend", "Price vs moving average", {"n": [10, 20, 50, 100, 150, 200]},
          lambda b, s, n: _above(b.close, ind(b, "sma", n), s),
          lambda s, n: f"close is {_word(s, 'above', 'below')} its {n}-bar average"),
    Block("ema_cross", "trend", "Fast vs slow average", {"fast": [5, 10, 20, 30, 50], "slow": [60, 80, 100, 150, 200]},
          lambda b, s, fast, slow: _above(ind(b, "ema", fast), ind(b, "ema", slow), s),
          lambda s, fast, slow: f"{fast}-bar EMA is {_word(s, 'above', 'below')} the {slow}-bar EMA"),
    Block("adx", "trend", "Strong directional trend", {"n": [7, 14, 21], "level": [15, 20, 25, 30]},
          lambda b, s, n, level: (ind(b, "adx", n) > level) & (ind(b, "di", n, s) > ind(b, "di", n, -s)),
          lambda s, n, level: f"ADX({n}) is over {level} and pointing {_word(s, 'up', 'down')}"),
    Block("roc", "momentum", "Momentum", {"n": [10, 20, 60, 120, 250], "pct": [0, 2, 5, 10]},
          lambda b, s, n, pct: s * ind(b, "roc", n) > pct / 100,
          lambda s, n, pct: f"price has {_word(s, 'risen', 'fallen')} more than {pct}% in {n} bars"),
    Block("macd", "momentum", "MACD histogram", {"fast": [8, 12, 16], "slow": [21, 26, 35], "signal": [5, 9, 13]},
          lambda b, s, fast, slow, signal: s * ind(b, "macd_hist", fast, slow, signal) > 0,
          lambda s, fast, slow, signal: f"MACD({fast},{slow},{signal}) histogram is {_word(s, 'positive', 'negative')}"),
    Block("donchian", "breakout", "Channel breakout", {"n": [5, 10, 20, 40, 55, 100, 200]},
          lambda b, s, n: _above(b.close, ind(b, "prior_high" if s > 0 else "prior_low", n), s),
          lambda s, n: f"close breaks the prior {n}-bar {_word(s, 'high', 'low')}"),
    Block("band_break", "breakout", "Bollinger breakout", {"n": [10, 20, 50], "k": [1.0, 1.5, 2.0, 2.5]},
          lambda b, s, n, k: s * ind(b, "zscore", n) > k,
          lambda s, n, k: f"close is {k:g} std devs {_word(s, 'above', 'below')} its {n}-bar average"),
    Block("rsi", "reversion", "RSI extreme", {"n": [2, 3, 5, 14], "level": [5, 10, 20, 30, 40, 50]},
          lambda b, s, n, level: (ind(b, "rsi", n) < level) if s > 0 else (ind(b, "rsi", n) > 100 - level),
          lambda s, n, level: f"RSI({n}) is {_word(s, f'under {level:g}', f'over {100 - level:g}')}"),
    Block("stretch", "reversion", "Stretched from average", {"n": [5, 10, 20, 50], "k": [0.0, 0.5, 1.0, 1.5, 2.0, 2.5]},
          lambda b, s, n, k: s * ind(b, "zscore", n) < -k,
          lambda s, n, k: f"close is {f'{k:g} std devs ' if k else ''}{_word(s, 'below', 'above')} its {n}-bar average"),
    Block("close_location", "reversion", "Close at bar's edge", {"level": [0.1, 0.2, 0.3, 0.4]},
          lambda b, s, level: (ind(b, "close_location") < level) if s > 0 else (ind(b, "close_location") > 1 - level),
          lambda s, level: f"close is in the {_word(s, 'bottom', 'top')} {level:.0%} of the bar's range"),
    Block("streak", "reversion", "Losing or winning streak", {"n": [2, 3, 4, 5]}, _streak,
          lambda s, n: f"{n} {_word(s, 'lower', 'higher')} closes in a row"),
    Block("calm", "volatility", "Calm market", {"pct": [20, 35, 50, 65, 80]},
          lambda b, s, pct: ind(b, "vol_rank", ATR_N, 252) <= pct / 100,
          lambda s, pct: f"volatility is in the calmest {pct}% of the past 252 bars", directional=False),
    Block("wild", "volatility", "Volatile market", {"pct": [20, 35, 50, 65, 80]},
          lambda b, s, pct: ind(b, "vol_rank", ATR_N, 252) >= 1 - pct / 100,
          lambda s, pct: f"volatility is in the wildest {pct}% of the past 252 bars", directional=False),
    Block("volume_surge", "volume", "Volume surge", {"n": [10, 20, 50], "x": [1.0, 1.25, 1.5, 2.0, 3.0]},
          lambda b, s, n, x: ind(b, "volume_ratio", n) > x,
          lambda s, n, x: f"volume is over {x:g}x its {n}-bar average", directional=False),
    Block("supertrend", "trend", "Supertrend", {"n": [7, 10, 14, 21], "k": [1.5, 2.0, 3.0, 4.0]},
          lambda b, s, n, k: ind(b, "supertrend", n, k) == s,
          lambda s, n, k: f"Supertrend({n}, {k:g}) points {_word(s, 'up', 'down')}"),
    Block("day_break", "breakout", "Break of past days' range", {"days": [1, 2, 3, 5, 10]},
          lambda b, s, days: _above(b.close, ind(b, "day_extreme", days, s), s),
          lambda s, days: f"close breaks the {_word(s, 'high', 'low')} of the last {days} finished day(s)"),
    Block("open_range", "breakout", "Opening range breakout", {"bars": [1, 2, 4, 8, 12]},
          lambda b, s, bars: _above(b.close, ind(b, "open_range", bars, s), s),
          lambda s, bars: f"close breaks the {_word(s, 'high', 'low')} of the day's first {bars} bar(s)"),
    Block("hour_range", "breakout", "Break of an hourly range", {"start": list(range(16)), "hours": [2, 3, 4, 5, 6, 8]},
          lambda b, s, start, hours: _above(b.close, ind(b, "hour_range", start, hours, s), s),
          lambda s, start, hours: f"close breaks the {_word(s, 'high', 'low')} set between {start:02d}:00 and {start + hours:02d}:00, broker time"),
    Block("noise_area", "breakout", "Beyond the New York noise area", {"days": [5, 10, 14, 20, 25], "k": [0.75, 1.0, 1.25, 1.5]},
          lambda b, s, days, k: _above(b.close, ind(b, "noise_band", days, k, s), s),
          lambda s, days, k: f"in the New York session, close is {_word(s, 'above', 'below')} {k:g}x its usual move by that time over {days} sessions"),
    Block("noise_over", "breakout", "Back in the New York noise area", {"days": [5, 10, 14, 20, 25], "k": [0.75, 1.0, 1.25, 1.5]}, _noise_over,
          lambda s, days, k: f"in the New York session, close is back {_word(s, 'above', 'below')} the session VWAP or the {k:g}x, {days}-session noise band"),
    Block("stoch", "reversion", "Stochastic extreme", {"n": [5, 8, 14, 21], "level": [10, 20, 30]},
          lambda b, s, n, level: (ind(b, "stoch", n) < level) if s > 0 else (ind(b, "stoch", n) > 100 - level),
          lambda s, n, level: f"Stochastic({n}) is {_word(s, f'under {level:g}', f'over {100 - level:g}')}"),
    Block("engulf", "pattern", "Engulfing bar", {"body": [1.0, 1.25, 1.5, 2.0]}, _engulf,
          lambda s, body: f"a {_word(s, 'rising', 'falling')} bar engulfs the previous one (body at least {body:g}x)"),
    Block("squeeze", "volatility", "Bands squeezed", {"n": [20, 50], "pct": [10, 20, 35, 50]},
          lambda b, s, n, pct: ind(b, "width_rank", n, 100) <= pct / 100,
          lambda s, n, pct: f"the {n}-bar bands are among the narrowest {pct}% of the past 100 bars", directional=False),
    Block("session", "session", "Time of day", {"start": list(range(24)), "hours": [1, 2, 3, 4, 6, 8, 10, 12]}, _session,
          lambda s, start, hours: f"the bar opened between {start:02d}:00 and {(start + hours) % 24:02d}:00, broker time",
          directional=False),
    Block("weekday", "session", "Day of the week", {"day": [0, 1, 2, 3, 4]},
          lambda b, s, day: (b.ts // 86400 + 3) % 7 == day,
          lambda s, day: f"it is {('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday')[day]}", directional=False),
    Block("vwap", "trend", "Price vs the day's VWAP", {"k": [0.0, 0.5, 1.0, 2.0]},
          lambda b, s, k: s * (b.close - ind(b, "vwap")) > k * ind(b, "atr", ATR_N),
          lambda s, k: f"close is {f'over {k:g} ATR ' if k else ''}{_word(s, 'above', 'below')} the day's volume-weighted average"),
]}

INTRADAY = ("session", "open_range", "hour_range", "noise_area", "noise_over", "vwap")  # blocks that mean nothing on daily bars

EXIT_BLOCKS = [k for k, b in BLOCKS.items() if b.directional]


# ---------------------------------------------------------------- validation and identity


def _number(value, grid: list, what: str):
    """A finite number within the grid's range; whole when the grid is whole."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise SpecError(f"{what} must be a number")
    if not min(grid) <= value <= max(grid):
        raise SpecError(f"{what} must be between {min(grid)} and {max(grid)}, got {value}")
    if all(isinstance(g, int) for g in grid):
        if value != int(value):
            raise SpecError(f"{what} must be a whole number, got {value}")
        return int(value)
    return round(float(value), 4)


def _conditions(items, role: str, limit: int, allowed) -> list:
    if not isinstance(items, list):
        raise SpecError(f"{role} must be a list of conditions")
    unique = {}
    for item in items:
        if not isinstance(item, dict) or item.get("block") not in allowed:
            name = item.get("block") if isinstance(item, dict) else item
            raise SpecError(f"unknown {role} block {name!r}; choose from {', '.join(allowed)}")
        block, given = BLOCKS[item["block"]], item.get("params", {})
        if not isinstance(given, dict) or set(given) != set(block.params):
            raise SpecError(f"{role} block {block.key!r} needs exactly these parameters: {', '.join(block.params)}")
        params = {k: _number(given[k], grid, f"{block.key}.{k}") for k, grid in block.params.items()}
        clean = {"block": block.key, "params": params}
        unique[json.dumps(clean, sort_keys=True)] = clean
    if len(unique) > limit:
        raise SpecError(f"{role} allows at most {limit} conditions")
    return [unique[k] for k in sorted(unique)]


def normalize(spec: dict) -> dict:
    """Validate a definition and return its one canonical form."""
    if not isinstance(spec, dict):
        raise SpecError("a strategy must be a JSON object")
    known = {"mode", "entry", "exit", "stop", "take_atr", "max_hold", "vol_target", *EXTRAS}
    if set(spec) - known:
        raise SpecError(f"unknown fields: {', '.join(sorted(set(spec) - known))}")
    if spec.get("mode") not in MODES:
        raise SpecError(f"mode must be one of {', '.join(MODES)}")
    optional = lambda key, grid: None if spec.get(key) is None else _number(spec[key], grid, key)
    stop = spec.get("stop")
    if stop is not None:
        if not isinstance(stop, dict) or set(stop) != {"kind", "atr"} or stop["kind"] not in STOP_KINDS:
            raise SpecError('stop must be null or {"kind": "fixed" or "trail", "atr": number}')
        stop = {"kind": stop["kind"], "atr": _number(stop["atr"], STOP_ATR, "stop.atr")}
    clean = {
        "mode": spec["mode"],
        "entry": _conditions(spec.get("entry"), "entry", MAX_ENTRY, list(BLOCKS)),
        "exit": _conditions(spec.get("exit") or [], "exit", MAX_EXIT, EXIT_BLOCKS),
        "stop": stop,
        "take_atr": optional("take_atr", TAKE_ATR),
        "max_hold": optional("max_hold", MAX_HOLD),
        "vol_target": optional("vol_target", VOL_TARGET),
    }
    clean |= {k: optional(k, grid) for k, grid in EXTRAS.items() if spec.get(k) is not None and (k != "breakeven" or stop)}
    if not any(BLOCKS[c["block"]].directional for c in clean["entry"]):
        raise SpecError("entry needs at least one directional block (volatility and volume only filter)")
    if not clean["exit"] and not clean["max_hold"] and "exit_hour" not in clean:
        raise SpecError("a strategy needs an exit condition or a max_hold or an exit_hour, or it may never close a trade")
    return clean


def spec_id(spec: dict) -> str:
    return hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()[:10]


def families(spec: dict) -> list[str]:
    return sorted({BLOCKS[c["block"]].family for c in spec["entry"]})


def niche(spec: dict) -> str:
    """The kind of idea this is. The brain keeps the best strategy of each kind."""
    return f"{spec['mode']}: {' + '.join(families(spec))}"


def design(spec: dict) -> str:
    """The strategy with its numbers removed. Two strategies with one design differ only in settings."""
    blocks = [",".join(sorted(c["block"] for c in spec[role])) for role in ("entry", "exit")]
    risk = [spec["stop"]["kind"] if spec["stop"] else ""] + [k for k in ("take_atr", "max_hold", "vol_target") if spec[k]] + [k for k in EXTRAS if k in spec]
    return "|".join([spec["mode"], *blocks, ",".join(risk)])


def name(spec: dict) -> str:
    return f"{spec['mode'].capitalize()} {' + '.join(families(spec))} {spec_id(spec)[:4]}"


def complexity(spec: dict) -> int:
    return len(spec["entry"]) + len(spec["exit"]) + sum(
        spec[k] is not None for k in ("stop", "take_atr", "max_hold", "vol_target")) + sum(k in spec for k in EXTRAS)


# ---------------------------------------------------------------- meaning


def describe(spec: dict) -> dict[str, str]:
    """The strategy in English."""
    side = -1 if spec["mode"] == "short" else 1
    say = lambda c, s: BLOCKS[c["block"]].text(s, **c["params"])
    out = {"Enter " + ("short" if side < 0 else "long"): " and ".join(say(c, side) for c in spec["entry"])}
    if spec["mode"] == "both":
        out["Enter short"] = " and ".join(say(c, -1) for c in spec["entry"])
    exits = [say(c, -side) for c in spec["exit"]]
    if spec["max_hold"]:
        exits.append(f"{spec['max_hold']} bars have passed")
    if "exit_hour" in spec:
        exits.append(f"the clock reaches {spec['exit_hour']:02d}:00, broker time")
    out["Exit when"] = " or ".join(exits) + (" (mirrored for shorts)" if spec["mode"] == "both" and spec["exit"] else "")
    if spec["stop"]:
        kind = "trails the best price by" if spec["stop"]["kind"] == "trail" else "sits"
        tail = "" if spec["stop"]["kind"] == "trail" else " from entry"
        out["Stop loss"] = f"{kind} {spec['stop']['atr']:g} ATR{tail}"
        if "breakeven" in spec:
            out["Stop loss"] += f", and moves to the entry price after a gain of {spec['breakeven']:g} ATR"
    if spec["take_atr"]:
        out["Take profit"] = f"{spec['take_atr']:g} ATR from entry"
    out["Position size"] = (
        f"scaled down to target {spec['vol_target']:.0%} yearly volatility, never above 100%"
        if spec["vol_target"] else "100% of the capital given to each symbol")
    return out


@dataclass
class Signals:
    """Decisions known at each bar's close; orders fill at the next bar's open."""

    entry: np.ndarray  # +1 long, -1 short, 0 nothing
    exit_long: np.ndarray
    exit_short: np.ndarray
    size: np.ndarray
    atr: np.ndarray


def signals(spec: dict, bars: Bars, bars_per_year: float) -> Signals:
    n = len(bars)
    check = lambda c, side: BLOCKS[c["block"]].test(bars, side, **c["params"])

    def enter(side):
        hit = np.ones(n, dtype=bool)
        for c in spec["entry"]:
            hit &= check(c, side)
        return hit

    def leave(side):
        hit = np.zeros(n, dtype=bool)
        for c in spec["exit"]:
            hit |= check(c, -side)
        return hit

    exit_long, exit_short = leave(1), leave(-1)
    go_long = enter(1) & ~exit_long if spec["mode"] != "short" else np.zeros(n, dtype=bool)
    go_short = enter(-1) & ~exit_short if spec["mode"] != "long" else np.zeros(n, dtype=bool)
    if spec["vol_target"]:
        yearly = ind(bars, "realized_vol", VOL_N) * math.sqrt(bars_per_year)
        size = np.minimum(1.0, spec["vol_target"] / np.maximum(yearly, 1e-9))
    else:
        size = np.ones(n)
    return Signals(go_long.astype(int) - go_short.astype(int), exit_long, exit_short, size, ind(bars, "atr", ATR_N))
