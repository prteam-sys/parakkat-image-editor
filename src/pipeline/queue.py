"""
Background worker pool. Processes the job-state DB's pending queue across
multiple processes in parallel so a big batch doesn't freeze the UI or
take forever. Each worker runs the full per-image pipeline (align ->
retouch -> fidelity check -> export) and reports outcome back through
state.py, never by holding anything only in memory.
"""

from __future__ import annotations

import json
import multiprocessing as mp
import os
import traceback
from pathlib import Path
from typing import Callable

import cv2

from image_engine import align, retouch, export, fidelity, naming
from pipeline.state import JobStateDB


def _worker_count(cfg: dict) -> int:
    setting = cfg["job_queue"]["max_parallel_workers"]
    if setting == "cpu_count_minus_one":
        return max(1, (os.cpu_count() or 2) - 1)
    return int(setting)


def process_one(path: Path, cfg: dict, folders: dict) -> dict:
    """Runs the full pipeline on a single file. Pure function (no shared
    state) so it's safe to run in a worker process. Returns a result dict;
    never raises for an expected failure mode -- those become 'exception'
    outcomes, not crashed workers."""
    parsed = naming.parse_filename(path.name, cfg)
    if parsed is None:
        return {"status": "exception", "sku": None, "reason": f"bad_filename: {path.name}"}

    bgr = cv2.imread(str(path))
    if bgr is None:
        return {"status": "exception", "sku": parsed.sku, "reason": "unreadable_image"}

    align_result = align.align_and_crop(bgr, cfg)
    if align_result.confidence < cfg["alignment"]["min_confidence_to_auto_apply"]:
        return {
            "status": "exception", "sku": parsed.sku,
            "reason": f"low_alignment_confidence ({align_result.confidence}) notes={align_result.notes}",
        }

    retouch_result = retouch.smooth_reflections(align_result.image, cfg)
    if retouch_result.confidence < cfg["retouch"]["min_confidence_to_auto_apply"]:
        return {
            "status": "exception", "sku": parsed.sku,
            "reason": f"low_retouch_confidence ({retouch_result.confidence}) notes={retouch_result.notes}",
        }

    master_path = Path(folders["catalogue_masters"]).expanduser() / f"{parsed.sku}.jpg"
    if master_path.exists():
        master = cv2.imread(str(master_path))
        fid = fidelity.check_against_master(retouch_result.image, master, cfg)
        if not fid.passed:
            return {
                "status": "exception", "sku": parsed.sku,
                "reason": f"fidelity_check_failed: {fid.notes}",
            }
    else:
        fid = None  # no master on file yet -- not a failure, just unverifiable; logged, not blocked

    output_root = Path(folders["output_root"]).expanduser()
    written = export.export_all(retouch_result.image, parsed.sku, parsed.seq, output_root, cfg)

    return {
        "status": "done",
        "sku": parsed.sku,
        "align_confidence": align_result.confidence,
        "retouch_confidence": retouch_result.confidence,
        "fidelity_checked": fid is not None,
        "exports": [str(p) for p in written],
    }


def _worker_loop(db_path: Path, cfg: dict, folders: dict):
    db = JobStateDB(db_path)
    while True:
        job = db.claim_next()
        if job is None:
            return
        try:
            result = process_one(Path(job.path), cfg, folders)
            if result["status"] == "done":
                db.mark_done(job.path, result["sku"], json.dumps(result))
            else:
                db.mark_exception(job.path, result.get("sku"), result["reason"])
        except Exception:  # noqa: BLE001 -- a worker crash must not take the batch down
            db.mark_failed(job.path, traceback.format_exc(limit=5))


def run_batch(db_path: Path, cfg: dict, folders: dict, on_progress: Callable[[dict], None] | None = None):
    """Spins up the worker pool, waits for the queue to drain, then returns
    final counts. `on_progress` (optional) gets polled counts for a UI
    status bar -- polling the DB, not shared memory, keeps this safe across
    process boundaries."""
    n_workers = _worker_count(cfg)
    procs = [
        mp.Process(target=_worker_loop, args=(db_path, cfg, folders))
        for _ in range(n_workers)
    ]
    for p in procs:
        p.start()

    db = JobStateDB(db_path)
    if on_progress:
        import time
        interval = cfg["job_queue"]["heartbeat_interval_sec"]
        while any(p.is_alive() for p in procs):
            on_progress(db.counts())
            time.sleep(interval)

    for p in procs:
        p.join()

    return db.counts()
