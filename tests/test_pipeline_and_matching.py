"""
Integration tests for the parts that don't fit test_engine_end_to_end.py:
the job queue/state machine (crash-safety, resumability) and the one-time
raw<->final library-pairing script. Still synthetic data -- see that file's
docstring for why.
"""

import json
import shutil
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import cv2
import pytest

from pipeline.state import JobStateDB
from pipeline.watcher import scan_once
from pipeline.queue import run_batch, find_master
from matching.pair_library import build_pairs
from tests.fixtures.make_synthetic import write_fixture_set

CFG = json.loads((ROOT / "config" / "settings.default.json").read_text())
FIXTURES_DIR = ROOT / "tests" / "fixtures" / "generated"


@pytest.fixture(scope="module", autouse=True)
def fixtures():
    if FIXTURES_DIR.exists():
        shutil.rmtree(FIXTURES_DIR)
    write_fixture_set(FIXTURES_DIR)
    yield


def test_watcher_enqueues_only_raw_files(tmp_path):
    incoming = tmp_path / "incoming"
    incoming.mkdir()
    for f in FIXTURES_DIR.glob("*__raw__*.jpg"):
        shutil.copy(f, incoming / f.name)
    # a master file sitting in the same folder (shouldn't normally happen,
    # but the watcher should still just enqueue every image it sees --
    # correctness here is enforced later by naming.parse_filename, not by
    # the watcher guessing what's a "real" raw file)
    shutil.copy(FIXTURES_DIR / "PCH59_master.jpg", incoming / "PCH59_master.jpg")

    db = JobStateDB(tmp_path / "jobs.sqlite3")
    n = scan_once(incoming, db)
    assert n == 4  # 3 raw + 1 master, all valid image files
    counts = db.counts()
    assert counts["pending"] == 4

    # Re-scanning must not double-enqueue, and reports 0 NEW files.
    n2 = scan_once(incoming, db)
    assert n2 == 0
    assert db.counts()["pending"] == 4


def test_batch_run_routes_bad_filename_to_exception(tmp_path):
    """The master file has no SKU__stage__seq naming -- the queue must route
    it to 'exception', never crash the batch or silently misname an output."""
    incoming = tmp_path / "incoming"
    incoming.mkdir()
    shutil.copy(FIXTURES_DIR / "PCH59_master.jpg", incoming / "PCH59_master.jpg")
    shutil.copy(FIXTURES_DIR / "PCH59__raw__01.jpg", incoming / "PCH59__raw__01.jpg")

    folders = {
        "incoming_raw": str(incoming),
        "catalogue_masters": str(FIXTURES_DIR),  # master files are named {sku}_master.jpg there
        "output_root": str(tmp_path / "output"),
        "job_state_db": str(tmp_path / "jobs.sqlite3"),
    }
    # fidelity check in process_one looks for {sku}.jpg under catalogue_masters,
    # which doesn't match our fixture naming (_master suffix) -- that's fine,
    # it's the "no master on file yet" path, not a failure.

    db = JobStateDB(Path(folders["job_state_db"]))
    scan_once(incoming, db)
    counts = run_batch(Path(folders["job_state_db"]), CFG, folders)

    assert counts.get("exception", 0) == 1, "the badly-named master file must land in exceptions"
    assert counts.get("done", 0) == 1, "the properly-named raw file must process successfully"

    out_root = Path(folders["output_root"])
    shopify_files = list((out_root / "shopify").glob("*"))
    assert len(shopify_files) == 1
    assert shopify_files[0].name == "PCH59__shopify__01." + CFG["export_sizes"]["shopify"]["format"]


def test_batch_is_resumable_after_simulated_crash(tmp_path):
    """Simulates a crash mid-batch: a job left in 'processing' must be picked
    back up when the next batch starts (requeue_interrupted), never while a
    batch may still be working on it, and must not be retried forever
    (poison-file cap of 2 attempts)."""
    db = JobStateDB(tmp_path / "jobs.sqlite3")
    db.enqueue_if_new("/fake/path/PCH59__raw__01.jpg")

    job = db.claim_next()
    assert job is not None and job.attempts == 1
    # Simulate crash: never call mark_done/mark_exception/mark_failed.

    # Within a running batch, a job another worker holds is NOT re-claimed
    # (the old behaviour re-claimed it, so every photo was processed twice).
    assert db.claim_next() is None

    db.requeue_interrupted()  # next batch starts
    resumed = db.claim_next()
    assert resumed is not None and resumed.path == job.path and resumed.attempts == 2

    db.requeue_interrupted()  # crashed again: hit the cap, give up
    assert db.claim_next() is None
    assert db.counts() == {"failed": 1}


