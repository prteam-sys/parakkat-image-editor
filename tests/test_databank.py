"""0.14.0: the photo bank. Sanal's RAW, Neuroviz and final photos, in many folders, are joined by name, measured
without being touched, and turned into changes the held-back photos confirm; plus the pack for his Claude."""

import json
import sys
import time
import zipfile
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from calibration import databank  # noqa: E402
from tests.test_eyes_and_marks import _ring  # noqa: E402

CFG = json.loads((ROOT / "config" / "settings.default.json").read_text())


def _tiny(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), np.full((8, 8, 3), 30, np.uint8))


def _snapshot(root: Path):
    return sorted((str(p.relative_to(root)), p.stat().st_size, p.stat().st_mtime_ns) for p in root.rglob("*"))


# ---------------- names ----------------
def test_the_three_sets_are_joined_by_the_sku_and_shot_in_the_name():
    k = lambda n: databank.key_of(n, CFG)  # noqa: E731
    same = ("RAW PGB21-26-091_3.webp", "Raw PGB21-26-091_3.webp", "PGB21-26-091_3.webp", "PGB21-26-091_3 edited.webp",
            "neuroviz-ai_PGB21-26-091_3.webp", "PGB21-26-091__shopify__03.jpg", "RAW PGB21-26-091 3.webp")
    assert {k(n) for n in same} == {("PGB21-26-091", 3)}
    assert k("RAW PIDRMG116-053 2.webp") == ("PIDRMG116-053", 2) and k("PGGBR4-20.5-094_1.webp") == ("PGGBR4-20.5-094", 1)
    # a name that gives no SKU or no shot number is not guessed
    assert [k(n) for n in ("PGB21-26-091.jpg", "IMG_1234.jpg", "IMG_123.jpg", "photo.webp", "neuroviz-ai_9f3a1c.webp")] == [None] * 5


# ---------------- the folders ----------------
def test_many_folders_and_single_files_are_read_and_nothing_is_touched(tmp_path):
    shots = tmp_path / "shots"
    for p in ("raw/2026/a/RAW PSR306W-12-021_1.png", "raw/2026/b/RAW PSR306W-12-021_2.png", "raw/old/RAW PGB21-26-091_1.png",
              "nv/NV PIDRMG116-053.png", "nv/neuroviz-ai_PSR306W-12-021_1.png", "fin/x/PSR306W-12-021_1.png",
              "fin/y/PSR306W-12-021_2.png", "fin2/PGB21-26-091_1.png", "fin2/PGB21-26-091_1 copy.png",
              "fin/x/._PSR306W-12-021_1.png", "fin/x/.hidden/PSR306W-12-021_9.png", "fin/neuroviz-ai_PSR306W-12-021_5.png",
              "loose/PIDRMG116-053_1.png"):
        _tiny(shots / p)
    (shots / "fin/x/notes.txt").write_text("not a photo")
    (shots / "raw/2026/a/IMG_0001.CR2").write_bytes(b"camera raw")
    (shots / "raw/2026/a/IMG_0002.cr2").write_bytes(b"camera raw")
    before = _snapshot(shots)
    bank = tmp_path / "bank"
    databank.add_sources(bank, "raw", [str(shots / "raw/2026"), str(shots / "raw/old"), str(shots / "raw/old")])  # twice: once
    databank.add_sources(bank, "neuroviz", [str(shots / "nv")])
    databank.add_sources(bank, "final", [str(shots / "fin"), str(shots / "fin2"), str(shots / "loose" / "PIDRMG116-053_1.png"), str(tmp_path / "gone")])
    assert len(databank.load_sources(bank)["raw"]) == 2
    cov = databank.scan(bank / "bank.sqlite3", databank.load_sources(bank), CFG)
    assert cov["files"] == {"raw": 3, "neuroviz": 2, "final": 5}  # hidden files, notes and a Neuroviz file in his finals are left out
    assert cov["set_aside_neuroviz_in_finals"] == 1 and cov["missing_sources"] == [str(tmp_path / "gone")]
    assert cov["shots"] == 4 and cov["with_final"] == 4 and cov["all_three"] == 1  # all three: PSR306W-12-021 shot 1
    assert cov["duplicates"] == 0 and cov["unnamed_examples"]["neuroviz"] == ["NV PIDRMG116-053.png"]
    assert cov["unnamed_examples"]["final"] == ["PGB21-26-091_1 copy.png"]
    assert cov["other_types"] == {"raw": [[".cr2", 2]], "final": [[".txt", 1]]} or cov["other_types"] == {"raw": [(".cr2", 2)], "final": [(".txt", 1)]}
    assert _snapshot(shots) == before, "his photos are only read"
    databank.remove_source(bank, "raw", str(shots / "raw/old"))
    assert databank.load_sources(bank)["raw"] == [str(shots / "raw/2026")]


