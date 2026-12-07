"""
Folder watcher. Polls the incoming-raw folder (polling, not OS file-events,
deliberately -- it's dependency-free, survives Mac sleep/wake cleanly, and
at this volume the overhead is irrelevant) and enqueues any new file into
the job-state DB. Safe to call repeatedly; enqueue_if_new is a no-op for
anything already known.
"""

from __future__ import annotations

import time
from pathlib import Path

from pipeline.state import JobStateDB

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}


def scan_once(incoming_dir: Path, db: JobStateDB) -> int:
    """Returns how many NEW files were queued (already-known files don't count)."""
    if not incoming_dir.exists():
        return 0
    return sum(
        db.enqueue_if_new(str(p))
        for p in sorted(incoming_dir.iterdir())
        if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS and not p.name.startswith(".")
    )


def watch_forever(incoming_dir: Path, db_path: Path, poll_interval_sec: int = 5):
    db = JobStateDB(db_path)
    while True:
        scan_once(incoming_dir, db)
        time.sleep(poll_interval_sec)
