"""0.17.0 Settings tools: clear the work data (never what the tool has learned), find and remove older copies of the tool, check
the system, and clear the results board. None of these may touch his own folders, the running copy or what was learned."""

import json
import plistlib
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from app import maintenance  # noqa: E402
from pipeline.state import JobStateDB  # noqa: E402
from tests.test_eyes_and_marks import _api  # noqa: E402


def _w(p: Path, text: str = "x") -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def _home(tmp_path):
    """A fake app folder with work data and learned data in it, and his own photo folders beside it."""
    sup = tmp_path / "ParakkatImageEditor"
    f = {k: str(sup / k) for k in ("vault", "held", "exceptions", "reviews", "databank", "library_raw", "library_final")}
    f["logs"] = str(sup / "logs")
    f["incoming_raw"], f["output_root"] = str(tmp_path / "Photos to edit"), str(tmp_path / "Finished")
    for k in ("vault", "held", "exceptions"):
        _w(Path(f[k]) / "a" / "photo.jpg", "w" * 100)
    for k in ("reviews", "databank", "library_raw", "library_final"):
        _w(Path(f[k]) / "keep.json", "learned")
    _w(Path(f["incoming_raw"]) / "his-photo.jpg", "his")
    _w(Path(f["output_root"]) / "his-final.jpg", "his")
    log = Path(f["logs"]) / "feedback_log.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("\n".join(json.dumps(x) for x in ({"type": "touchup", "n": 1}, {"type": "exception", "n": 2}, {"type": "review", "n": 3},
                                                      {"type": "feedback", "n": 4}, {"type": "error", "n": 5})) + "\nnot json\n")
    db = JobStateDB(tmp_path / "jobs.db")
    for i in range(3):
        db.enqueue_if_new(str(tmp_path / f"p{i}.jpg"))
    return sup, f, db


def test_clear_work_empties_the_work_and_keeps_everything_learned_and_his_own_photos(tmp_path):
    sup, f, db = _home(tmp_path)
    seen = maintenance.storage_info(f, db, tmp_path / "none.json")
    assert seen["work_bytes"] > 300 and seen["jobs"]["waiting"] == 3
    r = maintenance.clear_work(f, db, sup)
    assert r["jobs"] == 3 and r["freed"] > 300 and r["skipped"] == []
    for k in ("vault", "held", "exceptions"):
        assert list(Path(f[k]).iterdir()) == []  # emptied, the folder itself stays
    for k in ("reviews", "databank", "library_raw", "library_final"):
        assert (Path(f[k]) / "keep.json").read_text() == "learned"
    assert (Path(f["incoming_raw"]) / "his-photo.jpg").exists() and (Path(f["output_root"]) / "his-final.jpg").exists()
    kept = [json.loads(x)["type"] for x in (Path(f["logs"]) / "feedback_log.jsonl").read_text().splitlines()]
    assert kept == ["touchup", "review", "feedback"]  # his reflection clicks, reviews and notes
    assert db.counts().get("pending", 0) == 0
    assert maintenance.clear_work(f, db, sup)["freed"] == 0  # nothing left: clearing twice is harmless


def test_clear_work_never_empties_a_folder_outside_the_app_folder(tmp_path):
    sup, f, db = _home(tmp_path)
    f["vault"] = str(tmp_path / "Photos to edit")  # he pointed a setting at his own folder
    r = maintenance.clear_work(f, db, sup)
    assert r["skipped"] == ["vault"]
    assert (Path(f["vault"]) / "his-photo.jpg").exists()


def test_old_copies_are_found_listed_with_versions_and_the_running_copy_data_and_source_are_left_out(tmp_path):
    sup = tmp_path / "ParakkatImageEditor"
    _w(sup / "ParakkatImageEditor-0.1.0.zip")  # inside the data folder: never listed
    d = tmp_path / "Downloads"

    def app(path: Path, ver: str):
        (path / "Contents").mkdir(parents=True)
        (path / "Contents" / "Info.plist").write_bytes(plistlib.dumps({"CFBundleShortVersionString": ver}))
        _w(path / "Contents" / "MacOS" / "x", "y" * 50)
    app(d / "Parakkat Image Editor.app", "0.15.0")
    app(d / "old" / "release" / "Parakkat Image Editor 0.9.0" / "Parakkat Image Editor.app", "0.9.0")
    app(d / "Other Thing.app", "9.9.9")
    _w(d / "ParakkatImageEditor-0.12.0-macOS.zip", "z" * 20)
    _w(d / "notes.zip")
    _w(d / "parakkat-image-editor" / "src" / "main.py")  # a source checkout: not a copy to remove
    _w(d / ".hidden" / "Parakkat Image Editor.app" / "Contents" / "Info.plist")
    got = maintenance.find_old_copies("0.17.0", roots=[d, sup.parent], app_support=sup)
    by = {Path(c["path"]).name: c for c in got}
    assert set(by) == {"Parakkat Image Editor.app", "Parakkat Image Editor 0.9.0", "ParakkatImageEditor-0.12.0-macOS.zip"}, set(by)
    assert by["Parakkat Image Editor.app"]["version"] == "0.15.0" and by["Parakkat Image Editor.app"]["older"]
    assert by["Parakkat Image Editor 0.9.0"]["kind"] == "folder" and by["ParakkatImageEditor-0.12.0-macOS.zip"]["kind"] == "zip"
    assert all(c["bytes"] > 0 for c in got) and not any(c["newer"] or c["same"] for c in got)
    # a copy newer than this one is listed, marked newer, never as older
    app(d / "Parakkat Image Editor 0.18.0.app", "0.18.0")
    assert [c for c in maintenance.find_old_copies("0.17.0", roots=[d], app_support=sup) if c["version"] == "0.18.0"][0]["newer"]


