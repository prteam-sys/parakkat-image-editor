"""0.17.0 step 2: the hand tools of the Edit workbench: magic picker, grow / shrink, eraser, keep, heal, clone stamp, colour,
undo of all of them, and the learning record of every action (colour is recorded as never learned)."""

import json
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from image_engine import edittools  # noqa: E402
from pipeline.queue import process_one  # noqa: E402
from tests.test_eyes_and_marks import _api, _strict  # noqa: E402
from tests.test_tiny_reflections import _lab_L, _piece  # noqa: E402


def _finished(tmp_path, diameters=(30, 34, 38, 8)):
    """A finished photo of a gold disc with several black reflections of the given sizes (px)."""
    api, folders = _api(tmp_path)
    api.cfg["finish_review"]["enabled"] = False
    img, product, spots = _piece(list(diameters), black=0.93)
    raw = tmp_path / "in" / "RAW PGB27-22-091_1.png"
    cv2.imwrite(str(raw), cv2.copyMakeBorder(img, 150, 150, 350, 350, cv2.BORDER_CONSTANT, value=0))
    api.db.enqueue_if_new(str(raw))
    res = process_one(raw, api.cfg, folders)
    assert res["status"] == "done", res
    api.db.mark_done(str(raw), res["sku"], json.dumps(res))
    return api, folders, raw


def _share(api, x, y):
    x0, y0, side = api._touch["crop"]
    return (x - x0) / side, (y - y0) / side


def _canvas_mid(api):
    """The middle of the piece, as shares of the view."""
    ys, xs = np.nonzero(api._touch["product"])
    return _share(api, xs.mean(), ys.mean())


# ---------------- engine pieces ----------------
def test_grow_and_shrink_an_outline_and_nothing_left_is_none():
    m = np.zeros((60, 60), bool)
    m[25:35, 25:35] = True
    assert edittools.resize_mask(m, 3).sum() > m.sum() > edittools.resize_mask(m, -2).sum()
    assert edittools.resize_mask(m, -9) is None


def test_clone_copies_the_picture_from_the_source_and_leaves_the_rest():
    img = np.zeros((80, 80, 3), np.uint8)
    img[:, 40:] = (10, 200, 250)
    w = np.zeros((80, 80), np.float32)
    w[38:42, 30:34] = 1.0  # a small brush area on the dark side
    out = edittools.clone(img, w, 20, 0)  # the picture 20 px to the right
    assert (out[38:42, 30:34] == (10, 200, 250)).all(), "copied from the source"
    assert (out[:30] == img[:30]).all() and (out[:, :30] == img[:, :30]).all(), "nothing else changed"
    assert edittools.clone(img, np.zeros((80, 80), np.float32), 20, 0) is img


def test_colour_changes_only_where_painted_and_a_zero_change_is_the_same_picture():
    img = np.full((60, 60, 3), (40, 170, 210), np.uint8)
    w = np.zeros((60, 60), np.float32)
    w[20:40, 20:40] = 1.0
    out = edittools.recolour(img, w, hue=20, sat=30, light=-8)
    assert not np.array_equal(out[30, 30], img[30, 30]) and np.array_equal(out[5, 5], img[5, 5])
    assert _lab_L(out)[30, 30] < _lab_L(img)[30, 30], "darker where asked"
    same = edittools.recolour(img, w, 0, 0, 0)
    assert np.abs(same.astype(int) - img.astype(int)).max() <= 1


