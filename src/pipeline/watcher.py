"""
Folder scanner. Sanal points the app at the folder he already keeps the
Neuroviz photos in; this walks it, subfolders included, and queues every
photo that has no finished version yet, in folder-then-name order (so a
product's _1, _2, _3 run together and _10 comes after _9).

File names never stop a photo. They are used only to tell an original from
a finished photo: a photo is a finished one when another photo in the same
folder would be saved under its name (Sanal's PGB21-26-091_1.webp beside
RAW PGB21-26-091_1.webp, or our "IMG_1234 edited.webp" beside IMG_1234.jpg).

Polling, not OS file events, deliberately: dependency-free, survives Mac
sleep/wake, and at this volume the cost is nothing. Safe to call
repeatedly; a photo already known to the job database is never queued twice.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from image_engine import rawdevelop
from image_engine.naming import CAMERA_RAW_EXTENSIONS, EDITED_SUFFIX, IMAGE_EXTENSIONS, output_stem
from pipeline.queue import finished_photo
from pipeline.state import JobStateDB


def _natural(p: Path):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", str(p).lower())]


def _images(source_dir: Path, cfg: dict, folders: dict, camera_raw: list | None = None, previews: list | None = None) -> list[Path]:
    """Every image under source_dir, minus Finder/zip leftovers and the
    tool's own output folders (Meta/, Instagram/, With SKU/, or the separate folder).
    Camera RAW files are edited when camera_raw.enabled; otherwise they are collected in `camera_raw` (if given) so they can be
    shown and left alone. With them on, any other file with the same name beside a RAW (the camera's JPEG, a converted DNG, a TIFF export) is
    the same shot: it is left out of the list and put in `previews` (if given), so the shot is edited once, from the
    RAW (the original RAW type before a DNG)."""
    ours = {s["folder"].lower() for s in cfg["export_sizes"].values() if s["folder"]} | {cfg["sku_label"]["folder"].lower()}
    out_root = Path(folders["output_root"]).expanduser() if cfg["output_location"] == "separate_folder" else None
    found = []
    for p in source_dir.rglob("*"):
        rel = p.relative_to(source_dir).parts
        if any(part.startswith(".") or part == "__MACOSX" for part in rel):
            continue  # .DS_Store, ._name, __MACOSX/
        if any(part.lower() in ours for part in rel[:-1]) or (out_root and p.is_relative_to(out_root)):
            continue
        if p.suffix.lower() in IMAGE_EXTENSIONS and p.is_file():
            found.append(p)
        elif p.suffix.lower() in CAMERA_RAW_EXTENSIONS and p.is_file():
            if rawdevelop.enabled(cfg):
                found.append(p)
            elif camera_raw is not None:
                camera_raw.append(p)
    if rawdevelop.enabled(cfg):
        shots: dict = {}
        for p in found:
            shots.setdefault((p.parent, p.stem.lower()), []).append(p)
        twins = []
        for same in shots.values():
            raws = sorted((p for p in same if p.suffix.lower() in CAMERA_RAW_EXTENSIONS), key=lambda p: (p.suffix.lower() == ".dng", p.suffix.lower()))
            if raws:
                twins += [p for p in same if p is not raws[0]]
        if previews is not None:
            previews.extend(twins)
        skip = set(twins)
        found = [p for p in found if p not in skip]
    return sorted(found, key=_natural)


def scan_once(source_dir: Path, db: JobStateDB, cfg: dict, folders: dict, settle_sec: float = 5.0) -> dict:
    """Returns {"new": queued now, "already_finished": originals whose
    finished photo is already there (usually Sanal's own edit), "ignored":
    the finished photos themselves, "camera_raw": camera RAW files seen and left alone (a later update edits them)}.
    A photo this tool finished itself is not counted as "already finished": that is for Sanal's own edits. A file touched in the last `settle_sec`
    seconds is left for the next scan: it may still be copying in."""
    out = {"new": 0, "already_finished": 0, "ignored": 0, "camera_raw": 0}
    if not source_dir.is_dir():
        return out
    rawdevelop.configure(cfg)
    cam: list[Path] = []
    twins: list[Path] = []
    images = _images(source_dir, cfg, folders, cam, twins)
    out["camera_raw"] = len(cam)
    out["ignored"] += len(twins)
    finished_names = {(p.parent, output_stem(p.name, cfg).lower()) for p in images}
    now = time.time()
    for p in images:
        stem = p.stem.lower()
        if (p.parent, stem) in finished_names or stem.endswith(EDITED_SUFFIX):
            out["ignored"] += 1
            continue
        if finished_photo(p, cfg, folders) is not None:
            job = db.get(str(p))
            if job is None or job["status"] not in ("done", "review"):  # not this tool's own work: his edit
                out["already_finished"] += 1
            continue
        st = p.stat()
        if now - max(st.st_mtime, st.st_ctime) < settle_sec:
            continue
        job = db.get(str(p))
        if job is None:
            out["new"] += db.enqueue_if_new(str(p))
        elif job["status"] == "done":  # its finished photo was deleted: redo it
            out["new"] += db.retry(str(p))
    return out
