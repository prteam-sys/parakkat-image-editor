"""
Alignment + crop.

Deterministic, classical computer vision -- no AI call, no per-image cost.
Finds the product against its (near-uniform) background, straightens it,
centers it in a square canvas at a consistent fill ratio, and reports a
confidence score. Low confidence routes to the exceptions queue instead of
silently shipping a bad crop -- see config.alignment.min_confidence_to_auto_apply.

Background colour is MEASURED from the photo's border, never assumed:
Parakkat's house style is gold on pure black, and a white-assuming version
of this module pasted every product as a black box on a white canvas (found
in the 2026-12-07 real-photo test). The same measured colour is used for the
canvas, the rotation fill, the retouch mask and the export padding.

A product can be several separate pieces (earring pairs, a necklace set with
its earrings). The crop covers every significant piece, not just the
largest -- the largest-only version silently dropped one earring of a pair.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import cv2
import numpy as np


@dataclass
class AlignResult:
    image: np.ndarray
    confidence: float
    rotation_deg: float
    fill_ratio: float
    notes: str = ""
    pieces: int = 0
    floor_y: int | None = None  # canvas row where the product meets a glossy floor
    body_height: int = 0  # canvas px from the product's top to the floor (or its bottom)
    subject: np.ndarray | None = None  # the piece as Sanal outlined it, on the canvas (0/255); None = the tool's own find


def background_color(bgr: np.ndarray, border_px: int) -> np.ndarray:
    """Median colour of the image border -- the backdrop, whatever colour it is."""
    border = np.concatenate(
        [
            bgr[:border_px, :].reshape(-1, 3),
            bgr[-border_px:, :].reshape(-1, 3),
            bgr[:, :border_px].reshape(-1, 3),
            bgr[:, -border_px:].reshape(-1, 3),
        ]
    )
    return np.median(border, axis=0)


def subject_mask(bgr: np.ndarray, cfg: dict) -> np.ndarray:
    """Everything that differs from the backdrop by more than the backdrop's
    own noise. The threshold is set from the border's noise level, not from
    the whole image's spread -- the old spread-based threshold rose with the
    amount of gold in frame and erased fine chains and shaded gold."""
    acfg = cfg["alignment"]
    border_px = acfg["background_sample_border_px"]
    bg = background_color(bgr, border_px)
    diff = np.linalg.norm(bgr.astype(np.float32) - bg.astype(np.float32), axis=2)
    edge = np.concatenate([diff[:border_px].ravel(), diff[-border_px:].ravel(),
                           diff[:, :border_px].ravel(), diff[:, -border_px:].ravel()])
    # 90th percentile, not max/99th: a chain running off the frame edge puts
    # gold in the border sample, and a high percentile then read the gold as
    # "noise" and erased the whole product (seen on a real catalogue photo).
    thresh = max(float(acfg["background_diff_threshold"]), float(np.percentile(edge, 90)) * 1.5)
    mask = (diff > thresh).astype(np.uint8) * 255

    # Clean up: close small gaps, drop speckle noise.
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel, iterations=2)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel, iterations=1)
    return mask


def product_pieces(mask: np.ndarray, cfg: dict) -> list:
    """Every contour big enough to be part of the product (a piece at least
    min_piece_area_ratio of the largest one); smaller blobs are dust."""
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return []
    largest = max(cv2.contourArea(c) for c in contours)
    floor = largest * cfg["alignment"]["min_piece_area_ratio"]
    return [c for c in contours if cv2.contourArea(c) >= floor]


def find_floor_line(bgr: np.ndarray, mask: np.ndarray, min_score: float = 0.05) -> int | None:
    """Row where the product stands on Neuroviz's glossy floor, or None.

    Below the contact line the frame holds a dimmer, upside-down copy of the
    product's base. Score each row by how well the band just below mirrors
    the band just above (horizontal-edge pattern, so brightness differences
    don't matter) times how much darker the band below is (a reflection
    never outshines the metal). Only the lower 40% of the subject is
    searched (the reflection is at most ~0.4 of the body's height, and a
    bangle seen front-on is mirror-symmetric about its own middle). The best
    row is then snapped to the sharpest brightness drop nearby, the real
    contact line.

    Checked on Sanal's first 13 raw/final pairs: all 13 within 8 px of the
    floor his edit implies (2026-12-07). On 16 finished store photos it put
    the line at each product's base, never through a piece. Too high is the
    harmful direction (it would darken the product itself)."""
    ys, xs = np.nonzero(mask)
    if len(ys) == 0:
        return None
    top, bot = ys.min(), ys.max() + 1
    g = cv2.cvtColor(bgr[top:bot, xs.min():xs.max() + 1], cv2.COLOR_BGR2GRAY).astype(np.float32)
    k = min(1.0, 300 / g.shape[0])  # coarse is plenty for a row index
    g = cv2.resize(g, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
    m = cv2.resize(mask[top:bot, xs.min():xs.max() + 1], (g.shape[1], g.shape[0]), interpolation=cv2.INTER_NEAREST) > 0
    gx = np.abs(cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3))
    h = g.shape[0]
    best, best_y = min_score, None
    for y in range(int(0.6 * h), h - max(6, int(0.06 * h))):
        d = min(y, h - y, int(0.12 * h))
        # Per product pixel, not per band: the lower half of a round piece is
        # narrower (less gold in the band) but not dimmer, a reflection is.
        lo_m, up_m = m[y:y + d], m[y - d:y]
        if not lo_m.any() or not up_m.any():
            continue
        darker = 1 - min(1.0, g[y:y + d][lo_m].mean() / max(1e-3, g[y - d:y][up_m].mean()))
        a, b = gx[y - d:y][::-1], gx[y:y + d]
        a, b = a - a.mean(), b - b.mean()
        score = (a * b).sum() / (np.sqrt((a * a).sum() * (b * b).sum()) + 1e-6) * darker
        if score > best:
            best, best_y = score, y
    if best_y is None:
        return None
    p95 = np.convolve(np.percentile(g, 95, axis=1), np.ones(3) / 3, "same")
    w = max(2, int(0.06 * h))
    lo, hi = max(1, best_y - w), min(h - 1, best_y + w)
    snapped = lo + int(np.argmax(p95[lo - 1:hi - 1] - p95[lo:hi]))
    return int(top + snapped / k)


def floor_below_all_pieces(bgr: np.ndarray, pieces: list) -> int | None:
    """One floor row that is never above any piece. A pair placed at
    different depths stands on different contact lines (the nearer piece
    sits lower in the frame), so take the lowest; a piece with no
    reflection counts with its own bottom edge. None if nothing reflects."""
    floors, found = [], False
    for c in pieces:
        pm = np.zeros(bgr.shape[:2], np.uint8)
        cv2.drawContours(pm, [c], -1, 255, thickness=cv2.FILLED)
        f = find_floor_line(bgr, pm)
        found |= f is not None
        floors.append(f if f is not None else int(c[:, 0, 1].max()) + 1)
    return max(floors) if found else None


def kind_of(cfg: dict, sku: str | None) -> str | None:
    """The kind of piece (a by_kind name) from the SKU: the first whose sku
    pattern matches, or None (framed with the default values)."""
    for name, kind in cfg["alignment"].get("by_kind", {}).items():
        if sku and re.match(kind["sku"], sku):
            return name
    return None


def framing(cfg: dict, sku: str | None) -> dict:
    """Alignment settings for this piece. Sanal frames by kind (measured on his
    live store photos, 2026-12-11): rings and earrings small, necklaces big
    and higher."""
    acfg, name = cfg["alignment"], kind_of(cfg, sku)
    if name is None:
        return acfg
    kind = acfg["by_kind"][name]
    return {**acfg, "target_fill_ratio": kind["target_fill_ratio"], "body_centre_y": kind["body_centre_y"]}


def align_and_crop(bgr: np.ndarray, cfg: dict, sku: str | None = None, hint: np.ndarray | None = None) -> AlignResult:
    """`hint`: a mask (0/255, the photo's size) of where the piece is, drawn by Sanal on a photo the tool stopped on;
    used in place of the tool's own find of the piece."""
    acfg = framing(cfg, sku)
    subject = (lambda im: subject_mask(im, cfg)) if hint is None else (lambda im: hint)  # `hint` is turned with the photo below
    canvas_w, canvas_h = acfg["canvas_size_px"]
    target_fill = acfg["target_fill_ratio"]
    max_rot = acfg["max_rotation_correction_deg"]
    bg = background_color(bgr, acfg["background_sample_border_px"])
    if 0 < bg.max() <= acfg["black_backdrop_below"]:
        # A near-black backdrop is meant to be black (house style): set it as
        # the black point, like Levels in Photoshop. Two of the first 15
        # Neuroviz raws came in at 2 and 9; Sanal blacked out the border by
        # hand and left a visible grey box mid-frame.
        # Only off the product: a global Levels also darkened and shifted the
        # product's own colour (the owner's rule: colour stays as shot).
        keep = cv2.GaussianBlur(subject(bgr), (0, 0), 2).astype(np.float32)[..., None] / 255.0
        levels = (bgr.astype(np.float32) - bg) * (255.0 / (255.0 - bg))
        bgr = np.clip(np.round(levels * (1 - keep) + bgr * keep), 0, 255).astype(np.uint8)
        bg = np.zeros(3)
    bg_fill = tuple(int(c) for c in bg)

    pieces = product_pieces(subject(bgr), cfg)
    total_area = sum(cv2.contourArea(c) for c in pieces)
    if not pieces or total_area < (bgr.shape[0] * bgr.shape[1] * acfg["min_subject_area_ratio"]):
        # Nothing confidently distinguishable from the background.
        return AlignResult(image=bgr, confidence=0.0, rotation_deg=0.0, fill_ratio=0.0,
                           notes="no_subject_found")

    rect = cv2.minAreaRect(np.vstack(pieces))
    (cx, cy), (rw, rh), angle = rect

    # OpenCV's angle convention: normalize to the smallest correction needed
    # to make the long edge of the bounding box horizontal or vertical.
    correction = angle
    if rw < rh:
        correction = angle - 90
    # Fold into [-45, 45]
    while correction > 45:
        correction -= 90
    while correction < -45:
        correction += 90

    rotation_applied = 0.0
    working = bgr
    if abs(correction) > 0.5 and abs(correction) <= max_rot:
        h, w = bgr.shape[:2]
        M = cv2.getRotationMatrix2D((w / 2, h / 2), correction, 1.0)
        # Fill the uncovered corners with the measured backdrop: a white fill
        # on a black photo became "the subject" and broke the crop.
        working = cv2.warpAffine(bgr, M, (w, h), flags=cv2.INTER_CUBIC,
                                 borderMode=cv2.BORDER_CONSTANT, borderValue=bg_fill)
        rotation_applied = correction
        # Re-detect on the straightened image for an accurate crop box.
        if hint is not None:
            hint = cv2.warpAffine(hint, M, (w, h), flags=cv2.INTER_NEAREST, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
        pieces = product_pieces(subject(working), cfg)
        if not pieces:
            return AlignResult(image=bgr, confidence=0.0, rotation_deg=0.0, fill_ratio=0.0,
                               notes="lost_subject_after_rotation")

    x, y, w, h = cv2.boundingRect(np.vstack(pieces))
    piece_mask = np.zeros(working.shape[:2], np.uint8)
    cv2.drawContours(piece_mask, pieces, -1, 255, thickness=cv2.FILLED)

    # On a glossy floor, frame the BODY and let the reflection hang below it:
    # Sanal centres the product itself, not product-plus-reflection (centre
    # 0.49 of the height in his 2026-12-10 edits, 0.49-0.50 in his first 13).
    floor = floor_below_all_pieces(working, pieces)
    body_h = (floor - y) if floor is not None else h

    # Scale directly off the TIGHT bounding box's limiting dimension so the
    # longer side of the subject lands at exactly target_fill of the
    # canvas, whatever the subject's aspect ratio. (An earlier version padded
    # w and h by the same fractional pad_ratio before letterbox-fitting into
    # the square canvas -- that preserves the box's original aspect ratio,
    # so for a non-square subject like a chain laid out flat (wide, short)
    # the short dimension ends up scaled far below target_fill once the
    # long dimension is fit to the canvas edge, which understated fill_ratio
    # and tanked confidence on perfectly good crops. Scaling straight off
    # max(w, h) makes fill_ratio -- and therefore confidence -- correct for
    # square and elongated products alike.)
    limiting_dim = max(w, body_h)
    canvas_limiting_dim = min(canvas_w, canvas_h)
    scale = (target_fill * canvas_limiting_dim) / limiting_dim
    new_w, new_h = max(1, round(w * scale)), max(1, round(h * scale))

    cropped = working[y:y + h, x:x + w]
    resized = cv2.resize(cropped, (new_w, new_h), interpolation=cv2.INTER_CUBIC)

    # Blend the crop onto a clean backdrop through a soft mask of the product
    # (plus a small margin) so the crop box's edges never show, even when
    # the raw backdrop isn't perfectly uniform.
    margin = max(3, round(0.01 * limiting_dim))
    piece_mask = cv2.dilate(piece_mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * margin + 1,) * 2))
    alpha = cv2.resize(piece_mask[y:y + h, x:x + w], (new_w, new_h), interpolation=cv2.INTER_LINEAR)
    alpha = cv2.GaussianBlur(alpha, (0, 0), max(1.0, margin * scale / 2)).astype(np.float32)[..., None] / 255.0

    canvas = np.empty((canvas_h, canvas_w, 3), dtype=np.uint8)
    canvas[:] = bg_fill
    # Body centred; a long reflection may run past the canvas edge, so clip.
    ox, oy = (canvas_w - new_w) // 2, round(canvas_h * acfg["body_centre_y"] - body_h * scale / 2)
    sx, sy = max(0, -ox), max(0, -oy)
    cw, ch = min(new_w - sx, canvas_w - max(0, ox)), min(new_h - sy, canvas_h - max(0, oy))
    dst = canvas[max(0, oy):max(0, oy) + ch, max(0, ox):max(0, ox) + cw]
    a = alpha[sy:sy + ch, sx:sx + cw]
    dst[:] = np.clip(resized[sy:sy + ch, sx:sx + cw] * a + dst * (1 - a), 0, 255).astype(np.uint8)

    fill_ratio = max(w, body_h) * scale / canvas_limiting_dim
    floor_y = None if floor is None else oy + round(body_h * scale)

    # Confidence: penalize (a) subject touching the original frame edge
    # (may be clipped), (b) very large rotation corrections, (c) a fill
    # ratio far from what we targeted (suggests the crop box was wrong).
    # A floor reflection running off the bottom is normal for Neuroviz
    # (11 of 13 raws), not a clipped product.
    bottom_is_reflection = floor is not None and floor < working.shape[0] - 2
    edge_touch = (x <= 2 or y <= 2 or x + w >= working.shape[1] - 2
                  or (y + h >= working.shape[0] - 2 and not bottom_is_reflection))
    fill_error = abs(fill_ratio - target_fill)
    confidence = 1.0
    if edge_touch:
        confidence -= 0.35
    confidence -= min(0.3, abs(rotation_applied) / max_rot * 0.3)
    confidence -= min(0.3, fill_error * 2.0)
    confidence = max(0.0, min(1.0, confidence))

    subj = None
    if hint is not None:  # the outline carried onto the canvas the same way the photo was, for the steps after this one
        grown = cv2.dilate(piece_mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
        part = cv2.resize(cv2.bitwise_and(hint, grown)[y:y + h, x:x + w], (new_w, new_h), interpolation=cv2.INTER_NEAREST)
        subj = np.zeros((canvas_h, canvas_w), np.uint8)
        subj[max(0, oy):max(0, oy) + ch, max(0, ox):max(0, ox) + cw] = part[sy:sy + ch, sx:sx + cw]
    return AlignResult(
        image=canvas,
        confidence=round(confidence, 3),
        rotation_deg=round(rotation_applied, 2),
        fill_ratio=round(fill_ratio, 3),
        notes="edge_touch" if edge_touch else "",
        pieces=len(pieces),
        floor_y=floor_y,
        body_height=round(body_h * scale),
        subject=subj,
    )
