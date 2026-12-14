"""Reviews and learning: Sanal's reviews and versions become setting changes
that a person applies, and can undo."""

import json
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from calibration import learn  # noqa: E402
from image_engine import align  # noqa: E402

CFG = json.loads((ROOT / "config" / "settings.default.json").read_text())


def _review(kind="ring", verdict="needs_work", tags=(), fill=0.5, centre=0.49, lift=0.5, mine=None, ts=0):
    return {"kind": kind, "verdict": verdict, "tags": list(tags), "ts": ts, "app_version": "0.8.0",
            "tool": {"fill": fill, "centre": centre, "lift": lift, "shadow": 1.0}, "sanal": mine}


def test_reviews_that_agree_become_one_proposal_each():
    reviews = [_review(tags=["too_big"], ts=i) for i in range(3)]
    assert learn.propose(reviews, CFG) == [], "fewer than min_reviews: nothing yet"

    reviews += [_review(mine={"fill": 0.40, "centre": 0.49}, ts=3), _review(mine={"fill": 0.42, "centre": 0.49}, ts=4),
                _review(verdict="good", ts=5), _review(tags=["too_big", "too_small"], ts=6)]  # both ways: no size
    props = {p["id"]: p for p in learn.propose(reviews, CFG)}
    # targets 0.46 x3 (too big), 0.40 and 0.42 (his versions), 0.50 (good): median 0.46
    # (0.48 if his versions were ignored)
    assert set(props) == {"fill:ring"}, "centre and lift agreed with the tool: no change"
    p = props["fill:ring"]
    assert (p["current"], p["value"]) == (0.5, 0.46)
    assert p["path"] == ["alignment", "by_kind", "ring", "target_fill_ratio"]
    assert "smaller" in p["what"] and "From 6 reviews: 2 of your own versions, 3 marked by you, 1 fine" in p["evidence"]

    lift = learn.propose([_review(kind="other", tags=["gold_too_dark"], fill=0.64, ts=i) for i in range(5)], CFG)
    assert [(p["id"], p["value"], p["path"][-1]) for p in lift] == [("lift:all", 0.6, "strength")]
    assert learn.propose([_review(kind="gone", tags=["too_big"]) for _ in range(9)], CFG) == [], "unknown kinds are skipped"


def test_summary_counts_good_by_version_and_what_was_marked():
    reviews = [_review(verdict="good"), _review(tags=["specks_left"]), _review(tags=["specks_left", "too_big"]),
               {**_review(verdict="good"), "app_version": "0.7.0"}, _review(verdict=None)]
    s = learn.summary(reviews, CFG)
    assert (s["reviews"], s["good"], s["versions"]) == (4, 2, 0)
    assert s["by_version"] == [{"version": "0.7.0", "good": 1, "total": 1}, {"version": "0.8.0", "good": 1, "total": 3}]
    assert s["tags"][0] == {"tag": "Black specks left", "count": 2}
    assert s["progress"] == [{"kind": "Rings", "reviews": 4, "needed": 5}]


def _textured_ring_raw():
    rng = np.random.default_rng(4)
    img = np.zeros((1100, 1500, 3), np.uint8)
    cv2.ellipse(img, (750, 520), (170, 260), 0, 0, 360, (40, 170, 215), 60)
    for _ in range(500):  # engraving, so keypoints have something to grip
        a = rng.uniform(0, 2 * np.pi)
        x, y = int(750 + 170 * np.cos(a) + rng.integers(-22, 22)), int(520 + 260 * np.sin(a) + rng.integers(-22, 22))
        cv2.circle(img, (x, y), int(rng.integers(2, 6)), (20, 90, 120), -1)
    return img