def test_a_held_back_fifth_is_chosen_by_product_not_by_shot():
    skus = [f"PSR306W-12-{i:03d}" for i in range(200)]
    held = [s for s in skus if databank.split_of(s, CFG) == "check"]
    assert 20 < len(held) < 60 and all(databank.split_of(s, CFG) == "check" for s in held)  # about a fifth, always the same ones


# ---------------- measuring ----------------
def _studied(tmp_path, n=2, make_final=True):
    """n synthetic shots: a RAW photo, and his final (the tool's own edit, framed smaller and re-saved)."""
    from pipeline.queue import edit_photo
    for p in ("raw", "fin"):
        (tmp_path / p).mkdir(exist_ok=True)
    for i in range(1, n + 1):
        raw = _ring(seed=3 + i)
        cv2.imwrite(str(tmp_path / "raw" / f"RAW PSR306W-12-021_{i}.png"), raw)
        _, rr, why = edit_photo(raw, f"PSR306W-12-021_{i}.png", CFG)
        assert rr is not None, why
        small = cv2.resize(rr.image, None, fx=0.8, fy=0.8, interpolation=cv2.INTER_AREA)
        mine = np.zeros_like(rr.image)
        o = (rr.image.shape[0] - small.shape[0]) // 2
        mine[o:o + small.shape[0], o:o + small.shape[1]] = small
        if make_final:
            cv2.imwrite(str(tmp_path / "fin" / f"PSR306W-12-021_{i}.png"), mine)
    bank = tmp_path / "bank"
    databank.add_sources(bank, "raw", [str(tmp_path / "raw")])
    databank.add_sources(bank, "final", [str(tmp_path / "fin")])
    db = bank / "bank.sqlite3"
    databank.scan(db, databank.load_sources(bank), CFG)
    return bank, db


def test_a_photo_is_measured_once_and_again_only_when_it_or_the_settings_change(tmp_path, monkeypatch):
    bank, db = _studied(tmp_path)
    runs = {"tool": 0, "look": 0}
    real_tool, real_look = databank._tool, databank._look
    monkeypatch.setattr(databank, "_tool", lambda *a, **k: runs.__setitem__("tool", runs["tool"] + 1) or real_tool(*a, **k))
    monkeypatch.setattr(databank, "_look", lambda *a, **k: runs.__setitem__("look", runs["look"] + 1) or real_look(*a, **k))
    assert databank.study(db, CFG, "raw") == {"measured": 2, "left": 0} and runs == {"tool": 2, "look": 2}
    rep = databank.report(db, CFG, "raw")
    assert rep["studied"] == 2 and rep["tool"]["n"] == 2 and rep["kinds"][0]["kind"] == "ring"
    assert abs(rep["tool"]["fill_gap"] - 0.1) < 0.03, "his version is 20% smaller: the tool is about 0.10 bigger"
    assert databank.study(db, CFG, "raw") == {"measured": 0, "left": 0} and runs == {"tool": 2, "look": 2}, "remembered"
    c2 = json.loads(json.dumps(CFG))
    c2["alignment"]["by_kind"]["ring"]["target_fill_ratio"] = 0.45  # the tool's settings changed
    assert databank.study(db, c2, "raw")["measured"] == 2 and runs == {"tool": 4, "look": 2}, "his finals are not measured again"
    time.sleep(0.02)
    (tmp_path / "fin" / "PSR306W-12-021_1.png").write_bytes((tmp_path / "fin" / "PSR306W-12-021_2.png").read_bytes())  # a final replaced
    databank.scan(db, databank.load_sources(bank), CFG)
    assert databank.study(db, c2, "raw")["measured"] == 1 and runs["look"] == 3
    assert databank.study(db, c2, "raw", limit=1)["left"] == 0
    st = databank.study(db, json.loads(json.dumps(CFG)), "raw", limit=1)  # back to the first settings: one per press
    assert st == {"measured": 1, "left": 1}


