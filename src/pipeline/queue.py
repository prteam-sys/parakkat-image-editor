"""
Background worker pool. Processes the job-state DB's pending queue in
parallel so a big batch doesn't freeze the UI or take forever. Each worker
runs the full per-image pipeline (align -> retouch -> fidelity check ->
export) and reports outcome back through state.py, never by holding
anything only in memory.

Workers are threads, not processes: OpenCV and NumPy release the GIL for
the heavy pixel work, so threads still use every core, and they avoid
multiprocessing's re-launch-the-executable step, which is fragile inside a
frozen py2app .app bundle.

Anything that doesn't come out "done" is written to the feedback log (what
the app's Exceptions tab shows) and a copy of the raw file is put in the
exceptions folder, so Sanal can see every photo that needs his eyes.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import threading
import time
import traceback
from pathlib import Path
from typing import Callable

import cv2
import numpy as np
from PIL import Image, ImageCms

from app import feedback_log
from image_engine import align, retouch, export, fidelity, naming, rawdevelop, touchup
from calibration import reflection_model
from pipeline import held, vault
from pipeline.state import JobStateDB



def _worker_count(cfg: dict) -> int:
    setting = cfg["job_queue"]["max_parallel_workers"]
    if setting == "cpu_count_minus_one":
        return max(1, (os.cpu_count() or 2) - 1)
    return int(setting)


def read_image(path: Path):
    """cv2.imread can't open non-ASCII paths on Windows; decoding bytes can.
    OpenCV ignores colour profiles, so a photo tagged with one (an iPhone or
    Mac photo is usually Display P3) is converted to sRGB here; otherwise its
    colours would come out duller than shot. Untagged photos (all Neuroviz
    raws so far) are taken as sRGB, as browsers do.
    A camera RAW file is developed in memory (rawdevelop) first.
    Never raises: a missing, empty, cut-off or unreadable file gives None (why_unreadable says which)."""
    if Path(path).suffix.lower() in naming.CAMERA_RAW_EXTENSIONS:
        return rawdevelop.develop(path)
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
    except (OSError, ValueError):
        return None
    if data.size == 0:  # cv2.imdecode raises on an empty buffer instead of returning None
        return None
    try:
        bgr = cv2.imdecode(data, cv2.IMREAD_COLOR)
    except cv2.error:
        bgr = None
    if bgr is None:  # a type OpenCV's decoder refuses but Pillow reads (CMYK jpeg, odd tiff)
        try:
            bgr = np.ascontiguousarray(np.asarray(Image.open(io.BytesIO(data.tobytes())).convert("RGB"))[..., ::-1])
        except Exception:  # noqa: BLE001 -- cut off, damaged or not a picture
            return None
    try:
        icc = Image.open(io.BytesIO(data.tobytes())).info.get("icc_profile")
    except Exception:  # a format Pillow can't read: no profile to honour
        icc = None
    if not icc:
        return bgr
    try:
        rgb = ImageCms.profileToProfile(Image.fromarray(np.ascontiguousarray(bgr[..., ::-1])),
                                        ImageCms.ImageCmsProfile(io.BytesIO(icc)), ImageCms.createProfile("sRGB"),
                                        renderingIntent=ImageCms.Intent.RELATIVE_COLORIMETRIC)
    except Exception:  # noqa: BLE001 -- a damaged profile: the pixels are still good, taken as sRGB
        return bgr
    return np.ascontiguousarray(np.asarray(rgb)[..., ::-1])


def why_unreadable(path: Path | str) -> str:
    """In plain words, why this file could not be read as a photo and what to do about it."""
    p = Path(path)
    try:
        if not p.exists():
            return f"The file isn't there any more ({p.name}): it was moved, renamed or deleted."
        if p.is_dir():
            return f"{p.name} is a folder, not a photo."
        size = p.stat().st_size
        open(p, "rb").close()
    except PermissionError:
        return ("The Mac isn't letting this app read it. Open System Settings, Privacy & Security, Files and Folders "
                "(or Full Disk Access), allow Parakkat Image Editor, then try again.")
    except OSError as e:
        return f"The file can't be opened right now ({e.strerror or type(e).__name__}). If it's on a drive or in the cloud, make sure it's connected and downloaded."
    if size == 0:
        return ("The file is empty (0 KB). It may still be copying, or it's an iCloud / OneDrive file that isn't "
                "downloaded to this Mac yet. Wait for it, or download it in Finder, then Try again.")
    ext = p.suffix.lower()
    if ext in naming.CAMERA_RAW_EXTENSIONS:
        return rawdevelop.explain(p)
    if ext not in naming.IMAGE_EXTENSIONS:
        return f"{ext or 'This'} isn't a photo type the tool reads (JPEG, PNG, TIFF and WebP are)."
    return ("The file is damaged or cut off (it may not have finished copying), or it isn't really a photo. "
            "Copy it again from the original, then Try again.")


def find_master(masters_dir: Path, sku: str, seq: str = "01") -> Path | None:
    """The catalogue photo of the SAME shot: PGB21-26-091_2.webp for shot 02
    (how Sanal's finished files are already named). A photo named with just
    the SKU (PGB21-26-091.jpg, or design code PGB21.jpg) counts as shot 1
    only -- checking a side view against a front view would send every
    second and third angle to Exceptions."""
    n = int(seq)
    stems = [f"{code}_{s}" for code in (sku, sku.split("-")[0]) for s in (n, seq)]
    if n == 1:
        stems += [sku, sku.split("-")[0]]
    for stem in dict.fromkeys(stems):
        for ext in sorted(naming.IMAGE_EXTENSIONS):
            for candidate in (masters_dir / f"{stem}{ext}", masters_dir / f"{stem}{ext.upper()}"):
                if candidate.exists():
                    return candidate
    return None


def destination(raw: Path, cfg: dict, folders: dict) -> Path:
    """Where a raw's finished photos go: beside it, in Sanal's own folders
    (the default), or under the separate output folder in the same
    subfolder the raw sits in."""
    if cfg["output_location"] != "separate_folder":
        return raw.parent
    try:
        rel = raw.parent.relative_to(Path(folders["incoming_raw"]))
    except ValueError:  # a raw queued from an earlier "Photos to edit" folder
        rel = Path()
    return Path(folders["output_root"]) / rel


def folder_gone(path: Path, cfg: dict, folders: dict) -> str:
    """Why finished sizes can't go beside `path`: its folder was moved or deleted, and writing would quietly recreate
    it elsewhere (and the new files would then look like new photos). "" if they can."""
    d = destination(path, cfg, folders)
    if cfg["output_location"] == "separate_folder" or d.is_dir():
        return ""
    return (f"The folder this photo was in ({d.name}) isn't there any more, so the finished sizes have nowhere to go. "
            "Put the folder back where it was, then try again.")


def finished_photo(raw: Path, cfg: dict, folders: dict) -> Path | None:
    """The raw's finished photo if one is already there (any image type),
    e.g. Sanal's own PGB21-26-091_1.webp beside RAW PGB21-26-091_1.webp."""
    d, stem = destination(raw, cfg, folders), naming.output_stem(raw.name, cfg)
    return next((d / f"{stem}{ext}" for ext in naming.IMAGE_EXTENSIONS if (d / f"{stem}{ext}").exists()), None)


def edit_photo(bgr: np.ndarray, name: str, cfg: dict, hint: np.ndarray | None = None):
    """The tool's own edit of one photo, in memory (nothing is written): (align result, retouch result, "")
    or (None, None, why it stopped). The photo bank studies Sanal's folders through this too."""
    align_result = align.align_and_crop(bgr, cfg, naming.label_sku(name, cfg), hint=hint)
    if align_result.confidence < cfg["alignment"]["min_confidence_to_auto_apply"]:
        return None, None, (f"Unsure about the crop/alignment (confidence {align_result.confidence}"
                            f"{', ' + align_result.notes if align_result.notes else ''})")
    retouch_result = retouch.smooth_reflections(align_result.image, cfg, align_result.floor_y,
                                                align_result.body_height, subject=align_result.subject)
    if retouch_result.confidence < cfg["retouch"]["min_confidence_to_auto_apply"]:
        return None, None, (f"Unsure about the retouch (confidence {retouch_result.confidence}"
                            f"{', ' + retouch_result.notes if retouch_result.notes else ''})")
    return align_result, retouch_result, ""


def process_one(path: Path, cfg: dict, folders: dict, hold: bool = False) -> dict:
    """Runs the full pipeline on a single file. With `hold`, it stops before the
    exports (status "review"): the photo waits for Sanal to check its black
    reflections, and is finished from there (app.touchup_finish). No shared state, so it's
    safe to run on several threads at once. Returns a result dict; never
    raises for an expected failure mode -- those become 'exception'
    outcomes, not crashed workers. The file name never stops a photo: it is
    only read for the SKU, to double-check against the catalogue."""
    rawdevelop.configure(cfg)
    parsed = naming.parse_filename(path.name, cfg)
    sku = parsed.sku if parsed else None

    vdir = folders.get("vault") and Path(folders["vault"]).expanduser()
    bgr = read_image(path)
    from_copy = False
    if bgr is None:  # moved, empty or damaged since: a retry still works from the copy kept earlier
        spare = vault.find_spare(vdir, path, folders.get("exceptions") and Path(folders["exceptions"]).expanduser())
        bgr = read_image(spare) if spare is not None else None
        from_copy = bgr is not None
        if from_copy and (gone := folder_gone(path, cfg, folders)):
            return {"status": "exception", "sku": sku, "reason": gone}
    if bgr is None:
        if path.suffix.lower() in naming.CAMERA_RAW_EXTENSIONS and folders.get("logs"):  # a camera file the decoder could not read: Vivek needs to know which camera
            feedback_log.log_error(Path(folders["logs"]).expanduser(), where=f"camera RAW not decoded: {path.name}", error=why_unreadable(path)[:300], file=str(path))
        return {"status": "exception", "sku": sku, "reason": "Couldn't open this photo. " + why_unreadable(path)}
    if not from_copy and cfg.get("vault", {}).get("keep", True):  # so feedback and fixes still work if the file is moved later
        vault.keep_original(vdir, path)

    hint = outline_of(path, bgr, cfg, folders)
    used = ["the piece you outlined"] if hint is not None else []
    use_cfg = cfg
    if folders.get("reviews"):
        from calibration import learn
        try:  # what he said about this photo (too big, too dark ...) is applied to this photo's re-edit
            use_cfg, said = learn.photo_cfg(Path(folders["reviews"]).expanduser(), path, cfg)
            used += said
        except Exception as e:  # noqa: BLE001 -- a damaged review never stops a photo, but Vivek is told his feedback was not applied
            use_cfg = cfg
            if folders.get("logs"):
                feedback_log.log_error(Path(folders["logs"]).expanduser(), where=f"re-edit: his feedback was not applied: {path.name}",
                                       error=repr(e), trace="".join(traceback.format_exc().splitlines(True)[-6:]), file=str(path))
    align_result, retouch_result, why = edit_photo(bgr, path.name, use_cfg, hint)
    if why:
        return {"status": "exception", "sku": sku, "reason": why, "feedback_used": used}

    master_path = parsed and find_master(Path(folders["catalogue_masters"]).expanduser(), parsed.sku, parsed.seq)
    fid = None  # no SKU or no master on file -- not a failure, just unverifiable; recorded in the result
    if master_path:
        master = read_image(master_path)
        if master is None:
            return {"status": "exception", "sku": sku,
                    "reason": f"Couldn't open catalogue photo {master_path.name}", "feedback_used": used}
        fid = fidelity.check_against_master(retouch_result.image, master, cfg, subject=align_result.subject)
        if not fid.passed:
            return {"status": "exception", "sku": sku,
                    "reason": f"Doesn't match catalogue photo: {fid.notes}", "feedback_used": used}

    # Likely black reflections left on the gold: Sanal is shown them, outlined, to pick which to remove.
    product, size = touchup.product_and_size(retouch_result.image, cfg, align_result.floor_y, align_result.body_height,
                                             subject=align_result.subject)
    canvas = retouch_result.image
    marks = touchup.find_reflections(canvas, product, size, cfg["touchup"], cfg["retouch"]["reflection_lift"])
    auto_removed = 0
    if marks and hold and folders.get("logs"):
        # What the tool has learned from Sanal about patches like these. In `auto` mode (only while
        # his own decisions still show it earns it), a photo whose every outline is one it is sure
        # of is finished without waiting for his check.
        state = reflection_model.current(Path(folders["logs"]).expanduser(), cfg)
        for m, sc in zip(marks, reflection_model.score(marks, str(path), state, cfg)):
            m.update(sc)
        if state["mode"] == "auto" and all(m["p"] >= cfg["learning"]["reflections"]["auto_p"] for m in marks):
            tcfg, lcfg = cfg["touchup"], cfg["retouch"]["reflection_lift"]
            for k, m in enumerate(marks):
                others = [o["mask"] for o in marks[k + 1:]]
                ignore = np.logical_or.reduce(others) if others else None
                canvas = touchup.fill_reflection(canvas, m["mask"], product, size, tcfg, lcfg, seed=k, ignore=ignore)
            auto_removed, marks, hold = len(marks), [], False
    if hold and folders.get("held"):  # the pop-up opens from this, without redoing the edit
        held.save(Path(folders["held"]).expanduser(), path, canvas, product, size, marks)
    written = [] if hold else save_finished(canvas, path, cfg, folders)

    return {
        "status": "review" if hold else "done",
        "sku": sku,
        "align_confidence": align_result.confidence,
        "retouch_confidence": retouch_result.confidence,
        "pieces": align_result.pieces,
        "reflection_faded": retouch_result.reflection_faded,
        "reflections_lifted": retouch_result.lifted_share,
        "specks_healed": retouch_result.specks_healed,
        "reflections_to_check": len(marks),
        "reflections_removed_auto": auto_removed,
        "used_outline": hint is not None,  # aligned on the piece as Sanal outlined it
        "feedback_used": used,  # what from his feedback this edit acted on, in words
        "fidelity_checked": fid is not None,
        "fidelity": None if fid is None else {"matches": fid.good_matches, "ssim": fid.ssim_on_matched_region,
                                              "coverage": fid.coverage},
        "exports": [str(p) for p in written],
    }


def outline_of(path: Path, bgr: np.ndarray, cfg: dict, folders: dict) -> np.ndarray | None:
    """The piece as Sanal outlined it on this photo in Needs your eyes (a mask of the photo's size), or None."""
    if not folders.get("reviews"):
        return None
    from calibration import learn
    try:
        return learn.piece_hint(Path(folders["reviews"]).expanduser(), Path(path), bgr, cfg)
    except Exception as e:  # noqa: BLE001 -- a damaged review never stops a photo, but the outline not being used is reported
        if folders.get("logs"):
            feedback_log.log_error(Path(folders["logs"]).expanduser(), where=f"outline not applied: {Path(path).name}", error=repr(e),
                                   trace="".join(traceback.format_exc().splitlines(True)[-6:]), file=str(path))
        return None


def save_finished(canvas: np.ndarray, path: Path, cfg: dict, folders: dict) -> list[Path]:
    """Writes every export size of a finished canvas for the raw at `path`
    (also used by the reflection touch-up). The SKU is not part of it: it is
    added afterwards, when wanted (add_sku)."""
    written = export.export_all(canvas, naming.output_stem(path.name, cfg), destination(path, cfg, folders), cfg)
    if written and cfg.get("vault", {}).get("keep", True) and folders.get("vault"):
        vault.keep_result(Path(folders["vault"]).expanduser(), path, written[0])
    return written


def add_sku(path: Path, exports: list[str], cfg: dict, folders: dict) -> list[Path] | str:
    """Copies of a finished photo's sizes with the SKU under the product, in the
    label folder beside them. Returns the copies, or why there are none."""
    label = naming.label_sku(path.name, cfg)
    if not label:
        return "There's no SKU in this file name."
    found = [Path(p) for p in exports if Path(p).exists()]
    if not found:
        return "The finished photo isn't there any more."
    return export.add_sku_to_exports(found, destination(path, cfg, folders), label, cfg) or "Couldn't write the copies."


def _route_to_exceptions(path: Path, sku: str | None, reason: str, folders: dict) -> None:
    """Make an exception visible: a line in the log the Exceptions tab reads,
    plus a copy of the raw file in exceptions/ (a copy, so nothing is ever
    lost if this step itself fails)."""
    copied = ""
    exceptions_dir = folders.get("exceptions")
    if exceptions_dir:
        try:
            dest = Path(exceptions_dir).expanduser() / path.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dest)
            copied = str(dest)
        except OSError:
            pass
    if folders.get("logs"):
        feedback_log.log_exception(Path(folders["logs"]).expanduser(), sku=sku, reason=reason,
                                   file_path=copied or str(path))


