"""0.12.1: the page always gets an answer; Needs-your-eyes photos can be marked up, given feedback and his own
version; and what he outlines as the piece is used the next time the photo is tried."""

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


def _strict(x):
    """What pywebview does to every answer: a bare json.dumps (no NaN allowed through a strict reader)."""
    return json.loads(json.dumps(x, allow_nan=False))


def _ring(bg=0, seed=4):
    rng = np.random.default_rng(seed)
    img = np.full((1100, 1500, 3), bg, np.uint8)
    cv2.ellipse(img, (750, 520), (170, 260), 0, 0, 360, (40, 170, 215), 60)
    for _ in range(500):  # engraving, so keypoints have something to grip
        a = rng.uniform(0, 2 * np.pi)
        x, y = int(750 + 170 * np.cos(a) + rng.integers(-22, 22)), int(520 + 260 * np.sin(a) + rng.integers(-22, 22))
        cv2.circle(img, (x, y), int(rng.integers(2, 6)), (20, 90, 120), -1)
    return img


def _api(tmp_path, monkeypatch=None):
    """An Api on a real job database and real folders (no window)."""
    from app.main import Api
    from pipeline.state import JobStateDB
    folders = {"catalogue_masters": str(tmp_path / "none"), "incoming_raw": str(tmp_path / "in"), "logs": str(tmp_path / "logs"),
               "reviews": str(tmp_path / "reviews"), "exceptions": str(tmp_path / "exc"), "held": str(tmp_path / "held"),
               "library_raw": str(tmp_path / "lib_raw"), "library_final": str(tmp_path / "lib_final")}
    (tmp_path / "in").mkdir(exist_ok=True)
    api = Api.__new__(Api)
    api.cfg, api.folders, api.db, api._thumbs, api.window, api._touch, api._eyes = (
        json.loads(json.dumps(CFG)), folders, JobStateDB(tmp_path / "jobs.db"), {}, None, None, None)
    return api, folders


def _stopped(api, raw, reason="Couldn't tell where the piece is"):
    api.db.enqueue_if_new(str(raw))
    api.db.mark_exception(str(raw), None, reason)


# ---------------- the page always gets an answer ----------------
def test_everything_sent_to_the_page_is_plain_and_a_failure_becomes_a_message(tmp_path):
    from app.main import Api, _plain
    got = _plain({"a": np.float32(0.5), "b": np.int64(3), "c": {1, 2}, "d": float("nan"), "e": [np.bool_(True), (1, 2)],
                  "f": Path("x/y"), 3: np.array([1.0, np.inf])})
    assert got == {"a": 0.5, "b": 3, "c": [1, 2], "d": None, "e": [True, [1, 2]], "f": str(Path("x/y")), "3": [1.0, None]}
    _strict(got)

    class _Broken(Api):
        def __init__(self):
            self.folders = {"logs": str(tmp_path / "logs")}

        def thing(self):
            raise KeyError("nope")
    from app.main import _guard
    out = _guard(_Broken.thing)(_Broken())
    assert out["ok"] is False and "KeyError" in out["why"] and "Send log" in out["why"]
    logged = [json.loads(x) for x in (tmp_path / "logs" / "feedback_log.jsonl").read_text().splitlines()]
    assert logged[-1]["type"] == "error" and logged[-1]["where"] == "thing"
    public = [n for n, f in vars(Api).items() if callable(f) and not n.startswith("_")]
    assert public and all(hasattr(getattr(Api, n), "__wrapped__") for n in public), "every call from the page is guarded"


def test_a_photo_whose_original_is_gone_says_so_and_never_opens_blank(tmp_path):
    api, folders = _api(tmp_path)
    raw = tmp_path / "in" / "RAW PSR306W-12-021_1.png"
    api.db.enqueue_if_new(str(raw))
    api.db.mark_done(str(raw), "PSR306W-12-021", json.dumps({"exports": [], "reflections_to_check": 1}))
    out = api.touchup_open(str(raw))
    assert out["ok"] is False and "original" in out["why"] and "RAW PSR306W-12-021_1.png" in out["why"]
    assert out["can_relink"] is True, "the page offers Find the original"
    assert api.touchup_open(str(tmp_path / "unknown.png"))["ok"] is False


