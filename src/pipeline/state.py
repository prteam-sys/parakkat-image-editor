"""
Persistent job state. A SQLite file, not an in-memory list -- so a crash,
force-quit, or sleep-interrupt mid-batch can resume exactly where it left
off instead of silently losing or duplicating work. This is the module
that makes "batch of any size, unattended" actually safe.
"""

from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    path TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'pending',  -- pending | processing | done | exception | failed
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    claimed_at REAL,
    finished_at REAL,
    sku TEXT,
    result_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
"""


@dataclass
class Job:
    path: str
    status: str
    attempts: int
    sku: Optional[str] = None


class JobStateDB:
    """Every call opens its own short connection, so worker threads can
    share one database safely; SQLite's 30s busy timeout serialises writes.
    claim_next is a single UPDATE, so two workers can never claim the same
    job (the old SELECT-then-UPDATE let them, and every photo got processed
    twice)."""

    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        with self._connect() as conn:
            conn.executescript(SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def enqueue_if_new(self, path: str) -> bool:
        """True if the file was new (and is now queued)."""
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO jobs (path, status) VALUES (?, 'pending')", (path,)
            )
            return cur.rowcount == 1

    def requeue_interrupted(self, max_attempts: int = 2) -> None:
        """Call once when a batch starts, before any worker runs: anything
        still marked 'processing' was cut off by a crash, force-quit or sleep.
        Put it back in the queue, unless it has already been tried
        max_attempts times (a file that crashes the engine every time must
        not loop forever)."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE jobs SET status='failed', last_error='interrupted twice, gave up', finished_at=? "
                "WHERE status='processing' AND attempts >= ?", (time.time(), max_attempts),
            )
            conn.execute("UPDATE jobs SET status='pending' WHERE status='processing'")

    def claim_next(self) -> Optional[Job]:
        """Atomically claim one pending job (one statement: no other worker
        can claim it between the pick and the update)."""
        with self._connect() as conn:
            row = conn.execute(
                """
                UPDATE jobs SET status='processing', attempts=attempts+1, claimed_at=?
                WHERE path = (SELECT path FROM jobs WHERE status='pending' ORDER BY rowid LIMIT 1)
                RETURNING path, attempts, sku
                """,
                (time.time(),),
            ).fetchall()  # fetchall, not fetchone: the statement must finish before commit
            if not row:
                return None
            path, attempts, sku = row[0]
            return Job(path=path, status="processing", attempts=attempts, sku=sku)

    def mark_done(self, path: str, sku: str, result_json: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE jobs SET status='done', sku=?, result_json=?, finished_at=? WHERE path=?",
                (sku, result_json, time.time(), path),
            )

    def mark_exception(self, path: str, sku: str | None, reason: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE jobs SET status='exception', sku=?, last_error=?, finished_at=? WHERE path=?",
                (sku, reason, time.time(), path),
            )

    def mark_failed(self, path: str, reason: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE jobs SET status='failed', last_error=?, finished_at=? WHERE path=?",
                (reason, time.time(), path),
            )

    def counts(self) -> dict:
        with self._connect() as conn:
            cur = conn.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status")
            return dict(cur.fetchall())