def test_only_copies_a_fresh_scan_finds_can_be_moved_to_the_trash(tmp_path, monkeypatch):
    sup = tmp_path / "ParakkatImageEditor"
    d = tmp_path / "Downloads"
    zipf = _w(d / "ParakkatImageEditor-0.12.0-macOS.zip")
    mine = _w(tmp_path / "his-photo.jpg")
    data = _w(sup / "reviews" / "keep.json")
    moved = []

    def fake(p):
        moved.append(p)
        Path(p).unlink()
        return True, ""
    monkeypatch.setattr(maintenance, "to_trash", fake)
    r = maintenance.trash_copies([str(zipf), str(mine), str(data), str(tmp_path / "nothing")], "0.17.0", roots=[d], app_support=sup)
    assert r["done"] == [str(zipf.resolve())] and len(r["failed"]) == 3
    assert moved == [str(zipf.resolve())] and mine.exists() and data.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="the Recycle Bin is a Windows thing; the Mac path is checked on the Mac")
def test_to_trash_really_uses_the_recycle_bin_on_windows(tmp_path):
    f = _w(tmp_path / "ParakkatImageEditor-0.1.0.zip", "bin")
    ok, why = maintenance.to_trash(str(f))
    assert ok and not f.exists(), why
    d = tmp_path / "ParakkatImageEditor 0.1.0"
    _w(d / "inner.txt")
    ok, why = maintenance.to_trash(str(d))
    assert ok and not d.exists(), why
    assert maintenance.to_trash(str(f))[0] is False  # already gone: a plain answer, no crash


def test_system_check_lists_every_part_offline_and_names_what_cannot_be_written(tmp_path):
    f = {"incoming_raw": str(tmp_path / "in"), "output_root": str(tmp_path / "out"), "vault": str(tmp_path / "vault")}
    r = maintenance.system_check(f, online=False)
    ids = [x["id"] for x in r["rows"]]
    assert {"python", "cv2", "numpy", "skimage", "rawpy", "webview", "system", "incoming_raw", "output_root", "vault", "disk"} <= set(ids)
    assert all(x["status"] in ("ok", "warn", "fail", "info") and x["detail"] for x in r["rows"])
    assert r["worst"] in ("ok", "warn") and next(x for x in r["rows"] if x["id"] == "numpy")["status"] == "ok"
    blocker = _w(tmp_path / "file-not-folder")
    f["vault"] = str(blocker / "sub")  # a place that cannot be a folder
    bad = maintenance.system_check(f, online=False)
    assert next(x for x in bad["rows"] if x["id"] == "vault")["status"] == "fail" and bad["worst"] == "fail"


def test_newer_version_is_reported_but_never_installed(monkeypatch, tmp_path):
    monkeypatch.setattr(maintenance, "pypi_latest", lambda dist, timeout=4.0: "99.0.0")
    f = {"incoming_raw": str(tmp_path / "in"), "output_root": str(tmp_path / "out"), "vault": str(tmp_path / "vault")}
    rows = {x["id"]: x for x in maintenance.system_check(f)["rows"]}
    assert rows["numpy"]["status"] == "info" and "99.0.0" in rows["numpy"]["detail"] and "only with a new version of the app" in rows["numpy"]["detail"]


def test_clear_queue_clears_only_the_board_and_the_history_count_grows(tmp_path, monkeypatch):
    from app import main
    api, folders = _api(tmp_path)
    monkeypatch.setattr(main, "CONFIG_LOCAL", tmp_path / "settings.local.json")
    api._reload = lambda: setattr(api, "cfg", main._deep_merge(api.cfg, json.loads((tmp_path / "settings.local.json").read_text())))
    for i in range(3):
        p = str(tmp_path / "in" / f"{i}.jpg")
        api.db.enqueue_if_new(p)
        api.db.mark_done(p, f"SKU{i}", json.dumps({"exports": [str(tmp_path / f"{i}.webp")]}))
    stuck = str(tmp_path / "in" / "stuck.jpg")
    api.db.enqueue_if_new(stuck)
    api.db.mark_exception(stuck, None, "Couldn't tell where the piece is")
    first = api.list_jobs()
    assert len(first["recent"]) == 3 and first["history"] == 0 and len(first["needs_eyes"]) == 1
    r = api.clear_queue()
    assert r == {"ok": True, "needs": 1}  # the photo that needs him is not cleared
    time.sleep(0.02)
    after = api.list_jobs()
    assert after["recent"] == [] and after["history"] == 3 and len(after["needs_eyes"]) == 1
    assert api.db.counts()["done"] == 3  # nothing was deleted: only the board
    p = str(tmp_path / "in" / "new.jpg")
    api.db.enqueue_if_new(p)
    api.db.mark_done(p, "SKUN", json.dumps({"exports": []}))
    assert [j["name"] for j in api.list_jobs()["recent"]] == ["new.jpg"]  # the next batch shows alone