def test_a_stopped_photo_is_found_from_its_copy_in_needs_your_eyes(tmp_path):
    api, folders = _api(tmp_path)
    raw = tmp_path / "in" / "RAW A1_1.png"
    exc = Path(folders["exceptions"])
    exc.mkdir()
    cv2.imwrite(str(exc / raw.name), _ring())  # only the copy is left: the original was moved away
    _stopped(api, raw)
    assert api._file(str(raw), "raw") == exc / raw.name
    assert api.eyes_open(str(raw))["ok"]
    raw.parent.mkdir(exist_ok=True)
    cv2.imwrite(str(raw), _ring())
    assert api._file(str(raw), "raw") == raw, "the original wins when it is there"


# ---------------- marks ----------------
def test_marks_are_cleaned_drawn_and_only_where_painted():
    good = {"label": "piece", "r": 0.02, "pts": [[0.3, 0.3], [0.5, 0.5]]}
    clean = learn.clean_regions([good, {"label": "nonsense", "r": 0.02, "pts": [[0, 0]]}, {"label": "keep", "pts": [[0, 0]]},
                                 {"label": "problem", "r": 9, "pts": [[-1, 2], ["a", "b"][:0] or [0.5, 0.5]]}, "junk", None,
                                 {"label": "keep", "r": 0.01, "pts": []}])
    assert [g["label"] for g in clean] == ["piece", "problem"], "only well-formed strokes with a known label stay"
    assert clean[1]["r"] == 0.2 and clean[1]["pts"][0] == [0.0, 1.0], "size and points are kept inside the photo"
    img = np.full((200, 300, 3), 128, np.uint8)
    m = learn.region_mask(clean, img.shape[:2], "piece")
    assert m[60, 90] == 255 and m[100, 150] == 255 and m[190, 10] == 0 and learn.region_mask(clean, img.shape[:2], "keep").sum() == 0
    shown = learn.render_highlights(img, clean)
    assert (shown[60, 90] != 128).any() and (shown[190, 290] == 128).all(), "tinted under the strokes, untouched elsewhere"


