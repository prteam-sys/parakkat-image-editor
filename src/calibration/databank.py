"""
The photo bank: Sanal's RAW photos, Neuroviz output and finished (final retouched) photos, spread over any
number of folders on his Mac, studied so the tool learns from far more photos than the few it was
calibrated on.

Rules this module keeps:
  - READ-ONLY on his photos. Nothing is moved, copied, renamed or written beside them; the tool's own edit
    of a photo is made in memory (pipeline.queue.edit_photo) and only measured.
  - The three sets are joined by what the file NAME says: the SKU and the shot number (RAW PGB21-26-091_3.webp
    and PGB21-26-091_3.webp are the same shot). A name that gives neither is counted and shown, never guessed;
    no image matching is done at this scale.
  - Each photo is measured on its own (size, position, floor reflection: learn.framing_detail), so there is no
    pairing step that can fail; the tool's edit of the RAW (or Neuroviz) photo is measured the same way and
    compared with Sanal's final.
  - A fifth of the products (chosen by SKU, so every shot of one product lands on the same side) is held back
    and never used to propose a change; a change is offered only if it also beats the current setting on
    those. Floor reflection is not proposed from the numbers alone: it is tried (the tool re-edits the
    held-back photos with the new value) and offered only if the edits came closer to his.
  - Everything is cached and resumable (a Mac with tens of thousands of photos is studied a sample at a time);
    a measurement is redone only when the photo changed or the tool's settings did.

Claude (route B, Sanal's own Claude login): make_pack() writes a folder of contact sheets, numbers and a
prompt; he gives it to his Claude and pastes the reply back (save_notes); the pack goes to Vivek in one zip.
Nothing here calls Claude by itself.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import sqlite3
import statistics
import time
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from image_engine import align, naming
from pipeline.queue import edit_photo, read_image
from . import learn

SETS = {"raw": "RAW photos", "neuroviz": "Neuroviz output", "final": "Final retouched"}
KIND_OTHER = "other"
_SKIP_DIRS = {"__macosx"}
MAX_SIDE = 1600  # measured photos are shrunk to this (every number is a share of the photo's size)


# ---------------- where the photos are (his choice, per set) ----------------
def _files(bank: Path) -> Path:
    return Path(bank) / "sources.json"


def load_sources(bank: Path) -> dict:
    try:
        got = json.loads(_files(bank).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        got = {}
    return {s: [p for p in got.get(s, []) if isinstance(p, str)] for s in SETS}


def _save_sources(bank: Path, src: dict) -> None:
    Path(bank).mkdir(parents=True, exist_ok=True)
    _files(bank).write_text(json.dumps(src, indent=1), encoding="utf-8")


def add_sources(bank: Path, which: str, paths: list[str]) -> dict:
    src = load_sources(bank)
    for p in paths:
        p = str(Path(p))
        if which in SETS and p not in src[which]:
            src[which].append(p)
    _save_sources(bank, src)
    return src


def remove_source(bank: Path, which: str, path: str) -> dict:
    src = load_sources(bank)
    if which in src and path in src[which]:
        src[which].remove(path)
        _save_sources(bank, src)
    return src


# ---------------- the index ----------------
def _connect(db: Path) -> sqlite3.Connection:
    Path(db).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db), timeout=30)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript("""
        CREATE TABLE IF NOT EXISTS files(which TEXT, path TEXT, size INT, mtime REAL, sku TEXT, shot INT,
                                         PRIMARY KEY(which, path));
        CREATE TABLE IF NOT EXISTS rows(sku TEXT, shot INT, data TEXT, PRIMARY KEY(sku, shot));
        CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);""")
    return con


def _meta(con, key: str, value=None):
    if value is None:
        r = con.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
        return json.loads(r[0]) if r else None
    con.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, json.dumps(value)))
    con.commit()


_TOKEN_IN = re.compile(r"^(?:raw|neuroviz[-_ ]?ai)[ _.\-]+", re.IGNORECASE)
_TOKEN_OUT = re.compile(r"[ _.\-]+(?:raw|edited)$", re.IGNORECASE)
_SHOT = re.compile(rf"^({naming.SKU_REGEX})[ _](\d{{1,3}})$")


def key_of(name: str, cfg: dict) -> tuple[str, int] | None:
    """(SKU, shot number) from a file name, or None. A name with no shot number (PGB21-26-091.jpg) is None:
    it is not guessed to be shot 1."""
    p = naming.parse_filename(name, cfg)
    if p:
        return p.sku.upper(), int(p.seq)
    stem = _TOKEN_OUT.sub("", _TOKEN_IN.sub("", Path(name).stem))
    m = _SHOT.match(stem)
    if m and "-" in m[1] and re.search(r"\d", m[1]):
        return m[1].upper(), int(m[2])
    return None


def _walk(src: Path, other: Counter):
    """Image files under a folder (or the file itself): (path, size, mtime). Hidden files and folders and
    macOS resource forks are skipped; files of any other type are counted by extension in `other`."""
    try:
        if src.is_file():
            if src.suffix.lower() in naming.IMAGE_EXTENSIONS:
                st = src.stat()
                yield str(src), st.st_size, st.st_mtime
            else:
                other[src.suffix.lower() or "(none)"] += 1
            return
        stack = [str(src)]
        while stack:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    if e.name.startswith(".") or e.name.lower() in _SKIP_DIRS:
                        continue
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                    elif Path(e.name).suffix.lower() in naming.IMAGE_EXTENSIONS:
                        st = e.stat()
                        yield e.path, st.st_size, st.st_mtime
                    else:
                        other[Path(e.name).suffix.lower() or "(none)"] += 1
    except OSError:
        return  # a folder that went away (an unplugged drive) is reported as missing, not fatal


def scan(db: Path, sources: dict, cfg: dict) -> dict:
    """Index the files of every source by name only (no photo is opened). Returns the coverage report."""
    con = _connect(db)
    con.execute("DELETE FROM files")
    missing, unnamed, not_his = [], {s: [] for s in SETS}, 0
    counts, skipped = {s: 0 for s in SETS}, {s: Counter() for s in SETS}
    for which in SETS:
        batch = []
        for src in sources.get(which, []):
            if not Path(src).exists():
                missing.append(src)
                continue
            for path, size, mtime in _walk(Path(src), skipped[which]):
                name = Path(path).name
                if which == "final" and "neuroviz" in name.lower():
                    not_his += 1  # a Neuroviz file in his finals folder is not his edit (live store: neuroviz-ai_*)
                    continue
                k = key_of(name, cfg)
                counts[which] += 1
                if k is None and len(unnamed[which]) < 8:
                    unnamed[which].append(name)
                batch.append((which, path, size, mtime, k[0] if k else None, k[1] if k else None))
        con.executemany("INSERT OR REPLACE INTO files VALUES(?,?,?,?,?,?)", batch)
    con.commit()
    rep = {**_coverage(con, counts), "unnamed_examples": unnamed, "set_aside_neuroviz_in_finals": not_his,
           "other_types": {s: c.most_common(5) for s, c in skipped.items() if c},
           "missing_sources": missing, "at": time.time()}
    _meta(con, "scan", rep)
    con.close()
    return rep


def linked(con) -> dict:
    """{(sku, shot): {set: (path, size, mtime)}}, the newest file when a set holds a shot twice."""
    out: dict = {}
    for which, path, size, mtime, sku, shot in con.execute(
            "SELECT which,path,size,mtime,sku,shot FROM files WHERE sku IS NOT NULL ORDER BY mtime"):
        out.setdefault((sku, shot), {})[which] = (path, size, mtime)
    return out


def _coverage(con, counts: dict) -> dict:
    links = linked(con)
    dup = con.execute("SELECT COUNT(*) FROM (SELECT 1 FROM files WHERE sku IS NOT NULL "
                      "GROUP BY which,sku,shot HAVING COUNT(*)>1)").fetchone()[0]
    combos = Counter(tuple(s for s in SETS if s in v) for v in links.values())
    return {"files": counts, "named": {s: sum(1 for v in links.values() if s in v) for s in SETS},
            "shots": len(links), "with_final": sum(1 for v in links.values() if "final" in v),
            "all_three": combos.get(tuple(SETS), 0), "duplicates": dup,
            "combos": [{"has": [SETS[s] for s in c], "n": n} for c, n in combos.most_common()]}


# ---------------- measuring ----------------
def split_of(sku: str, cfg: dict) -> str:
    """`check` for the products held back (never used to propose a change), else `learn`."""
    every = cfg["databank"]["check_every"]
    return "check" if int(hashlib.sha1(sku.encode()).hexdigest(), 16) % every == 0 else "learn"


def kind_name(sku: str, cfg: dict) -> str:
    return align.kind_of(cfg, sku) or KIND_OTHER


def _stamp(cfg: dict) -> str:
    """What the tool's own edit depends on: its settings and the app's version."""
    try:
        from app import __version__ as ver
    except ImportError:
        ver = ""
    return hashlib.sha1(json.dumps([cfg["alignment"], cfg["retouch"], ver], sort_keys=True).encode()).hexdigest()[:10]


def _shrink(bgr: np.ndarray) -> np.ndarray:
    s = MAX_SIDE / max(bgr.shape[:2])
    return bgr if s >= 1 else cv2.resize(bgr, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)


def _look(path: str, cfg: dict):
    """The photo's framing and floor reflection, or why it couldn't be measured."""
    bgr = read_image(Path(path))
    if bgr is None:
        return "couldn't be opened"
    return learn.framing_detail(_shrink(bgr), cfg) or "no piece found"


def _tool(path: str, sku: str, shot: int, cfg: dict) -> dict:
    """The tool's own edit of this photo, in memory, measured the same way."""
    bgr = read_image(Path(path))
    if bgr is None:
        return {"look": None, "why": "couldn't be opened"}
    _, rr, why = edit_photo(bgr, f"{sku}_{shot}.png", cfg)  # named by its key: the kind of piece comes from the SKU
    if rr is None:
        return {"look": None, "why": why}
    return {"look": learn.framing_detail(rr.image, cfg) or "no piece found", "why": ""}