def test_a_photo_that_cannot_be_used_is_counted_not_guessed(tmp_path):
    bank, db = _studied(tmp_path, n=1)
    cv2.imwrite(str(tmp_path / "fin" / "PIDRMG116-053_1.png"), np.zeros((300, 300, 3), np.uint8))  # nothing in it
    (tmp_path / "fin" / "PIDRMG116-053_2.png").write_bytes(b"not an image")
    databank.scan(db, databank.load_sources(bank), CFG)
    databank.study(db, CFG, "raw")
    rep = databank.report(db, CFG, "raw")
    assert rep["studied"] == 3 and rep["with_final_look"] == 1 and rep["no_piece"] == 2


# ---------------- what it can change ----------------
def _put(db, sku, shot, fill, floor=10.0, tool_floor=None, which="final"):
    con = databank._connect(db)
    row = {"final": {"which": "final", "stamp": [1, 1], "look": {"fill": fill, "centre": 0.49, "floor": floor}}}
    con.execute("INSERT OR REPLACE INTO rows VALUES(?,?,?)", (sku, shot, json.dumps(row)))
    con.execute("INSERT OR REPLACE INTO files VALUES('final',?,1,1,?,?)", (f"/f/{sku}_{shot}.png", sku, shot))
    con.execute("INSERT OR REPLACE INTO files VALUES('raw',?,1,1,?,?)", (f"/r/{sku}_{shot}.png", sku, shot))
    con.commit()
    con.close()


def test_size_is_proposed_from_his_finals_only_if_the_held_back_products_agree(tmp_path):
    db = tmp_path / "b.sqlite3"
    skus = [f"PSR306W-12-{i:03d}" for i in range(120)]
    assert all(databank.kind_name(s, CFG) == "ring" for s in skus)
    for s in skus:
        _put(db, s, 1, 0.40)  # his rings: 40% of the photo; the tool's rings are 50%
    got = databank.propose(db, CFG, "raw")
    p = next(p for p in got if p["id"] == "bank-fill:ring")
    assert p["value"] == 0.4 and p["current"] == 0.5 and p["path"] == ["alignment", "by_kind", "ring", "target_fill_ratio"]
    assert p["what"].startswith("Rings: smaller") and "held-back" in p["evidence"] and p["source"] == "bank"
    assert not any(p["id"] == "bank-centre:ring" for p in got), "position already matches"
    for s in skus:  # the held-back products say the tool is right: nothing is offered
        if databank.split_of(s, CFG) == "check":
            _put(db, s, 1, 0.50)
    assert [p["id"] for p in databank.propose(db, CFG, "raw")] == []
    few = tmp_path / "few.sqlite3"
    for s in skus[:20]:
        _put(few, s, 1, 0.40)
    assert databank.propose(few, CFG, "raw") == [], "too few finals of that kind"


