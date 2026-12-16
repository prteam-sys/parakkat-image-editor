"""0.15.0: Sanal moves, renames and deletes his files. Feedback, reviews, Fix reflections and the Before / After view must
keep working from the copies the app keeps, and must never lose what he marked when something is missing.
(The bug: he painted marks on a finished photo whose original had been moved, pressed Save feedback, and got
'Something went wrong (FileNotFoundError)': everything he had marked was lost.)"""

import json
import shutil
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from calibration import learn  # noqa: E402
from pipeline import vault  # noqa: E402
from pipeline.queue import process_one, read_image, run_batch, why_unreadable  # noqa: E402
from tests.test_eyes_and_marks import CFG, _api, _ring, _strict  # noqa: E402

STROKE = [{"label": "problem", "r": 0.03, "pts": [[0.45, 0.45], [0.55, 0.55]]}]


def _done(tmp_path, name="RAW PSR306W-12-021_2.png", seed=4):
    """An Api with one photo the tool has really finished (exports written, vault filled)."""
    api, folders = _api(tmp_path)
    folders["vault"] = str(tmp_path / "vault")
    api.cfg["finish_review"]["enabled"] = False
    raw = tmp_path / "in" / name
    cv2.imwrite(str(raw), _ring(seed=seed))
    api.db.enqueue_if_new(str(raw))
    res = process_one(raw, api.cfg, folders)
    assert res["status"] == "done", res
    api.db.mark_done(str(raw), res["sku"], json.dumps(res))
    return api, folders, raw, res


def test_marks_on_a_finished_photo_are_saved_after_its_original_is_moved(tmp_path):
    api, folders, raw, res = _done(tmp_path)
    raw.rename(tmp_path / "in" / "moved-elsewhere.png")  # what he does with his folders
    opened = api.eyes_open(str(raw), "finished")
    assert opened["ok"] and opened["which"] == "finished"
    saved = api.eyes_save([{"label": "problem", "r": 0.03, "pts": [[0.45, 0.45], [0.55, 0.55]]}], ["too_big"], "note")
    assert saved["ok"] is True, saved
    # filed under the photo's own path, so it is found again, with its picture
    r = learn.load(Path(folders["reviews"]), raw)
    assert r and len(r["regions"]) == 1 and r["tags"] == ["too_big"]
    assert list(learn.review_dir(Path(folders["reviews"]), raw).glob("raw.*")), "the kept original was used for the review's copy"
    assert api.eyes_open(str(raw), "finished")["strokes"], "the marks come back when the window is opened again"
    _strict(api.compare(str(raw)))


def test_review_fix_reflections_and_before_after_work_from_the_kept_copies(tmp_path):
    api, folders, raw, res = _done(tmp_path)
    for f in [raw] + [Path(p) for p in res["exports"]]:  # the original AND the finished file are moved away
        f.rename(f.with_name("gone-" + f.name))
    cmp = api.compare(str(raw))
    assert cmp["before"] and cmp["after"], "both sides still show, from the kept copies"
    assert api.review_save(str(raw), "good", [], "")["ok"]
    assert api.touchup_open(str(raw))["ok"], "Fix reflections re-opens from the kept original"
    api.touchup_close()
    opened = api.eyes_open(str(raw), "finished")
    assert opened["ok"] and opened["which"] == "finished", "the finished picture comes from the kept result"


def test_a_finished_photo_moved_before_copies_were_kept_is_marked_on_its_original(tmp_path):
    api, folders, raw, res = _done(tmp_path)
    shutil.rmtree(folders["vault"])  # a photo made by an older version: no kept copies
    for p in res["exports"]:
        Path(p).rename(str(p) + ".gone")
    out = api.eyes_open(str(raw), "finished")
    assert out["ok"] and out["which"] == "raw" and "marking the original" in out["switched"]
    assert api.eyes_save(STROKE, [], "")["ok"]
    assert api.review_save(str(raw), "needs_work", [], "")["ok"]


def test_nothing_is_lost_when_neither_the_original_nor_a_copy_can_be_found(tmp_path):
    """The reported bug, in its worst form: the marks are still saved, and the page is told what is missing."""
    api, folders, raw, res = _done(tmp_path)
    api.eyes_open(str(raw), "finished")  # the window is open on the finished photo...
    shutil.rmtree(folders["vault"])
    raw.unlink()  # ...and the original is deleted before he presses Save
    saved = api.eyes_save(STROKE, ["too_big"], "n")
    assert saved["ok"] is True, saved
    assert learn.load(Path(folders["reviews"]), raw)["regions"], "the marks are on disk"
    assert api.review_save(str(raw), "good", [], "")["ok"]
    out = api.eyes_open(str(raw), "raw")
    assert out["ok"] is False and out["can_relink"] is True and "Find the original" in out["why"]
    assert api.touchup_open(str(raw))["can_relink"] is True


