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
from statistics import median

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
CREATE TABLE IF NOT EXISTS archive (
    universe TEXT NOT NULL REFERENCES universes(name), niche TEXT NOT NULL,
    strategy_id TEXT NOT NULL REFERENCES strategies(id), PRIMARY KEY (universe, niche)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS luck (
    universe TEXT NOT NULL REFERENCES universes(name), world INTEGER NOT NULL, ideas INTEGER NOT NULL,
    best REAL NOT NULL, PRIMARY KEY (universe, world)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS activity (
    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, universe TEXT, why TEXT NOT NULL, outcome TEXT NOT NULL,
    started_at TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY, who TEXT NOT NULL, text TEXT NOT NULL, links TEXT NOT NULL, at TEXT NOT NULL);
"""

# Memories from version 0.1 have no archive: fill it with the best strategy of each kind.
FILL_ARCHIVE = """
INSERT OR IGNORE INTO archive
SELECT universe, niche, id FROM (
    SELECT t.universe, s.niche, s.id, ROW_NUMBER() OVER (PARTITION BY t.universe, s.niche ORDER BY t.score DESC, s.id) AS place
    FROM trials t JOIN strategies s ON s.id = t.strategy_id
    LEFT JOIN exams e ON e.strategy_id = t.strategy_id AND e.universe = t.universe
    WHERE e.strategy_id IS NULL OR e.raw IS NOT NULL) WHERE place = 1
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
        if self.db.execute("PRAGMA user_version").fetchone()[0] < 1:
            with self.db:
                self.db.execute(FILL_ARCHIVE)
                self.db.execute("PRAGMA user_version = 1")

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

    def ideas(self, universe: str) -> int:
        """How many strategies have been tried here."""
        return self._row("SELECT COUNT(*) AS n FROM trials WHERE universe = ?", universe)["n"]

    def best(self, universe: str) -> float | None:
        """The best development score among strategies the brain stands by."""
        return self._row("SELECT MAX(t.score) AS best FROM archive a JOIN trials t"
                         " ON t.strategy_id = a.strategy_id AND t.universe = a.universe WHERE a.universe = ?", universe)["best"]

    def recent_keepers(self, universe: str, window: int) -> tuple[int, int]:
        """(ideas kept, ideas tried) among the last `window` tried."""
        row = self._row("SELECT COALESCE(SUM(kept), 0) AS kept, COUNT(*) AS n FROM ("
                        " SELECT kept FROM trials WHERE universe = ? ORDER BY rowid DESC LIMIT ?)", universe, window)
        return row["kept"], row["n"]

    def first_used(self, universe: str) -> dict[str, int]:
        """Each building block ever tried here, and how many ideas had been tried before it was."""
        order = "SELECT strategy_id, ROW_NUMBER() OVER (ORDER BY rowid) - 1 AS n FROM trials WHERE universe = ?"
        return {r["block"]: r["n"] for r in self._rows(
            f"SELECT b.block, MIN(t.n) AS n FROM ({order}) t JOIN strategy_blocks b ON b.strategy_id = t.strategy_id GROUP BY b.block", universe)}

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

    def specs(self, universe: str) -> dict[str, dict]:
        """Every strategy ever tried here, by id."""
        return {r["id"]: json.loads(r["spec"]) for r in self._rows(
            "SELECT s.id, s.spec FROM trials t JOIN strategies s ON s.id = t.strategy_id WHERE t.universe = ? ORDER BY t.rowid", universe)}

    def children(self, universe: str) -> dict[str, int]:
        """How many ideas have been bred from each strategy here."""
        return {r["parent"]: r["n"] for r in self._rows(
            "SELECT p.value AS parent, COUNT(*) AS n FROM trials t JOIN strategies s ON s.id = t.strategy_id,"
            " json_each(s.parents) p WHERE t.universe = ? GROUP BY p.value", universe)}

    def archive(self, universe: str, sid: str, drop: list[str] = ()) -> None:
        """Make this the best strategy of its kind, and let go of `drop`, the weaker copies of it."""
        with self.db:
            self.db.executemany("DELETE FROM archive WHERE universe = ? AND strategy_id = ?", [(universe, d) for d in drop])
            self.db.execute("INSERT OR REPLACE INTO archive SELECT ?, niche, id FROM strategies WHERE id = ?", (universe, sid))

    def elites(self, universe: str) -> list[dict]:
        """The best strategy of each kind, no two of which behave alike."""
        return [{**r, "spec": json.loads(r["spec"])} for r in self._rows(
            "SELECT s.id, s.spec, s.niche, t.score, e.strategy_id IS NOT NULL AS examined"
            " FROM archive a JOIN strategies s ON s.id = a.strategy_id"
            " JOIN trials t ON t.strategy_id = a.strategy_id AND t.universe = a.universe"
            " LEFT JOIN exams e ON e.strategy_id = a.strategy_id AND e.universe = a.universe"
            " WHERE a.universe = ? ORDER BY t.score DESC, s.id", universe)]

    def spec(self, sid: str) -> dict | None:
        row = self._row("SELECT spec FROM strategies WHERE id = ?", sid)
        return json.loads(row["spec"]) if row else None

    def find(self, prefix: str) -> str:
        """The full id for an unambiguous id prefix."""
        hits = [r["id"] for r in self._rows("SELECT id FROM strategies WHERE substr(id, 1, ?) = ? LIMIT 3", len(prefix), prefix)]
        if len(hits) != 1:
            raise KeyError(f"não há nenhuma estratégia {prefix!r} na memória" if not hits else f"{prefix!r} corresponde a várias estratégias")
        return hits[0]

    def rejudge(self, universe: str, trials: list[tuple], archive: dict[str, str]) -> None:
        """Replace every score here, as (score, kept, id), after the way of measuring them changed.

        The luck line and whatever was decided from the old scores are forgotten. Looks at the holdout are not.
        """
        with self.db:
            self.db.executemany("UPDATE trials SET score = ?, kept = ? WHERE strategy_id = ? AND universe = ?", [(*t, universe) for t in trials])
            self.db.execute("DELETE FROM archive WHERE universe = ?", (universe,))
            self.db.executemany("INSERT INTO archive VALUES (?, ?, ?)", [(universe, kind, sid) for kind, sid in archive.items()])
            self.db.execute("DELETE FROM luck WHERE universe = ?", (universe,))

    def regrade(self, sid: str, universe: str, dev_gates: list, holdout: dict, raw: float) -> None:
        """Correct an exam already taken. It stays the same look."""
        with self.db:
            self.db.execute("UPDATE exams SET dev_gates = ?, holdout = ?, raw = ? WHERE strategy_id = ? AND universe = ?",
                            (json.dumps(dev_gates), json.dumps(holdout), raw, sid, universe))

    def forget(self, prefix: str) -> None:
        with self.db:
            self.db.execute("DELETE FROM settings WHERE substr(key, 1, ?) = ?", (len(prefix), prefix))

    # -- exams

    def looks(self, universe: str) -> int:
        """How many strategies have been shown this universe's holdout."""
        return self._row("SELECT COUNT(*) AS n FROM exams WHERE universe = ? AND raw IS NOT NULL", universe)["n"]

    def chances(self, universe: str) -> tuple[int, str]:
        """(how many looks to hold against a result found here, in words).

        Trying many markets is one more way to get lucky, so looks at every real market count
        together. A made-up market is a world of its own.
        """
        n = self._row("SELECT COUNT(*) AS n FROM exams e JOIN universes u ON u.name = e.universe WHERE e.raw IS NOT NULL"
                      " AND (u.name = ?1 OR (u.source != 'synthetic'"
                      "   AND (SELECT source FROM universes WHERE name = ?1) != 'synthetic'))", universe)["n"]
        return n, "aos dados selados" + ("" if n == self.looks(universe) else " de todos os mercados")

    def opened(self, universe: str) -> list[dict]:
        """The strategies that have been shown this universe's holdout."""
        return [{"id": r["id"], "spec": json.loads(r["spec"]), "name": name(json.loads(r["spec"]))} for r in self._rows(
            "SELECT s.id, s.spec FROM exams e JOIN strategies s ON s.id = e.strategy_id"
            " WHERE e.universe = ? AND e.raw IS NOT NULL ORDER BY e.rowid", universe)]

    def record_exam(self, sid: str, universe: str, dev_gates: list, holdout: dict | None, raw: float | None) -> None:
        with self.db:
            self.db.execute("INSERT INTO exams VALUES (?, ?, ?, ?, ?, ?)",
                            (sid, universe, json.dumps(dev_gates), json.dumps(holdout) if holdout else None, raw, now()))
            if raw is None:  # too weak to stand for its kind: make room for something else
                self.db.execute("DELETE FROM archive WHERE universe = ? AND strategy_id = ?", (universe, sid))

    def strategies(self, universe: str, status: str | None = None) -> list[dict]:
        """Every strategy worth a look: all that were examined, the best of each kind, and yours."""
        chances = self.chances(universe)
        elite = {e["id"] for e in self.elites(universe)}
        rows = [self._card(r, chances) for r in self._rows(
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
        return self._card(row, self.chances(universe)) if row else None

    def homes(self, sid: str) -> list[str]:
        """Universes this strategy has been tried on."""
        return [r["universe"] for r in self._rows("SELECT universe FROM trials WHERE strategy_id = ? ORDER BY at", sid)]

    @staticmethod
    def _card(row: dict, chances: tuple[int, str]) -> dict:
        gates = json.loads(row["dev_gates"]) if row["dev_gates"] else []
        holdout = json.loads(row["holdout"]) if row["holdout"] else None
        status, sure = ("rejected" if gates else "idea"), None
        if row["raw"] is not None:
            status, sure, more = verdict(holdout["trades"], row["raw"], *chances)
            if not all(g["passed"] for g in gates):  # rejudged since, and it would not have earned the exam
                status = "failed"
            gates += more
        return {"id": row["id"], "name": name(json.loads(row["spec"])), "niche": row["niche"], "origin": row["origin"],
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

    def journal(self, universe: str | None = None, limit: int = 50, author: str | None = None) -> list[dict]:
        return self._rows("SELECT * FROM journal WHERE (?1 IS NULL OR universe = ?1) AND (?3 IS NULL OR author = ?3)"
                          " ORDER BY id DESC LIMIT ?2", universe, limit, author)

    # -- paper accounts

    def open_paper(self, sid: str, universe: str, start_ts: int, capital: float) -> int:
        with self.db:
            return self.db.execute(
                "INSERT INTO paper (strategy_id, universe, start_ts, capital, created_at) VALUES (?, ?, ?, ?, ?)",
                (sid, universe, start_ts, capital, now())).lastrowid

    def papers(self) -> list[dict]:
        return [{**r, "name": name(json.loads(r["spec"]))} for r in self._rows(
            "SELECT p.*, s.spec FROM paper p JOIN strategies s ON s.id = p.strategy_id ORDER BY p.id")]

    def stop_paper(self, paper_id: int, stop_ts: int) -> bool:
        with self.db:
            return self.db.execute("UPDATE paper SET stop_ts = ? WHERE id = ? AND stop_ts IS NULL", (stop_ts, paper_id)).rowcount > 0

    # -- the luck line (see luck.py)

    def luck(self, universe: str) -> list[dict]:
        return self._rows("SELECT world, ideas, best FROM luck WHERE universe = ? ORDER BY world", universe)

    def set_luck(self, universe: str, world: int, ideas: int, best: float) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO luck VALUES (?, ?, ?, ?)", (universe, world, ideas, best))

    # -- settings, activity and conversation

    def setting(self, key: str, default=None):
        row = self._row("SELECT value FROM settings WHERE key = ?", key)
        return json.loads(row["value"]) if row else default

    def set(self, key: str, value) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, json.dumps(value)))

    def log(self, kind: str, universe: str | None, why: str, outcome: str) -> None:
        """Note what the autopilot did. More of the same updates the last line instead of adding one."""
        last = self._row("SELECT id, kind, universe FROM activity ORDER BY id DESC LIMIT 1")
        with self.db:
            if last and (last["kind"], last["universe"]) == (kind, universe) and kind in ("research", "rest", "luck", "error"):
                self.db.execute("UPDATE activity SET why = ?, outcome = ?, at = ? WHERE id = ?", (why, outcome, now(), last["id"]))
            else:
                self.db.execute("INSERT INTO activity (kind, universe, why, outcome, started_at, at) VALUES (?, ?, ?, ?, ?, ?)",
                                (kind, universe, why, outcome, now(), now()))

    def activity(self, limit: int = 30, since: str = "") -> list[dict]:
        return self._rows("SELECT * FROM activity WHERE at >= ? ORDER BY id DESC LIMIT ?", since, limit)

    def say(self, who: str, text: str, links: list = ()) -> None:
        """`who` is "you", "brain" for an answer, or "news" for what the brain brings up by itself."""
        with self.db:
            self.db.execute("INSERT INTO messages (who, text, links, at) VALUES (?, ?, ?, ?)", (who, text, json.dumps(list(links)), now()))

    def messages(self, limit: int = 30, after: int = 0) -> list[dict]:
        rows = self._rows("SELECT * FROM messages WHERE id > ? ORDER BY id DESC LIMIT ?", after, limit)
        return [{**r, "links": json.loads(r["links"])} for r in reversed(rows)]

    def since(self, when: str) -> dict:
        """What happened after a moment: ideas tried per universe, and exams taken."""
        return {"ideas": {r["universe"]: r["n"] for r in self._rows(
                    "SELECT universe, COUNT(*) AS n FROM trials WHERE at >= ? GROUP BY universe", when)},
                "exams": [self.strategy(r["strategy_id"], r["universe"]) for r in self._rows(
                    "SELECT strategy_id, universe FROM exams WHERE at >= ? ORDER BY rowid", when)]}

    def reality(self) -> tuple[float, float, int] | None:
        """(typical development score, typical edge on unseen data, exams) on real markets."""
        rows = self._rows("SELECT t.score, e.holdout FROM exams e JOIN universes u ON u.name = e.universe"
                          " JOIN trials t ON t.strategy_id = e.strategy_id AND t.universe = e.universe"
                          " WHERE e.raw IS NOT NULL AND u.source != 'synthetic'")
        if len(rows) < 3:
            return None
        unseen = [min(h["sharpe"], h["alpha_sharpe"]) for h in (json.loads(r["holdout"]) for r in rows)]
        return median(r["score"] for r in rows), median(unseen), len(rows)
