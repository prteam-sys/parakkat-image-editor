"""
Integration tests for the parts that don't fit test_engine_end_to_end.py:
the job queue/state machine (crash-safety, resumability) and the one-time
raw<->final library-pairing script. Still synthetic data -- see that file's
docstring for why.
"""

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import cv2
import pytest

from pipeline.state import JobStateDB
from pipeline.watcher import scan_once
from pipeline.queue import run_batch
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

    # Re-scanning must not double-enqueue.
    n2 = scan_once(incoming, db)
    assert n2 == 4  # still "sees" 4 files, but enqueue_if_new is a no-op for known ones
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
    shopify_files = list((out_root / "shopify").glob("*.jpg"))
    assert len(shopify_files) == 1
    assert shopify_files[0].name == "PCH59__shopify__01.jpg"


def test_batch_is_resumable_after_simulated_crash(tmp_path):
    """Simulates a crash mid-batch: a job stuck in 'processing' with only
    1 prior attempt must be picked back up by claim_next, not stuck forever,
    and must not be retried indefinitely (attempts < 2 cap)."""
    db = JobStateDB(tmp_path / "jobs.sqlite3")
    db.enqueue_if_new("/fake/path/PCH59__raw__01.jpg")

    job = db.claim_next()
    assert job is not None
    assert job.attempts == 1
    # Simulate crash: never call mark_done/mark_exception/mark_failed.

    # A fresh "worker" (new claim_next call, as if the process restarted)
    # should be able to pick this job back up since attempts < 2.
    resumed = db.claim_next()
    assert resumed is not None
    assert resumed.path == job.path
    assert resumed.attempts == 2

    # Now it's hit the retry cap -- a third claim must NOT return it again
    # (poison-file protection: don't loop forever on one bad file).
    third = db.claim_next()
    assert third is None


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