def _measure(key, files: dict, cfg: dict, input_set: str, old: dict | None) -> dict:
    """One shot's row. Parts that haven't changed since `old` are reused."""
    sku, shot = key
    old, data = old or {}, {}
    other = next((s for s in ("neuroviz", "raw") if s != input_set and s in files), None)
    for slot, which in (("final", "final"), ("other", other)):
        if which is None or which not in files:
            continue
        stamp = list(files[which][1:])
        o = old.get(slot) or {}
        same = o.get("which") == which and o.get("stamp") == stamp
        data[slot] = o if same else {"which": which, "stamp": stamp, "look": _look(files[which][0], cfg)}
    if input_set in files:
        stamp, cs = list(files[input_set][1:]), _stamp(cfg)
        o = old.get("tool") or {}
        same = o.get("which") == input_set and o.get("stamp") == stamp and o.get("cfg") == cs
        data["tool"] = o if same else {"which": input_set, "stamp": stamp, "cfg": cs, **_tool(files[input_set][0], sku, shot, cfg)}
    return data


def _order(keys) -> list:
    """A fixed shuffle, so any first N is a fair sample and the next press carries on from the same order."""
    return sorted(keys, key=lambda k: hashlib.sha1(f"{k[0]}_{k[1]}".encode()).hexdigest())