def test_the_marking_window_saves_in_the_photos_own_shares_and_reopens_where_it_was(tmp_path):
    api, folders = _api(tmp_path)
    raw = tmp_path / "in" / "RAW PSR306W-12-021_1.png"
    cv2.imwrite(str(raw), _ring())  # 1500 x 1100: shown on a square with grey bands above and below
    _stopped(api, raw, "Couldn't tell where the piece is")
    o = api.eyes_open(str(raw))
    _strict(o)
    assert o["ok"] and o["which"] == "raw" and o["strokes"] == [] and o["image"].startswith("data:image/jpeg")
    bx0, by0, bx1, by1 = o["box"]
    assert (bx0, bx1) == (0.0, 1.0) and abs((by1 - by0) - 1100 / 1500) < 0.01, "the picture sits centred in the square"
    assert o["reason"] == "Couldn't tell where the piece is" and "piece_missed" in o["tags"] and "piece" in o["labels"]

    r = api.eyes_region(0.25, 0.25, 0.75, 0.75, 800)
    assert r["ok"] and r["image"].startswith("data:image/jpeg") and r["box"] == [0.25, 0.25, 0.75, 0.75]
    assert api.eyes_region(0.5, 0.5, 0.51, 0.51)["ok"] is False, "a sliver is refused rather than a blank picture"

    cx, cy = 0.5, (by0 + by1) / 2  # the middle of the photo, in shares of the square
    saved = api.eyes_save([{"label": "piece", "r": 0.03, "pts": [[cx - 0.1, cy], [cx + 0.1, cy]]},
                           {"label": "problem", "r": 0.02, "pts": [[cx, by0 + 0.01]]}, {"label": "bad"}],
                          ["piece_missed", "not_a_tag"], " the whole ring ")
    _strict(saved)
    assert saved == {"ok": True, "marks": {"piece": 1, "problem": 1}, "piece": True, "reedit": True, "will_use": []}
    rv = learn.load(Path(folders["reviews"]), raw)
    assert rv["verdict"] == "needs_work" and rv["tags"] == ["piece_missed"] and rv["note"] == "the whole ring"
    assert rv["regions_on"] == "raw" and rv["stopped"] == "Couldn't tell where the piece is" and "tool" not in rv
    piece = next(g for g in rv["regions"] if g["label"] == "piece")
    assert abs(piece["pts"][0][0] - 0.4) < 0.002 and abs(piece["pts"][0][1] - 0.5) < 0.002, "shares of the photo, not of the square"
    assert abs(piece["r"] - 0.03) < 0.002
    prob = next(g for g in rv["regions"] if g["label"] == "problem")
    assert abs(prob["pts"][0][1] - 0.0) < 0.02, "the top of the photo is 0, not the top of the grey band"
    d = learn.review_dir(Path(folders["reviews"]), raw)
    assert (d / "highlights.jpg").exists() and (d / "raw.png").exists() and not list(d.glob("tool.*"))
    assert 0 <= rv["piece_overlap"] <= 1

    again = api.eyes_open(str(raw))
    assert again["tags_on"] == ["piece_missed"] and again["note"] == "the whole ring"
    p2 = next(g for g in again["strokes"] if g["label"] == "piece")
    assert abs(p2["pts"][0][0] - (cx - 0.1)) < 0.003 and abs(p2["pts"][0][1] - cy) < 0.003 and abs(p2["r"] - 0.03) < 0.002

    api.eyes_save([], ["wrong_crop"], "")
    assert learn.load(Path(folders["reviews"]), raw)["regions"] == [], "taking every mark off clears them"
    jobs = api.list_jobs()["needs_eyes"]
    assert jobs[0]["marks"] == 0 and jobs[0]["mine"] is False and jobs[0]["review"] == "needs_work"
    _strict(jobs)


def test_marking_a_finished_photo_paints_on_the_tools_result(tmp_path):
    from pipeline.queue import process_one
    api, folders = _api(tmp_path)
    raw = tmp_path / "in" / "RAW PSR306W-12-021_1.png"
    cv2.imwrite(str(raw), _ring())
    res = process_one(raw, api.cfg, folders)
    assert res["status"] == "done"
    api.db.enqueue_if_new(str(raw))
    api.db.mark_done(str(raw), res["sku"], json.dumps(res))
    o = api.eyes_open(str(raw), "finished")
    assert o["ok"] and o["which"] == "finished" and o["box"] == [0.0, 0.0, 1.0, 1.0], "a square photo needs no bands"
    out = api.eyes_save([{"label": "problem", "r": 0.02, "pts": [[0.5, 0.5]]}], ["too_big"], "")
    assert out["ok"] and out["marks"] == {"problem": 1}
    rv = learn.load(Path(folders["reviews"]), raw)
    assert rv["regions_on"] == "finished" and rv["tool"]["fill"] and rv["tags"] == ["too_big"]
    assert (learn.review_dir(Path(folders["reviews"]), raw) / "tool.webp").exists()
    assert api.eyes_open(str(raw), "finished")["strokes"][0]["label"] == "problem"
    assert api.eyes_open(str(raw), "raw")["strokes"] == [], "marks belong to the picture they were painted on"
    assert api.list_jobs()["recent"][0]["marks"] == 1
    assert api.eyes_save([], [], "")["ok"], "closing with nothing marked is fine"
    assert api.eyes_open(str(tmp_path / "nowhere.png"))["ok"] is False
    api._eyes = None
    assert api.eyes_save([], [], "") == {"ok": False, "why": "Open a photo first."}
    assert api.eyes_region(0, 0, 1, 1) == {"ok": False}


