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
    """One writer process model: the queue owns this. Workers report back
    through a multiprocessing.Queue (see queue.py) rather than opening
    their own connection, so SQLite's single-writer limitation is a
    non-issue."""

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

    def enqueue_if_new(self, path: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO jobs (path, status) VALUES (?, 'pending')", (path,)
            )

    def claim_next(self) -> Optional[Job]:
        """Atomically claim one pending job, including jobs stuck in
        'processing' from a previous crash (attempts < 2 only, to avoid an
        infinite retry loop on a genuinely poisonous file)."""
        with self._connect() as conn:
            cur = conn.execute(
                """
                SELECT path, status, attempts, sku FROM jobs
                WHERE status = 'pending'
                   OR (status = 'processing' AND attempts < 2)
                ORDER BY rowid LIMIT 1
                """
            )
            row = cur.fetchone()
            if row is None:
                return None
            path, status, attempts, sku = row
            conn.execute(
                "UPDATE jobs SET status='processing', attempts=?, claimed_at=? WHERE path=?",
                (attempts + 1, time.time(), path),
            )
            return Job(path=path, status="processing", attempts=attempts + 1, sku=sku)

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