def test_find_the_original_checks_the_shot_and_keeps_a_copy(tmp_path):
    api, folders, raw, res = _done(tmp_path)
    shutil.rmtree(folders["vault"])
    raw.rename(tmp_path / "in" / "x.png")
    other = tmp_path / "other.png"
    cv2.imwrite(str(other), _ring(seed=99)[::-1, :, :][:, ::-1] * 0 + 40)  # not this shot: a flat grey picture
    assert api._relink(str(raw), other)["ok"] is False
    assert api._relink(str(raw), tmp_path / "missing.png")["ok"] is False
    ok = api._relink(str(raw), tmp_path / "in" / "x.png")
    assert ok["ok"] is True and api._original(str(raw)) is not None
    assert api.eyes_open(str(raw), "raw")["ok"]


# ---------------- files that cannot be read ----------------
def test_empty_damaged_and_camera_raw_files_are_explained_not_crashed_on(tmp_path):
    (tmp_path / "e.webp").write_bytes(b"")
    (tmp_path / "g.webp").write_bytes(b"not a picture")
    (tmp_path / "x.CR2").write_bytes(b"abc")
    for n in ("e.webp", "g.webp", "x.CR2", "missing.webp"):
        assert read_image(tmp_path / n) is None, n  # never an OpenCV exception
    assert "0 KB" in why_unreadable(tmp_path / "e.webp") and "iCloud" in why_unreadable(tmp_path / "e.webp")
    assert "damaged" in why_unreadable(tmp_path / "g.webp")
    assert "RAW file is damaged" in why_unreadable(tmp_path / "x.CR2")  # 0.16: camera RAW is decoded now, so a bad one is explained as damaged
    assert "isn't there" in why_unreadable(tmp_path / "missing.webp")
    cut = tmp_path / "cut.png"
    cv2.imwrite(str(cut), _ring())
    cut.write_bytes(cut.read_bytes()[:3000])
    assert read_image(cut) is None and "damaged or cut off" in why_unreadable(cut)


def test_a_batch_with_an_empty_file_stops_on_it_in_plain_words_and_goes_on(tmp_path):
    api, folders = _api(tmp_path)
    folders["job_state_db"] = str(tmp_path / "jobs.db")
    folders["vault"] = str(tmp_path / "vault")
    api.cfg["finish_review"]["enabled"] = False
    (tmp_path / "in" / "RAW A-1_1.webp").write_bytes(b"")
    good = tmp_path / "in" / "RAW PSR306W-12-021_2.png"
    cv2.imwrite(str(good), _ring())
    for p in sorted((tmp_path / "in").iterdir()):
        api.db.enqueue_if_new(str(p))
    counts = run_batch(tmp_path / "jobs.db", api.cfg, folders)
    assert counts == {"done": 1, "exception": 1}, counts  # an empty file is a stop, not a crash
    stopped = api.list_jobs()["needs_eyes"][0]
    assert stopped["kind"] == "unreadable" and "0 KB" in stopped["reason"] and "Traceback" not in stopped["reason"]


def test_old_traceback_rows_and_crashes_show_a_short_reason_never_a_traceback():
    from app.main import _stopped_reason
    r, kind = _stopped_reason('Traceback (most recent call last):\n File "x", line 1\ncv2.error: boom')
    assert kind == "crashed" and "Traceback" not in r and "Share logs" in r
    assert _stopped_reason("Couldn't open the image file")[1] == "unreadable"
    assert _stopped_reason("Unsure about the crop/alignment (confidence 0.3)")[1] == "unsure"
    assert _stopped_reason("Doesn't match catalogue photo: x")[1] == "catalogue"
    assert _stopped_reason(None) == (None, None)