# ---------------- what he marks is learned from ----------------
def _pale_piece():
    """A piece only a little darker than its backdrop: below the tool's threshold, so it stops; found by a looser one."""
    img = np.full((1100, 1500, 3), 240, np.uint8)
    cv2.ellipse(img, (750, 520), (230, 330), 0, 0, 360, (232, 232, 232), -1)
    cv2.ellipse(img, (750, 520), (120, 200), 0, 0, 360, (240, 240, 240), -1)  # an opening
    return img


def test_the_piece_he_outlines_is_used_next_time_the_tool_tries_that_photo(tmp_path):
    from pipeline.queue import process_one
    api, folders = _api(tmp_path)
    raw = tmp_path / "in" / "RAW PSR306W-12-021_1.png"
    cv2.imwrite(str(raw), _pale_piece())
    first = process_one(raw, CFG, folders)
    assert first["status"] == "exception", first

    strokes = [{"label": "piece", "r": 0.03, "pts": [[0.5 - 0.1, 0.47], [0.5, 0.47], [0.5 + 0.1, 0.47]]}]  # a line through the metal
    learn.save_feedback(Path(folders["reviews"]), raw, None, CFG, tags=["piece_missed"], note="", regions=strokes, on="raw",
                        reason=first["reason"], app_version="t")
    again = process_one(raw, CFG, folders)
    assert again["status"] == "done" and again["used_outline"] is True, again
    assert again["exports"] and all(Path(p).exists() for p in again["exports"])
    api.db.enqueue_if_new(str(raw))
    api.db.mark_done(str(raw), again["sku"], json.dumps(again))
    opened = api.touchup_open(str(raw))  # Fix reflections re-renders from the raw: on his outline too, not blank
    assert opened["ok"] and opened["image"].startswith("data:image/jpeg"), opened
    assert api._touch["product"].sum() > 0, "the piece is known to the fix window"

    other = tmp_path / "in" / "RAW PSR306W-12-021_2.png"
    cv2.imwrite(str(other), _pale_piece())
    assert process_one(other, CFG, folders)["status"] == "exception", "only the photo he outlined is helped"
    learn.save_feedback(Path(folders["reviews"]), raw, None, CFG, tags=[], note="", regions=[], on="raw", reason="", app_version="t")
    assert process_one(raw, CFG, folders)["status"] == "exception", "no outline left, no help"


def test_an_outline_is_turned_with_the_photo_when_it_is_straightened():
    raw = np.zeros((1100, 1500, 3), np.uint8)
    box = cv2.boxPoints(((750, 520), (300, 460), 7))  # a piece tilted 7 degrees
    cv2.fillPoly(raw, [box.astype(np.int32)], (40, 170, 215))
    cv2.circle(raw, (150, 150), 60, (40, 170, 215), -1)  # something else that the tool would also see
    hint = np.zeros(raw.shape[:2], np.uint8)
    cv2.fillPoly(hint, [box.astype(np.int32)], 255)
    plain = align.align_and_crop(raw, CFG)
    pointed = align.align_and_crop(raw, CFG, hint=hint)
    assert pointed.pieces == 1 and plain.pieces == 2
    assert abs(pointed.rotation_deg) > 3, "the piece was straightened"
    m = align.subject_mask(pointed.image, CFG)
    ys, xs = np.nonzero(m)
    assert xs.min() > 150 and (xs.max() - xs.min()) < 0.6 * pointed.image.shape[1], "the other blob is not in the result"