def study(db: Path, cfg: dict, input_set: str, limit: int | None = None, stop=None, progress=None) -> dict:
    """Measure the next `limit` shots that have a final and aren't up to date; resumable. Returns
    {"measured": n, "left": n}."""
    con = _connect(db)
    links, rows = linked(con), {(r[0], r[1]): json.loads(r[2]) for r in con.execute("SELECT sku,shot,data FROM rows")}
    limit = limit or cfg["databank"]["sample_per_run"]
    keys = [k for k in _order(links) if "final" in links[k]]
    todo = [k for k in keys if _measure_needed(links[k], rows.get(k), input_set, cfg)]
    left, todo = len(todo) - min(limit, len(todo)), todo[:limit]
    done = 0
    with ThreadPoolExecutor(max_workers=cfg["databank"]["workers"]) as pool:
        for i in range(0, len(todo), 8):
            if stop is not None and stop.is_set():
                left += len(todo) - done
                break
            chunk = todo[i:i + 8]
            for k, data in zip(chunk, pool.map(lambda k: _measure(k, links[k], cfg, input_set, rows.get(k)), chunk)):
                con.execute("INSERT OR REPLACE INTO rows VALUES(?,?,?)", (k[0], k[1], json.dumps(data)))
                done += 1
            con.commit()
            if progress:
                progress(done, len(todo))
    con.close()
    return {"measured": done, "left": left}


