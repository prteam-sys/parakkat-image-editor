"""0.16.0: the feedback is acted on. Black reflections painted on a finished photo in the marking window are
outlined and picked in Fix reflections at once (touchup_open_marked), instead of only being stored for later."""

import json
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from pipeline.queue import process_one  # noqa: E402
from tests.test_eyes_and_marks import CFG, _api, _strict  # noqa: E402
from tests.test_engine_end_to_end import _gold_with_reflection  # noqa: E402


def _finished(tmp_path):
    """A finished photo (exports written) of a gold piece with one real black reflection on it."""
    api, folders = _api(tmp_path)
    api.cfg["finish_review"]["enabled"] = False
    img, *_ = _gold_with_reflection()
    raw = tmp_path / "in" / "RAW PGB27-22-091_1.png"
    cv2.imwrite(str(raw), cv2.copyMakeBorder(img, 150, 150, 350, 350, cv2.BORDER_CONSTANT, value=0))
    api.db.enqueue_if_new(str(raw))
    res = process_one(raw, api.cfg, folders)
    assert res["status"] == "done", res
    api.db.mark_done(str(raw), res["sku"], json.dumps(res))
    return api, folders, raw


def _where_the_reflection_is(api, raw):
    """Its middle, as shares of the finished (square, Shopify-size) photo, found the way the tool's own outline finds it."""
    api.touchup_open(str(raw))
    f = api._touch["found"][0]
    h, w = api._touch["product"].shape
    api.touchup_close()
    return f["x"] / w, f["y"] / h, f["mask"]


def test_the_blacks_he_painted_on_the_finished_photo_come_up_outlined_and_picked(tmp_path):
    api, folders, raw = _finished(tmp_path)
    fx, fy, real = _where_the_reflection_is(api, raw)
    assert api.eyes_open(str(raw), "finished")["ok"]
    stroke = {"label": "reflection", "r": 0.012, "pts": [[fx, fy - 0.03], [fx, fy + 0.03]]}
    assert api.eyes_save([stroke], [], "")["ok"]

    out = api.touchup_open_marked(str(raw))
    _strict(out)
    assert out["ok"] and out["from_marks"] == {"asked": 1, "found": 1, "missed": 0, "skipped": 0}, out["from_marks"]
    assert len(out["pre"]) == 1 and out["pre"][0] in [c["id"] for c in out["cands"]], "outlined, and picked for him"
    picked = api._touch["found"][out["pre"][0]]
    assert (picked["mask"] & real).sum() > 0.5 * real.sum(), "it is the reflection he painted (the tool had outlined it too: that outline is the one picked)"
    assert len(api._touch["found"]) == 1, "nothing is outlined twice"
    # he checks it and removes it, exactly as in Fix reflections
    assert api.touchup_remove(out["pre"])["ok"]
    assert api.touchup_save()["ok"]


def test_a_mark_with_no_black_inside_is_said_so_and_other_marks_do_not_come_up(tmp_path):
    api, folders, raw = _finished(tmp_path)
    fx, fy, _ = _where_the_reflection_is(api, raw)
    api.eyes_open(str(raw), "finished")
    away = {"label": "reflection", "r": 0.01, "pts": [[0.03, 0.03], [0.05, 0.04]]}  # on the backdrop
    other = {"label": "problem", "r": 0.02, "pts": [[fx, fy], [fx, fy + 0.01]]}  # a different kind of mark: not a reflection
    api.eyes_save([away, other], ["too_big"], "")
    out = api.touchup_open_marked(str(raw))
    assert out["ok"] and out["from_marks"] == {"asked": 1, "found": 0, "missed": 1, "skipped": 0} and out["pre"] == []
    # marks made on the original (another framing) cannot be placed on the finished photo
    api.eyes_open(str(raw), "raw")
    api.eyes_save([{"label": "reflection", "r": 0.02, "pts": [[0.5, 0.5], [0.52, 0.5]]}], [], "")
    assert api.touchup_open_marked(str(raw))["from_marks"]["asked"] == 0
    assert api.touchup_open_marked(str(tmp_path / "unknown.png"))["ok"] is False


def test_marking_the_finished_photo_keeps_the_piece_he_outlined_on_the_original(tmp_path):
    from calibration import learn
    api, folders, raw = _finished(tmp_path)
    piece = {"label": "piece", "r": 0.02, "pts": [[0.45, 0.4], [0.5, 0.5], [0.55, 0.6]]}
    api.eyes_open(str(raw), "raw")
    assert api.eyes_save([piece], [], "")["ok"]
    img = cv2.imread(str(raw))
    root = Path(folders["reviews"])
    assert learn.piece_hint(root, raw, img, api.cfg) is not None
    fx, fy, _ = _where_the_reflection_is(api, raw)
    api.eyes_open(str(raw), "finished")
    assert api.eyes_save([{"label": "reflection", "r": 0.012, "pts": [[fx, fy - 0.03], [fx, fy + 0.03]]}], [], "")["ok"]
    review = learn.load(root, raw)
    assert review["regions_on"] == "finished" and [g["label"] for g in review["piece_regions"]] == ["piece"]
    assert learn.piece_hint(root, raw, img, api.cfg) is not None, "the framing outline is not lost"
    assert [g["label"] for g in api.eyes_open(str(raw), "raw")["strokes"]] == ["piece"], "and it shows when he opens the original again"
    api.eyes_save([], ["too_big"], "")  # new marks on the original replace the old ones, as before
    assert learn.load(root, raw)["piece_regions"] == []


def test_a_great_many_marks_are_bounded(tmp_path, monkeypatch):
    api, folders, raw = _finished(tmp_path)
    fx, fy, _ = _where_the_reflection_is(api, raw)
    monkeypatch.setattr(type(api), "_MARKED_MAX", 2)
    api.eyes_open(str(raw), "finished")
    strokes = [{"label": "reflection", "r": 0.01, "pts": [[0.03 + 0.01 * i, 0.03], [0.04 + 0.01 * i, 0.04]]} for i in range(4)]
    api.eyes_save(strokes, [], "")
    got = api.touchup_open_marked(str(raw))["from_marks"]
    assert got["asked"] == 4 and got["skipped"] == 2 and got["found"] + got["missed"] == 2, got
