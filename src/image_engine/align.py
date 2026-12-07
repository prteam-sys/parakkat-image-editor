"""
Alignment + crop.

Deterministic, classical computer vision -- no AI call, no per-image cost.
Finds the product against its (near-uniform) background, straightens it,
centers it in a square canvas at a consistent fill ratio, and reports a
confidence score. Low confidence routes to the exceptions queue instead of
silently shipping a bad crop -- see config.alignment.min_confidence_to_auto_apply.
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


def _subject_mask(bgr: np.ndarray, border_px: int) -> np.ndarray:
    """Estimate background color from the image border, then threshold
    everything that differs from it. Works for the flat/near-white product
    backgrounds this pipeline assumes; this is the one assumption worth
    re-checking if background style ever changes."""
    h, w = bgr.shape[:2]
    border = np.concatenate(
        [
            bgr[:border_px, :].reshape(-1, 3),
            bgr[-border_px:, :].reshape(-1, 3),
            bgr[:, :border_px].reshape(-1, 3),
            bgr[:, -border_px:].reshape(-1, 3),
        ]
    )
    bg_color = np.median(border, axis=0)

    diff = np.linalg.norm(bgr.astype(np.float32) - bg_color.astype(np.float32), axis=2)
    thresh = max(18.0, float(np.std(diff)) * 1.5)
    mask = (diff > thresh).astype(np.uint8) * 255

    # Clean up: close small gaps, drop speckle noise.
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel, iterations=2)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel, iterations=1)
    return mask


def _largest_contour(mask: np.ndarray):
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    return max(contours, key=cv2.contourArea)


def align_and_crop(bgr: np.ndarray, cfg: dict) -> AlignResult:
    acfg = cfg["alignment"]
    border_px = acfg["background_sample_border_px"]
    canvas_w, canvas_h = acfg["canvas_size_px"]
    target_fill = acfg["target_fill_ratio"]
    max_rot = acfg["max_rotation_correction_deg"]

    mask = _subject_mask(bgr, border_px)
    contour = _largest_contour(mask)

    if contour is None or cv2.contourArea(contour) < (bgr.shape[0] * bgr.shape[1] * 0.01):
        # Nothing confidently distinguishable from the background.
        return AlignResult(
            image=bgr, confidence=0.0, rotation_deg=0.0, fill_ratio=0.0,
            notes="no_subject_found",
        )

    rect = cv2.minAreaRect(contour)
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
        working = cv2.warpAffine(
            bgr, M, (w, h), flags=cv2.INTER_CUBIC,
            borderMode=cv2.BORDER_CONSTANT, borderValue=(255, 255, 255),
        )
        rotation_applied = correction
        # Re-detect on the straightened image for an accurate crop box.
        mask = _subject_mask(working, border_px)
        contour = _largest_contour(mask)
        if contour is None:
            return AlignResult(
                image=bgr, confidence=0.0, rotation_deg=0.0, fill_ratio=0.0,
                notes="lost_subject_after_rotation",
            )

    x, y, w, h = cv2.boundingRect(contour)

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

    canvas = np.full((canvas_h, canvas_w, 3), 255, dtype=np.uint8)
    ox, oy = (canvas_w - new_w) // 2, (canvas_h - new_h) // 2
    canvas[oy:oy + new_h, ox:ox + new_w] = resized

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
    )
