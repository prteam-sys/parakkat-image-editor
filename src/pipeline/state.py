"""
Persistent job state. A SQLite file, not an in-memory list -- so a crash,
force-quit, or sleep-interrupt mid-batch can resume exactly where it left
off instead of silently losing or duplicating work. This is the module
that makes "batch of any size, unattended" actually safe.
"""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    path TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'pending',  -- pending | processing | review | done | exception | failed | handled
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    claimed_at REAL,
    finished_at REAL,
    sku TEXT,
    result_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
"""

_COLS = "path, status, sku, last_error, result_json, finished_at"
_KEYS = ("path", "status", "sku", "reason", "result_json", "finished_at")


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
            # Up to 0.2.0 a badly named photo was an exception. Names no longer
            # stop a photo, so forget those: the next scan picks them up afresh.
            conn.execute("DELETE FROM jobs WHERE status='exception' AND last_error LIKE 'File name doesn%'")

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

    def mark_review(self, path: str, sku: str | None, result_json: str) -> None:
        """Retouched, nothing exported yet: it waits for Sanal to check its black reflections."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE jobs SET status='review', sku=?, result_json=?, finished_at=? WHERE path=?",
                (sku, result_json, time.time(), path),
            )

    def requeue_review(self) -> int:
        """Photos waiting for a check go back in the queue (to be finished as they are)."""
        with self._connect() as conn:
            return conn.execute("UPDATE jobs SET status='pending', attempts=0, finished_at=NULL WHERE status='review'").rowcount

    def update_result(self, path: str, **fields) -> None:
        """Changes fields of a finished photo's result (e.g. its reflections were checked)."""
        with self._connect() as conn:
            row = conn.execute("SELECT result_json FROM jobs WHERE path=?", (path,)).fetchone()
            if row and row[0]:
                conn.execute("UPDATE jobs SET result_json=? WHERE path=?", (json.dumps({**json.loads(row[0]), **fields}), path))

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

    def jobs(self, statuses: tuple[str, ...], limit: int = 300, newest_first: bool = False) -> list[dict]:
        """Jobs in queue order (or most recently finished first)."""
        order = "finished_at DESC" if newest_first else "rowid"
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT {_COLS} FROM jobs "
                f"WHERE status IN ({','.join('?' * len(statuses))}) ORDER BY {order} LIMIT ?",
                (*statuses, limit),
            ).fetchall()
        return [dict(zip(_KEYS, r)) for r in rows]

    def get(self, path: str) -> Optional[dict]:
        with self._connect() as conn:
            r = conn.execute(f"SELECT {_COLS} FROM jobs WHERE path=?", (path,)).fetchone()
        return dict(zip(_KEYS, r)) if r else None

    def retry(self, path: str) -> bool:
        """Back in the queue: an exception after a fix, or a finished photo deleted to be redone."""
        with self._connect() as conn:
            return conn.execute(
                "UPDATE jobs SET status='pending', attempts=0, last_error=NULL, finished_at=NULL "
                "WHERE path=? AND status IN ('exception', 'failed', 'done', 'review')", (path,),
            ).rowcount == 1

    def mark_handled(self, path: str) -> bool:
        """Sanal fixed it by hand: off the Needs-your-eyes list."""
        with self._connect() as conn:
            return conn.execute(
                "UPDATE jobs SET status='handled', finished_at=? WHERE path=? AND status IN ('exception', 'failed')",
                (time.time(), path),
            ).rowcount == 1

    def drop_pending_outside(self, folder: Path) -> int:
        """When Sanal switches folders, forget queued (never started) photos from the old one."""
        stale = [j["path"] for j in self.jobs(("pending",), 1_000_000) if not Path(j["path"]).is_relative_to(folder)]
        with self._connect() as conn:
            conn.executemany("DELETE FROM jobs WHERE path=? AND status='pending'", [(p,) for p in stale])
        return len(stale)

    def wipe(self) -> int:
        """Forgets every job (the list only: no photo is touched). Returns how many were there."""
        with self._connect() as conn:
            n = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
            conn.execute("DELETE FROM jobs")
        return n

    def finished_since(self, t: float) -> int:
        with self._connect() as conn:
            return conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE finished_at >= ? AND status IN ('done', 'review', 'exception', 'failed')", (t,)
            ).fetchone()[0]
