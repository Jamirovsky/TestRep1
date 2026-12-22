"""The brain's long-term memory: one SQLite file.

Everything ever tried is kept, failures included. That is what lets the brain skip ideas it
has already tested, learn which building blocks earn their place, and count how many times
each holdout has been opened. Status is never stored; it is derived from the exam and the
current number of looks, so an old "validated" weakens as more strategies are tried.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .evaluate import verdict
from .strategy import BLOCKS, name, niche, spec_id

SCHEMA = """
CREATE TABLE IF NOT EXISTS universes (
    name TEXT PRIMARY KEY, source TEXT NOT NULL, interval TEXT NOT NULL, symbols TEXT NOT NULL,
    fetch_from INTEGER, cost_bps REAL NOT NULL, borrow_annual REAL NOT NULL,
    holdout_start INTEGER NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS strategies (
    id TEXT PRIMARY KEY, spec TEXT NOT NULL, name TEXT NOT NULL, niche TEXT NOT NULL,
    origin TEXT NOT NULL, parents TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS strategy_blocks (
    strategy_id TEXT NOT NULL REFERENCES strategies(id), role TEXT NOT NULL, block TEXT NOT NULL,
    PRIMARY KEY (strategy_id, role, block)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY, universe TEXT NOT NULL REFERENCES universes(name), focus TEXT, seed INTEGER NOT NULL,
    state TEXT NOT NULL, trials INTEGER NOT NULL DEFAULT 0, recalled INTEGER NOT NULL DEFAULT 0,
    best_before REAL, best_after REAL, looks INTEGER NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL, finished_at TEXT);
CREATE TABLE IF NOT EXISTS trials (
    strategy_id TEXT NOT NULL REFERENCES strategies(id), universe TEXT NOT NULL REFERENCES universes(name),
    score REAL NOT NULL, op TEXT NOT NULL, kept INTEGER NOT NULL, run_id INTEGER REFERENCES runs(id),
    at TEXT NOT NULL, PRIMARY KEY (strategy_id, universe));
CREATE INDEX IF NOT EXISTS trials_by_score ON trials (universe, score DESC);
CREATE TABLE IF NOT EXISTS exams (
    strategy_id TEXT NOT NULL REFERENCES strategies(id), universe TEXT NOT NULL REFERENCES universes(name),
    dev_gates TEXT NOT NULL, holdout TEXT, raw REAL, at TEXT NOT NULL, PRIMARY KEY (strategy_id, universe));
CREATE TABLE IF NOT EXISTS journal (
    id INTEGER PRIMARY KEY, universe TEXT, run_id INTEGER REFERENCES runs(id), author TEXT NOT NULL,
    text TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS paper (
    id INTEGER PRIMARY KEY, strategy_id TEXT NOT NULL REFERENCES strategies(id),
    universe TEXT NOT NULL REFERENCES universes(name), start_ts INTEGER NOT NULL, capital REAL NOT NULL,
    created_at TEXT NOT NULL, stop_ts INTEGER);
"""

SHRINK = 20  # trials' worth of doubt before a block's record is believed
OP_WINDOW = 400  # judge each way of inventing on its recent record only


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Memory:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    def _rows(self, sql: str, *args) -> list[dict]:
        return [dict(r) for r in self.db.execute(sql, args)]

    def _row(self, sql: str, *args) -> dict | None:
        row = self.db.execute(sql, args).fetchone()
        return dict(row) if row else None

    # -- universes

    def add_universe(self, **u) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO universes VALUES (:name, :source, :interval, :symbols, :fetch_from, :cost_bps,"
                " :borrow_annual, :holdout_start, :created_at)",
                {**u, "symbols": json.dumps(u["symbols"]), "created_at": now()})

    def universe(self, name: str) -> dict | None:
        row = self._row("SELECT * FROM universes WHERE name = ?", name)
        return {**row, "symbols": json.loads(row["symbols"])} if row else None

    def universes(self) -> list[dict]:
        return [self.universe(r["name"]) | {"trials": r["trials"], "looks": self.looks(r["name"])} for r in self._rows(
            "SELECT u.name, COUNT(t.strategy_id) AS trials FROM universes u LEFT JOIN trials t ON t.universe = u.name"
            " GROUP BY u.name ORDER BY u.created_at, u.name")]

    # -- strategies and trials

    def record(self, spec: dict, universe: str, score: float, op: str, kept: bool,
               parents: list[str] = (), run_id: int | None = None) -> str:
        """Remember one trial, right away, so an interrupted run loses nothing."""
        sid = spec_id(spec)
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO strategies VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (sid, json.dumps(spec, sort_keys=True), name(spec), niche(spec), op, json.dumps(list(parents)), now()))
            self.db.executemany("INSERT OR IGNORE INTO strategy_blocks VALUES (?, ?, ?)",
                                [(sid, role, c["block"]) for role in ("entry", "exit") for c in spec[role]])
            self.db.execute("INSERT OR IGNORE INTO trials VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (sid, universe, score, op, int(kept), run_id, now()))
        return sid

    def known(self, universe: str) -> set[str]:
        return {r["strategy_id"] for r in self._rows("SELECT strategy_id FROM trials WHERE universe = ?", universe)}

    def elites(self, universe: str) -> list[dict]:
        """The best strategy of each kind, skipping any that failed its development checks."""
        return [{**r, "spec": json.loads(r["spec"])} for r in self._rows(
            "SELECT id, spec, niche, score, examined FROM ("
            "  SELECT s.id, s.spec, s.niche, t.score, e.strategy_id IS NOT NULL AS examined,"
            "    ROW_NUMBER() OVER (PARTITION BY s.niche ORDER BY t.score DESC, s.id) AS place"
            "  FROM trials t JOIN strategies s ON s.id = t.strategy_id"
            "  LEFT JOIN exams e ON e.strategy_id = t.strategy_id AND e.universe = t.universe"
            "  WHERE t.universe = ? AND (e.strategy_id IS NULL OR e.raw IS NOT NULL))"
            " WHERE place = 1 ORDER BY score DESC, id", universe)]

    def spec(self, sid: str) -> dict | None:
        row = self._row("SELECT spec FROM strategies WHERE id = ?", sid)
        return json.loads(row["spec"]) if row else None

    def find(self, prefix: str) -> str:
        """The full id for an unambiguous id prefix."""
        hits = [r["id"] for r in self._rows("SELECT id FROM strategies WHERE substr(id, 1, ?) = ? LIMIT 3", len(prefix), prefix)]
        if len(hits) != 1:
            raise KeyError(f"no strategy {prefix!r} in memory" if not hits else f"{prefix!r} matches several strategies")
        return hits[0]

    # -- exams

    def looks(self, universe: str) -> int:
        """How many strategies have been shown this universe's holdout."""
        return self._row("SELECT COUNT(*) AS n FROM exams WHERE universe = ? AND raw IS NOT NULL", universe)["n"]

    def opened(self, universe: str) -> list[dict]:
        """Definitions of the strategies that have been shown this universe's holdout."""
        return [json.loads(r["spec"]) for r in self._rows(
            "SELECT s.spec FROM exams e JOIN strategies s ON s.id = e.strategy_id"
            " WHERE e.universe = ? AND e.raw IS NOT NULL ORDER BY e.rowid", universe)]

    def record_exam(self, sid: str, universe: str, dev_gates: list, holdout: dict | None, raw: float | None) -> None:
        with self.db:
            self.db.execute("INSERT INTO exams VALUES (?, ?, ?, ?, ?, ?)",
                            (sid, universe, json.dumps(dev_gates), json.dumps(holdout) if holdout else None, raw, now()))

    def strategies(self, universe: str, status: str | None = None) -> list[dict]:
        """Every strategy worth a look: all that were examined, the best of each kind, and yours."""
        looks = self.looks(universe)
        elite = {e["id"] for e in self.elites(universe)}
        rows = [self._card(r, looks) for r in self._rows(
            "SELECT s.*, t.score, t.universe, e.dev_gates, e.holdout, e.raw FROM trials t"
            " JOIN strategies s ON s.id = t.strategy_id"
            " LEFT JOIN exams e ON e.strategy_id = t.strategy_id AND e.universe = t.universe"
            " WHERE t.universe = ? AND (e.strategy_id IS NOT NULL OR s.id IN (SELECT value FROM json_each(?))"
            "   OR s.origin = 'user') ORDER BY t.score DESC", universe, json.dumps(sorted(elite)))]
        rank = {"validated": 0, "promising": 1, "idea": 2, "failed": 3, "rejected": 4}
        rows = [r for r in rows if status is None or r["status"] == status]
        return sorted(rows, key=lambda r: (rank[r["status"]], -(r["confidence"] or 0), -r["score"]))

    def strategy(self, sid: str, universe: str) -> dict | None:
        row = self._row(
            "SELECT s.*, t.score, t.universe, e.dev_gates, e.holdout, e.raw FROM trials t"
            " JOIN strategies s ON s.id = t.strategy_id"
            " LEFT JOIN exams e ON e.strategy_id = t.strategy_id AND e.universe = t.universe"
            " WHERE t.universe = ? AND s.id = ?", universe, sid)
        return self._card(row, self.looks(universe)) if row else None

    def homes(self, sid: str) -> list[str]:
        """Universes this strategy has been tried on."""
        return [r["universe"] for r in self._rows("SELECT universe FROM trials WHERE strategy_id = ? ORDER BY at", sid)]

    @staticmethod
    def _card(row: dict, looks: int) -> dict:
        gates = json.loads(row["dev_gates"]) if row["dev_gates"] else []
        holdout = json.loads(row["holdout"]) if row["holdout"] else None
        status, sure = ("rejected" if gates else "idea"), None
        if row["raw"] is not None:
            status, sure, more = verdict(holdout["trades"], row["raw"], looks)
            gates += more
        return {"id": row["id"], "name": row["name"], "niche": row["niche"], "origin": row["origin"],
                "parents": json.loads(row["parents"]), "created_at": row["created_at"], "spec": json.loads(row["spec"]),
                "universe": row["universe"], "score": row["score"], "status": status, "confidence": sure,
                "gates": gates, "holdout": holdout}

    # -- what has been learned

    def teachers(self, universe: str) -> list[str]:
        """Universes whose lessons may be used here.

        Another market qualifies only if its development data ended before this holdout began;
        otherwise its lessons would smuggle in knowledge of the sealed period. Synthetic data
        never teaches real markets, nor the reverse.
        """
        return [r["name"] for r in self._rows(
            "SELECT o.name FROM universes o JOIN universes u ON u.name = ?"
            " WHERE o.name = u.name OR (o.interval = u.interval AND o.holdout_start <= u.holdout_start"
            "   AND (o.source = 'synthetic') = (u.source = 'synthetic')) ORDER BY o.name != u.name, o.name", universe)]

    def lessons(self, universe: str) -> list[dict]:
        """How much better or worse than average strategies scored when they used each block."""
        tally: dict[tuple, list] = {}
        for teacher in self.teachers(universe):
            mean = self._row("SELECT AVG(score) AS m FROM trials WHERE universe = ?", teacher)["m"] or 0.0
            for r in self._rows(
                    "SELECT b.role, b.block, COUNT(*) AS n, SUM(t.score) AS total FROM trials t"
                    " JOIN strategy_blocks b ON b.strategy_id = t.strategy_id WHERE t.universe = ?"
                    " GROUP BY b.role, b.block", teacher):
                entry = tally.setdefault((r["role"], r["block"]), [0, 0.0])
                entry[0] += r["n"]
                entry[1] += r["total"] - r["n"] * mean
        out = [{"role": role, "block": block, "label": BLOCKS[block].label, "family": BLOCKS[block].family,
                "trials": n, "lift": gain / (n + SHRINK)} for (role, block), (n, gain) in tally.items()]
        return sorted(out, key=lambda x: (x["role"], -x["lift"]))

    def op_record(self, universe: str) -> dict[str, tuple[int, int]]:
        """op -> (times it produced a keeper, times tried), recent trials only."""
        return {r["op"]: (r["won"], r["n"]) for r in self._rows(
            "SELECT op, SUM(kept) AS won, COUNT(*) AS n FROM ("
            "  SELECT op, kept, ROW_NUMBER() OVER (PARTITION BY op ORDER BY rowid DESC) AS age"
            "  FROM trials WHERE universe = ?) WHERE age <= ? GROUP BY op", universe, OP_WINDOW)}

    # -- runs and journal

    def start_run(self, universe: str, focus: str | None, seed: int, best: float | None) -> int:
        with self.db:
            self.db.execute("UPDATE runs SET state = 'interrupted' WHERE universe = ? AND state = 'running'", (universe,))
            return self.db.execute(
                "INSERT INTO runs (universe, focus, seed, state, best_before, started_at) VALUES (?, ?, ?, 'running', ?, ?)",
                (universe, focus, seed, best, now())).lastrowid

    def update_run(self, run_id: int, **values) -> None:
        with self.db:
            self.db.execute(f"UPDATE runs SET {', '.join(f'{k} = ?' for k in values)} WHERE id = ?", (*values.values(), run_id))

    def runs(self, universe: str, limit: int = 20) -> list[dict]:
        return self._rows("SELECT * FROM runs WHERE universe = ? ORDER BY id DESC LIMIT ?", universe, limit)

    def write_journal(self, text: str, universe: str | None, run_id: int | None = None, author: str = "brain") -> None:
        with self.db:
            self.db.execute("INSERT INTO journal (universe, run_id, author, text, at) VALUES (?, ?, ?, ?, ?)",
                            (universe, run_id, author, text, now()))

    def journal(self, universe: str | None = None, limit: int = 50) -> list[dict]:
        return self._rows("SELECT * FROM journal WHERE ?1 IS NULL OR universe = ?1 ORDER BY id DESC LIMIT ?2", universe, limit)

    # -- paper accounts

    def open_paper(self, sid: str, universe: str, start_ts: int, capital: float) -> int:
        with self.db:
            return self.db.execute(
                "INSERT INTO paper (strategy_id, universe, start_ts, capital, created_at) VALUES (?, ?, ?, ?, ?)",
                (sid, universe, start_ts, capital, now())).lastrowid

    def papers(self) -> list[dict]:
        return self._rows("SELECT p.*, s.name, s.spec FROM paper p JOIN strategies s ON s.id = p.strategy_id ORDER BY p.id")

    def stop_paper(self, paper_id: int, stop_ts: int) -> bool:
        with self.db:
            return self.db.execute("UPDATE paper SET stop_ts = ? WHERE id = ? AND stop_ts IS NULL", (stop_ts, paper_id)).rowcount > 0
