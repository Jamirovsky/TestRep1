"""The strategy language.

A strategy is plain JSON built from a fixed vocabulary of blocks, so the brain can invent
it, mutate it, store it, compare it, and explain it in plain words. No code is ever executed.

    {"mode": "long",                                      long | short | both
     "entry": [{"block": "donchian", "params": {"n": 50}}],   all must agree
     "exit":  [{"block": "sma_side", "params": {"n": 20}}],   any one, read in the opposite direction
     "stop": {"kind": "trail", "atr": 3.0},               or null
     "take_atr": null, "max_hold": 40, "vol_target": 0.15}

A few more fields are optional and left out when unused: "exit_hour" closes at the first bar that opens
at or after that hour of the broker's day, and "breakeven" moves the stop to the entry price once the
trade has gone that many ATR the right way. "take_r" and "breakeven_r" say the same in multiples of the
distance to the stop, and "daily_max" limits the trades opened in one day of the broker. A stop of kind
"range" sits at the far side of the entry's hourly range, but never further than its number of ATR.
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
from .words import FAMILIES as FAMILY_WORDS, MODES as MODE_WORDS, short

MODES = ("long", "short", "both")
STOP_KINDS = ("fixed", "trail", "range")
STOP_ATR = [1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0]
TAKE_ATR = [1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 8.0]
MAX_HOLD = [1, 2, 3, 5, 10, 20, 40, 80, 120]
VOL_TARGET = [0.05, 0.10, 0.15, 0.20, 0.30]
EXIT_HOUR = list(range(24))
BREAKEVEN = [0.5, 1.0, 1.5, 2.0, 3.0, 4.0]
TAKE_R = [1.0, 1.5, 2.0, 2.5, 3.0, 4.0]
BREAKEVEN_R = [0.5, 1.0, 1.5, 2.0]
DAILY_MAX = [1, 2, 3]
EXTRAS = {"exit_hour": EXIT_HOUR, "breakeven": BREAKEVEN, "take_r": TAKE_R, "breakeven_r": BREAKEVEN_R, "daily_max": DAILY_MAX}  # absent unless used, so older strategies keep their ids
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
    text: Callable[..., str]  # (side, **params) -> plain words
    directional: bool = True  # has a bullish and a bearish reading
    compares: bool = False  # reads the other symbols of the market too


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


def _utc_break(bars: Bars, side: int, start: int, hours: int, within: int, margin: float) -> np.ndarray:
    return side * (bars.close - ind(bars, "utc_range", start, hours, within, side)) > margin * ind(bars, "atr", ATR_N)


def _range_size(bars: Bars, side: int, start: int, hours: int, least: float, most: float) -> np.ndarray:
    top, bottom = (ind(bars, "hour_range", start, hours, s) for s in (1, -1))
    size = 100 * (top - bottom) / bottom
    return (size >= least) & (size <= most)


def _among(bars: Bars, n: int, pct: int, best: bool) -> np.ndarray:
    """Is the symbol among the best (or worst) `pct`% of its market by return over n bars? At least one always is."""
    better, worse, known = ind(bars, "place", n)
    return (better if best else worse) < np.maximum(np.floor(known * pct / 100), 1)  # false where nothing is known


BLOCKS: dict[str, Block] = {b.key: b for b in [
    Block("sma_side", "trend", "Preço vs média", {"n": [10, 20, 50, 100, 150, 200]},
          lambda b, s, n: _above(b.close, ind(b, "sma", n), s),
          lambda s, n: f"o fecho está {_word(s, 'acima', 'abaixo')} da média de {n} barras"),
    Block("ema_cross", "trend", "Cruzamento de médias", {"fast": [5, 10, 20, 30, 50], "slow": [60, 80, 100, 150, 200]},
          lambda b, s, fast, slow: _above(ind(b, "ema", fast), ind(b, "ema", slow), s),
          lambda s, fast, slow: f"a EMA {fast} está {_word(s, 'acima', 'abaixo')} da EMA {slow}"),
    Block("adx", "trend", "Tendência forte (ADX)", {"n": [7, 14, 21], "level": [15, 20, 25, 30]},
          lambda b, s, n, level: (ind(b, "adx", n) > level) & (ind(b, "di", n, s) > ind(b, "di", n, -s)),
          lambda s, n, level: f"o ADX({n}) passa de {level} e aponta para {_word(s, 'cima', 'baixo')}"),
    Block("roc", "momentum", "Momento", {"n": [10, 20, 60, 120, 250], "pct": [0, 2, 5, 10]},
          lambda b, s, n, pct: s * ind(b, "roc", n) > pct / 100,
          lambda s, n, pct: f"o preço {_word(s, 'subiu', 'caiu')} mais de {short(pct)}% em {n} barras"),
    Block("macd", "momentum", "MACD", {"fast": [8, 12, 16], "slow": [21, 26, 35], "signal": [5, 9, 13]},
          lambda b, s, fast, slow, signal: s * ind(b, "macd_hist", fast, slow, signal) > 0,
          lambda s, fast, slow, signal: f"o histograma do MACD({fast},{slow},{signal}) é {_word(s, 'positivo', 'negativo')}"),
    Block("donchian", "breakout", "Rutura de canal", {"n": [5, 10, 20, 40, 55, 100, 200]},
          lambda b, s, n: _above(b.close, ind(b, "prior_high" if s > 0 else "prior_low", n), s),
          lambda s, n: f"o fecho rompe o {_word(s, 'máximo', 'mínimo')} das {n} barras anteriores"),
    Block("band_break", "breakout", "Rutura de Bollinger", {"n": [10, 20, 50], "k": [1.0, 1.5, 2.0, 2.5]},
          lambda b, s, n, k: s * ind(b, "zscore", n) > k,
          lambda s, n, k: f"o fecho está {short(k)} desvios {_word(s, 'acima', 'abaixo')} da média de {n}"),
    Block("rsi", "reversion", "RSI extremo", {"n": [2, 3, 5, 14], "level": [5, 10, 20, 30, 40, 50]},
          lambda b, s, n, level: (ind(b, "rsi", n) < level) if s > 0 else (ind(b, "rsi", n) > 100 - level),
          lambda s, n, level: f"o RSI({n}) está {_word(s, f'abaixo de {short(level)}', f'acima de {short(100 - level)}')}"),
    Block("stretch", "reversion", "Esticado face à média", {"n": [5, 10, 20, 50], "k": [0.0, 0.5, 1.0, 1.5, 2.0, 2.5]},
          lambda b, s, n, k: s * ind(b, "zscore", n) < -k,
          lambda s, n, k: f"o fecho está {f'{short(k)} desvios ' if k else ''}{_word(s, 'abaixo', 'acima')} da média de {n}"),
    Block("close_location", "reversion", "Fecho na ponta da barra", {"level": [0.1, 0.2, 0.3, 0.4]},
          lambda b, s, level: (ind(b, "close_location") < level) if s > 0 else (ind(b, "close_location") > 1 - level),
          lambda s, level: f"o fecho fica nos {level:.0%} {_word(s, 'inferiores', 'superiores')} da barra"),
    Block("streak", "reversion", "Série de fechos", {"n": [2, 3, 4, 5]}, _streak,
          lambda s, n: f"há {n} fechos seguidos a {_word(s, 'descer', 'subir')}"),
    Block("calm", "volatility", "Mercado calmo", {"pct": [20, 35, 50, 65, 80]},
          lambda b, s, pct: ind(b, "vol_rank", ATR_N, 252) <= pct / 100,
          lambda s, pct: f"a volatilidade está nos {pct}% mais calmos das últimas 252 barras", directional=False),
    Block("wild", "volatility", "Mercado agitado", {"pct": [20, 35, 50, 65, 80]},
          lambda b, s, pct: ind(b, "vol_rank", ATR_N, 252) >= 1 - pct / 100,
          lambda s, pct: f"a volatilidade está nos {pct}% mais agitados das últimas 252 barras", directional=False),
    Block("volume_surge", "volume", "Volume alto", {"n": [10, 20, 50], "x": [1.0, 1.25, 1.5, 2.0, 3.0]},
          lambda b, s, n, x: ind(b, "volume_ratio", n) > x,
          lambda s, n, x: f"o volume passa de {short(x)} vezes a média de {n} barras", directional=False),
    Block("supertrend", "trend", "Supertrend", {"n": [7, 10, 14, 21], "k": [1.5, 2.0, 3.0, 4.0]},
          lambda b, s, n, k: ind(b, "supertrend", n, k) == s,
          lambda s, n, k: f"o Supertrend({n}; {short(k)}) aponta para {_word(s, 'cima', 'baixo')}"),
    Block("day_break", "breakout", "Rutura de dias anteriores", {"days": [1, 2, 3, 5, 10]},
          lambda b, s, days: _above(b.close, ind(b, "day_extreme", days, s), s),
          lambda s, days: f"o fecho rompe o {_word(s, 'máximo', 'mínimo')} " + ("do dia anterior" if days == 1 else f"dos {days} dias anteriores")),
    Block("open_range", "breakout", "Rutura da abertura", {"bars": [1, 2, 4, 8, 12]},
          lambda b, s, bars: _above(b.close, ind(b, "open_range", bars, s), s),
          lambda s, bars: f"o fecho rompe o {_word(s, 'máximo', 'mínimo')} " + ("da primeira barra do dia" if bars == 1 else f"das primeiras {bars} barras do dia")),
    Block("hour_range", "breakout", "Rutura de um intervalo de horas", {"start": list(range(16)), "hours": [2, 3, 4, 5, 6, 8]},
          lambda b, s, start, hours: _above(b.close, ind(b, "hour_range", start, hours, s), s),
          lambda s, start, hours: f"o fecho rompe o {_word(s, 'máximo', 'mínimo')} feito entre as {start:02d}h e as {start + hours:02d}h (hora da corretora)"),
    Block("utc_range", "breakout", "Rutura de um intervalo em horas de Londres no inverno (UTC)",
          {"start": list(range(16)), "hours": [2, 3, 4, 5, 6, 8], "within": [2, 4, 6, 8, 12], "margin": [0.0, 0.05, 0.1, 0.25]}, _utc_break,
          lambda s, start, hours, within, margin: f"nas {within} horas seguintes, o fecho rompe o {_word(s, 'máximo', 'mínimo')} feito entre as {start:02d}h e as {start + hours:02d}h UTC"
          + (f", com {short(margin)} ATR de margem" if margin else "")),
    Block("range_size", "volatility", "Tamanho do intervalo de horas",
          {"start": list(range(16)), "hours": [2, 3, 4, 5, 6, 8], "least": [0.0, 0.1, 0.2, 0.3, 0.5, 1.0], "most": [0.3, 0.5, 1.0, 1.6, 2.5, 5.0]}, _range_size,
          lambda s, start, hours, least, most: f"o intervalo entre as {start:02d}h e as {start + hours:02d}h mede de {short(least)}% a {short(most)}% do preço",
          directional=False),
    Block("noise_area", "breakout", "Fora do ruído de Nova Iorque", {"days": [5, 10, 14, 20, 25], "k": [0.75, 1.0, 1.25, 1.5]},
          lambda b, s, days, k: _above(b.close, ind(b, "noise_band", days, k, s), s),
          lambda s, days, k: f"na sessão de Nova Iorque, o fecho está {_word(s, 'acima', 'abaixo')} de {short(k)} vezes o movimento normal a essa hora (média de {days} sessões)"),
    Block("noise_over", "breakout", "De volta ao ruído de Nova Iorque", {"days": [5, 10, 14, 20, 25], "k": [0.75, 1.0, 1.25, 1.5]}, _noise_over,
          lambda s, days, k: f"na sessão de Nova Iorque, o fecho volta para {_word(s, 'cima', 'baixo')} do VWAP da sessão ou da banda de ruído ({short(k)} vezes, {days} sessões)"),
    Block("stoch", "reversion", "Estocástico extremo", {"n": [5, 8, 14, 21], "level": [10, 20, 30]},
          lambda b, s, n, level: (ind(b, "stoch", n) < level) if s > 0 else (ind(b, "stoch", n) > 100 - level),
          lambda s, n, level: f"o Estocástico({n}) está {_word(s, f'abaixo de {short(level)}', f'acima de {short(100 - level)}')}"),
    Block("engulf", "pattern", "Barra envolvente", {"body": [1.0, 1.25, 1.5, 2.0]}, _engulf,
          lambda s, body: f"uma barra de {_word(s, 'subida', 'descida')} envolve a anterior (corpo {short(body)} vezes maior)"),
    Block("squeeze", "volatility", "Bandas apertadas", {"n": [20, 50], "pct": [10, 20, 35, 50]},
          lambda b, s, n, pct: ind(b, "width_rank", n, 100) <= pct / 100,
          lambda s, n, pct: f"as bandas de {n} barras estão entre as {pct}% mais estreitas das últimas 100", directional=False),
    Block("session", "session", "Horário", {"start": list(range(24)), "hours": [1, 2, 3, 4, 6, 8, 10, 12]}, _session,
          lambda s, start, hours: f"a barra abriu entre as {start:02d}h e as {(start + hours) % 24:02d}h (hora da corretora)", directional=False),
    Block("weekday", "session", "Dia da semana", {"day": [0, 1, 2, 3, 4]},
          lambda b, s, day: (b.ts // 86400 + 3) % 7 == day,
          lambda s, day: f"é {('segunda', 'terça', 'quarta', 'quinta', 'sexta')[day]}-feira", directional=False),
    Block("vwap", "trend", "Preço vs VWAP do dia", {"k": [0.0, 0.5, 1.0, 2.0]},
          lambda b, s, k: s * (b.close - ind(b, "vwap")) > k * ind(b, "atr", ATR_N),
          lambda s, k: f"o fecho está {f'mais de {short(k)} ATR ' if k else ''}{_word(s, 'acima', 'abaixo')} do VWAP do dia"),
    Block("strongest", "relative", "Mais forte do grupo", {"n": [20, 60, 120, 250], "pct": [20, 35, 50]},
          lambda b, s, n, pct: _among(b, n, pct, s > 0),
          lambda s, n, pct: f"está entre os {pct}% {_word(s, 'mais fortes', 'mais fracos')} do mercado em {n} barras", compares=True),
    Block("laggard", "relative", "Atrasado do grupo", {"n": [2, 3, 5, 10, 20], "pct": [20, 35, 50]},
          lambda b, s, n, pct: _among(b, n, pct, s < 0),
          lambda s, n, pct: f"está entre os {pct}% que mais {_word(s, 'ficaram para trás', 'se adiantaram')} no mercado em {n} barras", compares=True),
    Block("breadth", "relative", "Maioria do grupo", {"n": [20, 50, 100, 200], "pct": [50, 65, 80]},
          lambda b, s, n, pct: ind(b, "breadth", n) > pct / 100 if s > 0 else ind(b, "breadth", n) < 1 - pct / 100,
          lambda s, n, pct: f"mais de {pct}% dos símbolos do mercado estão {_word(s, 'acima', 'abaixo')} da sua média de {n} barras", compares=True),
]}

INTRADAY = ("session", "open_range", "hour_range", "utc_range", "range_size", "noise_area", "noise_over", "vwap")  # blocks that mean nothing on daily bars

EXIT_BLOCKS = [k for k, b in BLOCKS.items() if b.directional]


# ---------------------------------------------------------------- validation and identity


def _number(value, grid: list, what: str):
    """A finite number within the grid's range; whole when the grid is whole."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise SpecError(f"{what} tem de ser um número")
    if not min(grid) <= value <= max(grid):
        raise SpecError(f"{what} tem de estar entre {min(grid)} e {max(grid)}, e não {value}")
    if all(isinstance(g, int) for g in grid):
        if value != int(value):
            raise SpecError(f"{what} tem de ser um número inteiro, e não {value}")
        return int(value)
    return round(float(value), 4)