def test_his_own_version_of_a_stopped_photo_goes_to_the_library_and_teaches_the_size(tmp_path):
    from pipeline.queue import process_one
    api, folders = _api(tmp_path)
    raw = tmp_path / "in" / "RAW PSR306W-12-021_1.png"
    cv2.imwrite(str(raw), _ring())
    res = process_one(raw, api.cfg, folders)  # to have a picture in the right shape to scale down as "his version"
    tool = cv2.imread(res["exports"][0])
    small = cv2.resize(tool, None, fx=0.8, fy=0.8, interpolation=cv2.INTER_AREA)
    mine = np.zeros_like(tool)
    o = (tool.shape[0] - small.shape[0]) // 2
    mine[o:o + small.shape[0], o:o + small.shape[1]] = small
    cv2.imwrite(str(tmp_path / "mine.jpg"), mine)
    other = tmp_path / "other.png"
    cv2.imwrite(str(other), _ring(seed=99))  # another piece's engraving

    _stopped(api, raw)  # the tool "stopped" on it: no photo of the tool's to compare with
    assert api._attach_version(str(raw), other)["ok"] is False, "a different shot is refused"
    v = api._attach_version(str(raw), tmp_path / "mine.jpg")
    _strict(v)
    assert v["ok"] and v["review"]["sanal"]["fill"] and "tool" not in v["review"] and v["version"].startswith("data:image/jpeg")
    d = learn.review_dir(Path(folders["reviews"]), raw)
    assert (d / "sanal.jpg").exists() and not list(d.glob("tool.*"))
    assert len(list(Path(folders["library_raw"]).glob("*"))) == 1 and len(list(Path(folders["library_final"]).glob("*"))) == 1
    assert Path(next(Path(folders["library_raw"]).glob("*"))).stem == Path(next(Path(folders["library_final"]).glob("*"))).stem, \
        "the pair share a name, which is how the calibration pairs them"
    cards = api.list_jobs()["needs_eyes"]
    assert cards[0]["mine"] is True and cards[0]["review"] == "needs_work"

    # His version alone (no tool photo) counts towards the size of that kind of piece.
    rv = [learn.load(Path(folders["reviews"]), raw)]
    assert learn._target(rv[0], "fill", 0.0) == rv[0]["sanal"]["fill"]
    s = learn.summary(rv, api.cfg)
    assert s["versions"] == 1 and s["pointed"]["stopped"] == 1 and s["pointed"]["photos"] == 0
    more = [dict(rv[0], ts=i) for i in range(5)]
    props = learn.propose(more, api.cfg)
    assert props and props[0]["path"][-1] == "target_fill_ratio" and props[0]["value"] < 0.5, props


def test_learning_tab_counts_what_he_pointed_at():
    reviews = [{"verdict": "needs_work", "regions": [{"label": "piece"}, {"label": "piece"}, {"label": "problem"}],
                "piece_overlap": 0.4, "stopped": "x", "tool": None},
               {"verdict": "needs_work", "regions": [{"label": "keep"}], "piece_overlap": 0.8, "tool": {"fill": 0.5}},
               {"verdict": "good", "tool": {"fill": 0.5}}]
    p = learn.pointed_counts(reviews)
    assert p["photos"] == 2 and p["areas"] == 4 and p["stopped"] == 1 and p["outline_match"] == 0.8
    assert p["by_label"][0] == {"label": learn.REGION_LABELS["piece"], "n": 2}
    assert learn.pointed_counts([])["outline_match"] is None


def test_pywebview_is_not_left_to_walk_the_window_or_the_database(tmp_path, monkeypatch):
    """pywebview looks through every public attribute of the api object for functions to give the page. Left to walk the
    window it went through the browser's whole native object graph (seconds on Windows, the Cocoa objects on a Mac)."""
    from app import main as m
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    api = m.Api.__new__(m.Api)

    class _Window:  # stands in for pywebview's window
        pass
    api.window = m._hidden(_Window())
    api._reload()
    walked = [n for n in dir(api) if not n.startswith("_") and not callable(getattr(api, n))
              and getattr(getattr(api, n), "_serializable", True) and hasattr(getattr(api, n), "__module__")]
    assert walked == [], f"pywebview would walk into: {walked}"
    assert m._hidden(object()) is not None, "an object that takes no attributes is passed through"