# ---------------- the session (Api) ----------------
def test_the_magic_picker_picks_the_tapped_black_and_the_ones_like_it_and_logs_it(tmp_path):
    api, folders, raw = _finished(tmp_path)
    assert api.touchup_open(str(raw))["ok"]
    t = api._touch
    sizes = sorted(int(f["mask"].sum()) for f in t["found"])
    f0 = max(t["found"], key=lambda f: f["mask"].sum())
    fx, fy = _share(api, f0["x"], f0["y"])
    r = api.touchup_similar(fx, fy, 0.6)
    _strict(r)
    assert r["ok"] and len(r["ids"]) >= 2, ("the tapped black and at least one like it", r, sizes)
    assert r["similar"] == len(r["ids"]) - 1
    assert all(i in {c["id"] for c in r["cands"]} for i in r["ids"]), "every picked black is outlined"
    assert t["actions"][-1]["tool"] == "magic" and t["actions"][-1]["picked"] == len(r["ids"])
    nothing = api.touchup_similar(*_canvas_mid(api), 0.5)  # a tap on plain gold
    assert not nothing["ok"] and nothing["why"]


def test_grow_shrink_and_the_eraser_change_the_outline_but_not_the_picture(tmp_path):
    api, folders, raw = _finished(tmp_path)
    api.touchup_open(str(raw))
    t = api._touch
    i = max(range(len(t["found"])), key=lambda k: t["found"][k]["mask"].sum())
    before = int(t["found"][i]["mask"].sum())
    shot = t["stack"][-1].copy()
    assert api.touchup_adjust([i], "grow", 2)["ok"] and t["found"][i]["mask"].sum() > before
    grown = int(t["found"][i]["mask"].sum())
    assert api.touchup_adjust([i], "shrink", 1)["ok"] and t["found"][i]["mask"].sum() < grown
    assert np.array_equal(t["stack"][-1], shot) and api._fixes() == 0, "an outline edit is not a fix"
    f = t["found"][i]
    ys, xs = np.nonzero(f["mask"])
    fx, fy = _share(api, xs.mean(), ys.mean())
    r = api.touchup_erase([[fx, fy]], 0.2)  # a brush that covers all of it
    assert r["ok"] and i not in {c["id"] for c in r["cands"]}, "an outline with nothing left goes"
    assert [a["tool"] for a in t["actions"]] == ["grow", "shrink", "eraser"]


def test_keep_drops_the_outlines_inside_it_blocks_picking_there_and_undo_brings_them_back(tmp_path):
    api, folders, raw = _finished(tmp_path)
    api.touchup_open(str(raw))
    t = api._touch
    f = max(t["found"], key=lambda f: f["mask"].sum())
    fx, fy = _share(api, f["x"], f["y"])
    n = len(api._touch_cands())
    r = api.touchup_keep([[fx, fy]], 0.1)
    _strict(r)
    assert r["ok"] and r["dropped"] >= 1 and len(r["cands"]) == n - r["dropped"] and r["keeps"], r["dropped"]
    assert api._fixes() == 0, "keeping something is not a picture change"
    why = api.touchup_probe(fx, fy)  # tapping in the kept area
    assert not why["ok"] and "leave alone" in why["why"]
    assert api.touchup_heal([[fx, fy]], 0.01)["ok"] is False, "no healing in a kept area"
    u = api.touchup_undo()
    assert u["ok"] and len(u["cands"]) == n and not u["keeps"], "undo brings the outlines and the area back"


def test_heal_rebuilds_what_he_paints_and_counts_as_a_fix_that_undo_takes_back(tmp_path):
    api, folders, raw = _finished(tmp_path)
    api.touchup_open(str(raw))
    t = api._touch
    i = max(range(len(t["found"])), key=lambda k: t["found"][k]["mask"].sum())
    f = t["found"][i]
    ys, xs = np.nonzero(f["mask"])
    cy, cx = int(ys.mean()), int(xs.mean())
    L0 = _lab_L(t["stack"][-1])
    assert L0[cy, cx] < 0.5 * np.percentile(L0[t["product"] > 0], 80), "it is a real black"
    fx, fy = _share(api, cx, cy)
    r = api.touchup_heal([[fx, fy - 0.01], [fx, fy + 0.01]], 0.02)
    _strict(r)
    assert r["ok"] and r["fixes"] == 1
    Lh = _lab_L(t["stack"][-1])
    assert Lh[cy, cx] > 2 * L0[cy, cx], "rebuilt in the gold"
    assert i not in {c["id"] for c in r["cands"]}, "the outline it covered counts as repaired"
    assert api.touchup_undo()["fixes"] == 0 and np.array_equal(_lab_L(t["stack"][-1]), L0)
    out = api.touchup_heal([[0.01, 0.01]], 0.01)  # far from the piece
    assert not out["ok"] and "outside" in out["why"]


