"""SQLite persistence: runs, step states, reviews, hash-chained audit log.

Every state change appends an audit event whose hash covers the previous
event's hash, so tampering with or deleting history breaks ``verify_chain``
— the property you want when a human approved something and later asks
"who approved this, and what exactly did they see?".
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time

GENESIS = "0" * 64

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY, content_hash TEXT UNIQUE, name TEXT,
    goal TEXT, status TEXT, created_at REAL);
CREATE TABLE IF NOT EXISTS steps (
    run_id TEXT, step_id TEXT, status TEXT, output TEXT,
    confidence REAL, revisions INTEGER, feedback TEXT,
    reviewed_by TEXT, error TEXT, PRIMARY KEY (run_id, step_id));
CREATE TABLE IF NOT EXISTS audit (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, event TEXT,
    payload TEXT, prev_hash TEXT, hash TEXT, ts REAL);
"""


class Store:
    def __init__(self, path: str = ":memory:"):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(_SCHEMA)

    # -- runs / steps ---------------------------------------------------
    def create_run(self, run_id: str, content_hash: str, name: str,
                   goal: str) -> str | None:
        """Insert a run; return existing run_id if content already seen."""
        row = self.db.execute(
            "SELECT run_id FROM runs WHERE content_hash=?",
            (content_hash,)).fetchone()
        if row:
            return row["run_id"]
        self.db.execute(
            "INSERT INTO runs VALUES (?,?,?,?,?,?)",
            (run_id, content_hash, name, goal, "pending", time.time()))
        self.db.commit()
        return None

    def set_run_status(self, run_id: str, status: str) -> None:
        self.db.execute("UPDATE runs SET status=? WHERE run_id=?",
                        (status, run_id))
        self.db.commit()

    def save_step(self, run_id: str, st) -> None:
        self.db.execute(
            "INSERT INTO steps VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(run_id, step_id) DO UPDATE SET status=excluded.status,"
            " output=excluded.output, confidence=excluded.confidence,"
            " revisions=excluded.revisions, feedback=excluded.feedback,"
            " reviewed_by=excluded.reviewed_by, error=excluded.error",
            (run_id, st.step_id, st.status.value, st.output, st.confidence,
             st.revisions, st.feedback, st.reviewed_by, st.error))
        self.db.commit()

    def run_row(self, run_id: str):
        return self.db.execute("SELECT * FROM runs WHERE run_id=?",
                               (run_id,)).fetchone()

    def step_rows(self, run_id: str):
        return self.db.execute(
            "SELECT * FROM steps WHERE run_id=? ORDER BY step_id",
            (run_id,)).fetchall()

    # -- audit ----------------------------------------------------------
    def audit(self, run_id: str, event: str, payload: dict) -> str:
        prev = self.db.execute(
            "SELECT hash FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
        prev_hash = prev["hash"] if prev else GENESIS
        body = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        digest = hashlib.sha256(
            f"{prev_hash}|{run_id}|{event}|{body}".encode()).hexdigest()
        self.db.execute(
            "INSERT INTO audit (run_id, event, payload, prev_hash, hash, ts)"
            " VALUES (?,?,?,?,?,?)",
            (run_id, event, body, prev_hash, digest, time.time()))
        self.db.commit()
        return digest

    def audit_rows(self, run_id: str | None = None):
        if run_id:
            return self.db.execute(
                "SELECT * FROM audit WHERE run_id=? ORDER BY seq",
                (run_id,)).fetchall()
        return self.db.execute("SELECT * FROM audit ORDER BY seq").fetchall()

    def verify_chain(self) -> bool:
        prev_hash = GENESIS
        for row in self.audit_rows():
            expect = hashlib.sha256(
                f"{prev_hash}|{row['run_id']}|{row['event']}|{row['payload']}"
                .encode()).hexdigest()
            if row["prev_hash"] != prev_hash or row["hash"] != expect:
                return False
            prev_hash = row["hash"]
        return True