def _measure_needed(files: dict, old: dict | None, input_set: str, cfg: dict) -> bool:
    if not old or "final" not in old or old["final"].get("stamp") != list(files["final"][1:]):
        return True
    if input_set in files:
        t = old.get("tool") or {}
        if t.get("which") != input_set or t.get("stamp") != list(files[input_set][1:]) or t.get("cfg") != _stamp(cfg):
            return True
    return False


def _rows(db: Path, cfg: dict) -> list[dict]:
    con = _connect(db)
    out = []
    for sku, shot, data in con.execute("SELECT sku,shot,data FROM rows"):
        d = json.loads(data)
        out.append({"sku": sku, "shot": shot, "split": split_of(sku, cfg), "kind": kind_name(sku, cfg), **d})
    con.close()
    return out


def _ok(slot) -> dict | None:
    look = (slot or {}).get("look")
    return look if isinstance(look, dict) else None


# ---------------- what it says ----------------
def _med(v):
    return round(statistics.median(v), 4) if v else None


def _gaps(r: dict) -> dict | None:
    """The tool's edit against Sanal's final, per measure (tool minus his)."""
    f, t = _ok(r.get("final")), _ok(r.get("tool"))
    return None if f is None or t is None else {k: t[k] - f[k] for k in ("fill", "centre", "floor")}


def _score(g: dict, cfg: dict) -> float:
    d = cfg["databank"]
    return max(abs(g["fill"]) / d["fill_ok"], abs(g["centre"]) / d["centre_ok"], abs(g["floor"]) / d["floor_ok"])


