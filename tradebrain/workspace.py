"""A workspace folder: the brain's memory plus the market data it works on.

Shared by the command line and the web app, so both behave the same.
"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path

import numpy as np

from . import data
from .again import Again
from .brain import Brain
from .data import Bars, DataError, introduce, iso
from .evaluate import WARMUP, Lab, Track, luck_adjusted
from .luck import LuckLine
from .memory import Memory
from .strategy import BLOCKS, SpecError, compares, describe, normalize

HOLDOUT_SHARE = 0.25
MIN_BARS = 600
COST_BPS = {"yahoo": 3.0, "binance": 12.0, "csv": 5.0, "synthetic": 5.0, "mt5": 3.0}  # per fill: commission + slippage
BORROW = {"yahoo": 0.01, "binance": 0.05, "csv": 0.01, "synthetic": 0.0, "mt5": 0.03}  # yearly cost of being short


class Workspace:
    """Open one per thread; the parsed market data is shared between them."""

    _labs: dict = {}
    _lock = threading.Lock()
    luck_processes: int | None = None  # None: as many as the computer can spare; 0: no extra processes
    comparing = True  # may a strategy compare the symbols of a market with each other?

    def __init__(self, home: str | Path | None = None):
        self.home = Path(home or os.environ.get("TRADEBRAIN_HOME") or "workspace").resolve()
        self.memory = Memory(self.home / "brain.db")

    # -- universes

    def folder(self, universe: str) -> Path:
        return self.home / "data" / universe

    def create(self, name: str, bars: list[Bars], source: str, interval: str, fetch_from: int | None = None,
               cost_bps: float | None = None, borrow_annual: float | None = None, costs: dict | None = None) -> dict:
        """Register a universe and seal its holdout. The cut date never moves afterwards."""
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}", name):
            raise DataError("o nome de um mercado usa letras sem acentos, algarismos, - e _ (40 no máximo)")
        if self.memory.universe(name):
            raise DataError(f"o mercado {name!r} já existe; escolhe outro nome, para os dados selados dele continuarem honestos")
        symbols = [b.symbol for b in bars]
        if not bars or len(set(symbols)) != len(symbols):
            raise DataError("um mercado precisa de pelo menos um símbolo, cada um uma só vez")
        for b in bars:
            if not data.SYMBOL_RE.fullmatch(b.symbol):
                raise DataError(f"nome de símbolo não suportado: {b.symbol!r}")
        timeline = np.unique(np.concatenate([b.ts for b in bars]))
        cut = int(timeline[int(len(timeline) * (1 - HOLDOUT_SHARE))])
        short = [b.symbol for b in bars if len(b) < MIN_BARS or np.searchsorted(b.ts, cut) <= WARMUP + 50]
        if short:
            raise DataError(f"histórico insuficiente para {', '.join(short)}: precisa de {MIN_BARS} barras ou mais, "
                            f"com mais de {WARMUP + 50} antes de {iso(cut)}")
        for b in bars:
            data.write_csv(b, self.folder(name) / f"{b.symbol}.csv")
        if costs:
            (self.folder(name) / "costs.json").write_text(json.dumps(costs, indent=1), encoding="utf-8")
        self.memory.add_universe(
            name=name, source=source, interval=interval, symbols=symbols, fetch_from=fetch_from, holdout_start=cut,
            cost_bps=COST_BPS[source] if cost_bps is None else cost_bps,
            borrow_annual=BORROW[source] if borrow_annual is None else borrow_annual)
        return self.memory.universe(name)

    def fetch(self, name: str, source: str, symbols: list[str], interval: str, start: str, **costs) -> dict:
        if self.memory.universe(name):
            raise DataError(f"o mercado {name!r} já existe; usa `data update {name}` para ir buscar barras novas")
        since = data.parse_time(start)
        return self.create(name, data.fetch(source, symbols, interval, since), source, interval, since, **costs)

    def create_synthetic(self, name: str, kind: str, seed: int = 7) -> dict:
        """Made-up markets: "trend" hides a real edge to find, "noise" has none to find."""
        if kind not in ("trend", "noise"):
            raise DataError("os dados inventados são trend ou noise")
        bars = [data.synthetic(f"SIM{i + 1}", seed * 100 + i, trending=kind == "trend") for i in range(4)]
        return self.create(name, bars, "synthetic", "1d")

    def update(self, name: str) -> dict[str, int]:
        """Download new bars. Returns symbol -> bars added."""
        u = self.universe(name)
        if u["source"] not in data.FETCHERS:
            raise DataError(f"{name!r} não veio da internet, por isso não se atualiza sozinho; usa `data append` com ficheiros CSV novos")
        if u["source"] == "yahoo":  # dividends and splits rewrite the past, so all of it is fetched again
            return self._extend(u, data.fetch("yahoo", u["symbols"], u["interval"], u["fetch_from"]))
        longer = []
        for symbol in u["symbols"]:
            old = data.read_csv(self.folder(name) / f"{symbol}.csv", symbol)
            longer.append(old.then(data.fetch(u["source"], [symbol], u["interval"], int(old.ts[-5]))[0]))
        return self._extend(u, longer)

    def append(self, name: str, bars: list[Bars]) -> dict[str, int]:
        """Replace CSV-based histories with longer versions of the same series."""
        return self._extend(self.universe(name), bars)

    def _extend(self, u: dict, bars: list[Bars]) -> dict[str, int]:
        added = {}
        for new in bars:
            if new.symbol not in u["symbols"]:
                raise DataError(f"{new.symbol} não faz parte de {u['name']!r}")
            old = data.read_csv(self.folder(u["name"]) / f"{new.symbol}.csv", new.symbol)
            if new.ts[0] > old.ts[0] or new.ts[-1] < old.ts[-1]:
                raise DataError(f"{new.symbol}: os dados novos vão de {iso(new.ts[0])} a {iso(new.ts[-1])}, e perdiam "
                                f"histórico já guardado ({iso(old.ts[0])} a {iso(old.ts[-1])})")
            added[new.symbol] = int(np.sum(new.ts > old.ts[-1]))
        for new in bars:
            data.write_csv(new, self.folder(u["name"]) / f"{new.symbol}.csv")
        return added

    def universe(self, name: str) -> dict:
        u = self.memory.universe(name)
        if u is None:
            have = ", ".join(x["name"] for x in self.memory.universes()) or "ainda nenhum"
            raise KeyError(f"não há nenhum mercado {name!r} (há: {have})")
        return u

    def lab(self, name: str) -> Lab:
        u = self.universe(name)
        paths = [self.folder(name) / f"{s}.csv" for s in u["symbols"]]
        key = (str(self.home), name)
        stamp = tuple(p.stat().st_mtime_ns for p in [*paths, self.folder(name) / "costs.json"] if p.exists())
        with self._lock:
            if key not in self._labs or self._labs[key][0] != stamp:
                bars = [data.read_csv(p, s) for p, s in zip(paths, u["symbols"])]
                self._labs[key] = (stamp, Lab(bars, u["holdout_start"], u["cost_bps"], u["borrow_annual"],
                                               data.read_costs(self.folder(name))))
            return self._labs[key][1]

    def brain(self, name: str, seed: int | None = None) -> Brain:
        brain = Brain(self.memory, self.lab(name), name, seed, self.luck(name), self.again(name))
        brain.alone |= not self.comparing
        return brain

    def luck(self, name: str) -> LuckLine:
        return LuckLine(self.memory, self.home, name, self.luck_processes, self.comparing)

    def again(self, name: str) -> Again:
        return Again(self.memory, self.home, name, self.lab(name), self.luck_processes, self.comparing)

    # -- strategies

    def add_strategy(self, universe: str, spec: dict) -> dict:
        """Remember a hand-made strategy and score it on development data."""
        spec, lab = normalize(spec), self.lab(universe)
        if compares(spec) and not self.comparing:
            raise SpecError("aqui cada estratégia negoceia um símbolo sozinho, e esta compara símbolos entre si")
        if compares(spec) and len(lab.dev) < 2:
            raise SpecError(f"o mercado {universe!r} só tem um símbolo, e esta estratégia compara símbolos entre si")
        score = lab.dev_score(spec)
        sid = self.memory.record(spec, universe, score, "user", False)
        return self.memory.strategy(sid, universe)

    def inspect(self, sid: str, universe: str) -> dict:
        """Everything known about a strategy, with charts. The holdout stays hidden until its exam."""
        card = self.memory.strategy(sid, universe)
        if card is None:
            raise KeyError(f"a estratégia {sid!r} não foi testada em {universe!r}")
        lab = self.lab(universe)
        dev = lab.develop(card["spec"])
        card |= {"rules": describe(card["spec"]), "dev": dev.metrics(), "curve": curve(dev), "trades": trade_list(dev),
                 "holdout_start": iso(lab.holdout_start), "holdout_curve": None, "homes": self.memory.homes(sid)}
        if card["holdout"]:
            unseen = lab.holdout(card["spec"])
            card |= {"holdout_curve": curve(unseen), "trades": card["trades"] + trade_list(unseen)}
        card["trades"] = card["trades"][-200:][::-1]
        return card

    # -- paper trading

    def open_paper(self, sid: str, universe: str, capital: float) -> int:
        """Start following a strategy with pretend money, from the next bar on. No backdating."""
        if not 0 < capital < 1e12:
            raise ValueError("o capital tem de ser um valor positivo")
        if self.memory.strategy(sid, universe) is None:
            raise KeyError(f"a estratégia {sid!r} não foi testada em {universe!r}")
        last = max(int(b.ts[-1]) for b in self.lab(universe).full)
        return self.memory.open_paper(sid, universe, last, capital)

    def stop_paper(self, paper_id: int) -> None:
        paper = next((p for p in self.memory.papers() if p["id"] == paper_id), None)
        if paper is None or paper["stop_ts"] is not None:
            raise KeyError(f"não há nenhuma conta fictícia aberta com o número {paper_id}")
        self.memory.stop_paper(paper_id, max(int(b.ts[-1]) for b in self.lab(paper["universe"]).full))

    def paper_report(self) -> list[dict]:
        """Replay every paper account over the bars that arrived after it was opened.

        The account is a pure function of its start date and the market data, so there is no
        running state to corrupt, and refreshing twice changes nothing.
        """
        out, papers = [], self.memory.papers()
        for p in papers:
            lab, spec = self.lab(p["universe"]), json.loads(p["spec"])
            row = {k: p[k] for k in ("id", "strategy_id", "name", "universe", "capital")}
            row |= {"since": iso(p["start_ts"]), "stopped": iso(p["stop_ts"]) if p["stop_ts"] else None,
                    "bars": 0, "equity": p["capital"], "return": 0.0, "market_return": 0.0, "max_drawdown": 0.0, "confidence": None,
                    "curve": None, "trades": [], "positions": []}
            stop = p["stop_ts"] or 1 << 62
            bars = introduce([b.head(int(np.searchsorted(b.ts, stop, "right"))) for b in lab.full]) if p["stop_ts"] else lab.full
            starts = [int(np.searchsorted(b.ts, p["start_ts"], "right")) for b in bars]
            if any(s < len(b) for b, s in zip(bars, starts)):
                track = lab.track(spec, bars, starts)
                m = track.metrics()
                row |= {"bars": len(track.ts), "equity": p["capital"] * (1 + m["total_return"]), "return": m["total_return"],
                        "market_return": float(np.prod(1 + track.market) - 1), "max_drawdown": m["max_drawdown"],
                        "curve": curve(track), "trades": trade_list(track)[::-1]}
                if len(track.ts) >= 60:  # clean evidence, discounted for every account ever opened
                    row["confidence"] = luck_adjusted(track.confidence(), len(papers))
            if not p["stop_ts"]:
                row["positions"] = positions(lab, spec, bars, starts)
            out.append(row)
        return out


def positions(lab: Lab, spec: dict, bars: list[Bars], starts: list[int]) -> list[dict]:
    """What the strategy holds now and what it would order for the next open."""
    out = []
    for b, start in zip(bars, starts):
        res = lab.run(spec, b, start)
        held = res.trades[-1] if res.trades and res.trades[-1].exit is None else None
        out.append({"symbol": b.symbol, "as_of": iso(b.ts[-1]), "last_price": float(b.close[-1]),
                    "holding": {1: "long", -1: "short"}[held.side] if held else "flat",
                    "exposure": float(res.exposure[-1]), "entry_price": float(held.entry_price) if held else None,
                    "next_open": res.pending or ("hold" if held else "wait")})
    return out


def curve(track: Track, points: int = 500) -> dict:
    """Growth of 1 for the strategy and for buy-and-hold, thinned for display."""
    keep = np.unique(np.linspace(0, len(track.ts) - 1, min(points, len(track.ts))).astype(int))
    grow = lambda r: [round(float(x), 5) for x in np.cumprod(1 + r)[keep]]
    return {"dates": [iso(t) for t in track.ts[keep]], "strategy": grow(track.returns), "market": grow(track.market)}


def trade_list(track: Track, limit: int = 200) -> list[dict]:
    out = []
    for symbol, res in track.results.items():
        ts = track.stamps[symbol]
        out += [{"symbol": symbol, "side": "long" if t.side > 0 else "short", "entered": iso(ts[t.entry]),
                 "exited": iso(ts[t.exit]) if t.exit is not None else None, "entry_price": float(t.entry_price),
                 "exit_price": float(t.exit_price), "pnl": float(t.pnl), "reason": t.reason} for t in res.trades]
    return sorted(out, key=lambda t: t["entered"])[-limit:]


def vocabulary() -> list[dict]:
    """The building blocks, for the strategy builder."""
    return [{"key": b.key, "label": b.label, "family": b.family, "params": b.params, "directional": b.directional,
             "example": b.text(1, **{k: g[len(g) // 2] for k, g in b.params.items()})} for b in BLOCKS.values()]
