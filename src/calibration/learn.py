"""
Reviews and learning: Sanal's verdict on each finished photo, his own
version when he retouches one himself, and what the tool learns from them.

A review lives in its own folder (reviews/<photo> <id>/): the raw, the
tool's finished photo as he saw it, his version if he gave one, and
review.json. Nothing here is a trained model. Each review becomes a target
value for a few plain settings, and a change is proposed only when enough
reviews agree (config.learning). A person applies a proposal (the app's
"Use this"); nothing changes silently, and every change can be undone.

Learned now:
  - framing per kind of piece (how big, how high): his version is measured
    directly; "too big / small / high / low" move the tool's value one step;
  - how much dark reflections on the gold are lifted: "gold too dark /
    bright" move it one step. Not measured from his versions: the lift
    moves the gold's overall brightness by 2 L* at most, while his versions
    differ by 4-5 L* in overall tone, which the owner ruled is not copied
    (colour stays as shot). Measuring would learn his tone, not the lift.
A review that doesn't complain about one of these says the value was right.
Everything else he marks (specks, floor reflection, colour...) is counted
and travels in the Send reviews bundle, for the next update.

On a bundle Sanal sent:  python -m calibration.learn <reviews folder>
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import time
import zipfile
from pathlib import Path

import cv2
import numpy as np

from image_engine import align, naming
from . import reflection_model
from pipeline.queue import read_image, why_unreadable

TAGS = {  # id: the words on the button
    "too_big": "Too big", "too_small": "Too small", "too_high": "Too high", "too_low": "Too low",
    "gold_too_dark": "Gold too dark", "gold_too_bright": "Gold too bright", "colour_changed": "Colour changed",
    "specks_left": "Black specks left", "detail_lost": "Detail lost", "reflection_left": "Camera reflection left",
    "floor_too_strong": "Floor reflection too strong", "floor_too_weak": "Floor reflection too weak",
    "background": "Background not clean", "cut_off": "Piece cut off",
    "piece_missed": "Part of the piece not found", "wrong_crop": "Crop or position is wrong",
    "dark_piece": "Piece is dark or black",
}
# What he can point at on a photo (Needs your eyes, or a finished photo): colour, words.
REGION_LABELS = {"problem": "Something is wrong here", "reflection": "A black reflection",
                 "keep": "Fine as it is", "piece": "The whole piece"}
_STEPS = {"too_big": ("fill", -1), "too_small": ("fill", 1), "too_high": ("centre", 1), "too_low": ("centre", -1),
          "gold_too_dark": ("lift", 1), "gold_too_bright": ("lift", -1),
          "floor_too_weak": ("shadow", 1), "floor_too_strong": ("shadow", -1)}
KIND_NAMES = {"idol": "Idols", "ring": "Rings", "earrings": "Earrings", "necklace": "Necklaces", "other": "Other pieces"}
LABEL_BAND = 0.86  # the SKU label sits below this share of the height


# ---------------- measuring ----------------
def framing_detail(bgr: np.ndarray, cfg: dict) -> dict | None:
    """How a finished photo is framed, measured the way the tool frames: `fill` is the longer of the body's
    width and height (top to the floor line) over the photo's side, `centre` the body's middle as a share of
    the height; `floor` is how bright the floor reflection under the piece is (L* above the backdrop, 0 when
    there is none)."""
    h_img, w_img = bgr.shape[:2]
    work = bgr.copy()
    work[int(h_img * LABEL_BAND):] = 0  # ponytail: no piece reaches the label band (necklaces end ~0.82)
    pieces = align.product_pieces(align.subject_mask(work, cfg), cfg)
    if not pieces:
        return None
    x, y, w, h = cv2.boundingRect(np.vstack(pieces))
    floor = align.floor_below_all_pieces(work, pieces)
    body = (floor - y) if floor is not None else h
    level = 0.0
    if floor is not None and body > 0:
        lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)[..., 0].astype(np.float32)
        r1 = min(floor + int(0.4 * body), int(h_img * LABEL_BAND))
        if r1 > floor:
            level = float(np.maximum(lab[floor:r1, x:x + w] - np.median(lab[:12]), 0).mean())
    return {"fill": round(max(w, body) / min(h_img, w_img), 4), "centre": round((y + body / 2) / h_img, 4),
            "floor": round(level, 2)}


def framing_of(bgr: np.ndarray, cfg: dict) -> tuple[float, float] | None:
    """(fill, centre) of a finished photo (see framing_detail)."""
    d = framing_detail(bgr, cfg)
    return None if d is None else (d["fill"], d["centre"])


def same_photo(a: np.ndarray, b: np.ndarray) -> bool:
    """True if b is a version of the same shot as a (keypoints line up)."""
    from calibration.calibrate import register

    def small(im):
        s = min(1.0, 1200 / max(im.shape[:2]))
        return cv2.resize(im, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    return register(small(a), small(b), min_inliers=40) is not None


# ---------------- storing reviews ----------------
def review_dir(root: Path, raw: Path) -> Path:
    return root / f"{raw.stem} {hashlib.sha1(str(raw).encode('utf-8')).hexdigest()[:8]}"


def load(root: Path, raw: Path) -> dict | None:
    f = review_dir(root, raw) / "review.json"
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
    except json.JSONDecodeError:
        return None


def all_reviews(root: Path) -> list[dict]:
    out = []
    for f in sorted(Path(root).glob("*/review.json")):
        try:
            out.append(json.loads(f.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            continue
    return out


def _write(d: Path, review: dict) -> None:
    tmp = d / "review.json.tmp"
    tmp.write_text(json.dumps(review, indent=1), encoding="utf-8")
    tmp.replace(d / "review.json")


def _start(root: Path, raw: Path, finished: Path | None, cfg: dict, app_version: str,
           source: Path | None = None) -> tuple[Path, dict]:
    """The review's folder, holding the raw and the tool's photo as seen now (none when the tool
    stopped on this photo: then there is no tool photo, and nothing of the tool's to measure).
    The review is filed under `raw` (the photo's path, however the file has moved since); the picture itself is
    copied from `source` (the vault's or Needs-your-eyes copy when the original is gone). A missing picture never
    stops the review being saved: what he marked and said is the part that cannot be made again."""
    d = review_dir(root, raw)
    d.mkdir(parents=True, exist_ok=True)
    review = load(root, raw) or {"raw": str(raw), "name": raw.name, "verdict": None, "tags": [], "note": "", "sanal": None}
    src = Path(source) if source else raw
    if not any(d.glob("raw.*")) and src.is_file():
        try:
            shutil.copy2(src, d / f"raw{src.suffix.lower()}")
        except OSError:
            pass
    sku = naming.label_sku(raw.name, cfg)
    review.update({"sku": sku, "kind": align.kind_of(cfg, sku) or "other", "app_version": app_version, "ts": time.time()})
    if finished is None or not Path(finished).is_file():
        return d, review
    try:
        shutil.copy2(finished, d / f"tool{Path(finished).suffix.lower()}")
    except OSError:
        return d, review
    tool = read_image(finished)
    fr = framing_of(tool, cfg) if tool is not None else None
    # ponytail: lift as set now, not when the photo was made; differs only if changed in between
    review["tool"] = {"fill": fr and fr[0], "centre": fr and fr[1], "lift": cfg["retouch"]["reflection_lift"]["strength"],
                      "shadow": cfg["retouch"]["reflection_fade"].get("strength", 1.0)}
    return d, review


def save_review(root: Path, raw: Path, finished: Path | None, cfg: dict, *, verdict: str, tags: list, note: str,
                app_version: str, source: Path | None = None) -> dict:
    if verdict not in ("good", "needs_work"):
        raise ValueError("Unknown verdict.")
    tags = [t for t in tags if t in TAGS] if verdict == "needs_work" else []
    d, review = _start(root, raw, finished, cfg, app_version, source)
    review.update({"verdict": verdict, "tags": tags, "note": (note or "").strip()})
    _write(d, review)
    return review


def attach_version(root: Path, raw: Path, finished: Path | None, version: Path, cfg: dict, app_version: str,
                   library: tuple[Path, Path] | None = None, source: Path | None = None) -> dict:
    """Sanal's own retouch of this photo: kept beside the tool's (if it made one), measured, and the raw
    and his version also go into the raw/final library the calibration reads (`library` = its two folders)."""
    src = Path(source) if source else raw
    mine, raw_img = read_image(version), read_image(src)
    if mine is None:
        raise ValueError("Couldn't open that photo. " + why_unreadable(version))
    if raw_img is None:
        raise ValueError("The original of this photo can't be read, so your version can't be checked against it. "
                         + why_unreadable(src))
    if not same_photo(raw_img, mine):
        raise ValueError("That photo doesn't match this one. Pick your version of the same shot.")
    d, review = _start(root, raw, finished, cfg, app_version, source)
    for old in d.glob("sanal.*"):
        old.unlink()
    shutil.copy2(version, d / f"sanal{version.suffix.lower()}")
    fr = framing_of(mine, cfg)
    review["sanal"] = {"file": version.name, "fill": fr and fr[0], "centre": fr and fr[1]}
    try:  # recorded only: how his version differs from the tool's (framing and floor); no automatic setting reads it
        tool_img = read_image(finished) if finished else None
        td, md = tool_img is not None and framing_detail(tool_img, cfg), framing_detail(mine, cfg)
        if td and md:
            review["compare"] = {"tool": td, "his": md, "gap": {k: round(td[k] - md[k], 4) for k in ("fill", "centre", "floor")}}
    except Exception:  # noqa: BLE001 -- a comparison that fails is just not recorded
        review.pop("compare", None)
    review["verdict"] = "needs_work"  # he made his own: the tool's wasn't right as it was
    _write(d, review)
    if library:
        tag = hashlib.sha1(str(raw).encode("utf-8")).hexdigest()[:8]
        for folder, src, name in ((library[0], src, f"{raw.stem} {tag}{raw.suffix.lower()}"),
                                  (library[1], version, f"{raw.stem} {tag}{version.suffix.lower()}")):
            try:
                folder.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, folder / name)
            except OSError:
                pass  # the pair is in the review folder anyway
    return review


# ---------------- pointing at parts of a photo ----------------
def clean_regions(regions) -> list[dict]:
    """Strokes he painted, kept only if well formed: {label, r (share of the photo's width), pts [[x, y]...] as shares}."""
    out = []
    for g in list(regions or [])[:200]:
        try:
            label = g["label"]
            pts = [[min(1.0, max(0.0, float(x))), min(1.0, max(0.0, float(y)))] for x, y in g["pts"][:4000]]
            r = min(0.2, max(0.0005, float(g["r"])))
        except (KeyError, TypeError, ValueError):
            continue
        if label in REGION_LABELS and pts:
            out.append({"label": label, "r": round(r, 5), "pts": [[round(x, 4), round(y, 4)] for x, y in pts]})
    return out


def region_mask(regions: list[dict], shape: tuple[int, int], label: str) -> np.ndarray:
    """The strokes of one label as a mask of the photo's size (0/255)."""
    h, w = shape
    mask = np.zeros((h, w), np.uint8)
    for g in regions:
        if g["label"] != label:
            continue
        r = max(1, round(g["r"] * w))
        pts = [(round(x * (w - 1)), round(y * (h - 1))) for x, y in g["pts"]]
        for k, p in enumerate(pts):
            cv2.circle(mask, p, r, 255, -1)
            if k:
                cv2.line(mask, pts[k - 1], p, 255, 2 * r)
    return mask


_COLOURS = {"problem": (60, 60, 255), "reflection": (214, 43, 255), "keep": (80, 200, 80), "piece": (255, 160, 40)}  # BGR


def render_highlights(img: np.ndarray, regions: list[dict]) -> np.ndarray:
    """The photo with each labelled stroke tinted over it, for whoever reads the review."""
    out = img.astype(np.float32)
    for label, colour in _COLOURS.items():
        m = cv2.GaussianBlur(region_mask(regions, img.shape[:2], label), (0, 0), 1.5).astype(np.float32)[..., None] / 255.0
        out = out * (1 - 0.55 * m) + np.array(colour, np.float32) * 0.55 * m
    return np.clip(out, 0, 255).astype(np.uint8)


def save_feedback(root: Path, raw: Path, finished: Path | None, cfg: dict, *, tags: list, note: str, regions,
                  on: str, reason: str, app_version: str, source: Path | None = None) -> dict:
    """What he said about a photo the tool stopped on (or any finished one): the marks he painted on it
    (`on` = "raw" or "finished", the picture they were painted on), what is wrong, and a note."""
    d, review = _start(root, raw, finished, cfg, app_version, source)
    regions = clean_regions(regions)
    on = on if on in ("raw", "finished") else "raw"
    # Marks are kept for one picture only (`regions_on`), but the piece he outlined on the raw is what frames the photo
    # (piece_hint): marking the finished photo afterwards must not lose it, so it is kept aside in `piece_regions`.
    was = review.get("regions") if review.get("regions_on", "raw") == "raw" else review.get("piece_regions")
    review["piece_regions"] = [g for g in (was or []) if g.get("label") == "piece"] if on == "finished" else []
    review.update({"verdict": "needs_work", "tags": [t for t in tags if t in TAGS], "note": (note or "").strip(),
                   "regions": regions, "regions_on": on, "stopped": reason or None})
    held_pic = next(d.glob("tool.*" if on == "finished" else "raw.*"), None)
    base = read_image(held_pic) if held_pic is not None else None  # no picture kept (moved away): the marks are still saved
    if base is not None:
        small = base if max(base.shape[:2]) <= 1600 else cv2.resize(
            base, None, fx=1600 / max(base.shape[:2]), fy=1600 / max(base.shape[:2]), interpolation=cv2.INTER_AREA)
        cv2.imencode(".jpg", render_highlights(small, regions), [cv2.IMWRITE_JPEG_QUALITY, 88])[1].tofile(str(d / "highlights.jpg"))
        if regions and review.get("regions_on") == "raw":
            piece = region_mask(regions, base.shape[:2], "piece")
            if piece.any():  # how close the tool's own find of the piece was to what he outlined (for the log)
                found = align.subject_mask(base, cfg) > 0
                outlined = cv2.morphologyEx(piece, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8)) > 0
                review["piece_overlap"] = round(float((found & outlined).sum() / max(1, (found | outlined).sum())), 3)
    _write(d, review)
    return review


def piece_hint(root: Path, raw: Path, bgr: np.ndarray, cfg: dict) -> np.ndarray | None:
    """Where he said the piece is (stroked "The whole piece" on the raw): the parts of a looser find of
    the backdrop's difference that his strokes touch, plus his strokes themselves. None if he did not."""
    r = load(root, raw)
    if not r:
        return None
    strokes = region_mask((r.get("regions") if r.get("regions_on", "raw") == "raw" else r.get("piece_regions")) or [], bgr.shape[:2], "piece")
    if not strokes.any():
        return None
    loose = {**cfg, "alignment": {**cfg["alignment"], "background_diff_threshold": 6}}
    found = align.subject_mask(bgr, loose)
    n, lab = cv2.connectedComponents(found)
    hit = np.unique(lab[(strokes > 0) & (found > 0)])
    keep = np.isin(lab, hit[hit > 0]).astype(np.uint8) * 255
    k = max(3, round(0.004 * max(bgr.shape[:2])) | 1)
    return cv2.morphologyEx(np.maximum(keep, strokes), cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))


def photo_cfg(root: Path, raw: Path, cfg: dict) -> tuple[dict, list[str]]:
    """The settings for re-editing THIS photo with what he said about it: each "too big / too small / too high / too low /
    gold too dark / gold too bright / floor too weak / floor too strong" tag moves its value one learning step (both ways
    on one knob cancel). Returns (a copy of the settings, what was changed in words); the settings themselves are untouched."""
    import copy
    r = load(root, raw)
    if not r or not r.get("tags"):
        return cfg, []
    steps = cfg["learning"]["step"]
    kind = align.kind_of(cfg, naming.label_sku(Path(raw).name, cfg))
    out, said = copy.deepcopy(cfg), []
    for knob in ("fill", "centre", "lift", "shadow"):
        moves = {_STEPS[t][1] for t in r["tags"] if t in _STEPS and _STEPS[t][0] == knob}
        if len(moves) != 1:
            continue
        cur, path = _current(out, knob, kind if kind in out["alignment"]["by_kind"] else "other")
        new = cur + moves.pop() * steps[knob]
        node = out
        for k in path[:-1]:
            node = node[k]
        node[path[-1]] = new
        said.append(_say(knob, kind, cur, new))
    return out, said


def has_feedback(root: Path, raw: Path, cfg: dict) -> bool:
    """Did he say something this photo's re-edit can act on: a piece outline, or a size / position / gold / floor tag that
    does not cancel (too big AND too small say nothing)?"""
    r = load(root, raw)
    if not r:
        return False
    return bool(photo_cfg(root, raw, cfg)[1]) or any(g.get("label") == "piece" for g in (r.get("regions") or []) + (r.get("piece_regions") or []))


# ---------------- learning ----------------
def _target(review: dict, knob: str, step: float) -> float | None:
    """What this review says the value should have been."""
    mine = (review.get("sanal") or {}).get(knob)
    if mine is not None:
        return float(mine)
    base = (review.get("tool") or {}).get(knob)
    if base is None or review.get("verdict") is None:
        return None
    moves = {_STEPS[t][1] for t in review.get("tags", []) if t in _STEPS and _STEPS[t][0] == knob}
    if len(moves) > 1:
        return None  # marked both ways
    return float(base) + (moves.pop() * step if moves else 0.0)


def _current(cfg: dict, knob: str, kind: str | None) -> tuple[float, list]:
    if knob == "lift":
        return cfg["retouch"]["reflection_lift"]["strength"], ["retouch", "reflection_lift", "strength"]
    if knob == "shadow":
        return cfg["retouch"]["reflection_fade"].get("strength", 1.0), ["retouch", "reflection_fade", "strength"]
    key = "target_fill_ratio" if knob == "fill" else "body_centre_y"
    if kind == "other":
        return cfg["alignment"][key], ["alignment", key]
    return cfg["alignment"]["by_kind"][kind][key], ["alignment", "by_kind", kind, key]


def _say(knob: str, kind: str | None, cur: float, new: float) -> str:
    if knob == "shadow":
        return f"Floor shadow: keep {'more' if new > cur else 'less'} of it under the piece ({cur:.2f} → {new:.2f})"
    if knob == "lift":
        return f"Gold: lift dark reflections {'more' if new > cur else 'less'} ({cur:.2f} → {new:.2f})"
    name = KIND_NAMES.get(kind, kind)
    if knob == "fill":
        return f"{name}: {'smaller' if new < cur else 'bigger'} in the photo ({cur:.0%} → {new:.0%} of its height)"
    return f"{name}: placed {'higher' if new < cur else 'lower'} ({cur:.0%} → {new:.0%} down the photo)"


def _groups(reviews: list[dict], cfg: dict) -> dict:
    lcfg, kinds = cfg["learning"], cfg["alignment"]["by_kind"]
    groups: dict = {}
    for r in sorted(reviews, key=lambda r: r.get("ts", 0)):
        kind = r.get("kind") or "other"
        if kind != "other" and kind not in kinds:
            continue  # a kind no longer in the settings
        for knob in ("fill", "centre", "lift", "shadow"):
            t = _target(r, knob, lcfg["step"][knob])
            if t is not None:
                groups.setdefault((knob, None if knob in ("lift", "shadow") else kind), []).append((t, r))
    return {k: v[-lcfg["recent"]:] for k, v in groups.items()}


def propose(reviews: list[dict], cfg: dict) -> list[dict]:
    """Setting changes the reviews agree on, with the evidence in plain words."""
    lcfg, out = cfg["learning"], []
    for (knob, kind), items in _groups(reviews, cfg).items():
        if len(items) < lcfg["min_reviews"]:
            continue
        lo, hi = lcfg["range"][knob]
        new = round(min(hi, max(lo, float(np.median([t for t, _ in items])))), 2)
        cur, path = _current(cfg, knob, kind)
        if abs(new - cur) < lcfg["min_change"][knob] - 1e-9:
            continue
        versions = sum((r.get("sanal") or {}).get(knob) is not None for _, r in items)
        said = sum(any(_STEPS.get(t, ("",))[0] == knob for t in r.get("tags", [])) for _, r in items)
        parts = [f"{versions} of your own versions" if versions else "", f"{said} marked by you" if said else "",
                 f"{len(items) - versions - said} fine as they were" if len(items) - versions - said else ""]
        out.append({"id": f"{knob}:{kind or 'all'}", "knob": knob, "kind": kind, "path": path, "current": cur,
                    "value": new, "what": _say(knob, kind, cur, new),
                    "evidence": f"From {len(items)} reviews: " + ", ".join(x for x in parts if x) + "."})
    return out


def finder_counts(touchups: list[dict], cfg: dict) -> dict:
    """From the Fix reflections log (latest `recent` photos with outlines or
    hand fixes): outlines shown, outlines Sanal fixed, reflections he fixed
    that the tool hadn't outlined."""
    rows = [t for t in touchups if t.get("type") == "touchup"
            and (t.get("marks") or any(c.get("result") == "fixed" for c in t.get("clicks", [])))]
    rows = rows[-cfg["learning"]["recent"]:]
    shown = sum(not m.get("manual") for t in rows for m in t.get("marks", []))  # the tool's own, not blacks he pointed at
    fixed = sum(m.get("fixed", False) for t in rows for m in t.get("marks", []) if not m.get("manual"))
    missed = 0
    for t in rows:
        kept = []  # fixes still in place after any Undo: was each on an outline?
        for c in t.get("clicks", []):
            if c.get("result") == "fixed":
                kept.append(bool(c.get("marked")))
            elif c.get("result") == "undo" and kept:
                kept.pop()
        missed += t.get("saved", True) * kept.count(False)
    return {"photos": len(rows), "shown": shown, "fixed": fixed, "missed": missed}


def propose_finder(touchups: list[dict], cfg: dict) -> list[dict]:
    """Outline more when Sanal keeps finding reflections the tool missed and
    the outlines it shows are mostly right; outline fewer when he leaves most
    of them alone."""
    fl, c = cfg["learning"]["finder"], finder_counts(touchups, cfg)
    if c["photos"] < fl["min_photos"]:
        return []
    cur = cfg["touchup"]["find"]["dark_below"]
    right = c["fixed"] / c["shown"] if c["shown"] else 0.0
    if c["missed"] > c["fixed"] and (right >= 0.5 or not c["shown"]):
        new, what = cur + fl["step"], "Reflections: outline more of the dark areas as likely reflections"
    elif c["shown"] >= 2 * fl["min_photos"] and right < 0.25:
        new, what = cur - fl["step"], "Reflections: outline fewer areas, only the darkest"
    else:
        return []
    lo, hi = fl["range"]
    new = round(min(hi, max(lo, new)), 2)
    if abs(new - cur) < 1e-9:
        return []
    return [{"id": "finder:all", "knob": "finder", "kind": None, "path": ["touchup", "find", "dark_below"],
             "current": cur, "value": new, "what": f"{what} ({cur:.2f} → {new:.2f})",
             "evidence": f"From {c['photos']} photos: {c['fixed']} of the {c['shown']} outlines you fixed, "
                         f"{c['missed']} reflections you found yourself."}]


def propose_reflections(ev: dict, cfg: dict) -> list[dict]:
    """Offer to pick (then to finish without a check) the reflections the tool has shown it is sure of,
    once replaying Sanal's own decisions says it would have been right often enough."""
    mode = cfg["learning"]["reflections"]["mode"]
    out = []
    for want, key, what in (("pick", "pick", "Reflections: pick the ones the tool is sure of for you (you can untick)"),
                            ("auto", "auto", "Reflections: finish photos without waiting for your check when every outline is one it is sure of")):
        g = ev[key]
        if g["ready"] and (mode, want) in (("suggest", "pick"), ("suggest", "auto"), ("pick", "auto")):
            out.append({"id": f"reflections:{want}", "knob": "reflections", "kind": None,
                        "path": ["learning", "reflections", "mode"], "current": mode, "value": want, "what": what,
                        "evidence": f"Replaying your {ev['outlines']} decisions in order, the outlines it rated {g['p']:.0%} or more "
                                    f"were ones you removed in {g['right']} of {g['n']} cases ({g['precision']:.0%})."})
    return out


def pointed_counts(reviews: list[dict]) -> dict:
    """What he has pointed at on photos, and how many photos the tool stopped on that he gave feedback or his own version for."""
    from collections import Counter
    marked = [r for r in reviews if r.get("regions")]
    by = Counter(g["label"] for r in marked for g in r["regions"])
    overlaps = sorted(r["piece_overlap"] for r in marked if r.get("piece_overlap") is not None)
    return {"photos": len(marked), "areas": sum(by.values()), "by_label": [{"label": REGION_LABELS[k], "n": n} for k, n in by.most_common()],
            "stopped": sum(1 for r in reviews if r.get("stopped") is not None or r.get("tool") is None),
            "outline_match": overlaps[len(overlaps) // 2] if overlaps else None}


def compare_summary(reviews: list[dict]) -> dict | None:
    """His own versions against the tool's (reviews with a `compare`): how many, and the typical gap in fill, centre and
    floor brightness (median; `bias` keeps the sign: tool minus his). None when there are none. Information only."""
    gaps = [r["compare"]["gap"] for r in reviews if r.get("compare")]
    if not gaps:
        return None
    med = lambda xs: sorted(xs)[len(xs) // 2]
    return {"n": len(gaps), **{k: {"typical": round(med([abs(g[k]) for g in gaps]), 4), "bias": round(med([g[k] for g in gaps]), 4)}
                                for k in ("fill", "centre", "floor")}}


def summary(reviews: list[dict], cfg: dict, touchups: list[dict] = ()) -> dict:
    done = [r for r in reviews if r.get("verdict")]
    by_version: dict = {}
    for r in done:
        v = by_version.setdefault(r.get("app_version", "?"), {"good": 0, "total": 0})
        v["total"] += 1
        v["good"] += r["verdict"] == "good"
    tags: dict = {}
    for r in done:
        for t in r.get("tags", []):
            tags[t] = tags.get(t, 0) + 1
    need = cfg["learning"]["min_reviews"]
    ev = reflection_model.evidence(list(touchups), cfg)
    progress = sorted({KIND_NAMES.get(kind, kind): len(items) for (knob, kind), items in _groups(done, cfg).items()
                       if knob == "fill" and len(items) < need}.items())
    return {
        "reviews": len(done), "good": sum(r["verdict"] == "good" for r in done),
        "versions": sum(bool(r.get("sanal")) for r in done),
        "by_version": [{"version": k, **v} for k, v in sorted(by_version.items(), key=lambda kv: _vkey(kv[0]))],
        "tags": [{"tag": TAGS[t], "count": n} for t, n in sorted(tags.items(), key=lambda kv: -kv[1])],
        "progress": [{"kind": k, "reviews": n, "needed": need} for k, n in progress],
        "proposals": propose(done, cfg) + propose_finder(list(touchups), cfg) + propose_reflections(ev, cfg),
        "finder": finder_counts(list(touchups), cfg),
        "reflections": ev,
        "pointed": pointed_counts(done),
        "compare": compare_summary(done),
    }


def _vkey(v: str) -> tuple:
    return tuple(int(x) if x.isdigit() else 0 for x in v.split("."))


def share_bundle(root: Path, extra: list[Path], dest_zip: Path) -> Path:
    """Every review (photos included) plus the given files, in one zip."""
    dest_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(Path(root).rglob("*")):
            if p.is_file() and not p.name.endswith(".tmp"):
                zf.write(p, arcname=str(Path("reviews") / p.relative_to(root)))
        for p in extra:
            if p.exists():
                zf.write(p, arcname=p.name)
    return dest_zip


if __name__ == "__main__":
    cfg = json.loads((Path(__file__).resolve().parents[2] / "config" / "settings.default.json").read_text(encoding="utf-8"))
    print(json.dumps(summary(all_reviews(Path(sys.argv[1])), cfg), indent=1, ensure_ascii=False))
