"""0.12.0: the tool learns which black patches Sanal removes (and which he leaves) from what he does in the
Fix-reflections pop-up, and is trusted only as far as replaying his own decisions shows it would have been right."""

import copy
import json
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from calibration import learn, reflection_model  # noqa: E402

CFG = json.loads((ROOT / "config" / "settings.default.json").read_text())


def _mark(rng, removed, manual=False, cx=None, cy=None, base=None):
    """One logged outline. Removed ones are dark, gold-tinted, ringed by lit metal; left ones are the opposite."""
    f = ({"width": 0.012, "core_L": 5.0, "tint": 1.4, "neutral": 0.03, "outline": 0.85, "lit_ring": 0.9, "area": 0.0012,
          "rel_dark": 0.09, "elong": 0.4} if removed else
         {"width": 0.006, "core_L": 30.0, "tint": 0.2, "neutral": 0.7, "outline": 0.15, "lit_ring": 0.25, "area": 0.0004,
          "rel_dark": 0.5, "elong": 0.8})
    f = dict(base or f)
    for k in f:
        f[k] = f[k] * (1 + 0.05 * rng.standard_normal())
    f["cx"] = round(float(rng.uniform(0.2, 0.8) if cx is None else cx), 3)
    f["cy"] = round(float(rng.uniform(0.2, 0.8) if cy is None else cy), 3)
    return {"x": f["cx"], "y": f["cy"], "fixed": bool(removed), "manual": manual, "p": None, "pre": False, **f}


def _log(n_removed, n_left, seed=0, base=None):
    """n photos of different designs, each with outlines removed and outlines left, oldest first."""
    rng = np.random.default_rng(seed)
    out = []
    flags = [True] * n_removed + [False] * n_left
    rng.shuffle(flags)
    for i, removed in enumerate(flags):
        out.append({"type": "touchup", "ts": 1000 + i, "file": f"RAW PD{i:03d}-0{i % 7}_1.png", "saved": True, "clicks": [],
                    "marks": [_mark(rng, removed, base=base if removed else None)]})
    return out


def _write(logs, touchups):
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "feedback_log.jsonl").write_text("\n".join(json.dumps(t) for t in touchups) + "\n", encoding="utf-8")


def test_design_is_the_name_without_prefix_view_and_edited():
    d = reflection_model.design_of
    assert d("RAW PIDRMG116-053_3.webp") == "PIDRMG116-053"
    assert d("C:/x/RAW PGB27-22-091_1 edited.png") == "PGB27-22-091"
    assert d("PGB27-22-091_2.jpg") == "PGB27-22-091"


def test_only_saved_checks_with_measurements_become_examples_oldest_first():
    rng = np.random.default_rng(1)
    old = {"type": "touchup", "ts": 1, "file": "RAW A1_1.png", "saved": True, "marks": [_mark(rng, True, manual=True)]}
    new = {"type": "touchup", "ts": 9, "file": "RAW B2_1.png", "saved": True, "marks": [_mark(rng, False)]}
    closed = {"type": "touchup", "ts": 5, "file": "RAW C3_1.png", "saved": False, "marks": [_mark(rng, True)]}
    bare = {"type": "touchup", "ts": 6, "file": "RAW D4_1.png", "saved": True, "marks": [{"x": 0.5, "y": 0.5, "fixed": True}]}
    ex = reflection_model.examples_from_logs([new, closed, bare, {"type": "review"}, old])
    assert [(e["design"], e["y"], e["manual"]) for e in ex] == [("A1", 1, True), ("B2", 0, False)]
    assert all(e["user"] for e in ex) and set(ex[0]["f"]) == set(reflection_model.KEYS)


def test_the_same_patch_on_the_same_design_outranks_the_model():
    rng = np.random.default_rng(2)
    f = _mark(rng, True, cx=0.5, cy=0.5)
    seen = [{"design": "PX1", "photo": "a", "f": f, "y": 1, "manual": False, "user": True}]
    p, why = reflection_model.predict(None, seen, "PX1", dict(f, cx=0.52, cy=0.49))
    assert p >= 0.97 and "removed this same patch" in why
    seen[0]["y"] = 0
    p, why = reflection_model.predict(None, seen, "PX1", dict(f, cx=0.52, cy=0.49))
    assert p <= 0.1 and "left this same patch" in why
    for design, cx in (("PX2", 0.5), ("PX1", 0.8)):  # another design, or another place: no memory
        assert reflection_model.predict(None, seen, design, dict(f, cx=cx))[0] == 0.0
    start = [dict(e, user=False) for e in seen]
    assert reflection_model.predict(None, start, "PX1", f)[0] == 0.0, "the starting rows are not his memory"


def test_the_model_tells_the_two_kinds_apart_and_needs_both_to_learn():
    ex = reflection_model.examples_from_logs(_log(20, 20))
    model = reflection_model.fit(ex, CFG)
    rng = np.random.default_rng(9)
    assert reflection_model._prob(model, _mark(rng, True)) > 0.8
    assert reflection_model._prob(model, _mark(rng, False)) < 0.2
    assert reflection_model.fit([e for e in ex if e["y"]], CFG) is None, "one kind only: nothing to learn"
    assert reflection_model._prob(None, ex[0]["f"]) == 0.0