def test_clone_stamp_copies_texture_and_wants_a_source_away_from_the_brush(tmp_path):
    api, folders, raw = _finished(tmp_path, diameters=(40,))
    api.touchup_open(str(raw))
    t = api._touch
    mx, my = _canvas_mid(api)
    before = t["stack"][-1].copy()
    assert not api.touchup_clone([mx, my], [[mx, my]], 0.02)["ok"], "source on top of the brush"
    r = api.touchup_clone([mx + 0.08, my], [[mx, my], [mx + 0.01, my]], 0.02)
    _strict(r)
    assert r["ok"] and r["fixes"] == 1 and not np.array_equal(t["stack"][-1], before)
    a = t["actions"][-1]
    assert a["tool"] == "clone" and a["dx"] > 0 and abs(a["dy"]) < 0.01


def test_colour_is_applied_logged_as_never_learned_and_needs_a_slider_moved(tmp_path):
    api, folders, raw = _finished(tmp_path, diameters=(40,))
    api.touchup_open(str(raw))
    t = api._touch
    mx, my = _canvas_mid(api)
    assert not api.touchup_colour([[mx, my]], 0.05, 0, 0, 0)["ok"]
    r = api.touchup_colour([[mx, my]], 0.05, hue=25, sat=40, light=0)
    _strict(r)
    assert r["ok"] and r["fixes"] == 1
    assert t["actions"][-1]["tool"] == "colour" and t["actions"][-1]["learn"] is False
    r2 = api.touchup_colour([[mx, my]], 0.05, hue=999, sat=0, light=0)  # clamped, not refused
    assert r2["ok"] and t["actions"][-1]["hue"] == 45


