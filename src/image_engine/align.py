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


def align_and_crop(bgr: np.ndarray, cfg: dict) -> AlignResult:
    acfg = cfg["alignment"]
    canvas_w, canvas_h = acfg["canvas_size_px"]
    target_fill = acfg["target_fill_ratio"]
    max_rot = acfg["max_rotation_correction_deg"]
    bg = background_color(bgr, acfg["background_sample_border_px"])
    bg_fill = tuple(int(c) for c in bg)

    pieces = product_pieces(subject_mask(bgr, cfg), cfg)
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
        pieces = product_pieces(subject_mask(working, cfg), cfg)
        if not pieces:
            return AlignResult(image=bgr, confidence=0.0, rotation_deg=0.0, fill_ratio=0.0,
                               notes="lost_subject_after_rotation")

    x, y, w, h = cv2.boundingRect(np.vstack(pieces))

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
    limiting_dim = max(w, h)
    canvas_limiting_dim = min(canvas_w, canvas_h)
    scale = (target_fill * canvas_limiting_dim) / limiting_dim
    new_w, new_h = max(1, round(w * scale)), max(1, round(h * scale))
    new_w, new_h = min(new_w, canvas_w), min(new_h, canvas_h)

    cropped = working[y:y + h, x:x + w]
    resized = cv2.resize(cropped, (new_w, new_h), interpolation=cv2.INTER_CUBIC)

    # Blend the crop onto a clean backdrop through a soft mask of the product
    # (plus a small margin) so the crop box's edges never show, even when
    # the raw backdrop isn't perfectly uniform.
    piece_mask = np.zeros(working.shape[:2], np.uint8)
    cv2.drawContours(piece_mask, pieces, -1, 255, thickness=cv2.FILLED)
    margin = max(3, round(0.01 * limiting_dim))
    piece_mask = cv2.dilate(piece_mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * margin + 1,) * 2))
    alpha = cv2.resize(piece_mask[y:y + h, x:x + w], (new_w, new_h), interpolation=cv2.INTER_LINEAR)
    alpha = cv2.GaussianBlur(alpha, (0, 0), max(1.0, margin * scale / 2)).astype(np.float32)[..., None] / 255.0

    canvas = np.empty((canvas_h, canvas_w, 3), dtype=np.uint8)
    canvas[:] = bg_fill
    ox, oy = (canvas_w - new_w) // 2, (canvas_h - new_h) // 2
    region = canvas[oy:oy + new_h, ox:ox + new_w].astype(np.float32)
    canvas[oy:oy + new_h, ox:ox + new_w] = np.clip(resized * alpha + region * (1 - alpha), 0, 255).astype(np.uint8)

    fill_ratio = max(new_w / canvas_w, new_h / canvas_h)

    # Confidence: penalize (a) subject touching the original frame edge
    # (may be clipped), (b) very large rotation corrections, (c) a fill
    # ratio far from what we targeted (suggests the crop box was wrong).
    edge_touch = (x <= 2 or y <= 2 or x + w >= working.shape[1] - 2 or y + h >= working.shape[0] - 2)
    fill_error = abs(fill_ratio - target_fill)
    confidence = 1.0
    if edge_touch:
        confidence -= 0.35
    confidence -= min(0.3, abs(rotation_applied) / max_rot * 0.3)
    confidence -= min(0.3, fill_error * 2.0)
    confidence = max(0.0, min(1.0, confidence))

    return AlignResult(
        image=canvas,
        confidence=round(confidence, 3),
        rotation_deg=round(rotation_applied, 2),
        fill_ratio=round(fill_ratio, 3),
        notes="edge_touch" if edge_touch else "",
        pieces=len(pieces),
    )