def _conditions(items, role: str, limit: int, allowed) -> list:
    if not isinstance(items, list):
        raise SpecError(f"{role} tem de ser uma lista de condições")
    unique = {}
    for item in items:
        if not isinstance(item, dict) or item.get("block") not in allowed:
            name = item.get("block") if isinstance(item, dict) else item
            raise SpecError(f"bloco desconhecido em {role}: {name!r}; escolhe entre {', '.join(allowed)}")
        block, given = BLOCKS[item["block"]], item.get("params", {})
        if not isinstance(given, dict) or set(given) != set(block.params):
            raise SpecError(f"o bloco {block.key!r} em {role} precisa exatamente destes parâmetros: {', '.join(block.params)}")
        params = {k: _number(given[k], grid, f"{block.key}.{k}") for k, grid in block.params.items()}
        clean = {"block": block.key, "params": params}
        unique[json.dumps(clean, sort_keys=True)] = clean
    if len(unique) > limit:
        raise SpecError(f"{role} aceita no máximo {limit} condições")
    return [unique[k] for k in sorted(unique)]


def _range_block(spec: dict) -> dict | None:
    """The hourly range the entry breaks out of."""
    return next((c for c in spec["entry"] if c["block"] == "hour_range"), None)


def normalize(spec: dict) -> dict:
    """Validate a definition and return its one canonical form."""
    if not isinstance(spec, dict):
        raise SpecError("uma estratégia tem de ser um objeto JSON")
    known = {"mode", "entry", "exit", "stop", "take_atr", "max_hold", "vol_target", *EXTRAS}
    if set(spec) - known:
        raise SpecError(f"campos desconhecidos: {', '.join(sorted(set(spec) - known))}")
    if spec.get("mode") not in MODES:
        raise SpecError(f"mode tem de ser um destes: {', '.join(MODES)}")
    optional = lambda key, grid: None if spec.get(key) is None else _number(spec[key], grid, key)
    stop = spec.get("stop")
    if stop is not None:
        if not isinstance(stop, dict) or set(stop) != {"kind", "atr"} or stop["kind"] not in STOP_KINDS:
            raise SpecError('stop tem de ser null ou {"kind": "fixed" ou "trail", "atr": número}')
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
    needs_stop = ("breakeven", "take_r", "breakeven_r")
    clean |= {k: optional(k, grid) for k, grid in EXTRAS.items() if spec.get(k) is not None and (stop or k not in needs_stop)}
    if (clean["take_atr"] and "take_r" in clean) or ("breakeven" in clean and "breakeven_r" in clean):
        raise SpecError("o alvo e a passagem do stop para a entrada medem-se em ATR ou em múltiplos do risco, e não nos dois")
    if stop and stop["kind"] == "range" and not _range_block(clean):
        raise SpecError("um stop no outro lado do intervalo precisa de uma entrada por rutura de um intervalo de horas")
    if not any(BLOCKS[c["block"]].directional for c in clean["entry"]):
        raise SpecError("a entrada precisa de pelo menos um bloco com direção (volatilidade e volume só filtram)")
    if not clean["exit"] and not clean["max_hold"] and "exit_hour" not in clean:
        raise SpecError("a estratégia precisa de uma condição de saída ou de um limite de tempo ou hora de fecho, senão pode nunca fechar uma operação")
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
    return f"{MODE_WORDS[spec['mode']]} · {' + '.join(FAMILY_WORDS[f] for f in families(spec))} · {spec_id(spec)[:4]}"


