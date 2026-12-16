"""0.16.0: editing straight from camera RAW. The files here are synthetic (a real DNG written by
rawdevelop.write_test_dng, decoded by the real LibRaw), so they prove the plumbing; they say nothing about how
photos from Sanal's camera will look: that is for him to check on his first RAW photos."""

import json
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from app import main  # noqa: E402
from image_engine import rawdevelop  # noqa: E402
from pipeline import vault  # noqa: E402
from pipeline.queue import process_one, read_image, why_unreadable  # noqa: E402
from pipeline.state import JobStateDB  # noqa: E402
from pipeline.watcher import scan_once  # noqa: E402
from tests.test_eyes_and_marks import CFG, _api, _ring, _strict  # noqa: E402

pytestmark = pytest.mark.skipif(not rawdevelop.available(), reason="rawpy is not installed")


@pytest.fixture(autouse=True)
def _fresh_settings():
    rawdevelop.configure(CFG)
    yield
    rawdevelop.configure(CFG)


def _cfg(**camera_raw):
    cfg = json.loads(json.dumps(CFG))
    cfg["camera_raw"].update(camera_raw)
    rawdevelop.configure(cfg)
    return cfg


def _gold(img):
    """The mean colour of the ring's body (BGR), away from the black backdrop."""
    return img[300:700, 620:880].reshape(-1, 3).astype(float).mean(axis=0)


def test_a_camera_raw_file_is_developed_to_a_plain_picture_in_the_right_colours(tmp_path):
    src = _ring()
    rawdevelop.write_test_dng(tmp_path / "a.dng", src)
    out = read_image(tmp_path / "a.dng")
    assert out is not None and out.dtype == np.uint8 and out.shape == (1100, 1500, 3)
    b, g, r = _gold(out)
    assert r > g > b, "BGR order, gold stays gold"
    assert np.abs(_gold(out) - _gold(src)).max() < 3, (_gold(out), _gold(src))  # the real sRGB curve both ways: tight (LibRaw's own default curve is 16 levels off in the shadows)


def test_the_cameras_own_white_balance_is_used_and_brightness_moves_in_stops(tmp_path):
    src = _ring()
    rawdevelop.write_test_dng(tmp_path / "wb.dng", src, gains=(1.8, 1.4))  # a camera that boosted red and blue
    camera = _gold(read_image(tmp_path / "wb.dng"))
    assert camera[2] > camera[1] > camera[0], "the as-shot white balance undoes the camera's gains"
    auto = _cfg(white_balance="auto")
    assert read_image(tmp_path / "wb.dng") is not None and auto["camera_raw"]["white_balance"] == "auto"
    _cfg()
    base = read_image(tmp_path / "wb.dng").mean()
    _cfg(exposure_ev=1.0)
    assert read_image(tmp_path / "wb.dng").mean() > base * 1.25
    _cfg(exposure_ev=99.0)  # out of range: held to the limit, not an error
    assert read_image(tmp_path / "wb.dng") is not None


def test_the_develop_step_is_exact_srgb_and_does_not_re_stretch_to_the_brightest_pixel(tmp_path):
    levels = [40, 63, 89, 118, 149, 188, 230]
    ramp = np.zeros((200, 100 * len(levels), 3), np.uint8)
    for i, v in enumerate(levels):
        ramp[:, i * 100:(i + 1) * 100] = v
    rawdevelop.write_test_dng(tmp_path / "ramp.dng", ramp)
    out = rawdevelop.develop(tmp_path / "ramp.dng")
    got = [int(out[100, i * 100 + 50, 1]) for i in range(len(levels))]
    assert all(abs(g - v) <= 1 for g, v in zip(got, levels)), (got, levels)
    # the same patches in a photo whose brightest pixel is much lower: LibRaw's default would re-stretch them (+30%)
    rawdevelop.write_test_dng(tmp_path / "dim.dng", ramp[:, :400])
    dim = rawdevelop.develop(tmp_path / "dim.dng")
    assert all(abs(int(dim[100, i * 100 + 50, 1]) - levels[i]) <= 1 for i in range(4))


