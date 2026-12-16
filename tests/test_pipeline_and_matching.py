"""
Integration tests for the parts that don't fit test_engine_end_to_end.py:
the folder scanner, the job queue/state machine (crash-safety, resumability) and the one-time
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


def _folders(tmp_path, incoming, **extra):
    return {"incoming_raw": str(incoming), "catalogue_masters": str(tmp_path / "no_masters"),
            "output_root": str(tmp_path / "output"), "job_state_db": str(tmp_path / "jobs.sqlite3"), **extra}


def test_scanner_takes_every_photo_in_folder_order_and_skips_finished_ones(tmp_path):
    """Sanal's own folders as they are: any name is edited, subfolders in
    order (_9 before _10), his finished photos and ours are left alone."""
    incoming = tmp_path / "Photos"
    files = ["Shoot 2/RAW A-1_10.jpg", "Shoot 2/RAW A-1_9.jpg", "Shoot 1/IMG_1234.jpg",
             "Shoot 1/RAW B-2_1.jpg", "Shoot 1/B-2_1.webp",  # Sanal already finished this one
             "Shoot 1/Meta/B-2_1.jpg", "__MACOSX/Shoot 1/._IMG_1234.jpg", ".hidden.jpg", "notes.txt"]
    for name in files:
        (incoming / name).parent.mkdir(parents=True, exist_ok=True)
        (incoming / name).write_bytes(b"x")
    db = JobStateDB(tmp_path / "jobs.sqlite3")

    r = scan_once(incoming, db, CFG, _folders(tmp_path, incoming), settle_sec=0)
    assert r == {"new": 3, "already_finished": 1, "ignored": 1, "camera_raw": 0}
    assert [Path(j["path"]).relative_to(incoming).as_posix() for j in db.jobs(("pending",))] == [
        "Shoot 1/IMG_1234.jpg", "Shoot 2/RAW A-1_9.jpg", "Shoot 2/RAW A-1_10.jpg"]
    assert scan_once(incoming, db, CFG, _folders(tmp_path, incoming), settle_sec=0)["new"] == 0
    # A file still being copied in waits for the next scan.
    (incoming / "Shoot 3").mkdir()
    (incoming / "Shoot 3" / "new.jpg").write_bytes(b"x")
    assert scan_once(incoming, db, CFG, _folders(tmp_path, incoming), settle_sec=60)["new"] == 0


def test_any_name_is_edited_and_saved_next_to_the_original(tmp_path):
    """Names never stop a photo: a camera-named file is edited like a RAW
    one. Finished photos sit beside the originals; deleting one redoes it."""
    incoming = tmp_path / "Photos"
    shoot = incoming / "Shoot 1"
    shoot.mkdir(parents=True)
    shutil.copy(FIXTURES_DIR / "PCH59__raw__01.jpg", shoot / "RAW PCH59_1.jpg")
    shutil.copy(FIXTURES_DIR / "PCH60__raw__01.jpg", shoot / "IMG_1234.jpg")
    folders = _folders(tmp_path, incoming)
    db = JobStateDB(Path(folders["job_state_db"]))

    assert scan_once(incoming, db, CFG, folders, settle_sec=0)["new"] == 2
    assert run_batch(Path(folders["job_state_db"]), CFG, folders) == {"done": 2}
    for stem in ("PCH59_1", "IMG_1234 edited"):
        for spec in CFG["export_sizes"].values():
            assert (shoot / spec["folder"] / f"{stem}.{spec['format']}").exists(), (stem, spec["folder"])

    # the tool's own finished photos are not "already finished" (that count is for his own edits), and are never queued again
    assert scan_once(incoming, db, CFG, folders, settle_sec=0) == {"new": 0, "already_finished": 0, "ignored": 2, "camera_raw": 0}
    (shoot / f"IMG_1234 edited.{CFG['export_sizes']['shopify']['format']}").unlink()
    assert scan_once(incoming, db, CFG, folders, settle_sec=0)["new"] == 1


def test_separate_folder_copies_the_subfolders(tmp_path):
    incoming = tmp_path / "Photos"
    (incoming / "Shoot 1").mkdir(parents=True)
    shutil.copy(FIXTURES_DIR / "PCH59__raw__01.jpg", incoming / "Shoot 1" / "RAW PCH59_1.jpg")
    folders = _folders(tmp_path, incoming)
    cfg = json.loads(json.dumps(CFG))
    cfg["output_location"] = "separate_folder"
    db = JobStateDB(Path(folders["job_state_db"]))
    scan_once(incoming, db, cfg, folders, settle_sec=0)
    assert run_batch(Path(folders["job_state_db"]), cfg, folders) == {"done": 1}
    assert (tmp_path / "output" / "Shoot 1" / f"PCH59_1.{cfg['export_sizes']['shopify']['format']}").exists()
    assert sorted(p.name for p in (incoming / "Shoot 1").iterdir()) == ["RAW PCH59_1.jpg"]
    again = scan_once(incoming, db, cfg, folders, settle_sec=0)
    assert again["new"] == 0 and again["already_finished"] == 0, "the tool's own result is not counted as already finished"


def test_camera_raw_files_are_counted_and_left_alone(tmp_path):
    """0.15.0: a folder with camera RAW files says so (they are not edited yet) instead of silently skipping them."""
    incoming = tmp_path / "Photos"
    (incoming / "Shoot 1").mkdir(parents=True)
    for n in ("IMG_0001.CR2", "IMG_0002.NEF", "DSC_0003.dng"):
        (incoming / "Shoot 1" / n).write_bytes(b"raw")
    (incoming / "Shoot 1" / "RAW A-1_1.jpg").write_bytes(b"x")
    db = JobStateDB(tmp_path / "jobs.sqlite3")
    r = scan_once(incoming, db, CFG, _folders(tmp_path, incoming), settle_sec=0)
    assert r["camera_raw"] == 3 and r["new"] == 1
    assert [Path(j["path"]).name for j in db.jobs(("pending",))] == ["RAW A-1_1.jpg"], "camera RAW is never queued"


def test_old_naming_exceptions_are_cleared_on_upgrade(tmp_path):
    """0.2.0 sent badly named photos to exceptions; after the update they
    must come back as new photos, not sit on Needs your eyes forever."""
    db = JobStateDB(tmp_path / "jobs.sqlite3")
    for p in ("/a/IMG_1.jpg", "/a/IMG_2.jpg"):
        db.enqueue_if_new(p)
    db.mark_exception("/a/IMG_1.jpg", None, "File name doesn't follow SKU__raw__01.jpg (see Naming & Folders)")
    db.mark_exception("/a/IMG_2.jpg", None, "Unsure about the crop/alignment (confidence 0.4)")
    assert [j["path"] for j in JobStateDB(tmp_path / "jobs.sqlite3").jobs(("exception",))] == ["/a/IMG_2.jpg"]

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
    (incoming / "broken.jpg").write_bytes(b"not an image")  # can't be opened
    folders = _folders(tmp_path, incoming, exceptions=str(tmp_path / "exceptions"), logs=str(tmp_path / "logs"))
    cfg = json.loads(json.dumps(CFG))
    cfg["job_queue"]["max_parallel_workers"] = 4
    db = JobStateDB(Path(folders["job_state_db"]))
    scan_once(incoming, db, cfg, folders, settle_sec=0)
    counts = run_batch(Path(folders["job_state_db"]), cfg, folders)

    assert counts.get("exception") == 1 and counts.get("done") == len(list(FIXTURES_DIR.glob("*__raw__*.jpg")))
    with sqlite3.connect(folders["job_state_db"]) as conn:
        assert {a for (a,) in conn.execute("SELECT attempts FROM jobs")} == {1}

    from app import feedback_log
    logged = feedback_log.read_recent(Path(folders["logs"]))
    assert [e["type"] for e in logged] == ["exception"]
    assert (tmp_path / "exceptions" / "broken.jpg").exists()

    # Needs your eyes: Try again puts it back in the queue; Done takes it off the list.
    broken = str(incoming / "broken.jpg")
    assert db.retry(broken) and db.get(broken)["status"] == "pending"
    db.mark_exception(broken, None, "x")
    assert db.mark_handled(broken) and db.counts().get("exception") is None


def test_pause_finishes_nothing_new(tmp_path):
    import threading
    db = JobStateDB(tmp_path / "jobs.sqlite3")
    db.enqueue_if_new(str(FIXTURES_DIR / "PCH59__raw__01.jpg"))
    stop = threading.Event()
    stop.set()
    assert run_batch(tmp_path / "jobs.sqlite3", CFG, _folders(tmp_path, FIXTURES_DIR), stop=stop) == {"pending": 1}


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


def test_fix_reflections_rewrites_every_size_and_logs_the_click(tmp_path):
    """The app flow: open a finished photo, click the reflection, undo,
    click again, save: every export size is rewritten with the fix."""
    import json as _json
    import numpy as np
    from app.main import Api
    from image_engine.touchup import inside_silhouette
    from pipeline.queue import process_one
    from tests.test_engine_end_to_end import _gold_with_reflection

    img, *_ = _gold_with_reflection()
    raw = tmp_path / "in" / "RAW PGB27-22-091_1.png"
    raw.parent.mkdir()
    cv2.imwrite(str(raw), cv2.copyMakeBorder(img, 150, 150, 350, 350, cv2.BORDER_CONSTANT, value=0))
    cfg = _json.loads((ROOT / "config" / "settings.default.json").read_text())
    folders = {"catalogue_masters": str(tmp_path / "none"), "incoming_raw": str(raw.parent), "logs": str(tmp_path / "logs")}
    result = process_one(raw, cfg, folders)
    assert result["status"] == "done" and result["reflections_to_check"] == 1, "flagged: one likely reflection"
    shop = raw.parent / "PGB27-22-091_1.webp"
    before = cv2.imread(str(shop))

    class _DB:
        checked = []
        def get(self, path):
            return {"status": "done"}
        def update_result(self, path, **fields):
            self.checked.append((path, fields))
        def counts(self):
            return {}
    api = Api.__new__(Api)
    api.cfg, api.folders, api.db, api._thumbs, api._touch = cfg, folders, _DB(), {}, None

    opened = api.touchup_open(str(raw))
    assert opened["ok"] and len(opened["marks"]) == 1, "the reflection is outlined"
    assert all(0 <= v <= 1 for pt in opened["marks"][0] for v in pt), "as shares of the view"
    t = api._touch
    canvas = t["stack"][0]
    L = cv2.cvtColor(canvas, cv2.COLOR_BGR2LAB)[..., 0]
    ys, xs = np.nonzero((L < 25) & inside_silhouette(t["product"]) & (cv2.cvtColor(canvas, cv2.COLOR_BGR2HSV)[..., 1] > 60))
    x0, y0, side = t["crop"]
    fx, fy = (np.median(xs) - x0) / side, (np.median(ys) - y0) / side  # a click on the cropped view

    assert api.touchup_save()["ok"] is False, "nothing to save before a fix"
    assert api.touchup_click(fx, fy)["marks"] == [], "fixed: its outline goes"
    assert len(api.touchup_undo()["marks"]) == 1, "undone: back again"
    assert api.touchup_click(fx, fy)["fixes"] == 1
    saved = api.touchup_save()
    assert saved["ok"] is True and saved["fixes"] == 1 and saved["where"], "saved, and says where"
    assert [f for _, f in _DB.checked if "reflections_to_check" in f] == [{"reflections_to_check": 0}], "the photo's flag goes"
    assert any("exports" in f for _, f in _DB.checked), "and the photo's record says where its sizes now are"

    after = cv2.imread(str(shop))
    cx, cy = round(np.median(xs) * after.shape[1] / canvas.shape[1]), round(np.median(ys) * after.shape[0] / canvas.shape[0])
    spot = (slice(cy - 5, cy + 6), slice(cx - 3, cx + 4))
    assert after[spot].mean() > 3 * before[spot].mean(), "the 1024 photo has the reflection fixed"
    for sub in ("Meta", "Instagram"):
        assert (raw.parent / sub / "PGB27-22-091_1.jpg").stat().st_mtime >= shop.stat().st_mtime - 5
    log = [_json.loads(x) for x in (tmp_path / "logs" / "feedback_log.jsonl").read_text().splitlines()]
    assert log[-1]["type"] == "touchup" and [c["result"] for c in log[-1]["clicks"]] == ["fixed", "undo", "fixed"]
    assert [c.get("marked") for c in log[-1]["clicks"]] == [True, None, True]
    assert len(log[-1]["marks"]) == 1 and log[-1]["marks"][0]["fixed"] is True and "tint" in log[-1]["marks"][0],         "each outline is logged with its measurements and what Sanal did: data to learn from"


def test_photo_waits_for_sanals_check_then_is_finished_with_what_he_picked(tmp_path):
    """0.10.0: the retouched photo is held (nothing exported); a pop-up shows the outlined blacks, he
    picks which to remove (or taps one the tool missed), and only then is every size written."""
    import json as _json
    import numpy as np
    from app.main import Api
    from pipeline.queue import process_one
    from pipeline.state import JobStateDB
    from tests.test_engine_end_to_end import _gold_with_reflection

    img, *_ = _gold_with_reflection()
    folder = tmp_path / "in"
    folder.mkdir()
    raws = [folder / f"RAW PGB27-22-091_{n}.png" for n in (1, 2)]
    for raw in raws:
        cv2.imwrite(str(raw), cv2.copyMakeBorder(img, 150, 150, 350, 350, cv2.BORDER_CONSTANT, value=0))
    cfg = _json.loads((ROOT / "config" / "settings.default.json").read_text())
    folders = {"catalogue_masters": str(tmp_path / "none"), "incoming_raw": str(folder), "logs": str(tmp_path / "logs"),
               "held": str(tmp_path / "held")}
    db = JobStateDB(tmp_path / "jobs.sqlite3")
    for raw in raws:
        db.enqueue_if_new(str(raw))
        res = process_one(raw, cfg, folders, hold=True)
        assert res["status"] == "review" and res["exports"] == [] and res["reflections_to_check"] == 1
        db.mark_review(str(raw), res["sku"], _json.dumps(res))
    assert list(folder.glob("PGB27*")) == [], "nothing is exported while the photos wait"
    assert db.counts() == {"review": 2}

    api = Api.__new__(Api)
    api.cfg, api.folders, api.db, api._thumbs, api._touch, api._finish_now = cfg, folders, db, {}, None, False
    assert api._hold() and api.list_jobs()["waiting"][0]["name"] == raws[0].name

    from pipeline import held
    kept = held.load(tmp_path / "held", raws[0])
    assert kept is not None and len(kept[3]) == 1, "what the worker found is kept for the pop-up"
    first = api.touchup_open(str(raws[0]))
    assert first["held"] and first["left"] == 2 and len(first["cands"]) == 1 and first["cands"][0]["auto"]
    assert (api._touch["found"][0]["mask"] == kept[3][0]["mask"]).all(), "opened from the kept outlines, not recomputed"
    cid = first["cands"][0]["id"]
    x0, y0, side = api._touch["crop"]
    f = api._touch["found"][cid]
    fx, fy = (f["x"] - x0) / side, (f["y"] - y0) / side
    assert api.touchup_probe(fx, fy)["id"] == cid and len(api._touch["found"]) == 1, "tapping an outlined one picks that one"
    assert api.touchup_probe(0.02, 0.02)["ok"] is False, "a tap on the backdrop says why"
    ys, xs = np.nonzero(f["mask"])
    lo, hi = [(a - x0) / side for a in (xs.min() - 12, ys.min() - 12)], [(a - x0) / side for a in (xs.max() + 12, ys.max() + 12)]
    loop = [[lo[0], lo[1]], [hi[0], lo[1]], [hi[0], hi[1]], [lo[0], hi[1]]]
    assert api.touchup_outline(loop)["id"] == cid, "a loop round an outlined one picks that one"
    assert api.touchup_outline([[0.02, 0.02], [0.05, 0.02], [0.05, 0.05]])["ok"] is False, "a loop on the backdrop says why"
    assert api.touchup_outline([[0.5, 0.5]])["ok"] is False and len(api._touch["found"]) == 1
    assert api.touchup_remove([99])["ok"] is False

    r = api.touchup_remove([cid])
    assert r["ok"] and r["fixes"] == 1 and r["cands"] == [] and r["marks"] == []
    assert len(api.touchup_undo()["cands"]) == 1, "one Undo takes the whole pick back"
    api.touchup_remove([cid])
    done = api.touchup_finish()
    assert done == {"ok": True, "removed": 1, "left": 1}
    assert db.get(str(raws[0]))["status"] == "done" and (folder / "PGB27-22-091_1.webp").exists()
    assert held.load(tmp_path / "held", raws[0]) is None, "the kept copy goes when the photo is finished"
    assert (folder / "Meta" / "PGB27-22-091_1.jpg").exists() and not (folder / "PGB27-22-091_2.webp").exists()
    got = _json.loads(db.get(str(raws[0]))["result_json"])
    assert got["status"] == "done" and got["reflections_removed"] == 1 and got["exports"] and got["reflections_to_check"] == 0
    log = [_json.loads(x) for x in (tmp_path / "logs" / "feedback_log.jsonl").read_text().splitlines()]
    assert log[-1]["type"] == "touchup" and [c["result"] for c in log[-1]["clicks"]] == ["fixed", "undo", "fixed"]
    assert log[-1]["marks"][0]["fixed"] is True

    # "Later": closing the pop-up leaves the photo waiting and logs nothing.
    api.touchup_open(str(raws[1]))
    api.touchup_close()
    assert db.get(str(raws[1]))["status"] == "review" and len(log) == 1
    # Nothing to remove is a fine answer too: it is finished as retouched, and what he left is logged.
    api.touchup_open(str(raws[1]))
    assert api.touchup_finish() == {"ok": True, "removed": 0, "left": 0}
    assert (folder / "PGB27-22-091_2.webp").exists()
    last = [_json.loads(x) for x in (tmp_path / "logs" / "feedback_log.jsonl").read_text().splitlines()][-1]
    assert last["marks"][0]["fixed"] is False and last["saved"] is True
    # "Finish them as they are" sends waiting photos back to be exported without a hold.
    db.mark_review(str(raws[0]), None, "{}")
    assert db.requeue_review() == 1 and db.counts() == {"done": 1, "pending": 1}
    api._finish_now = True
    assert not api._hold()


def test_zoomed_paint_picks_a_black_exactly_and_what_he_does_is_logged_to_learn_from(tmp_path):
    """0.12.0: Sanal zooms in (a closer crop of the view), paints a patch the tool missed (taken exactly,
    joined when strokes touch), and everything he does is logged with the outline's measurements,
    pointed-at ones marked manual, ready for the tool to learn from."""
    import json as _json
    import numpy as np
    from app.main import Api
    from calibration import reflection_model
    from pipeline.queue import process_one
    from pipeline.state import JobStateDB
    from tests.test_engine_end_to_end import _gold_with_reflection

    img, *_ = _gold_with_reflection()
    folder = tmp_path / "in"
    folder.mkdir()
    raw = folder / "RAW PGB27-22-091_1.png"
    cv2.imwrite(str(raw), cv2.copyMakeBorder(img, 150, 150, 350, 350, cv2.BORDER_CONSTANT, value=0))
    cfg = _json.loads((ROOT / "config" / "settings.default.json").read_text())
    folders = {"catalogue_masters": str(tmp_path / "none"), "incoming_raw": str(folder), "logs": str(tmp_path / "logs"),
               "held": str(tmp_path / "held")}
    db = JobStateDB(tmp_path / "jobs.sqlite3")
    db.enqueue_if_new(str(raw))
    res = process_one(raw, cfg, folders, hold=True)
    db.mark_review(str(raw), res["sku"], _json.dumps(res))
    api = Api.__new__(Api)
    api.cfg, api.folders, api.db, api._thumbs, api._touch, api._finish_now = cfg, folders, db, {}, None, False

    opened = api.touchup_open(str(raw))
    cand = opened["cands"][0]
    assert {"likely", "pre", "why"} <= set(cand), "every outline says whether it looks like the ones he removes"
    assert 0.0 <= api._touch["found"][0]["p"] <= 1.0, "scored from the starting rows of Sanal's own edits"
    assert opened["mode"] == "suggest" and opened["pre"] == [], "with nothing learned yet it only suggests: nothing is picked for him"
    t = api._touch
    x0, y0, side = t["crop"]

    # a closer look: the part of the view asked for, at full detail; a sliver is refused
    near = api.touchup_region(0.3, 0.3, 0.6, 0.6, px=900)
    assert near["ok"] and near["image"].startswith("data:image/jpeg") and near["box"] == [0.3, 0.3, 0.6, 0.6]
    assert api.touchup_region(0.3, 0.3, 0.31, 0.6)["ok"] is False
    assert api.touchup_region(-1, -1, 2, 2)["box"] == [0.0, 0.0, 1.0, 1.0], "clamped to the view"

    # a patch the tool did not outline: dim gold that is nowhere near black. A tap or loop would refuse it.
    prod = t["product"] > 0
    ys, xs = np.nonzero(prod)
    px, py = int(np.median(xs)) + 110, int(np.median(ys)) + 90  # on the metal, clear of the reflection
    assert prod[py, px] and not t["found"][0]["mask"][py - 30:py + 30, px - 30:px + 30].any()
    assert api.touchup_probe((px - x0) / side, (py - y0) / side)["ok"] is False, "a tap judges by darkness: gold is refused"
    fx, fy = (px - x0) / side, (py - y0) / side
    r = 0.012
    first = api.touchup_paint([[fx, fy], [fx + 0.01, fy]], r)
    assert first["ok"] is True and len(first["cands"]) == 2
    mid = first["id"]
    painted = t["found"][mid]
    assert painted["manual"] is True and set(reflection_model.KEYS) <= set(painted["features"]), "measured like any outline"
    area = int(painted["mask"].sum())
    assert area > 0 and painted["mask"][py, px] and not painted["mask"][py + 4 * int(r * side) + 12:, :].any()
    again = api.touchup_paint([[fx + 0.01, fy], [fx + 0.02, fy]], r)
    assert again["id"] == mid and len(again["cands"]) == 2 and int(t["found"][mid]["mask"].sum()) > area, "touching strokes join"
    assert api.touchup_paint([[0.01, 0.01], [0.03, 0.02]], 0.01)["ok"] is False, "the backdrop is still refused"
    assert len(t["found"]) == 2 and t["found"][0].get("manual") is None

    # he removes the painted one and leaves the tool's own outline
    assert api.touchup_remove([mid])["ok"]
    done = api.touchup_finish()
    assert done["ok"] and done["removed"] == 1
    log = [_json.loads(x) for x in (tmp_path / "logs" / "feedback_log.jsonl").read_text().splitlines()]
    marks = log[-1]["marks"]
    assert [(m["manual"], m["fixed"]) for m in marks] == [(False, False), (True, True)], "tool's own: left; his own: removed"
    assert all(k in m for m in marks for k in reflection_model.KEYS) and marks[0]["p"] is not None

    # and that is what the model learns from: one labelled example per outline, his own marked as pointed-at
    ex = reflection_model.examples_from_logs(reflection_model.read_touchups(tmp_path / "logs"))
    assert [(e["y"], e["manual"], e["design"]) for e in ex] == [(0, False, "PGB27-22-091"), (1, True, "PGB27-22-091")]


def test_folder_and_photo_pickers_and_the_sku_step(tmp_path, monkeypatch):
    """0.11.0: Sanal picks the folder (or single photos) instead of copying files into a set folder, and the
    SKU is added afterwards as copies, for one photo or for every finished one."""
    import json as _json
    import threading
    import time
    import numpy as np
    from app import main
    from image_engine import export

    cfg0 = _json.loads((ROOT / "config" / "settings.default.json").read_text())
    home = tmp_path / "home"
    folders = {k: str(home / k) for k in cfg0["folders"]}
    folders["job_state_db"] = str(home / "state" / "jobs.sqlite3")
    local = tmp_path / "settings.local.json"
    local.write_text(_json.dumps({"folders": folders}))
    monkeypatch.setattr(main, "CONFIG_LOCAL", local)  # never the real settings of this machine

    api = main.Api.__new__(main.Api)
    api._lock, api._batch, api._stop, api._paused, api._finish_now = threading.Lock(), None, threading.Event(), True, False
    api._sku, api._thumbs, api._touch, api._update = {"running": False, "done": 0, "total": 0, "made": 0, "left_out": 0}, {}, None, None
    api._last_scan = {"new": 0, "already_finished": 0, "ignored": 0, "at": 0.0}
    api._reload()
    started = []
    api._start_batch = lambda finish_now=False: started.append(1) or True

    class Window:
        def __init__(self, picks):
            self.picks = picks

        def create_file_dialog(self, kind, **kw):
            if isinstance(self.picks, Exception):
                raise self.picks
            return self.picks

    # The folder picker: the chosen folder becomes the photos folder, is remembered, and editing starts.
    shoot = tmp_path / "Shoot 7"
    shoot.mkdir()
    img = np.full((200, 200, 3), (40, 170, 215), np.uint8)
    cv2.imwrite(str(shoot / "RAW PGB27-22-091_1.jpg"), img)
    api.window = Window([str(shoot)])
    st = api.choose_folder("incoming_raw")
    assert st["folders"]["incoming_raw"] == str(shoot) and started == [1] and api._paused is False
    assert _json.loads(local.read_text())["folders"]["incoming_raw"] == str(shoot)
    api.window = Window(RuntimeError("no dialog on this Mac"))
    assert "couldn't open" in api.choose_folder("incoming_raw")["error"], "a picker that can't open says so"
    api.window = Window([])
    assert "error" not in api.choose_folder("incoming_raw"), "cancelling is not an error"

    # Single photos from anywhere are queued in place; names, non-photos and already-finished ones are told apart.
    other = tmp_path / "Elsewhere"
    other.mkdir()
    cv2.imwrite(str(other / "IMG_1.jpg"), img)
    cv2.imwrite(str(other / "RAW PSR1-22-091_1.jpg"), img)
    cv2.imwrite(str(other / "PSR1-22-091_1.webp"), img)  # its finished photo is already there
    (other / "notes.txt").write_text("x")
    api.window = Window([str(other / n) for n in ("IMG_1.jpg", "RAW PSR1-22-091_1.jpg", "notes.txt")])
    got = api.choose_photos()
    assert (got["added"], got["skipped"]) == (1, 2) and api.db.counts() == {"pending": 1}

    # The SKU step: finished photos stay clean; copies go in "With SKU"; running it twice makes no new copies.
    api.db.mark_done(str(other / "IMG_1.jpg"), None, _json.dumps({"exports": []}))
    raw = shoot / "RAW PGB27-22-091_1.jpg"
    written = export.export_all(img, "PGB27-22-091_1", shoot, api.cfg)
    api.db.enqueue_if_new(str(raw))
    api.db.mark_done(str(raw), "PGB27-22-091", _json.dumps({"exports": [str(p) for p in written]}))
    one = api.add_sku(str(raw))
    assert one["ok"] and one["n"] == len(written) and (shoot / "With SKU" / "PGB27-22-091_1.webp").exists()
    assert api.add_sku(str(other / "IMG_1.jpg"))["ok"] is False, "no SKU in the name, no copy"
    import shutil
    shutil.rmtree(shoot / "With SKU")
    api.add_sku_all()
    for _ in range(100):
        if not api._sku["running"]:
            break
        time.sleep(0.1)
    assert api._sku["made"] == 1 and (shoot / "With SKU" / "Meta" / "PGB27-22-091_1.jpg").exists()
    assert api.add_sku_all()["sku"]["total"] == 0, "everything already has its copy"