def test_a_failure_reaches_the_page_in_plain_words_in_the_same_shape(tmp_path):
    from app.main import Api, _guard

    class _Broken(Api):
        def __init__(self):
            self.folders = {"logs": str(tmp_path / "logs")}

        def gone(self):
            raise FileNotFoundError(2, "No such file or directory", str(tmp_path / "RAW A-1_1.webp"))

        def denied(self):
            raise PermissionError(1, "Operation not permitted", "/x")

        def other(self):
            raise KeyError("k")
    a = _Broken()
    gone = _guard(_Broken.gone)(a)
    assert gone["ok"] is False and "RAW A-1_1.webp" in gone["why"] and "Find the original" in gone["why"]
    assert "Privacy & Security" in _guard(_Broken.denied)(a)["why"]
    assert "KeyError" in _guard(_Broken.other)(a)["why"] and "Share logs" in _guard(_Broken.other)(a)["why"]
    _strict(gone)


# ---------------- the vault ----------------
def test_the_vault_keeps_finds_prunes_and_clears(tmp_path):
    folder = tmp_path / "v"
    a, b = tmp_path / "a.webp", tmp_path / "b.webp"
    a.write_bytes(b"A" * 10)
    b.write_bytes(b"B" * 20)
    assert vault.keep_original(folder, a).read_bytes() == b"A" * 10
    assert vault.keep_original(folder, b)
    assert vault.keep_result(folder, a, b)
    assert vault.find_original(folder, a) == a, "the file itself wins while it is there"
    a.unlink()
    assert vault.find_original(folder, a).read_bytes() == b"A" * 10
    assert vault.find_original(folder, tmp_path / "never.webp") is None
    assert vault.find_result(folder, a, tmp_path / "gone.webp").read_bytes() == b"B" * 20
    assert vault.usage(folder) == {"files": 3, "bytes": 50}
    assert vault.keep_original(None, a) is None and vault.find_original(None, a) is None
    old = {"path": str(b), "status": "done", "finished_at": 1.0}
    assert vault.prune(folder, [old, {"path": str(a), "status": "review", "finished_at": 1.0}], 30) == 1  # b's goes; a's (waiting) stay
    assert vault.usage(folder)["files"] == 2
    assert vault.clear(folder, vault.protected([a])) == 0 and vault.clear(folder) == 2


def test_the_vault_never_stops_an_edit(tmp_path, monkeypatch):
    """A full disk or a locked folder is not a reason to fail a photo."""
    monkeypatch.setattr(shutil, "copyfile", lambda *a, **k: (_ for _ in ()).throw(OSError(28, "No space left")))
    f = tmp_path / "a.webp"
    f.write_bytes(b"x")
    assert vault.keep_original(tmp_path / "v", f) is None


# ---------------- the check pop-up is never a dead end ----------------
def test_a_waiting_photo_that_cannot_be_opened_moves_on_to_needs_your_eyes(tmp_path):
    api, folders = _api(tmp_path)
    folders["vault"] = str(tmp_path / "vault")
    raw = tmp_path / "in" / "RAW PSR306W-12-021_2.png"
    api.db.enqueue_if_new(str(raw))
    api.db.mark_review(str(raw), "PSR306W-12-021", json.dumps({"exports": []}))  # waiting; nothing kept, original gone
    out = api.touchup_open(str(raw))
    assert out["ok"] is False and out["can_relink"] is True and "Find the original" in out["why"]
    assert api.touchup_give_up(str(raw))["ok"] is True
    job = api.db.get(str(raw))
    assert job["status"] == "exception" and "Couldn't open it for the check" in job["reason"]
    assert api.list_jobs()["needs_eyes"][0]["kind"] == "unsure"
    assert api.touchup_give_up(str(raw))["ok"] is False, "only a waiting photo can be given up"


def test_a_fixed_photo_records_where_its_new_sizes_were_written(tmp_path):
    api, folders, raw, res = _done(tmp_path)
    for p in res["exports"]:
        Path(p).unlink()  # he moved the finished files away
    opened = api.touchup_open(str(raw))
    assert opened["ok"], opened
    api.touchup_outline([[0.4, 0.4], [0.6, 0.4], [0.6, 0.6], [0.4, 0.6]])
    api._touch["stack"].append(api._touch["stack"][-1].copy())  # one fix on the stack, as after Remove
    api._touch["batch"].append(1)
    saved = api.touchup_save()
    assert saved["ok"] and saved["where"]
    now = json.loads(api.db.get(str(raw))["result_json"])["exports"]
    assert now and all(Path(p).exists() for p in now), "the photo's view finds the files just written"