def test_hand_edited_settings_cannot_break_the_develop_step(tmp_path):
    rawdevelop.write_test_dng(tmp_path / "a.dng", _ring()[300:700, 620:880])  # the gold body, not the black backdrop
    base = rawdevelop.develop(tmp_path / "a.dng").mean()
    assert base > 5
    for bad in (float("nan"), "abc", None, [1], 1e9):
        rawdevelop.configure({"camera_raw": {"exposure_ev": bad}})
        out = rawdevelop.develop(tmp_path / "a.dng")
        assert out is not None and out.mean() > 0, bad
    rawdevelop.configure({"camera_raw": {"exposure_ev": 1e9}})
    assert rawdevelop.develop(tmp_path / "a.dng").mean() > base, "clamped to +3 stops, not ignored"
    for odd in ("oops", ["x"], 7, None):  # a settings file where the whole section is the wrong kind of thing
        rawdevelop.configure({"camera_raw": odd})
        assert rawdevelop.enabled({"camera_raw": odd}) is False


def test_a_raw_setting_copied_to_a_copy_that_cannot_decode_does_not_turn_files_into_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(rawdevelop, "available", lambda: False)
    folders = {"incoming_raw": str(tmp_path), "output_root": str(tmp_path / "out")}
    (tmp_path / "IMG_1.cr2").write_bytes(b"x" * 100)
    cv2.imwrite(str(tmp_path / "IMG_1.jpg"), _ring()[:200, :200])
    cfg = _cfg(enabled=True)
    assert rawdevelop.enabled(cfg) is False
    got = scan_once(tmp_path, JobStateDB(tmp_path / "n.db"), cfg, folders, settle_sec=0)
    assert got == {"new": 1, "already_finished": 0, "ignored": 0, "camera_raw": 1}, got  # the JPEG that worked before still works


def test_one_shot_in_several_files_is_edited_once_from_the_raw(tmp_path):
    folders = {"incoming_raw": str(tmp_path), "output_root": str(tmp_path / "out")}
    for name in ("IMG_1.cr2", "IMG_1.dng"):  # the original and a converted copy
        (tmp_path / name).write_bytes(b"x" * 100)
    cv2.imwrite(str(tmp_path / "IMG_1.tif"), _ring()[:200, :200])  # an export of it
    cv2.imwrite(str(tmp_path / "IMG_2.jpg"), _ring()[:200, :200])
    db = JobStateDB(tmp_path / "t.db")
    got = scan_once(tmp_path, db, _cfg(enabled=True), folders, settle_sec=0)
    assert got == {"new": 2, "already_finished": 0, "ignored": 2, "camera_raw": 0}, got
    assert {Path(j["path"]).name for j in db.jobs(("pending",), 50)} == {"IMG_1.cr2", "IMG_2.jpg"}


def test_a_raw_whose_original_moved_can_be_found_again_in_the_picker(tmp_path):
    api, folders = _api(tmp_path)
    api.cfg = _cfg(enabled=False)
    seen = []
    api._dialog = lambda kind, **kw: (seen.append(kw["file_types"][0]) or ([], None))
    raw = tmp_path / "in" / "RAW PGB27-22-091_1.cr2"
    api.db.enqueue_if_new(str(raw))
    api.relink_original(str(raw))
    plain = tmp_path / "in" / "RAW PGB27-22-091_2.webp"
    api.db.enqueue_if_new(str(plain))
    api.relink_original(str(plain))
    assert "*.cr2" in seen[0] and "*.dng" in seen[0], "a RAW's original is a RAW: it must be pickable even with the switch off"
    assert "*.cr2" not in seen[1], seen[1]


def test_a_raw_that_cannot_be_decoded_is_explained_in_plain_words(tmp_path):
    bad = tmp_path / "IMG_1.cr2"
    bad.write_bytes(b"not a camera file" * 40)
    assert read_image(bad) is None
    why = why_unreadable(bad)
    assert "RAW" in why and "Traceback" not in why and "rawpy" not in why
    empty = tmp_path / "IMG_2.nef"
    empty.write_bytes(b"")
    assert "empty" in why_unreadable(empty)