def test_batch_processes_each_photo_once_and_reports_exceptions(tmp_path):
    """Several workers, several photos: each photo is claimed exactly once,
    and every exception is both logged (what the Exceptions tab shows) and
    copied into the exceptions folder."""
    incoming = tmp_path / "incoming"
    incoming.mkdir()
    for f in FIXTURES_DIR.glob("*__raw__*.jpg"):
        shutil.copy(f, incoming / f.name)
    shutil.copy(FIXTURES_DIR / "PCH59__raw__01.jpg", incoming / "IMG_1234.jpg")  # misnamed
    folders = {
        "incoming_raw": str(incoming),
        "catalogue_masters": str(tmp_path / "no_masters"),
        "output_root": str(tmp_path / "output"),
        "exceptions": str(tmp_path / "exceptions"),
        "logs": str(tmp_path / "logs"),
        "job_state_db": str(tmp_path / "jobs.sqlite3"),
    }
    cfg = json.loads(json.dumps(CFG))
    cfg["job_queue"]["max_parallel_workers"] = 4
    db = JobStateDB(Path(folders["job_state_db"]))
    scan_once(incoming, db)
    counts = run_batch(Path(folders["job_state_db"]), cfg, folders)

    assert counts.get("exception") == 1 and counts.get("done") == len(list(FIXTURES_DIR.glob("*__raw__*.jpg")))
    with sqlite3.connect(folders["job_state_db"]) as conn:
        assert {a for (a,) in conn.execute("SELECT attempts FROM jobs")} == {1}

    from app import feedback_log
    logged = feedback_log.read_recent(Path(folders["logs"]))
    assert [e["type"] for e in logged] == ["exception"]
    assert (tmp_path / "exceptions" / "IMG_1234.jpg").exists()


def test_pair_library_matches_same_product_and_rejects_others(tmp_path):
    """Core correctness property of the one-time library-pairing script:
    a raw image should be paired with ITS OWN finished/master image, not a
    different product's, using keypoint geometry rather than color."""
    raw_dir = tmp_path / "raw"
    final_dir = tmp_path / "final"
    raw_dir.mkdir()
    final_dir.mkdir()

    for sku in ["PCH59", "PCH60", "IDL12"]:
        shutil.copy(FIXTURES_DIR / f"{sku}__raw__01.jpg", raw_dir / f"{sku}.jpg")
        shutil.copy(FIXTURES_DIR / f"{sku}_master.jpg", final_dir / f"{sku}_final.jpg")

    result = build_pairs(raw_dir, final_dir, high_confidence_threshold=20, ambiguous_threshold=5)

    matched_correctly = 0
    for pair in result["confirmed"] + result["ambiguous"]:
        raw_sku = Path(pair["raw"]).stem
        final_sku = Path(pair["final"]).stem.replace("_final", "")
        if raw_sku == final_sku:
            matched_correctly += 1

    # Every raw that got any match at all should match ITS OWN final --
    # these synthetic products are simple shapes, so this bar is reasonable
    # even without real calibration. (Unmatched raws are fine -- those
    # route to the "needs human pairing" bucket, per design.)
    total_matched = len(result["confirmed"]) + len(result["ambiguous"])
    assert total_matched > 0, "should match at least some pairs on simple synthetic shapes"
    assert matched_correctly == total_matched, "no raw should be paired with a DIFFERENT product's final"


def test_find_master_matches_the_same_shot(tmp_path):
    """Sanal's finished files are SKU_n.webp; shot 2 must be checked against
    shot 2, and a SKU-only catalogue photo counts as shot 1 only."""
    for name in ("PGB21-26-091_1.webp", "PGB21-26-091_2.webp", "PIDRGG89.jpg"):
        (tmp_path / name).write_bytes(b"x")
    assert find_master(tmp_path, "PGB21-26-091", "02").name == "PGB21-26-091_2.webp"
    assert find_master(tmp_path, "PGB21-26-091", "03") is None
    assert find_master(tmp_path, "PIDRGG89-003", "01").name == "PIDRGG89.jpg"
    assert find_master(tmp_path, "PIDRGG89-003", "02") is None