def test_every_action_reaches_the_learning_log_when_he_saves(tmp_path):
    api, folders, raw = _finished(tmp_path, diameters=(40,))
    api.touchup_open(str(raw))
    mx, my = _canvas_mid(api)
    api.touchup_heal([[mx, my]], 0.02)
    api.touchup_colour([[mx, my]], 0.03, hue=10, sat=0, light=0)
    api.touchup_undo()
    saved = api.touchup_save()
    assert saved["ok"] and saved["edits"] == 1
    lines = [json.loads(x) for p in Path(folders["logs"]).glob("*.jsonl") for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
    rec = [x for x in lines if x.get("type") == "touchup"][-1]
    assert [a["tool"] for a in rec["actions"]] == ["heal", "colour", "undo", "final"], rec["actions"]
    assert rec["saved"] is True and "clicks" in rec and "marks" in rec


def test_a_photo_opened_and_only_outlined_is_not_saved_as_a_fix(tmp_path):
    api, folders, raw = _finished(tmp_path)
    api.touchup_open(str(raw))
    api.touchup_adjust([max(range(len(api._touch["found"])), key=lambda k: api._touch["found"][k]["mask"].sum())], "grow", 1)
    assert api.touchup_save() == {"ok": False, "why": "Nothing fixed yet."}


# ---------------- learning labels and undo (review findings) ----------------
def _last_touch(folders):
    lines = [json.loads(x) for p in Path(folders["logs"]).glob("*.jsonl") for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
    return [x for x in lines if x.get("type") == "touchup"][-1]


def _biggest(api):
    t = api._touch
    i = max(range(len(t["found"])), key=lambda k: t["found"][k]["mask"].sum())
    f = t["found"][i]
    ys, xs = np.nonzero(f["mask"])
    return i, _share(api, xs.mean(), ys.mean())


def test_colour_and_keep_over_an_outline_never_log_it_as_a_fixed_reflection(tmp_path):
    api, folders, raw = _finished(tmp_path)
    api.touchup_open(str(raw))
    i, (fx, fy) = _biggest(api)
    assert api.touchup_colour([[fx, fy]], 0.03, hue=20, sat=30, light=0)["ok"]
    assert api.touchup_save()["ok"]
    assert not _last_touch(folders)["marks"][i]["fixed"], "colour is manual only, never a training label"
    (tmp_path / "b").mkdir()
    api2, folders2, raw2 = _finished(tmp_path / "b")
    api2.touchup_open(str(raw2))
    j, (kx, ky) = _biggest(api2)
    api2.touchup_keep([[kx, ky]], 0.1)
    mx, my = _canvas_mid(api2)
    api2.touchup_colour([[mx, my]], 0.02, hue=20, sat=30, light=0)
    assert api2.touchup_save()["ok"]
    assert not _last_touch(folders2)["marks"][j]["fixed"], "kept areas are not fixes"


def test_heal_over_an_outline_logs_it_fixed(tmp_path):
    api, folders, raw = _finished(tmp_path)
    api.touchup_open(str(raw))
    i, (fx, fy) = _biggest(api)
    assert api.touchup_heal([[fx, fy]], 0.02)["ok"]
    assert api.touchup_save()["ok"]
    assert _last_touch(folders)["marks"][i]["fixed"] is True


def test_grow_erase_and_magic_are_undoable_steps(tmp_path):
    api, folders, raw = _finished(tmp_path)
    api.touchup_open(str(raw))
    t = api._touch
    i, (fx, fy) = _biggest(api)
    m0 = t["found"][i]["mask"].copy()
    api.touchup_adjust([i], "grow", 3)
    assert t["found"][i]["mask"].sum() > m0.sum()
    api.touchup_undo()
    assert np.array_equal(t["found"][i]["mask"], m0), "grow then Undo restores the outline"
    api.touchup_erase([[fx, fy]], 0.01)
    assert t["found"][i]["mask"].sum() < m0.sum()
    api.touchup_undo()
    assert np.array_equal(t["found"][i]["mask"], m0), "erase then Undo restores the outline"
    marks0 = set(t["marks"][-1])
    r = api.touchup_similar(fx, fy, 0.9)
    assert r["ok"]
    api.touchup_undo()
    assert set(t["marks"][-1]) == marks0, "magic Undo removes what it picked"


# ---------------- step 3: soften, blend, smudge, frame and floor, his version vs the tool ----------------
def test_soften_blend_and_smudge_change_only_where_painted_and_stay_inside_the_piece():
    rng = np.random.default_rng(1)
    img = np.clip(rng.normal(120, 25, (80, 80, 3)), 0, 255).astype(np.uint8)
    w = np.zeros((80, 80), np.float32)
    w[30:50, 30:50] = 1
    healed = np.full_like(img, 200)
    s = edittools.soften(img, healed, w, 0.5)
    assert np.array_equal(s[:20], img[:20]) and abs(float(s[40, 40].mean()) - (float(img[40, 40].mean()) + 200) / 2) < 2
    assert np.array_equal(edittools.soften(img, healed, np.zeros_like(w), 1.0), img)
    on = np.zeros((80, 80), bool)
    on[:, :60] = True
    img2 = img.copy()
    img2[:, 60:] = 255  # a bright backdrop right of the piece
    b = edittools.blend(img2, w, on, 1.0, 4.0)
    assert np.array_equal(b[:20], img2[:20]) and b[30:50, 30:50].std() < img2[30:50, 30:50].std()
    assert b[30:50, 30:50].max() < 200, "the backdrop never bleeds in"
    m = edittools.smudge(img, [[20, 40], [60, 40]], 8, 0.8)
    assert not np.array_equal(m, img) and np.array_equal(m[:25], img[:25])
    assert np.array_equal(edittools.smudge(img, [[20, 40]], 8), img), "a lone point smudges nothing"


def test_soften_blend_smudge_are_undoable_manual_only_and_never_a_reflection_label(tmp_path):
    api, folders, raw = _finished(tmp_path)
    api.touchup_open(str(raw))
    t = api._touch
    i, (fx, fy) = _biggest(api)
    L0 = _lab_L(t["stack"][-1])
    r = api.touchup_soften([[fx, fy]], 0.02, 0.5)
    _strict(r)
    assert r["ok"] and r["fixes"] == 1 and not np.array_equal(_lab_L(t["stack"][-1]), L0)
    assert i in {c["id"] for c in r["cands"]}, "softening is not a repair: the outline stays"
    mx, my = _canvas_mid(api)
    assert api.touchup_blend([[mx, my], [mx + 0.01, my]], 0.03, 0.7)["ok"]
    assert api.touchup_smudge([[mx, my], [mx + 0.05, my]], 0.03, 0.6)["ok"]
    assert not api.touchup_smudge([[mx, my]], 0.03, 0.6)["ok"]
    assert api.touchup_undo()["fixes"] == 2 and api.touchup_undo()["fixes"] == 1 and api.touchup_undo()["fixes"] == 0
    assert np.array_equal(_lab_L(t["stack"][-1]), L0)
    api.touchup_soften([[fx, fy]], 0.02, 0.5)
    assert api.touchup_save()["ok"]
    rec = _last_touch(folders)
    assert not rec["marks"][i]["fixed"], "soften never trains the finder"
    tools = [a["tool"] for a in rec["actions"]]
    assert tools[:4] == ["soften", "blend", "smudge", "undo"] and tools[-2:] == ["soften", "final"]
    assert all(a.get("learn") is False for a in rec["actions"] if a["tool"] in ("soften", "blend", "smudge", "final"))
    assert "fill" in rec["actions"][-1] or rec["actions"][-1].get("none"), "the finished photo is measured and recorded"


def test_reframe_moves_the_piece_from_the_original_counts_as_a_change_and_is_refused_after_fixes(tmp_path):
    api, folders, raw = _finished(tmp_path)
    api.touchup_open(str(raw))
    before = api._touch["stack"][-1].copy()
    b0 = cv2.boundingRect(api._touch["product"])
    r = api.touchup_reframe(0.0, -0.2, 1.0)  # a smaller piece
    _strict(r)
    assert r["ok"] and r["fixes"] == 1, r
    t = api._touch
    b1 = cv2.boundingRect(t["product"])
    assert max(b1[2], b1[3]) < max(b0[2], b0[3]) and not np.array_equal(t["stack"][-1], before)
    assert [a["tool"] for a in t["actions"]] == ["frame"] and t["actions"][0]["scale"] == -0.2
    assert api.touchup_reframe(0.0, 0.0, 1.0)["fixes"] == 0, "back to the tool's own framing"
    mx, my = _canvas_mid(api)
    assert api.touchup_heal([[mx, my]], 0.02)["ok"]
    out = api.touchup_reframe(0.05, 0.0, 1.0)
    assert not out["ok"] and "before the fixes" in out["why"]


def test_compare_summary_is_information_only_and_skips_reviews_without_a_comparison():
    from calibration import learn
    assert learn.compare_summary([{"verdict": "good"}]) is None
    rs = [{"compare": {"gap": {"fill": 0.02, "centre": -0.01, "floor": 3.0}}},
          {"compare": {"gap": {"fill": -0.04, "centre": 0.02, "floor": -1.0}}},
          {"compare": {"gap": {"fill": 0.03, "centre": 0.0, "floor": 2.0}}}, {}]
    c = learn.compare_summary(rs)
    assert c["n"] == 3 and c["fill"]["typical"] == 0.03 and c["floor"]["bias"] == 2.0