def test_the_scanner_leaves_raw_files_alone_until_they_are_switched_on(tmp_path):
    folders = {"incoming_raw": str(tmp_path), "output_root": str(tmp_path / "out")}
    for name in ("IMG_1.cr2", "IMG_2.nef"):
        (tmp_path / name).write_bytes(b"x" * 100)
    cv2.imwrite(str(tmp_path / "IMG_1.jpg"), _ring()[:200, :200])  # the camera's own JPEG of the same shot
    cv2.imwrite(str(tmp_path / "Other.jpg"), _ring()[:200, :200])
    cfg = _cfg(enabled=False)
    db = JobStateDB(tmp_path / "off.db")
    assert scan_once(tmp_path, db, cfg, folders, settle_sec=0) == {"new": 2, "already_finished": 0, "ignored": 0, "camera_raw": 2}
    assert {Path(j["path"]).name for j in db.jobs(("pending",), 50)} == {"IMG_1.jpg", "Other.jpg"}
    cfg = _cfg(enabled=True)
    db = JobStateDB(tmp_path / "on.db")
    got = scan_once(tmp_path, db, cfg, folders, settle_sec=0)
    assert got == {"new": 3, "already_finished": 0, "ignored": 1, "camera_raw": 0}, got  # the RAW wins; its camera JPEG is left alone
    assert {Path(j["path"]).name for j in db.jobs(("pending",), 50)} == {"IMG_1.cr2", "IMG_2.nef", "Other.jpg"}


def test_a_raw_photo_goes_through_the_whole_pipeline_and_keeps_working_if_it_moves(tmp_path):
    api, folders = _api(tmp_path)
    folders["vault"] = str(tmp_path / "vault")
    api.cfg = _cfg(enabled=True)
    api.cfg["finish_review"]["enabled"] = False
    raw = tmp_path / "in" / "RAW PSR306W-12-021_2.dng"
    rawdevelop.write_test_dng(raw, _ring())
    api.db.enqueue_if_new(str(raw))
    res = process_one(raw, api.cfg, folders)
    assert res["status"] == "done", res
    assert (tmp_path / "in" / "PSR306W-12-021_2.webp").exists(), "named from the RAW's name, like any other photo"
    api.db.mark_done(str(raw), res["sku"], json.dumps(res))
    kept = vault._find(Path(folders["vault"]), "originals", raw)
    assert kept is not None and kept.suffix == ".dng", "the RAW itself is what is kept"
    raw.rename(tmp_path / "in" / "moved.dng")  # his folders change: marks and the Before view still work from the kept RAW
    opened = api.eyes_open(str(raw), "raw")
    assert opened["ok"] and opened["image"].startswith("data:image/jpeg")
    assert api.compare(str(raw))["before"]
    _strict(opened)


def test_the_settings_are_saved_clamped_and_switching_on_looks_at_the_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "CONFIG_LOCAL", tmp_path / "local.json")
    api, folders = _api(tmp_path)
    api._paused, api._scan = True, lambda: scan_once(tmp_path / "in", api.db, api.cfg, folders, settle_sec=0)
    api._reload = lambda: setattr(api, "cfg", main.load_config())
    api.cfg = main.load_config()
    (tmp_path / "in" / "IMG_9.nef").write_bytes(b"x" * 100)
    assert api.camera_raw_get()["enabled"] is False and api.camera_raw_get()["available"] is True
    out = api.camera_raw_set(True, "sideways", 99)
    assert out["ok"] and out["enabled"] and out["white_balance"] == "camera" and out["exposure_ev"] == rawdevelop.EV_RANGE[1]
    assert out["added"] == 1 and json.loads((tmp_path / "local.json").read_text())["camera_raw"]["enabled"] is True
    assert api.camera_raw_set(False)["enabled"] is False
    _strict(api.camera_raw_get())


def test_the_synthetic_raw_the_selftest_uses_decodes(tmp_path):
    rawdevelop.write_test_dng(tmp_path / "s.dng", _ring()[:400, :400])
    assert rawdevelop.develop(tmp_path / "s.dng").shape == (400, 400, 3)