def _worker_loop(db_path: Path, cfg: dict, folders: dict, stop: threading.Event | None = None,
                 hold: Callable[[], bool] = lambda: False):
    db = JobStateDB(db_path)
    while not (stop and stop.is_set()):  # Pause: finish the photo in hand, take no new one
        job = db.claim_next()
        if job is None:
            return
        path = Path(job.path)
        try:
            result = process_one(path, cfg, folders, hold())
            if result["status"] == "done":
                db.mark_done(job.path, result["sku"], json.dumps(result))
            elif result["status"] == "review":
                db.mark_review(job.path, result["sku"], json.dumps(result))
            else:
                db.mark_exception(job.path, result.get("sku"), result["reason"])
                _route_to_exceptions(path, result.get("sku"), result["reason"], folders)
                if result.get("feedback_used") and folders.get("logs"):  # he gave feedback and the re-edit still stopped: Vivek must see it
                    feedback_log.log_error(Path(folders["logs"]).expanduser(), where=f"re-edit with feedback: {path.name}",
                                           error="stopped: " + result["reason"][:300] + " (used: " + "; ".join(result["feedback_used"]) + ")", file=str(path))
        except Exception as e:  # noqa: BLE001 -- a worker crash must not take the batch down
            short = f"The tool hit an error on this photo ({type(e).__name__}). Try again; if it comes back, press Send log (top bar or Edit tab) and send the file to Vivek."
            db.mark_failed(job.path, short)
            if folders.get("logs"):
                feedback_log.log_error(Path(folders["logs"]).expanduser(), where=f"editing {path.name}", error=repr(e),
                                       trace="".join(traceback.format_exc().splitlines(True)[-8:]), file=str(path))
            _route_to_exceptions(path, None, short, folders)


def run_batch(db_path: Path, cfg: dict, folders: dict, on_progress: Callable[[dict], None] | None = None,
              stop: threading.Event | None = None, hold: Callable[[], bool] = lambda: False):
    """Spins up the worker pool, waits for the queue to drain, then returns
    final counts. `on_progress` (optional) gets polled counts for a UI
    status bar. Only one batch may run against a database at a time (the
    app enforces this); requeue_interrupted assumes no worker is live."""
    db = JobStateDB(db_path)
    db.requeue_interrupted(max_attempts=cfg["job_queue"]["retry_attempts_on_crash"] + 1)

    workers = [
        threading.Thread(target=_worker_loop, args=(db_path, cfg, folders, stop, hold), daemon=True)
        for _ in range(_worker_count(cfg))
    ]
    for t in workers:
        t.start()

    interval = cfg["job_queue"]["heartbeat_interval_sec"]
    while any(t.is_alive() for t in workers):
        if on_progress:
            on_progress(db.counts())
        for t in workers:
            t.join(timeout=interval)

    return db.counts()
