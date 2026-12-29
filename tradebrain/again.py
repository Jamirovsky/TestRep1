"""Would another search have found it too?

Where one search ends is partly chance: begun again from nothing, on the same prices, it ends
somewhere else. A real edge pulls most searches towards it. Noise has many equally good
accidents, so each search tends to settle on its own. Before an idea may see the sealed data,
the brain therefore searches again from scratch, with as many ideas, and looks for one that
moves like it.

This says little after a short search, and it is no proof after a long one. It is one more
thing an accident has to survive, and it costs far fewer real edges than a higher luck line
that keeps out as much noise (the README has the numbers).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

import numpy as np

from .evaluate import Lab
from .luck import level_up, open_lab
from .memory import Memory

SEARCHES = 2  # one of them reaching a like idea is enough
ALIKE = 0.6  # correlation of development returns from which two ideas count as the same find
TOP = 25  # only the best ideas of each search count as found
GIVEN = ("user", "catalogue")  # brought from outside, so there is no search to repeat


def search(home: str, universe: dict, which: int, ideas: int) -> tuple[int, int, None]:
    """Go on with one of the separate searches for `ideas` more ideas. Returns (which, new ideas it could think of, None)."""
    from .brain import Brain  # brain.py imports this module

    name, root = universe["name"], Path(home)
    memory = Memory(root / "again" / f"{name}-{which}.db")
    try:
        if memory.universe(name) is None:
            memory.add_universe(**{k: universe[k] for k in ("name", "interval", "symbols", "fetch_from", "cost_bps", "borrow_annual",
                                                            "holdout_start", "source")})
        done = memory.ideas(name)
        brain = Brain(memory, open_lab(home, universe), name, seed=(which + 1) * 7_000_003 + done)
        brain.alone |= not universe["comparing"]
        brain.taste, brain.seeds = universe["taste"], universe["seeds"]
        brain.keep_trying(ideas)
        return which, memory.ideas(name) - done, None
    finally:
        memory.close()


class Again:
    """The separate searches of one universe, taken further only when an exam depends on them."""

    def __init__(self, memory: Memory, home: Path, universe: str, lab: Lab, processes: int | None = None, comparing: bool = True):
        self.memory, self.home, self.universe, self.lab = memory, home, universe, lab
        self.processes, self.comparing = processes, comparing
        self.seeds: list[dict] = []  # what the real search was given to start from, so these start from it too

    def catch_up(self, target: int, should_stop: Callable[[], bool] = lambda: False,
                 on_progress: Callable[[dict], None] = lambda _: None) -> bool:
        """Give every search at least `target` ideas. False if stopped before that."""
        key = f"again:{self.universe}"
        done = dict(enumerate(self.memory.setting(key) or [0] * SEARCHES))

        def credit(which: int, _) -> None:
            self.memory.set(key, [done[k] for k in range(SEARCHES)])

        universe = self.memory.universe(self.universe) | {"comparing": self.comparing, "seeds": self.seeds,
                                                          "taste": self.memory.setting("taste") or {}}
        return level_up(done, target, search, str(self.home), json.loads(json.dumps(universe)), credit, self.processes, should_stop,
                        lambda done, of: on_progress({"stage": "again", "done": done, "of": of}))

    def likeness(self, spec: dict) -> float:
        """How alike the closest idea is that one of the other searches ranks among its best, up to 1."""
        shape, closest = self.lab.measure(spec)[1], 0.0
        for which in range(SEARCHES):
            memory = Memory(self.home / "again" / f"{self.universe}-{which}.db")
            try:
                found = [e["spec"] for e in memory.elites(self.universe)[:TOP] if e["score"] > 0]
            finally:
                memory.close()
            closest = max([closest] + [float(np.dot(self.lab.measure(s)[1], shape)) for s in found])
        return closest
