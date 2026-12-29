"""How good can pure luck look?

Search long enough and something will score well on any data. To know how well, the brain does
its whole search again on coin-flip copies of the market: every bar keeps its size, its volume
and its place in time, but a coin decides whether it went up or down. There is nothing to find
there, so the best score reached is luck and nothing else. A real idea has to beat it.

The copies are studied by the same code with the same number of ideas, so the comparison also
covers whatever the search itself does to flatter its results.
"""

from __future__ import annotations

import json
import multiprocessing
import os
import signal
import zlib
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

from . import data
from .data import Bars
from .evaluate import Lab
from .memory import Memory

WORLDS = 4  # beating all of them by luck happens about one time in five; the holdout does the rest
WORN_OUT = 0.1  # share of the ideas asked for that must be new; below this, there is nothing left to think of
CHUNK = 200  # ideas per world between chances to stop
_open_labs: dict[tuple, Lab] = {}  # per process


def coin_flip(bars: list[Bars], seed: int) -> list[Bars]:
    """Copies with each bar mirrored, or not, around its symbol's average move.

    Volatility, volume, drift and the way symbols move together all survive.
    Anything that predicted direction does not.
    """
    stamps = np.unique(np.concatenate([b.ts for b in bars]))
    tails = np.random.default_rng(seed).random(len(stamps)) < 0.5
    out = []
    for b in bars:
        before = np.concatenate([[b.open[0]], b.close[:-1]])
        o, h, l, c = (np.log(getattr(b, k) / before) for k in ("open", "high", "low", "close"))
        flip, twice = tails[np.searchsorted(stamps, b.ts)], 2 * c.mean()
        o, h, l, c = (np.where(flip, twice - mirrored, own) for own, mirrored in ((o, o), (h, l), (l, h), (c, c)))
        level = np.log(b.open[0]) + np.cumsum(c)
        start = np.concatenate([[np.log(b.open[0])], level[:-1]])
        out.append(Bars(b.symbol, b.ts.copy(), *(np.exp(start + x) for x in (o, h, l)), np.exp(level), b.volume.copy()).check())
    return out


def open_lab(home: str, universe: dict, world: int | None = None) -> Lab:
    """The development data of a universe, or of a coin-flip copy of it. The sealed data are cut off before anything else."""
    name, folder = universe["name"], Path(home) / "data" / universe["name"]
    key = (home, name, world)
    if key not in _open_labs:
        bars = [data.read_csv(folder / f"{s}.csv", s) for s in universe["symbols"]]
        bars = [b.head(int(np.searchsorted(b.ts, universe["holdout_start"]))) for b in bars]
        bars = [b for b in bars if len(b) > 1]
        if world is not None:
            bars = coin_flip(bars, zlib.crc32(f"{name}/{world}".encode()))
        _open_labs[key] = Lab(bars, universe["holdout_start"], universe["cost_bps"], universe["borrow_annual"], data.read_costs(folder))
    return _open_labs[key]


def explore(home: str, universe: dict, world: int, ideas: int) -> tuple[int, int, float]:
    """Study one coin-flip copy for `ideas` more ideas. Returns (world, new ideas it could think of, best score)."""
    from .brain import Brain  # brain.py imports this module

    name, root = universe["name"], Path(home)
    memory = Memory(root / "luck" / f"{name}-{world}.db")
    try:
        if memory.universe(name) is None:
            memory.add_universe(**{k: universe[k] for k in ("name", "interval", "symbols", "fetch_from", "cost_bps",
                                                            "borrow_annual", "holdout_start")}, source="coin-flip")
        done = memory.ideas(name)
        brain = Brain(memory, open_lab(home, universe, world), name, seed=world * 1_000_003 + done)
        brain.alone |= not universe.get("comparing", True)  # luck gets the same building blocks as the real search
        brain.keep_trying(ideas)
        return world, memory.ideas(name) - done, memory.best(name)
    finally:
        memory.close()


@dataclass
class Line:
    """The bar luck sets: the best score any coin-flip copy reached."""

    best: float
    ideas: int  # ideas tried on every copy
    worlds: int


class LuckLine:
    """The luck line of one universe, extended only when a decision needs it."""

    def __init__(self, memory: Memory, home: Path, universe: str, processes: int | None = None, comparing: bool = True):
        self.memory, self.home, self.universe, self.comparing = memory, home, universe, comparing
        self.processes = processes

    def line(self) -> Line | None:
        rows = self.memory.luck(self.universe)
        if len(rows) < WORLDS:
            return None
        return Line(max(r["best"] for r in rows), min(r["ideas"] for r in rows), len(rows))

    def catch_up(self, target: int, should_stop: Callable[[], bool] = lambda: False,
                 on_progress: Callable[[dict], None] = lambda _: None) -> Line | None:
        """Give every copy at least `target` ideas. None if stopped before that."""
        done = {w: 0 for w in range(WORLDS)} | {r["world"]: r["ideas"] for r in self.memory.luck(self.universe)}
        if min(done.values()) >= target:
            return self.line()
        universe, home = self.memory.universe(self.universe), str(self.home)
        universe = json.loads(json.dumps(universe | {"comparing": self.comparing}))  # plain data for the worker processes

        level = level_up(done, target, explore, home, universe, lambda world, best: self.memory.set_luck(self.universe, world, done[world], best),
                         self.processes, should_stop, lambda done, of: on_progress({"stage": "luck", "done": done, "of": of}))
        return self.line() if level else None


def level_up(done: dict[int, int], target: int, task: Callable, home: str, universe: dict, credit: Callable, processes: int | None,
             should_stop: Callable[[], bool], on_progress: Callable[[int, int], None]) -> bool:
    """Take the searches counted in `done` to `target` ideas each, side by side. False if stopped before that.

    `task(home, universe, which, ideas)` returns (which, new ideas, something to pass on to `credit`).
    """
    def rounds(run) -> bool:
        while behind := [w for w in done if done[w] < target]:
            if should_stop():
                return False
            asked = {w: min(CHUNK, target - done[w]) for w in behind}
            for which, new, found in run([(home, universe, w, n) for w, n in asked.items()]):
                # A search that can hardly think of anything new is finished: more tries would not change its best.
                done[which] = target if new <= WORN_OUT * asked[which] else done[which] + new
                credit(which, found)
            on_progress(sum(min(d, target) for d in done.values()), target * len(done))
        return True

    if processes is None:
        processes = min(len(done), max(1, (os.cpu_count() or 2) - 1))
    if processes == 0 or min(done.values()) >= target:
        return rounds(lambda jobs: [task(*job) for job in jobs])
    with ProcessPoolExecutor(processes, multiprocessing.get_context("spawn"), _be_polite) as pool:
        return rounds(lambda jobs: [f.result() for f in [pool.submit(task, *job) for job in jobs]])


def _be_polite() -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl-C is for the main process, which lets these finish
    if hasattr(os, "nice"):
        os.nice(10)