def report(db: Path, cfg: dict, input_set: str) -> dict:
    rows, d = _rows(db, cfg), cfg["databank"]
    con = _connect(db)
    scanned = _meta(con, "scan")
    con.close()
    finals = [r for r in rows if _ok(r.get("final"))]
    kinds = []
    for kind in dict.fromkeys([*cfg["alignment"].get("by_kind", {}), KIND_OTHER]):
        mine = [_ok(r["final"]) for r in finals if r["kind"] == kind]
        if not mine:
            continue
        cur_fill, cur_centre = learn._current(cfg, "fill", kind)[0], learn._current(cfg, "centre", kind)[0]
        kinds.append({"kind": kind, "label": learn.KIND_NAMES.get(kind, kind), "finals": len(mine),
                      "check": sum(r["split"] == "check" for r in finals if r["kind"] == kind),
                      "fill": _med([m["fill"] for m in mine]), "centre": _med([m["centre"] for m in mine]),
                      "floor": _med([m["floor"] for m in mine]), "now_fill": cur_fill, "now_centre": cur_centre,
                      "enough": len(mine) >= d["min_finals_per_kind"]})
    both = [(r, _gaps(r)) for r in rows]
    both = [(r, g) for r, g in both if g]
    stopped = Counter(r["tool"]["why"].split(" (")[0] for r in rows if (r.get("tool") or {}).get("why"))
    scores = sorted(((_score(g, cfg), r, g) for r, g in both), key=lambda t: -t[0])
    other = [(r["other"]["which"], abs(_ok(r["other"])["fill"] - _ok(r["final"])["fill"])) for r in rows
             if _ok(r.get("other")) and _ok(r.get("final"))]
    return {
        "input_set": input_set, "input_label": SETS[input_set], "scan": scanned,
        "studied": len(rows), "with_final_look": len(finals),
        "no_piece": sum(isinstance((r.get("final") or {}).get("look"), str) for r in rows),
        "kinds": kinds,
        "tool": {"n": len(both), "stopped": sum(stopped.values()), "stopped_why": stopped.most_common(3),
                 "fill_gap": _med([abs(g["fill"]) for _, g in both]), "centre_gap": _med([abs(g["centre"]) for _, g in both]),
                 "floor_gap": _med([abs(g["floor"]) for _, g in both]), "floor_bias": _med([g["floor"] for _, g in both]),
                 "within": round(sum(s <= 1 for s, _, _ in scores) / len(scores), 3) if scores else None},
        "other": {"label": SETS[other[0][0]], "n": len(other), "fill_gap": _med([g for _, g in other])} if other else None,
        "worst": [{"sku": r["sku"], "shot": r["shot"], "kind": r["kind"], "score": round(s, 1),
                   **{k: round(v, 3) for k, v in g.items()}} for s, r, g in scores[:10]],
        "scale": {"fill_ok": d["fill_ok"], "centre_ok": d["centre_ok"], "floor_ok": d["floor_ok"]},
        "need": {"finals": d["min_finals_per_kind"], "check": d["min_check"]},
    }


# ---------------- what it can change ----------------
def propose(db: Path, cfg: dict, input_set: str) -> list[dict]:
    """Changes to the settings that the bank supports, in the same shape as learn.propose (the app's
    "Use this" applies them). Size and position per kind come from Sanal's finals; a change is offered only
    if the held-back products come closer too. Floor reflection comes from the last trial."""
    d, lcfg, out = cfg["databank"], cfg["learning"], []
    rows = [r for r in _rows(db, cfg) if _ok(r.get("final"))]
    for kind in dict.fromkeys([*cfg["alignment"].get("by_kind", {}), KIND_OTHER]):
        mine = [r for r in rows if r["kind"] == kind]
        learn_, check = [r for r in mine if r["split"] == "learn"], [r for r in mine if r["split"] == "check"]
        if len(learn_) < d["min_finals_per_kind"] or len(check) < d["min_check"]:
            continue
        for knob in ("fill", "centre"):
            lo, hi = lcfg["range"][knob]
            new = round(min(hi, max(lo, statistics.median(_ok(r["final"])[knob] for r in learn_))), 2)
            cur, path = learn._current(cfg, knob, kind)
            if abs(new - cur) < lcfg["min_change"][knob] - 1e-9:
                continue
            gap = lambda v: statistics.median(abs(_ok(r["final"])[knob] - v) for r in check)  # noqa: E731
            if gap(new) > gap(cur) * (1 - d["better_by"]):
                continue  # the held-back products don't agree: not offered
            out.append({"id": f"bank-{knob}:{kind}", "knob": knob, "kind": kind, "path": path, "current": cur, "value": new,
                        "what": learn._say(knob, kind, cur, new),
                        "evidence": f"From {len(learn_)} of Sanal's finished photos: typically {new:.0%}, the tool uses {cur:.0%}. "
                                    f"On {len(check)} held-back products the gap to his drops from {gap(cur):.3f} to {gap(new):.3f}.",
                        "source": "bank"})
    con = _connect(db)
    t = _meta(con, "trial")
    con.close()
    if t and t["stamp"] == _stamp(cfg) and t["best"] != t["cur"]:
        out.append({"id": "bank-shadow:all", "knob": "shadow", "kind": None, "path": ["retouch", "reflection_fade", "strength"],
                    "current": t["cur"], "value": t["best"], "what": learn._say("shadow", None, t["cur"], t["best"]),
                    "evidence": f"Tried on {t['n']} held-back photos: the floor reflection's gap to Sanal's finals goes from "
                                f"{t['gaps'][str(t['cur'])]:.1f} to {t['gaps'][str(t['best'])]:.1f} (brightness steps).",
                    "source": "bank"})
    return out


