"""Scoring and judging.

History is cut once into a development part, where the brain may look as often as it likes,
and a sealed holdout, which each strategy meets once. `Lab` hands development runs a copy of
the data that physically ends at the cut, so nothing learned there can come from the holdout.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import NormalDist

import numpy as np

from . import backtest
from .data import Bars, bars_per_year, introduce, iso
from .strategy import (BLOCKS, EXTRAS, MAX_HOLD, STOP_ATR, TAKE_ATR, VOL_TARGET, SpecError, complexity, normalize, signals,
                       spec_id)
from .words import count, num, sure

WARMUP = 252  # bars before the first trade, so slow indicators are ready
FOLDS = 5
SCORE_LIMIT = 3.0
COMPLEXITY_PENALTY = 0.02
MEASURED_LIMIT = 400  # strategies whose development behaviour is kept at hand
MIN_DEV_TRADES = 30
MIN_HOLDOUT_TRADES = 10
MIN_NEIGHBOUR_SHARE = 0.5
PROMISING_CONFIDENCE = 0.80
VALIDATED_CONFIDENCE = 0.95
EVEN_ODDS = 0.5  # after allowing for every look; below this, not even promising


# ---------------------------------------------------------------- statistics


def _sharpe(r: np.ndarray, per_year: float, floor: float = 1e-9) -> float:
    spread = r.std()
    return float(r.mean() / spread * math.sqrt(per_year)) if spread > floor else 0.0


def _split_beta(r: np.ndarray, market: np.ndarray) -> tuple[float, np.ndarray, float]:
    """(beta, returns with market exposure removed, smallest residual spread worth measuring)."""
    variance = market.var()
    beta = float(np.mean((r - r.mean()) * (market - market.mean())) / variance) if variance > 0 else 0.0
    return beta, r - beta * market, max(0.05 * market.std(), 1e-9)


def edge(r: np.ndarray, market: np.ndarray, per_year: float) -> float:
    """The lower of Sharpe and Sharpe-after-removing-market-exposure.

    Riding a rising market earns nothing here, and neither does a hedge that loses money.
    """
    _, own, floor = _split_beta(r, market)
    return min(_sharpe(r, per_year), _sharpe(own, per_year, floor))


def confidence(r: np.ndarray, floor: float = 1e-9) -> float:
    """One-sided confidence that the true Sharpe is above zero, allowing for skew and fat tails
    (the probabilistic Sharpe ratio of Bailey and Lopez de Prado)."""
    spread = r.std()
    if spread <= floor or len(r) < 20:
        return 0.0
    z = (r - r.mean()) / spread
    sharpe, skew, kurtosis = r.mean() / spread, np.mean(z**3), np.mean(z**4)
    noise = 1 - skew * sharpe + (kurtosis - 1) / 4 * sharpe**2
    return float(NormalDist().cdf(sharpe * math.sqrt(len(r) - 1) / math.sqrt(max(noise, 1e-9))))


def luck_adjusted(raw: float, looks: int) -> float:
    """Confidence after `looks` strategies have been tried on the same holdout (Sidak correction)."""
    return raw ** max(looks, 1)


# ---------------------------------------------------------------- the lab


@dataclass
class Track:
    """What a strategy did across every symbol of a universe over one period."""

    ts: np.ndarray
    returns: np.ndarray  # equal weight across the symbols trading that bar
    market: np.ndarray  # buying and holding the same symbols
    by_symbol: dict[str, tuple[np.ndarray, np.ndarray]]
    results: dict[str, backtest.Result]
    stamps: dict[str, np.ndarray]  # every bar time of each symbol, to date its trades
    per_year: float
    exposure: float

    def metrics(self) -> dict:
        r, m = self.returns, self.market
        beta, own, floor = _split_beta(r, m)
        closed = [t for res in self.results.values() for t in res.trades if t.exit is not None]
        won = sum(t.pnl for t in closed if t.pnl > 0)
        lost = -sum(t.pnl for t in closed if t.pnl <= 0)
        curve = np.cumprod(1 + r)
        years = len(r) / self.per_year
        return {
            "sharpe": _sharpe(r, self.per_year),
            "alpha_sharpe": _sharpe(own, self.per_year, floor),
            "beta": beta,
            "total_return": float(curve[-1] - 1),
            "cagr": float(curve[-1] ** (1 / years) - 1),
            "volatility": float(r.std() * math.sqrt(self.per_year)),
            "max_drawdown": max_drawdown(r),
            "trades": len(closed),
            "win_rate": sum(t.pnl > 0 for t in closed) / len(closed) if closed else 0.0,
            "profit_factor": won / lost if lost > 0 else None,
            "exposure": self.exposure,
            "market_sharpe": _sharpe(m, self.per_year),
            "market_cagr": float(np.prod(1 + m) ** (1 / years) - 1),
            "market_max_drawdown": max_drawdown(m),
            "from": iso(self.ts[0]),
            "to": iso(self.ts[-1]),
        }

    def confidence(self) -> float:
        """That the edge is real, both outright and without market exposure."""
        _, own, floor = _split_beta(self.returns, self.market)
        return min(confidence(self.returns), confidence(own, floor))


def max_drawdown(r: np.ndarray) -> float:
    curve = np.concatenate([[1.0], np.cumprod(1 + r)])
    return float(np.min(curve / np.maximum.accumulate(curve)) - 1)


class Lab:
    """Runs strategies over one universe, keeping development and holdout apart."""

    def __init__(self, bars: list[Bars], holdout_start: int, cost_bps: float, borrow_annual: float,
                 costs: dict[str, dict] | None = None):
        self.full = introduce(bars)
        self.holdout_start = holdout_start
        self.cost = cost_bps / 1e4
        self.borrow_annual = borrow_annual
        self.costs = costs or {}  # symbol -> what this broker charges for it, where that is known
        self.per_year = float(np.median([bars_per_year(b.ts) for b in bars]))
        self._measured: dict[str, tuple[float, np.ndarray]] = {}
        self.latest: tuple[str, Track] | None = None  # the last strategy measured, for whoever is watching
        self.dev = []
        for b in bars:
            cut = int(np.searchsorted(b.ts, holdout_start))
            if cut > WARMUP + 50:
                self.dev.append(b.head(cut))
        if not self.dev:
            raise SpecError(f"histórico insuficiente: um símbolo precisa de mais de {WARMUP + 50} barras antes dos dados selados")
        introduce(self.dev)
        self.dev_bars = len(np.unique(np.concatenate([b.ts[WARMUP:] for b in self.dev])))

    # -- running

    def run(self, spec: dict, b: Bars, start: int = 1, cost_multiple: float = 1.0) -> backtest.Result:
        """One symbol, at that symbol's own costs."""
        own = self.costs.get(b.symbol, {})
        cost, spread = own["fill_bps"] / 1e4 if "fill_bps" in own else self.cost, None
        if "spread_day" in own:  # the spread is charged by the hour, so what is left per fill is slippage and commission
            cost, spread = own["other_bps"] / 1e4, tuple(cost_multiple * s for s in self._spread(b, own["spread_day"]))
        return backtest.run(b, signals(spec, b, self.per_year), spec, cost * cost_multiple,
                            own.get("short_annual", self.borrow_annual) / self.per_year, start,
                            own.get("long_annual", 0.0) / self.per_year, spread)

    def _spread(self, b: Bars, day: list[float]) -> tuple[np.ndarray, np.ndarray]:
        """(at the open, on average inside) for each bar, from the spread in basis points of each quarter hour of the day."""
        key = ("spread", *day)
        known = b.cache.get(key)  # kept with the bars, because some are only cut out for a moment
        if known is None:
            quarter = b.ts // 900 % 96
            covered = int(np.clip(np.median(np.diff(b.ts)) // 900, 1, 96))
            rates = np.array(day) / 1e4
            inside = np.mean([np.roll(rates, -k) for k in range(covered)], axis=0)
            known = b.cache[key] = rates[quarter], inside[quarter]
        return known

    def track(self, spec: dict, bars: list[Bars], starts: list[int], cost_multiple: float = 1.0) -> Track:
        results, series = {}, {}
        used = [(b, s) for b, s in zip(bars, starts) if s < len(b)]
        if not used:
            raise SpecError("ainda não há barras nesse período")
        timeline = np.unique(np.concatenate([b.ts[s:] for b, s in used]))
        ours = np.full((len(used), len(timeline)), np.nan)
        market = ours.copy()
        held = []
        for row, (b, s) in enumerate(used):
            res = self.run(spec, b, s, cost_multiple)
            hold = b.close / np.concatenate([[b.open[0]], b.close[:-1]]) - 1
            hold[s] = b.close[s] / b.open[s] - 1
            at = np.searchsorted(timeline, b.ts[s:])
            ours[row, at], market[row, at] = res.returns()[s:], hold[s:]
            series[b.symbol] = (ours[row, at], market[row, at])
            results[b.symbol] = res
            held.append(np.abs(res.exposure[s:]) > 0)
        # NaN marks a symbol that is not trading that bar; the others share its weight.
        per_year = bars_per_year(timeline) if len(timeline) > 50 else self.per_year
        return Track(timeline, np.nanmean(ours, axis=0), np.nanmean(market, axis=0), series, results,
                     {b.symbol: b.ts for b, _ in used}, per_year, float(np.mean(np.concatenate(held))))

    def develop(self, spec: dict, cost_multiple: float = 1.0) -> Track:
        return self.track(spec, self.dev, [WARMUP] * len(self.dev), cost_multiple)

    def since(self, spec: dict, when: int) -> Track:
        """The strategy traded only on bars from `when` on; earlier bars just warm up indicators."""
        return self.track(spec, self.full, [int(np.searchsorted(b.ts, when)) for b in self.full])

    def holdout(self, spec: dict) -> Track:
        return self.since(spec, self.holdout_start)

    # -- scoring

    def score(self, spec: dict, track: Track) -> float:
        """Average edge over consecutive sub-periods, less a charge for being erratic or complicated."""
        folds = [edge(r, m, track.per_year) for r, m in
                 zip(np.array_split(track.returns, FOLDS), np.array_split(track.market, FOLDS))]
        value = float(np.mean(folds) - 0.5 * np.std(folds)) - COMPLEXITY_PENALTY * complexity(spec)
        trades = sum(len(res.trades) for res in track.results.values())
        if trades < MIN_DEV_TRADES:
            value = min(value, 0.0) - (1 - trades / MIN_DEV_TRADES)
        return float(np.clip(value, -SCORE_LIMIT, SCORE_LIMIT))

    def dev_score(self, spec: dict, cost_multiple: float = 1.0) -> float:
        return self.score(spec, self.develop(spec, cost_multiple))

    def measure(self, spec: dict) -> tuple[float, np.ndarray]:
        """(score, shape) in development. The dot product of two shapes is how alike they behave, up to 1."""
        sid = spec_id(spec)
        found = self._measured.get(sid)
        if found is None:
            track = self.develop(spec)
            self.latest = sid, track
            shape = track.returns - track.returns.mean()
            size = float(np.linalg.norm(shape))
            found = self.score(spec, track), (shape / size if size > 1e-12 else shape * 0).astype(np.float32)
            if len(self._measured) >= MEASURED_LIMIT:
                self._measured.pop(list(self._measured)[0], None)
            self._measured[sid] = found
        return found

    # -- judging

    def dev_gates(self, spec: dict) -> list[dict]:
        """Checks that need no holdout data. All must pass before the holdout is opened."""
        track = self.develop(spec)
        score, trades = self.score(spec, track), track.metrics()["trades"]
        near = [self.dev_score(s) for s in neighbours(spec)]
        middle = float(np.median(near)) if near else score
        gates = [
            gate("Operações suficientes", trades >= MIN_DEV_TRADES, f"{count(trades, 'operação fechada', 'operações fechadas')}, precisa de {MIN_DEV_TRADES}"),
            gate("Vantagem no desenvolvimento", score > 0, f"pontuação {num(score)}, precisa de ser positiva"),
            gate("Aguenta parâmetros vizinhos", score > 0 and middle >= MIN_NEIGHBOUR_SHARE * score,
                 f"a mediana de {len(near)} pequenas mudanças pontua {num(middle)}, "
                 f"precisa de {num(MIN_NEIGHBOUR_SHARE * max(score, 0))}"),
        ]
        doubled = self.dev_score(spec, 2.0)
        gates.append(gate("Aguenta o dobro dos custos", doubled > 0, f"pontuação {num(doubled)} com o dobro dos custos"))
        if len(track.by_symbol) > 1:
            good = sum(edge(r, m, track.per_year) > 0 for r, m in track.by_symbol.values())
            gates.append(gate("Funciona na maioria dos símbolos", good * 2 > len(track.by_symbol),
                              f"positiva em {good} de {len(track.by_symbol)}"))
        return gates

    def holdout_exam(self, spec: dict) -> tuple[dict, float]:
        """(metrics, raw confidence) on the sealed data. Every call is a look that must be counted."""
        track = self.holdout(spec)
        return track.metrics(), track.confidence()


def gate(label: str, passed: bool, detail: str) -> dict:
    return {"label": label, "passed": bool(passed), "detail": detail}


def verdict(trades: int, raw: float, looks: int, where: str = "aos dados selados") -> tuple[str, float, list[dict]]:
    """(status, luck-adjusted confidence, gates) for a strategy whose holdout has been opened."""
    adjusted = luck_adjusted(raw, looks)
    gates = [
        gate("Operações suficientes em dados selados", trades >= MIN_HOLDOUT_TRADES,
             f"{count(trades, 'operação fechada', 'operações fechadas')}, precisa de {MIN_HOLDOUT_TRADES}"),
        gate("Vantagem em dados nunca vistos", raw >= PROMISING_CONFIDENCE,
             f"{sure(raw)} de confiança, precisa de {PROMISING_CONFIDENCE:.0%}"),
        gate("Não se explica pela sorte", adjusted >= VALIDATED_CONFIDENCE,
             f"{sure(adjusted)} de confiança depois de {count(looks, 'consulta', 'consultas')} {where}, "
             f"precisa de {VALIDATED_CONFIDENCE:.0%}"),
    ]
    if not (gates[0]["passed"] and gates[1]["passed"] and adjusted >= EVEN_ODDS):
        return "failed", adjusted, gates  # among this many tries, luck is the likelier explanation
    return ("validated" if gates[2]["passed"] else "promising"), adjusted, gates


# ---------------------------------------------------------------- neighbouring settings


def grid_step(value, grid: list, step: int):
    """The grid value `step` places from the one nearest `value`, or None past the end."""
    nearest = min(range(len(grid)), key=lambda i: abs(grid[i] - value))
    return grid[nearest + step] if 0 <= nearest + step < len(grid) else None


def knobs(spec: dict) -> list[tuple[tuple, list]]:
    """Every tunable number in a spec, as (path, grid)."""
    out = [((role, i, "params", p), grid) for role in ("entry", "exit") for i, c in enumerate(spec[role])
           for p, grid in BLOCKS[c["block"]].params.items()]
    if spec["stop"]:
        out.append((("stop", "atr"), STOP_ATR))
    out += [((k,), grid) for k, grid in (("take_atr", TAKE_ATR), ("max_hold", MAX_HOLD), ("vol_target", VOL_TARGET))
            if spec[k] is not None]
    out += [((k,), grid) for k, grid in EXTRAS.items() if k in spec]
    return out


def turn(spec: dict, path: tuple, value) -> dict:
    """A copy of the spec with one number replaced."""
    copy = {**spec, "stop": dict(spec["stop"]) if spec["stop"] else None}
    for role in ("entry", "exit"):
        copy[role] = [{"block": c["block"], "params": dict(c["params"])} for c in spec[role]]
    node = copy
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    return copy


def look_up(spec: dict, path: tuple):
    for key in path:
        spec = spec[key]
    return spec


def neighbours(spec: dict) -> list[dict]:
    """Every valid strategy one parameter step away."""
    out = {}
    for path, grid in knobs(spec):
        for step in (-1, 1):
            value = grid_step(look_up(spec, path), grid, step)
            if value is not None:
                near = normalize(turn(spec, path, value))
                out[spec_id(near)] = near
    out.pop(spec_id(spec), None)
    return list(out.values())
