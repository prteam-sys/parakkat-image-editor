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

from .align import subject_mask


@dataclass
class RetouchResult:
    image: np.ndarray
    confidence: float
    shadow_pixels_lifted_pct: float
    notes: str = ""


def _feather_inside(mask: np.ndarray, feather_px: int) -> np.ndarray:
    """Soft edge that fades INWARD only: never above the hard mask, so the
    backdrop right next to the product is never touched (on a black
    backdrop an outward feather left a grey halo around every piece)."""
    hard = mask.astype(np.float32) / 255.0
    if feather_px <= 0:
        return hard
    blurred = cv2.GaussianBlur(mask, (0, 0), sigmaX=feather_px).astype(np.float32) / 255.0
    return np.minimum(blurred, hard)


def smooth_reflections(bgr: np.ndarray, cfg: dict) -> RetouchResult:
    rcfg = cfg["retouch"]
    shadow_cfg = rcfg["shadow_recovery"]
    white_ceiling = rcfg["highlight_protect"]["white_point_ceiling"]

    # Same backdrop-relative mask alignment uses. The old "anything darker
    # than white" mask counted a whole black backdrop as product and lifted
    # it to grey (84% of the frame on a real store photo).
    # ponytail: on a black backdrop, gaps in filigree are backdrop seen
    # through the piece; the mask's gap-closing can let them be lifted
    # slightly. Check on Sanal's real raws during calibration.
    mask = subject_mask(bgr, cfg)
    if cv2.countNonZero(mask) < 100:
        return RetouchResult(image=bgr, confidence=0.0, shadow_pixels_lifted_pct=0.0,
                              notes="no_subject_mask")

    alpha = _feather_inside(mask, shadow_cfg["mask_feather_px"]) if shadow_cfg["apply_only_within_subject_mask"] else np.ones(mask.shape, dtype=np.float32)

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
    converted = cv2.cvtColor(np.clip(np.round(lab), 0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)
    # BGR->LAB->BGR isn't lossless, so only write back pixels this step lifted;
    # every other pixel stays bit-identical to the input.
    result = np.where(lifted[..., None], converted, bgr)

    # Share of the PRODUCT that was lifted (not of the whole frame).
    lifted_pct = float(np.mean(shadow_region[mask > 0] > 0.05)) * 100.0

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