def test_nothing_is_trusted_until_his_own_decisions_prove_it(tmp_path):
    want = copy.deepcopy(CFG)
    want["learning"]["reflections"]["mode"] = "auto"
    ev = reflection_model.evidence([], want)
    assert not ev["pick"]["ready"] and not ev["auto"]["ready"] and ev["mode_now"] == "suggest"
    assert ev["outlines"] == 0 and ev["starting_rows"] == len(reflection_model.reflection_prior.ROWS)

    some = reflection_model.evidence(_log(12, 12), want)  # enough to earn picking, not yet finishing alone
    assert some["pick"]["ready"] and not some["auto"]["ready"] and some["mode_now"] == "pick"
    assert some["pick"]["precision"] >= want["learning"]["reflections"]["gate_pick"]["precision"]

    lots = reflection_model.evidence(_log(45, 45), want)
    assert lots["auto"]["ready"] and lots["mode_now"] == "auto"
    asked = copy.deepcopy(want)
    asked["learning"]["reflections"]["mode"] = "suggest"
    assert reflection_model.mode_now(lots, asked) == "suggest", "it never goes further than he chose"
    asked["learning"]["reflections"]["mode"] = "pick"
    assert reflection_model.mode_now(lots, asked) == "pick"


def test_outlines_he_pointed_at_himself_do_not_count_towards_trust():
    rng = np.random.default_rng(3)
    pointed = [{"type": "touchup", "ts": 2000 + i, "file": f"RAW PM{i}-01_1.png", "saved": True, "clicks": [],
                "marks": [_mark(rng, True, manual=True)]} for i in range(60)]
    ev = reflection_model.evidence(_log(4, 4) + pointed, CFG)
    assert ev["pointed"] == 60 and ev["removed"] == 64
    assert ev["pick"]["n"] <= 8 and not ev["auto"]["ready"], "precision is only about outlines the tool itself showed"


def test_the_learning_tab_offers_each_step_only_when_earned(tmp_path):
    cfg = copy.deepcopy(CFG)
    lots = reflection_model.evidence(_log(45, 45), cfg)
    got = learn.propose_reflections(lots, cfg)
    assert [p["id"] for p in got] == ["reflections:pick", "reflections:auto"]
    assert got[0]["path"] == ["learning", "reflections", "mode"] and got[0]["value"] == "pick" and "Replaying" in got[0]["evidence"]
    cfg["learning"]["reflections"]["mode"] = "pick"
    assert [p["id"] for p in learn.propose_reflections(lots, cfg)] == ["reflections:auto"]
    cfg["learning"]["reflections"]["mode"] = "auto"
    assert learn.propose_reflections(lots, cfg) == []
    assert learn.propose_reflections(reflection_model.evidence([], CFG), CFG) == [], "nothing earned, nothing offered"
    s = learn.summary([], CFG, _log(12, 12))
    assert s["reflections"]["outlines"] == 24 and any(p["id"] == "reflections:pick" for p in s["proposals"])


def test_the_finder_counts_ignore_blacks_he_pointed_at():
    rng = np.random.default_rng(4)
    t = {"type": "touchup", "ts": 1, "file": "RAW Q1_1.png", "saved": True, "clicks": [],
         "marks": [_mark(rng, True), _mark(rng, False), _mark(rng, True, manual=True)]}
    c = learn.finder_counts([t], CFG)
    assert (c["shown"], c["fixed"]) == (2, 1), "the one he painted himself is not an outline the tool showed"


def _hold(tmp_path, name, cfg, logs):
    from pipeline.queue import process_one
    from tests.test_engine_end_to_end import _gold_with_reflection

    img, *_ = _gold_with_reflection()
    folder = tmp_path / "in"
    folder.mkdir(exist_ok=True)
    raw = folder / name
    cv2.imwrite(str(raw), cv2.copyMakeBorder(img, 150, 150, 350, 350, cv2.BORDER_CONSTANT, value=0))
    folders = {"catalogue_masters": str(tmp_path / "none"), "incoming_raw": str(folder), "logs": str(logs),
               "held": str(tmp_path / "held")}
    return raw, process_one(raw, cfg, folders, hold=True)


def test_a_photo_is_finished_without_waiting_only_when_the_tool_has_earned_it(tmp_path):
    from pipeline import held

    cfg = copy.deepcopy(CFG)
    cfg["learning"]["reflections"]["mode"] = "auto"
    logs = tmp_path / "logs"
    raw, res = _hold(tmp_path, "RAW PGB27-22-091_1.png", cfg, logs)
    assert res["status"] == "review" and res["reflections_to_check"] == 1, "with nothing learned it waits for his check"
    assert res["reflections_removed_auto"] == 0
    f = held.load(tmp_path / "held", raw)[3][0]["features"]

    base = {k: f[k] for k in f if k not in ("cx", "cy")}  # patches like the one the finder just outlined: he removes them
    thin = _log(3, 3, base=base)
    _write(logs, thin)
    raw2, res = _hold(tmp_path, "RAW PGB27-22-091_2.png", cfg, logs)
    assert res["status"] == "review", "a few examples are not enough to skip his check"

    _write(logs, _log(60, 60, base=base))
    ev = reflection_model.evidence(reflection_model.read_touchups(logs), cfg)
    assert ev["auto"]["ready"], ev["auto"]
    raw3, res = _hold(tmp_path, "RAW PGB27-22-091_3.png", cfg, logs)
    assert res["status"] == "done" and res["reflections_removed_auto"] == 1 and res["reflections_to_check"] == 0
    assert res["exports"] and all(Path(p).exists() for p in res["exports"]), "finished and exported with no check"
    assert held.load(tmp_path / "held", raw3) is None, "nothing is kept waiting"

    cfg["learning"]["reflections"]["mode"] = "pick"  # he only allowed picking for him: still waits for his say
    raw4, res = _hold(tmp_path, "RAW PGB27-22-091_4.png", cfg, logs)
    assert res["status"] == "review" and res["reflections_removed_auto"] == 0
