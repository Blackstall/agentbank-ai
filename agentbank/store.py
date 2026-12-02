"""Run, execution-log and audit storage (SQLite).

* runs: one row per workflow run with its status, summary and review.
* events: the execution log; every agent start/finish, tool call, retry, LLM call, routing decision
  and human decision, in order. The UI polls it to animate the agent activity view.
* audit_log: human decisions only; append-only (UPDATE and DELETE are blocked by triggers).

LangGraph's own checkpoints live in a separate file (see graph.py) so a run paused for approval survives
a restart of the API process.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY, case_id TEXT, status TEXT, created_at TEXT, updated_at TEXT, writer TEXT, options TEXT,
  disposition TEXT, score INTEGER, summary TEXT, review TEXT, outcome TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, ts TEXT, agent TEXT, type TEXT, title TEXT, detail TEXT, duration_ms REAL);
CREATE INDEX IF NOT EXISTS ix_events_run ON events(run_id, seq);
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, run_id TEXT, case_id TEXT, reviewer TEXT, decision TEXT, comment TEXT,
  disposition TEXT, summary_version INTEGER);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
"""

ACTIVE = ("queued", "running")


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.con = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode=WAL")
        self.lock = threading.Lock()
        self.con.executescript(SCHEMA)

    # ---- runs
    def create_run(self, case_id: str, writer: str, options: dict) -> str:
        run_id = "RUN-" + uuid.uuid4().hex[:8].upper()
        t = now()
        with self.lock:
            self.con.execute(
                "INSERT INTO runs (run_id, case_id, status, created_at, updated_at, writer, options) VALUES (?,?,?,?,?,?,?)",
                (run_id, case_id, "queued", t, t, writer, json.dumps(options)),
            )
        return run_id

    def update_run(self, run_id: str, **fields) -> None:
        for k in ("summary", "review"):
            if k in fields and not isinstance(fields[k], str | None):
                fields[k] = json.dumps(fields[k])
        fields["updated_at"] = now()
        cols = ", ".join(f"{k} = ?" for k in fields)
        with self.lock:
            self.con.execute(f"UPDATE runs SET {cols} WHERE run_id = ?", (*fields.values(), run_id))

    def get_run(self, run_id: str) -> dict | None:
        r = self.con.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return self._run(r) if r else None

    def list_runs(self, case_id: str | None = None, limit: int = 200) -> list[dict]:
        if case_id:
            rows = self.con.execute("SELECT * FROM runs WHERE case_id = ? ORDER BY created_at DESC LIMIT ?", (case_id, limit)).fetchall()
        else:
            rows = self.con.execute("SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [self._run(r, light=True) for r in rows]

    @staticmethod
    def _run(r: sqlite3.Row, light: bool = False) -> dict:
        d = dict(r)
        d["options"] = json.loads(d["options"] or "{}")
        for k in ("summary", "review"):
            d[k] = None if light or not d[k] else json.loads(d[k])
        return d

    # ---- events
    def emit(self, run_id: str, agent: str, type_: str, title: str, detail: dict | None = None, duration_ms: float | None = None) -> int:
        with self.lock:
            cur = self.con.execute(
                "INSERT INTO events (run_id, ts, agent, type, title, detail, duration_ms) VALUES (?,?,?,?,?,?,?)",
                (run_id, now(), agent, type_, title, json.dumps(detail or {}, default=str), duration_ms),
            )
            return cur.lastrowid

    def events(self, run_id: str, after: int = 0) -> list[dict]:
        rows = self.con.execute("SELECT * FROM events WHERE run_id = ? AND seq > ? ORDER BY seq", (run_id, after)).fetchall()
        return [{**dict(r), "detail": json.loads(r["detail"])} for r in rows]

    # ---- audit
    def audit(self, run_id: str, case_id: str, reviewer: str, decision: str, comment: str, disposition: str | None, version: int) -> None:
        with self.lock:
            self.con.execute(
                "INSERT INTO audit_log (ts, run_id, case_id, reviewer, decision, comment, disposition, summary_version) VALUES (?,?,?,?,?,?,?,?)",
                (now(), run_id, case_id, reviewer, decision, comment, disposition, version),
            )

    def audit_log(self, limit: int = 300) -> list[dict]:
        return [dict(r) for r in self.con.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]

    def stats(self) -> dict:
        q = self.con.execute
        by_status = {r[0]: r[1] for r in q("SELECT status, COUNT(*) FROM runs GROUP BY status").fetchall()}
        by_type = {r[0]: r[1] for r in q("SELECT type, COUNT(*) FROM events GROUP BY type").fetchall()}
        tool_ms = q("SELECT AVG(duration_ms) FROM events WHERE type = 'tool_result'").fetchone()[0]
        return {"runs_by_status": by_status, "events_by_type": by_type, "avg_tool_ms": round(tool_ms or 0, 2)}

    def reset(self) -> None:
        with self.lock:
            self.con.execute("DELETE FROM runs")
            self.con.execute("DELETE FROM events")


_store: Store | None = None
_store_lock = threading.Lock()


def get_store() -> Store:
    global _store
    with _store_lock:
        if _store is None:
            _store = Store(config.STATE_DIR / "agentbank.db")
        return _store