# ---------------- found by the independent review of 0.15.0 ----------------
def test_try_again_works_from_the_kept_copy_when_the_original_moved(tmp_path):
    api, folders, raw, res = _done(tmp_path)
    raw.rename(tmp_path / "in" / "moved.png")
    again = process_one(raw, api.cfg, folders)  # what Try again / Save and try again / Finish them as they are run
    assert again["status"] == "done", again
    # and with its folder gone too: no quiet recreation of the old folder, a plain reason instead
    shutil.rmtree(tmp_path / "in")
    gone = process_one(raw, api.cfg, folders)
    assert gone["status"] == "exception" and "isn't there any more" in gone["reason"] and not (tmp_path / "in").exists()


def test_an_empty_original_is_passed_over_for_the_kept_copy_and_never_overwrites_it(tmp_path):
    api, folders, raw, res = _done(tmp_path)
    kept = vault._find(Path(folders["vault"]), "originals", raw)
    good = kept.stat().st_size
    raw.write_bytes(b"")  # an iCloud placeholder / a bad copy in its place
    assert api._original(str(raw)) == kept and read_image(api._original(str(raw))) is not None
    assert api.eyes_open(str(raw), "finished")["ok"] and api.touchup_open(str(raw))["ok"]
    assert "isn't where it was" not in (api.compare(str(raw))["before_why"] or "")
    again = process_one(raw, api.cfg, folders)
    assert again["status"] == "done" and kept.stat().st_size == good, "the good copy is not replaced by the empty file"


def test_find_the_original_compares_with_the_waiting_photo_and_names_must_not_disagree(tmp_path):
    from pipeline import held
    api, folders = _api(tmp_path)
    folders["vault"] = str(tmp_path / "vault")
    raw = tmp_path / "in" / "RAW PSR306W-12-021_2.png"
    img = _ring(seed=4)
    cv2.imwrite(str(raw), img)
    api.db.enqueue_if_new(str(raw))
    api.db.mark_review(str(raw), "PSR306W-12-021", json.dumps({"exports": []}))
    held.save(Path(api._held_dir()), raw, img, np.full(img.shape[:2], 255, np.uint8), 300.0, [])
    raw.unlink()
    other = tmp_path / "other.png"
    cv2.imwrite(str(other), np.full_like(img, 40))
    assert api._relink(str(raw), other)["ok"] is False, "a different picture is refused while the retouched photo is there to compare"
    same = tmp_path / "in" / "x.png"
    cv2.imwrite(str(same), img)
    assert api._relink(str(raw), same) == {"ok": True, "unchecked": False}
    # nothing to compare with (a stopped photo): only a name that names another product is refused
    stopped = tmp_path / "in" / "RAW PGB21-26-091_1.png"
    api.db.enqueue_if_new(str(stopped))
    api.db.mark_exception(str(stopped), "PGB21-26-091", "Unsure")
    wrong = tmp_path / "in" / "RAW PIDLA98-052_1.png"
    cv2.imwrite(str(wrong), img)
    out = api._relink(str(stopped), wrong)
    assert out["ok"] is False and "PGB21-26-091" in out["why"]
    right = tmp_path / "in" / "IMG_0007.png"
    cv2.imwrite(str(right), img)
    assert api._relink(str(stopped), right) == {"ok": True, "unchecked": True}


def test_a_same_size_replacement_is_copied_again_and_compare_names_the_real_file(tmp_path):
    folder = tmp_path / "v"
    f = tmp_path / "a.tif"
    f.write_bytes(b"A" * 10)
    kept = vault.keep_original(folder, f)
    f.write_bytes(b"B" * 10)
    import os
    os.utime(f, (kept.stat().st_mtime + 5, kept.stat().st_mtime + 5))  # saved again later, same size
    assert vault.keep_original(folder, f).read_bytes() == b"B" * 10
    (tmp_path / "d").mkdir()
    api, folders, raw, res = _done(tmp_path / "d")
    for p in res["exports"]:
        Path(p).rename(Path(p).with_name("moved " + Path(p).name))
    named = api.compare(str(raw))["finished_name"]
    assert named == Path(res["exports"][0]).name, named


def test_fixing_reflections_never_recreates_a_folder_that_was_moved_away(tmp_path):
    api, folders, raw, res = _done(tmp_path)
    assert api.touchup_open(str(raw))["ok"]
    api.touchup_outline([[0.4, 0.4], [0.6, 0.4], [0.6, 0.6], [0.4, 0.6]])
    api._touch["stack"].append(api._touch["stack"][-1].copy())
    api._touch["batch"].append(1)
    (tmp_path / "in").rename(tmp_path / "Archive")  # the folder, with everything in it, moved
    out = api.touchup_save()
    assert out["ok"] is False and "isn't there any more" in out["why"] and not (tmp_path / "in").exists()
