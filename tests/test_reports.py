"""Automatic error reports, the Send log zip, and re-editing a photo with the feedback he gave (0.20.0)."""
from __future__ import annotations

import json
import sys
import time
import zipfile
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import feedback_log  # noqa: E402
from calibration import learn  # noqa: E402
from pipeline.queue import process_one  # noqa: E402
from tests.test_eyes_and_marks import _api, _ring  # noqa: E402
from tests.test_vault_and_errors import _done  # noqa: E402


def _wait_zip(logs: Path):
    for _ in range(100):
        z = sorted((logs / "reports").glob("report_*.zip")) if (logs / "reports").exists() else []
        if z:
            return z[-1]
        time.sleep(0.05)
    raise AssertionError("no report was made")


def test_an_error_makes_a_report_zip_by_itself_and_send_log_clears_the_count(tmp_path):
    logs = tmp_path / "logs"
    feedback_log._last_auto = 0.0
    img = tmp_path / "a.png"
    cv2.imwrite(str(img), _ring())
    feedback_log.log_error(logs, where="editing a.png", error="ValueError('x')", trace="line1", file=str(img))
    z = _wait_zip(logs)
    names = zipfile.ZipFile(z).namelist()
    assert "report.txt" in names and "recent_log.jsonl" in names and any(n.startswith("preview_1_") for n in names)
    assert "editing a.png" in zipfile.ZipFile(z).read("report.txt").decode()
    u = feedback_log.unsent_errors(logs)
    assert u["n"] == 1 and u["latest"] == "editing a.png" and u["zip"]
    feedback_log.mark_sent(logs)
    assert feedback_log.unsent_errors(logs)["n"] == 0
    feedback_log.log_error(logs, where="again", error="e")  # a second error right away: counted, no second zip within a minute
    assert feedback_log.unsent_errors(logs)["n"] == 1


def test_send_log_from_the_edit_tab_packs_the_note_the_photo_and_what_he_did(tmp_path, monkeypatch):
    api, folders, raw, res = _done(tmp_path)
    import app.main as m
    monkeypatch.setattr(m, "_select_in_finder", lambda p: None)
    api.touchup_open(str(raw))
    api._touch["actions"].append({"tool": "heal", "learn": True})
    r = api.send_report("the heal left a smear")
    assert r["ok"] and Path(r["path"]).exists()
    z = zipfile.ZipFile(r["path"])
    txt = z.read("report.txt").decode()
    assert "the heal left a smear" in txt and "heal" in txt and raw.name in txt
    assert sum(n.startswith("preview_") for n in z.namelist()) == 2, "the original and the finished photo, small"
    assert max(max(cv2.imdecode(__import__("numpy").frombuffer(z.read(n), "uint8"), 1).shape[:2]) for n in z.namelist() if n.startswith("preview_")) <= 800
    assert feedback_log.unsent_errors(Path(folders["logs"]))["n"] == 0


def test_a_failing_call_and_a_page_error_both_land_in_the_log_and_the_problem_count(tmp_path):
    api, folders = _api(tmp_path)
    feedback_log._last_auto = time.time()  # no zip needed here
    api.report_error("promise", "x is undefined", "at f (index.html:1)")
    api.eyes_save([], [], "")  # nothing open: a plain answer, not an error
    rows = feedback_log.read_recent(Path(folders["logs"]))
    assert [r["where"] for r in rows if r["type"] == "error"] == ["page: promise"]
    assert api.get_state.__func__ is not None
    assert feedback_log.unsent_errors(Path(folders["logs"]))["n"] == 1
    assert api.dismiss_problems()["ok"] and feedback_log.unsent_errors(Path(folders["logs"]))["n"] == 0


def test_tags_change_this_photos_settings_only_and_cancel_when_both_ways(tmp_path):
    api, folders, raw, res = _done(tmp_path)
    root = Path(folders["reviews"])
    api.eyes_open(str(raw), "finished")
    base = json.loads(json.dumps(api.cfg))
    assert api.eyes_save([], ["too_big", "floor_too_strong"], "")["reedit"] is True
    cfg2, said = learn.photo_cfg(root, raw, api.cfg)
    assert said and any("smaller" in s for s in said) and any("Floor" in s for s in said)
    assert api.cfg == base, "the real settings are untouched"
    assert cfg2["retouch"]["reflection_fade"]["strength"] < base["retouch"]["reflection_fade"]["strength"]
    api.eyes_save([], ["too_big", "too_small"], "")
    assert learn.photo_cfg(root, raw, api.cfg)[1] == [] and learn.has_feedback(root, raw, api.cfg) is False  # both ways cancel: nothing to act on
    assert api.eyes_save([], ["too_big", "too_small"], "")["reedit"] is False
    api.eyes_save([], [], "just a note")
    assert learn.has_feedback(root, raw, api.cfg) is False


def test_the_re_edit_uses_his_feedback_and_says_so_and_a_stop_is_logged_for_vivek(tmp_path):
    api, folders, raw, res = _done(tmp_path)
    before = res["exports"]
    api.eyes_open(str(raw), "finished")
    api.eyes_save([], ["too_big"], "")
    api._paused = True  # (the test Api has no batch thread)
    assert api.retry(str(raw))["ok"] is True
    assert any(r["type"] == "reedit" and r["tags"] == ["too_big"] for r in feedback_log.read_recent(Path(folders["logs"])))
    again = process_one(raw, api.cfg, folders)
    assert again["status"] == "done" and any("smaller" in s for s in again["feedback_used"]), again.get("feedback_used")
    assert again["exports"] and before
    # a re-edit that stops is logged as an error with what it used
    from pipeline import queue
    api.cfg["alignment"]["min_confidence_to_auto_apply"] = 2.0  # nothing can pass
    api.db.retry(str(raw))
    queue._worker_loop(tmp_path / "jobs.db", api.cfg, folders)
    errs = [r for r in feedback_log.read_recent(Path(folders["logs"])) if r["type"] == "error"]
    assert errs and errs[-1]["where"].startswith("re-edit with feedback") and "smaller" in errs[-1]["error"]


def test_old_errors_are_not_pushed_out_by_a_busy_log_and_swallowed_failures_are_reported(tmp_path):
    api, folders = _api(tmp_path)
    logs = Path(folders["logs"])
    feedback_log._last_auto = time.time()
    feedback_log.log_error(logs, where="first", error="e")
    for i in range(600):  # touch-up lines are written all day
        feedback_log.log_touchup(logs, file_path="x", clicks=[])
    assert feedback_log.unsent_errors(logs)["n"] == 1
    # a tool that fails is logged with the tool's name, and the page still gets its plain answer
    api._touch = {"path": str(tmp_path / "a.png"), "stack": [None], "product": __import__("numpy").zeros((20, 20), bool), "marks": [set()],
                  "found": [], "keeps": [], "fixed": [set()], "actions": [], "undos": [], "batch": [], "changed": [True], "clicks": []}
    api._err("touch-up heal", ValueError("boom"), file="a.png")
    assert feedback_log.read_errors(logs)[-1]["where"] == "touch-up heal"
    (tmp_path / "b").mkdir()
    api2, f2 = _api(tmp_path / "b")
    api2._err("self-check", error="engine failed")
    assert feedback_log.read_errors(Path(f2["logs"]))[-1]["error"] == "engine failed"