def compares(spec: dict) -> bool:
    """Does it need other symbols to compare with?"""
    return any(BLOCKS[c["block"]].compares for role in ("entry", "exit") for c in spec[role])


def meaningful(daily: bool, alone: bool) -> list[str]:
    """The building blocks that can say anything about a market, given its bars and whether its symbols may be compared."""
    return [k for k, b in BLOCKS.items() if not (daily and k in INTRADAY) and not (alone and b.compares)]


def complexity(spec: dict) -> int:
    return len(spec["entry"]) + len(spec["exit"]) + sum(
        spec[k] is not None for k in ("stop", "take_atr", "max_hold", "vol_target")) + sum(k in spec for k in EXTRAS)


# ---------------------------------------------------------------- meaning


def describe(spec: dict) -> dict[str, str]:
    """The strategy in plain words."""
    side = -1 if spec["mode"] == "short" else 1
    say = lambda c, s: BLOCKS[c["block"]].text(s, **c["params"])
    out = {"Vende quando" if side < 0 else "Compra quando": " e ".join(say(c, side) for c in spec["entry"])}
    if spec["mode"] == "both":
        out["Vende quando"] = " e ".join(say(c, -1) for c in spec["entry"])
    exits = [say(c, -side) for c in spec["exit"]]
    if spec["max_hold"]:
        exits.append(f"passaram {spec['max_hold']} barras")
    if "exit_hour" in spec:
        exits.append(f"chegam as {spec['exit_hour']:02d}h (hora da corretora)")
    out["Sai quando"] = " ou ".join(exits) + (" (ao contrário nas vendas)" if spec["mode"] == "both" and spec["exit"] else "")
    if spec["stop"]:
        out["Stop"] = f"{short(spec['stop']['atr'])} ATR " + ("atrás do melhor preço" if spec["stop"]["kind"] == "trail" else "da entrada")
        if spec["stop"]["kind"] == "range":
            out["Stop"] = f"no lado oposto do intervalo de horas, no máximo a {out['Stop']}"
        if "breakeven" in spec:
            out["Stop"] += f", e passa para o preço de entrada depois de ganhar {short(spec['breakeven'])} ATR"
        if "breakeven_r" in spec:
            out["Stop"] += f", e passa para o preço de entrada depois de ganhar {short(spec['breakeven_r'])} vezes o risco"
    if "take_r" in spec:
        out["Alvo"] = f"{short(spec['take_r'])} vezes a distância do stop"
    if "daily_max" in spec:
        out["Por dia"] = "uma operação" if spec["daily_max"] == 1 else f"até {spec['daily_max']} operações"
    if spec["take_atr"]:
        out["Alvo"] = f"{short(spec['take_atr'])} ATR da entrada"
    out["Tamanho"] = (
        f"reduzido para visar {spec['vol_target']:.0%} de volatilidade anual, nunca acima de 100%"
        if spec["vol_target"] else "100% do capital dado a cada símbolo")
    return out


@dataclass
class Signals:
    """Decisions known at each bar's close; orders fill at the next bar's open."""

    entry: np.ndarray  # +1 long, -1 short, 0 nothing
    exit_long: np.ndarray
    exit_short: np.ndarray
    size: np.ndarray
    atr: np.ndarray
    far: dict[int, np.ndarray] | None = None  # side -> the far edge of the range, where a "range" stop goes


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
    far = None
    if spec["stop"] and spec["stop"]["kind"] == "range":
        p = _range_block(spec)["params"]
        far = {side: ind(bars, "hour_range", p["start"], p["hours"], -side) for side in (1, -1)}
    return Signals(go_long.astype(int) - go_short.astype(int), exit_long, exit_short, size, ind(bars, "atr", ATR_N), far)