def trial_shadow(db: Path, cfg: dict, input_set: str, stop=None, progress=None) -> dict | None:
    """Re-edit the held-back photos with a little more and a little less floor reflection and keep which value
    comes closest to Sanal's finals. Stored; propose() offers it only if a value other than today's wins."""
    d, lcfg = cfg["databank"], cfg["learning"]
    con = _connect(db)
    links = linked(con)
    con.close()
    cur = float(cfg["retouch"]["reflection_fade"].get("strength", 1.0))
    lo, hi = lcfg["range"]["shadow"]
    step = lcfg["step"]["shadow"]
    cands = sorted({round(min(hi, max(lo, v)), 2) for v in (cur - step, cur, cur + step)})
    every = [r for r in _rows(db, cfg) if _ok(r.get("final"))]
    finals = {(r["sku"], r["shot"]): _ok(r["final"])["floor"] for r in every}
    check = _order([(r["sku"], r["shot"]) for r in every if r["split"] == "check" and input_set in links.get((r["sku"], r["shot"]), {})])
    check = check[:d["trial_photos"]]
    if len(check) < d["min_trial"]:
        return None
    gaps, total, done = {}, len(check) * len(cands), 0
    with ThreadPoolExecutor(max_workers=d["workers"]) as pool:
        for c in cands:
            c_cfg = copy.deepcopy(cfg)
            c_cfg["retouch"]["reflection_fade"]["strength"] = c

            def one(k, c_cfg=c_cfg):
                look = _tool(links[k][input_set][0], k[0], k[1], c_cfg)["look"]
                return abs(look["floor"] - finals[k]) if isinstance(look, dict) else None
            vals = []
            for v in pool.map(one, check):
                done += 1
                vals.append(v)
                if progress:
                    progress(done, total)
                if stop is not None and stop.is_set():
                    return None
            vals = [v for v in vals if v is not None]
            gaps[str(c)] = statistics.median(vals) if vals else float("inf")
    best = min(cands, key=lambda c: (gaps[str(c)], abs(c - cur)))
    if gaps[str(best)] > gaps[str(cur)] * (1 - d["better_by"]):
        best = cur  # not clearly better: today's value stays
    res = {"stamp": _stamp(cfg), "cur": cur, "best": best, "gaps": gaps, "n": len(check)}
    con = _connect(db)
    _meta(con, "trial", res)
    con.close()
    return res


# ---------------- the pack for Claude ----------------
PROMPT = """# Look at Sanal's photo-bank study (for Claude)

You are helping Parakkat Jewels improve their product-photo editing tool. This pack was made by the tool from
Sanal's own photos. Sanal keeps three sets: RAW photos, Neuroviz output and Final retouched (his finished
edits). The tool edits the {input_label} photos and is judged against his finals.

In this pack:
- REPORT.md: the numbers (how his finals are framed by kind of piece, how the tool's edit differs from his final).
- cases_01.jpg, cases_02.jpg ...: contact sheets. Each row is one case, labelled C01, C02 ...: RAW | Neuroviz |
  Tool | Final retouched. A tile that says "not in the bank" means that set has no photo of that product.
  The first cases are where the tool is furthest from his final; the rest are a fair sample.
- cases.json: the same cases with their numbers and file names.

Rules:
- Say only what you can see in the sheets or read in the numbers. If you are guessing, write "unverified".
- Do not invent product details, SKUs or what Sanal intended. If you can't tell, say so.
- Do not write code and do not change any file.

Write your answer as markdown with these headings, using case ids (C07) as evidence:
1. What Sanal does consistently
2. What he leaves alone
3. Where the tool differs from his final, worst first (case id and one line each)
4. Suggested setting changes (the setting, today's value, your suggestion, the cases that show it). The app tests
   any change on held-back photos before it is offered, so suggest freely but say how sure you are
5. Looks like a bug in the tool, needs Vivek (case ids)
6. What you could not tell from this pack
"""