def test_floor_reflection_is_tried_on_held_back_photos_and_changed_only_if_clearly_closer(tmp_path, monkeypatch):
    cfg = json.loads(json.dumps(CFG))
    cfg["databank"].update(min_trial=5, trial_photos=8, workers=1)
    # a tool whose floor is brighter the higher the strength: floor = 10 x strength
    monkeypatch.setattr(databank, "_tool", lambda path, sku, shot, c: {"look": {"fill": .5, "centre": .49,
                                                                         "floor": 10 * c["retouch"]["reflection_fade"]["strength"]}, "why": ""})
    for his, expect in ((16.0, 1.15), (10.0, 1.0)):
        db = tmp_path / f"t{his}.sqlite3"
        n = 0
        for i in range(400):
            s = f"PSR306W-12-{i:03d}"
            if databank.split_of(s, cfg) == "check" and n < 8:
                _put(db, s, 1, 0.5, floor=his)
                n += 1
        res = databank.trial_shadow(db, cfg, "raw")
        assert res["best"] == expect and res["n"] == 8, res
        shadow = [p for p in databank.propose(db, cfg, "raw") if p["id"] == "bank-shadow:all"]
        assert bool(shadow) == (expect != 1.0)
        if shadow:
            assert shadow[0]["value"] == 1.15 and shadow[0]["what"].startswith("Floor shadow: keep more")
            cfg2 = json.loads(json.dumps(cfg))
            cfg2["retouch"]["reflection_fade"]["strength"] = 1.15  # applied: the old trial no longer counts
            assert not [p for p in databank.propose(db, cfg2, "raw") if p["id"] == "bank-shadow:all"]
    thin = tmp_path / "thin.sqlite3"
    _put(thin, next(s for s in (f"PSR306W-12-{i:03d}" for i in range(99)) if databank.split_of(s, cfg) == "check"), 1, 0.5)
    assert databank.trial_shadow(thin, cfg, "raw") is None, "too few held-back photos to try anything"


# ---------------- Claude ----------------
def test_the_pack_for_claude_and_the_zip_for_vivek(tmp_path):
    bank, db = _studied(tmp_path, n=3)
    databank.study(db, CFG, "raw")
    pack = bank / "pack"
    out = databank.make_pack(db, CFG, pack, "raw")
    assert out["cases"] == 3 and out["sheets"] == 1
    names = sorted(p.name for p in pack.iterdir())
    assert names == ["PROMPT.md", "REPORT.md", "cases.json", "cases_01.jpg"]
    sheet = cv2.imread(str(pack / "cases_01.jpg"))
    assert sheet.shape[1] == 4 * 280 and sheet.shape[0] == 3 * (26 + 22 + 280)
    cases = json.loads((pack / "cases.json").read_text())
    assert [c["case"] for c in cases] == ["C01", "C02", "C03"] and set(cases[0]["files"]) == {"raw", "final"} and cases[0]["tool_minus_final"]
    prompt = (pack / "PROMPT.md").read_text()
    assert "RAW photos" in prompt and "unverified" in prompt and "needs Vivek" in prompt
    assert "3 photos" in (pack / "REPORT.md").read_text() and "Rings" in (pack / "REPORT.md").read_text()
    assert databank.zip_pack(tmp_path / "nothing") is None
    databank.save_notes(bank, "## 1. What Sanal does\nrings are framed small (C01)")
    z = databank.zip_pack(bank)
    assert sorted(zipfile.ZipFile(z).namelist()) == sorted(names + ["claude_notes.md"])
    assert databank.load_notes(bank).startswith("## 1.") and len(list((bank / "notes").glob("*.md"))) == 1
    databank.make_pack(db, CFG, pack, "raw")  # a new pack replaces the old sheets
    assert (pack / "claude_notes.md").exists(), "his saved answer survives a new pack"


# ---------------- the app ----------------
def _api_with_bank(tmp_path, monkeypatch):
    import threading

    import app.main as main
    monkeypatch.setattr(main, "CONFIG_LOCAL", tmp_path / "settings.local.json")  # never the real Mac's settings
    monkeypatch.setattr(main, "_reveal", lambda p: None)
    monkeypatch.setattr(main, "_select_in_finder", lambda p: None)
    api = main.Api.__new__(main.Api)
    api.cfg, api.window, api._lock = json.loads(json.dumps(CFG)), None, threading.Lock()
    api.folders = {"logs": str(tmp_path / "logs"), "reviews": str(tmp_path / "reviews"), "databank": str(tmp_path / "bank")}
    api._bank_thread, api._bank_stop = None, threading.Event()
    api._bank_state = {"running": False, "phase": "", "done": 0, "total": 0, "error": ""}
    api._reload = lambda: setattr(api, "cfg", main.load_config())
    return api