def test_app_review_version_apply_and_undo(tmp_path, monkeypatch):
    import app.main as main
    from app.main import Api
    from pipeline.queue import process_one

    raw = tmp_path / "in" / "RAW PSR306W-12-021_1.png"
    raw.parent.mkdir()
    cv2.imwrite(str(raw), _textured_ring_raw())
    other = tmp_path / "other.png"
    cv2.imwrite(str(other), cv2.flip(_textured_ring_raw(), 1)[:, ::-1][::-1])  # a different shot
    folders = {"catalogue_masters": str(tmp_path / "none"), "incoming_raw": str(raw.parent),
               "logs": str(tmp_path / "logs"), "reviews": str(tmp_path / "reviews")}
    result = process_one(raw, CFG, folders)
    assert result["status"] == "done"
    monkeypatch.setattr(main, "CONFIG_LOCAL", tmp_path / "settings.local.json")  # never the real Mac's settings

    class _DB:
        def get(self, path):
            return {"status": "done", "result_json": json.dumps(result), "path": path}
    api = Api.__new__(Api)
    api.cfg, api.folders, api.db, api._thumbs, api.window = dict(CFG), folders, _DB(), {}, None

    # A review: kept with copies of the raw and the tool's photo.
    r = api.review_save(str(raw), "needs_work", ["too_big", "not_a_tag"], " rings too big ")
    assert r["ok"] and r["review"]["tags"] == ["too_big"] and r["review"]["note"] == "rings too big"
    assert r["review"]["kind"] == "ring" and abs(r["review"]["tool"]["fill"] - 0.5) < 0.02
    d = learn.review_dir(Path(folders["reviews"]), raw)
    assert (d / "raw.png").exists() and (d / "tool.webp").exists()

    # His version: same shot, framed smaller. A different shot is refused.
    tool = cv2.imread(str(d / "tool.webp"))
    small = cv2.resize(tool, None, fx=0.84, fy=0.84, interpolation=cv2.INTER_AREA)
    mine = np.zeros_like(tool)
    o = (tool.shape[0] - small.shape[0]) // 2
    mine[o:o + small.shape[0], o:o + small.shape[1]] = small
    cv2.imwrite(str(tmp_path / "mine.jpg"), mine)
    assert api._attach_version(str(raw), other)["ok"] is False
    v = api._attach_version(str(raw), tmp_path / "mine.jpg")
    assert v["ok"] and v["version"].startswith("data:image/jpeg") and (d / "sanal.jpg").exists()
    assert abs(v["review"]["sanal"]["fill"] - 0.42) < 0.02 and v["review"]["verdict"] == "needs_work"
    log = [json.loads(x) for x in (tmp_path / "logs" / "feedback_log.jsonl").read_text().splitlines()]
    assert [e["type"] for e in log] == ["review", "review"] and log[-1]["his_version"] is True

    # Four more ring reviews saying "too big": the tool proposes smaller rings.
    for i in range(4):
        extra = Path(folders["reviews"]) / f"x{i}"
        extra.mkdir()
        (extra / "review.json").write_text(json.dumps(_review(tags=["too_big"], ts=i)))
    s = api.learning_summary()
    assert [p["id"] for p in s["proposals"]] == ["fill:ring"] and s["can_undo"] is False
    assert s["proposals"][0]["value"] == 0.46  # 0.46 x4, his 0.42

    assert api.learning_apply("fill:ring")["ok"]
    local = json.loads((tmp_path / "settings.local.json").read_text())
    assert local == {"alignment": {"by_kind": {"ring": {"target_fill_ratio": 0.46}}}}
    assert align.framing(api.cfg, "PSR1-1")["target_fill_ratio"] == 0.46, "new photos use it"
    assert align.kind_of(api.cfg, "PSR1-1") == "ring", "the rest of the ring entry is kept"
    after = api.learning_summary()
    assert after["proposals"] == [] and after["can_undo"] and after["changes"][0]["what"].startswith("Rings: smaller")

    u = api.learning_undo()
    assert u["ok"] and json.loads((tmp_path / "settings.local.json").read_text()) == {"alignment": {"by_kind": {"ring": {}}}}
    assert align.framing(api.cfg, "PSR1-1")["target_fill_ratio"] == 0.5
    assert api.learning_undo()["ok"] is False and u["summary"]["changes"][0]["undone"]

    bundle = learn.share_bundle(Path(folders["reviews"]), [tmp_path / "settings.local.json"], tmp_path / "b.zip")
    import zipfile
    names = zipfile.ZipFile(bundle).namelist()
    assert f"reviews/{d.name}/sanal.jpg" in names and "settings.local.json" in names


def test_floor_shadow_reviews_move_one_setting():
    weak = [_review(tags=["floor_too_weak"], ts=i) for i in range(5)]
    p = learn.propose(weak, CFG)
    assert [(x["id"], x["path"], x["current"], x["value"]) for x in p] == [
        ("shadow:all", ["retouch", "reflection_fade", "strength"], 1.0, 1.15)]
    assert "keep more" in p[0]["what"]
    strong = [_review(tags=["floor_too_strong"], ts=i) for i in range(5)] + [_review(kind="ring", ts=9)]
    assert [x["value"] for x in learn.propose(strong, CFG)] == [0.85]
    mixed = weak[:3] + [_review(tags=["floor_too_strong"], ts=i) for i in range(3)]
    assert learn.propose(mixed, CFG) == [], "marked both ways: no change"


def _touch(marks=(), clicks=(), saved=True):
    return {"type": "touchup", "file": "x", "saved": saved, "marks": [{"fixed": f, "tint": 1.4} for f in marks],
            "clicks": [{"result": r, "marked": m} for r, m in clicks]}


def test_reflection_outlines_learn_from_what_sanal_fixes():
    hit, miss, undo = ("fixed", True), ("fixed", False), ("undo", None)
    # He fixes every outline, and finds two more himself on each photo: outline more.
    found_more = [_touch([True], [hit, miss, miss]) for _ in range(5)]
    assert learn.propose_finder(found_more[:4], CFG) == [], "too few photos yet"
    p = learn.propose_finder(found_more, CFG)
    assert [(x["path"], x["current"], x["value"]) for x in p] == [(["touchup", "find", "dark_below"], 0.9, 0.95)]
    assert "5 of the 5 outlines you fixed, 10 reflections you found yourself" in p[0]["evidence"]

    # A fix he undid, or a session he cancelled, is not a reflection the tool missed.
    c = learn.finder_counts([_touch([], [miss, undo]), _touch([], [miss], saved=False), _touch([True], [hit])], CFG)
    assert c == {"photos": 3, "shown": 1, "fixed": 1, "missed": 0}

    # He leaves most outlines alone: outline fewer.
    ignored = [_touch([False, False, True]) for _ in range(5)] + [_touch([False, False]) for _ in range(3)]
    assert [x["value"] for x in learn.propose_finder(ignored, CFG)] == [0.85]
    # Mostly right and nothing missed: no change.
    assert learn.propose_finder([_touch([True, True]) for _ in range(8)], CFG) == []
    s = learn.summary([], CFG, found_more)
    assert s["finder"]["missed"] == 10 and [x["id"] for x in s["proposals"]] == ["finder:all"]