def _tile(img, label: str, size: int = 280) -> np.ndarray:
    tile = np.full((size + 22, size, 3), 235, np.uint8)
    if img is not None:
        s = size / max(img.shape[:2])
        small = cv2.resize(img, (max(1, int(img.shape[1] * s)), max(1, int(img.shape[0] * s))), interpolation=cv2.INTER_AREA)
        y, x = (size - small.shape[0]) // 2 + 22, (size - small.shape[1]) // 2
        tile[y:y + small.shape[0], x:x + small.shape[1]] = small
    else:
        cv2.putText(tile, "not in the bank", (40, size // 2 + 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (120, 120, 120), 1, cv2.LINE_AA)
    cv2.putText(tile, label, (6, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (30, 30, 30), 1, cv2.LINE_AA)
    return tile


def make_pack(db: Path, cfg: dict, dest: Path, input_set: str, progress=None) -> dict:
    """Contact sheets, numbers and the prompt for Sanal's Claude, in `dest` (replaced each time)."""
    d = cfg["databank"]
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    for old in [*dest.glob("cases_*.jpg"), dest / "cases.json", dest / "REPORT.md", dest / "PROMPT.md"]:
        old.unlink(missing_ok=True)
    rep = report(db, cfg, input_set)
    con = _connect(db)
    links = linked(con)
    con.close()
    rows = {(r["sku"], r["shot"]): r for r in _rows(db, cfg)}
    scored = [k for k, r in rows.items() if _gaps(r)]
    worst = sorted(scored, key=lambda k: -_score(_gaps(rows[k]), cfg))[:d["pack_cases"] // 2]
    rest = [k for k in _order([k for k in rows if _ok(rows[k].get("final"))]) if k not in worst]
    cases = (worst + rest)[:d["pack_cases"]]
    tiles, meta = [], []
    for n, k in enumerate(cases, 1):
        files, r = links.get(k, {}), rows[k]
        seen = {w: (lambda im: None if im is None else _shrink(im))(read_image(Path(files[w][0]))) if w in files else None for w in SETS}
        tool = None
        if seen.get(input_set) is not None:
            _, rr, _ = edit_photo(seen[input_set], f"{k[0]}_{k[1]}.png", cfg)
            tool = None if rr is None else rr.image
        row = [_tile(seen["raw"], "RAW"), _tile(seen["neuroviz"], "Neuroviz"), _tile(tool, "Tool"), _tile(seen["final"], "Final retouched")]
        head = np.full((26, sum(t.shape[1] for t in row), 3), 255, np.uint8)
        cv2.putText(head, f"C{n:02d}  {k[0]} shot {k[1]}  ({learn.KIND_NAMES.get(r['kind'], r['kind'])})", (6, 18),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 1, cv2.LINE_AA)
        tiles.append(np.vstack([head, np.hstack(row)]))
        g = _gaps(r)
        meta.append({"case": f"C{n:02d}", "sku": k[0], "shot": k[1], "kind": r["kind"], "held_back": r["split"] == "check",
                     "tool_minus_final": None if g is None else {a: round(b, 3) for a, b in g.items()},
                     "files": {s: files[s][0] for s in files}})
        if progress:
            progress(n, len(cases))
    per = d["pack_sheet_cases"]
    for i in range(0, len(tiles), per):
        cv2.imwrite(str(dest / f"cases_{i // per + 1:02d}.jpg"), np.vstack(tiles[i:i + per]), [cv2.IMWRITE_JPEG_QUALITY, 82])
    (dest / "cases.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    (dest / "REPORT.md").write_text(report_text(rep), encoding="utf-8")
    (dest / "PROMPT.md").write_text(PROMPT.format(input_label=SETS[input_set]), encoding="utf-8")
    return {"dir": str(dest), "cases": len(tiles), "sheets": -(-len(tiles) // per)}


def report_text(rep: dict) -> str:
    sc, t = rep["scan"] or {}, rep["tool"]
    lines = [f"# Photo bank report ({datetime.now():%Y-%m-%d})", "",
             f"Photos found: " + ", ".join(f"{SETS[s]} {n}" for s, n in (sc.get("files") or {}).items()) + ".",
             f"Products (SKU + shot) with a final retouched photo: {sc.get('with_final', 0)}; with all three sets: {sc.get('all_three', 0)}.",
             f"Studied so far: {rep['studied']} ({rep['with_final_look']} finals measured, {rep['no_piece']} with no piece found).", "",
             "## How Sanal's finals are framed, by kind of piece",
             "(size = how much of the photo the piece fills; position = how far down its middle sits; floor = brightness of the floor reflection)", ""]
    for k in rep["kinds"]:
        lines.append(f"- {k['label']}: {k['finals']} finals ({k['check']} held back). His typical size {k['fill']:.0%}, position {k['centre']:.0%}, "
                     f"floor {k['floor']:.1f}. The tool uses size {k['now_fill']:.0%}, position {k['now_centre']:.0%}.")
    lines += ["", f"## The tool's edit of the {rep['input_label']} against his finals ({t['n']} photos)"]
    if t["n"]:
        lines += [f"- Typical gap: size {t['fill_gap']:.3f}, position {t['centre_gap']:.3f}, floor reflection {t['floor_gap']:.1f}"
                  f" (the tool's floor is {'brighter' if t['floor_bias'] > 0 else 'dimmer'} by {abs(t['floor_bias']):.1f} on the typical photo).",
                  f"- {t['within']:.0%} are within tolerance on all three (size {rep['scale']['fill_ok']}, position {rep['scale']['centre_ok']}, floor {rep['scale']['floor_ok']})."]
    if t["stopped"]:
        lines.append(f"- The tool stopped (asked for a person's eyes) on {t['stopped']} photos: " + "; ".join(f"{w} ({n})" for w, n in t["stopped_why"]) + ".")
    if rep["other"]:
        lines.append(f"- For comparison, {rep['other']['label']} against his finals ({rep['other']['n']} products): typical size gap {rep['other']['fill_gap']:.3f}.")
    return "\n".join(lines) + "\n"


def save_notes(bank: Path, text: str) -> Path:
    """Claude's answer, as Sanal pasted it: beside the pack (it travels with it) and kept by date."""
    bank = Path(bank)
    (bank / "pack").mkdir(parents=True, exist_ok=True)
    (bank / "notes").mkdir(exist_ok=True)
    (bank / "notes" / f"{datetime.now():%Y-%m-%d_%H%M}.md").write_text(text, encoding="utf-8")
    f = bank / "pack" / "claude_notes.md"
    f.write_text(text, encoding="utf-8")
    return f


def load_notes(bank: Path) -> str:
    try:
        return (Path(bank) / "pack" / "claude_notes.md").read_text(encoding="utf-8")
    except OSError:
        return ""


def zip_pack(bank: Path) -> Path | None:
    """The pack folder (sheets, numbers, prompt, Claude's notes) in one zip to send to Vivek."""
    pack = Path(bank) / "pack"
    files = [p for p in sorted(pack.glob("*")) if p.is_file()] if pack.is_dir() else []
    if not files:
        return None
    dest = Path(bank) / "learning_pack.zip"
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in files:
            zf.write(p, arcname=p.name)
    return dest
