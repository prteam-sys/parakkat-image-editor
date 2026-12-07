"""
Deep-black reflection smoothing.

This is the automated stand-in for what Sanal does by hand: camera-light
reflections on polished gold create near-black specular patches that read
as harsh/unprofessional. The fix is a classic shadow-recovery curve applied
ONLY within the product's own silhouette (never the background, never
protecting highlights past a ceiling so the metal doesn't go flat/grey).

This module's parameters (black_point_target, lift_strength, ...) are
exactly what the calibration pipeline (src/calibration/calibrate.py) tunes
against Sanal's real before/after library. Nothing here is a magic number
picked by guessing -- the defaults in config/settings.default.json are
placeholders until that calibration runs.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


@dataclass
class RetouchResult:
    image: np.ndarray
    confidence: float
    shadow_pixels_lifted_pct: float
    notes: str = ""


def _subject_mask_from_canvas(bgr: np.ndarray, white_threshold: int = 248) -> np.ndarray:
    """After align.align_and_crop, background is flat white padding -- this
    is a cheap, reliable way to get the subject mask again without
    re-running contour detection."""
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    mask = (gray < white_threshold).astype(np.uint8) * 255
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel, iterations=2)
    return mask


def _feather(mask: np.ndarray, feather_px: int) -> np.ndarray:
    if feather_px <= 0:
        return mask.astype(np.float32) / 255.0
    blurred = cv2.GaussianBlur(mask, (0, 0), sigmaX=feather_px)
    return blurred.astype(np.float32) / 255.0


def smooth_reflections(bgr: np.ndarray, cfg: dict) -> RetouchResult:
    rcfg = cfg["retouch"]
    shadow_cfg = rcfg["shadow_recovery"]
    white_ceiling = rcfg["highlight_protect"]["white_point_ceiling"]

    mask = _subject_mask_from_canvas(bgr)
    if cv2.countNonZero(mask) < 100:
        return RetouchResult(image=bgr, confidence=0.0, shadow_pixels_lifted_pct=0.0,
                              notes="no_subject_mask")

    alpha = _feather(mask, shadow_cfg["mask_feather_px"]) if shadow_cfg["apply_only_within_subject_mask"] else np.ones(mask.shape, dtype=np.float32)

    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    L = lab[:, :, 0]  # 0-255 range in OpenCV's 8-bit LAB

    black_target = shadow_cfg["black_point_target"]
    strength = shadow_cfg["lift_strength"]

    # Identify genuinely deep-black reflection pixels within the subject
    # (not just anything a bit dark -- gold's natural shading should survive).
    subject_L = L[mask > 0]
    if subject_L.size == 0:
        return RetouchResult(image=bgr, confidence=0.0, shadow_pixels_lifted_pct=0.0,
                              notes="empty_subject")

    dark_floor = np.percentile(subject_L, 2)  # near-black end of this product's own range
    shadow_region = np.clip((black_target - L) / max(1.0, black_target - dark_floor), 0, 1)
    shadow_region *= alpha  # only inside the (feathered) subject

    # Lift: push L up toward black_target proportional to how far below it
    # a pixel sits, scaled by strength. Pixels already above black_target
    # are untouched (shadow_region == 0 there).
    lift_amount = shadow_region * strength * (black_target - L)
    lift_amount = np.clip(lift_amount, 0, None)

    # IMPORTANT: white_point_ceiling must only cap pixels this step actually
    # lifted (so a shadow can't get pushed past a blown-out highlight) -- it
    # must NEVER reclip untouched pixels. A global np.clip(..., 0, ceiling)
    # here would crush every pixel already brighter than the ceiling down to
    # it, including the pure-white background and any of the product's own
    # genuine highlights that were never part of the shadow, which is wrong.
    lifted = lift_amount > 0
    L_new = np.where(lifted, np.clip(L + lift_amount, 0, white_ceiling), L)
    lab[:, :, 0] = L_new
    result = cv2.cvtColor(lab.astype(np.uint8), cv2.COLOR_LAB2BGR)

    lifted_pct = float(np.mean(shadow_region > 0.05)) * 100.0

    # Confidence: if almost nothing in the subject was actually below the
    # black target, there was nothing meaningful to fix -- that's fine, not
    # a failure. Low confidence instead flags the opposite case: a very
    # large fraction of the subject needed lifting, which usually means
    # the mask leaked into shadow/background rather than real reflections.
    confidence = 1.0
    if lifted_pct > 60:
        confidence -= 0.5
    if lifted_pct > 85:
        confidence -= 0.3
    confidence = max(0.0, min(1.0, confidence))

    return RetouchResult(
        image=result,
        confidence=round(confidence, 3),
        shadow_pixels_lifted_pct=round(lifted_pct, 2),
    )