def _wait(api):
    t0 = time.time()
    while api.bank_state()["running"] and time.time() - t0 < 120:
        time.sleep(0.1)
    assert not api.bank_state()["running"]


def test_the_app_picks_several_folders_studies_and_proposes_through_the_same_use_this(tmp_path, monkeypatch):
    api = _api_with_bank(tmp_path, monkeypatch)
    for d, n in (("a", 1), ("b", 2)):
        _tiny(tmp_path / "raw" / d / f"RAW PSR306W-12-021_{n}.png")
        _tiny(tmp_path / "fin" / d / f"PSR306W-12-021_{n}.png")
    picks = {"FOLDER": [str(tmp_path / "raw" / "a"), str(tmp_path / "raw" / "b")]}
    monkeypatch.setattr(api, "_dialog", lambda kind, **kw: (picks.get(kind, []), ""))
    b = api.bank_add("raw", "folder")  # two folders in one go
    _wait(api)
    picks["FOLDER"] = [str(tmp_path / "fin")]
    api.bank_add("final", "folder")
    _wait(api)
    got = json.loads(json.dumps(api.bank_get(), allow_nan=False))
    assert [s["files"] for s in got["sets"]] == [2, 0, 2] and len(got["sets"][0]["sources"]) == 2 and got["input_set"] == "raw"
    assert got["scan"]["with_final"] == 2 and got["report"]["studied"] == 0
    assert api.bank_add("final", "folder")["sets"][2]["sources"][0]["path"] == str(tmp_path / "fin")  # the same folder twice: once
    _wait(api)
    monkeypatch.setattr(api, "_dialog", lambda kind, **kw: ([], "The folder picker couldn't open (X)."))
    assert api.bank_add("raw", "folder")["error"].startswith("The folder picker")
    assert api.bank_add("nope", "folder")["sets"]
    assert api.bank_input("neuroviz")["input_set"] == "neuroviz" and api.bank_input("final")["input_set"] == "neuroviz"
    api.bank_input("raw")
    api.bank_remove("final", str(tmp_path / "fin"))
    _wait(api)
    assert api.bank_get()["sets"][2]["sources"] == []
    assert api.bank_notes("  ")["ok"] is False and api.bank_notes("## notes")["ok"] and api.bank_get()["pack"]["notes"] == "## notes"
    assert api.bank_send()["ok"] is True and api.bank_copy_prompt()["ok"] is False and api.bank_open()["ok"] is True
    # studied rows become proposals in the same list as the reviews'
    db = Path(api.folders["databank"]) / "bank.sqlite3"
    for i in range(120):
        _put(db, f"PSR306W-12-{i:03d}", 1, 0.40)
    api._bank_view_cache = None
    ids = [p["id"] for p in api.learning_summary()["proposals"]]
    assert ids == ["bank-fill:ring"]
    assert api.learning_apply("bank-fill:ring")["ok"]
    assert json.loads((tmp_path / "settings.local.json").read_text())["alignment"]["by_kind"]["ring"]["target_fill_ratio"] == 0.4
    assert api.learning_summary()["proposals"] == [] and api.learning_undo()["ok"]
    assert [p["id"] for p in api.learning_summary()["proposals"]] == ["bank-fill:ring"]


def test_a_failure_in_the_background_is_shown_and_logged_not_lost(tmp_path, monkeypatch):
    api = _api_with_bank(tmp_path, monkeypatch)
    monkeypatch.setattr(databank, "scan", lambda *a, **k: (_ for _ in ()).throw(OSError("disk went away")))
    api.bank_study()
    _wait(api)
    assert "disk went away" in api.bank_state()["error"]
    assert any("photo bank" in x for x in (tmp_path / "logs" / "feedback_log.jsonl").read_text().splitlines())
    assert api.bank_study()["state"]["running"] in (True, False)  # and the next press starts cleanly
    _wait(api)
