"""
Sanal's retouch, as measured on his first 13 raw/final pairs (2026-12-07):

1. Floor reflection: the one edit you see at a glance. Neuroviz shoots on a
   glossy floor; Sanal keeps the reflection but darkens it hard, about x0.5
   right under the product, x0.2 a tenth of the product's height lower, and
   gone by ~0.4 of its height. Done here as a blend toward the backdrop,
   below the floor row alignment found.
2. A gentle tone curve on the product (highlights ~5 levels down, mids a
   few up, deepest blacks lifted slightly) and about 14% less colour
   saturation. Measured leave-one-product-out: the colour change cut the
   error against his finals by ~20%; the curve is small but consistent.

The old "lift the deep-black patches" step is gone: on the real pairs it
changed nothing measurable at any setting.

Every number lives in config.retouch and calibration re-fits it from
pairs (src/calibration/calibrate.py). Pixels outside the product and its
reflection stay bit-identical to the input: the LAB round trip is not
lossless, so only touched pixels are written back.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from .align import background_color, subject_mask


@dataclass
class RetouchResult:
    image: np.ndarray
    confidence: float
    notes: str = ""
    reflection_faded: bool = False


def _feather_inside(mask: np.ndarray, feather_px: int) -> np.ndarray:
    """Soft edge that fades INWARD only: never above the hard mask, so the
    backdrop right next to the product is never touched (on a black
    backdrop an outward feather left a grey halo around every piece)."""
    hard = mask.astype(np.float32) / 255.0
    if feather_px <= 0:
        return hard
    blurred = cv2.GaussianBlur(mask, (0, 0), sigmaX=feather_px).astype(np.float32) / 255.0
    return np.minimum(blurred, hard)


def reflection_fade(t: np.ndarray, fcfg: dict) -> np.ndarray:
    """Brightness kept at distance t below the floor (in product heights)."""
    keep = fcfg["settles_at"] + (fcfg["at_floor"] - fcfg["settles_at"]) * np.exp(-t / fcfg["decay_body_heights"])
    gone = fcfg["gone_by_body_heights"]
    tail = np.clip((gone - t) / (0.4 * gone), 0, 1)  # last 40% of the reach fades to nothing
    return keep * tail


def smooth_reflections(bgr: np.ndarray, cfg: dict, floor_y: int | None = None,
                       body_height: int = 0) -> RetouchResult:
    rcfg = cfg["retouch"]
    mask = subject_mask(bgr, cfg)
    if cv2.countNonZero(mask) < 100:
        return RetouchResult(image=bgr, confidence=0.0, notes="no_subject_mask")

    # 1. Tone curve + saturation, inside the product only.
    alpha = _feather_inside(mask, rcfg["mask_feather_px"])
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    curve = rcfg["tone_curve"]
    lab[..., 0] = np.interp(lab[..., 0], curve["input"], curve["output"])
    lab[..., 1:] = 128 + (lab[..., 1:] - 128) * rcfg["chroma_scale"]
    toned = cv2.cvtColor(np.clip(np.round(lab), 0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR).astype(np.float32)
    touched = alpha > 0
    a = alpha[..., None]
    out = np.where(touched[..., None], toned * a + bgr * (1 - a), bgr.astype(np.float32))

    # 2. Darken the floor reflection toward the backdrop.
    faded = floor_y is not None and body_height > 0 and floor_y < bgr.shape[0]
    if faded:
        bg = background_color(bgr, cfg["alignment"]["background_sample_border_px"]).astype(np.float32)
        t = (np.arange(floor_y, bgr.shape[0]) - floor_y) / body_height
        keep = reflection_fade(t, rcfg["reflection_fade"])[:, None, None]
        out[floor_y:] = bg + (out[floor_y:] - bg) * keep
        touched[floor_y:] = True

    result = np.where(touched[..., None], np.clip(np.round(out), 0, 255).astype(np.uint8), bgr)
    return RetouchResult(image=result, confidence=1.0, reflection_faded=faded)
