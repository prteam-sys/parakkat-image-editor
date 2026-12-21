"""Hand tools of the Edit workbench (0.17.0): plain functions on a canvas, no app state.

The reflection tools (tap, loop, paint, remove) live in `touchup`; these are the rest: the magic picker (blacks like
the one he tapped), grow / shrink a picked outline, and the brush tools that change pixels (clone stamp, colour).
All masks are boolean arrays the size of the canvas; brush strokes are lists of canvas pixels.

Colour is MANUAL ONLY: nothing here is learned into the automatic colour (the tool keeps gold exactly as shot)."""

from __future__ import annotations

import cv2
import numpy as np

from image_engine import touchup


def disk(r: int) -> np.ndarray:
    r = max(1, int(r))
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))


def stroke_mask(shape, pts, r: int) -> np.ndarray:
    """The area a round brush `r` pixels wide covers along `pts` (a lone point is a dot)."""
    m = np.zeros(shape[:2], np.uint8)
    for k, (x, y) in enumerate(pts):
        cv2.circle(m, (int(x), int(y)), r, 1, -1)
        if k:
            cv2.line(m, (int(pts[k - 1][0]), int(pts[k - 1][1])), (int(x), int(y)), 1, 2 * r)
    return m > 0


def soft(mask: np.ndarray, r: int) -> np.ndarray:
    """A brush area as 0..1 weights: full in the middle, falling off over its outer third (a hard edge shows as a seam)."""
    out = np.zeros(mask.shape, np.float32)
    ys, xs = np.nonzero(mask)
    if not len(ys):
        return out
    sig = max(0.8, r * 0.3)
    pad = int(3 * sig) + max(1, r // 2) + 3  # only the part of the canvas the brush can reach is worked on
    H, W = mask.shape
    y0, y1, x0, x1 = max(0, ys.min() - pad), min(H, ys.max() + pad + 1), max(0, xs.min() - pad), min(W, xs.max() + pad + 1)
    m = mask[y0:y1, x0:x1]
    a = cv2.GaussianBlur(m.astype(np.float32), (0, 0), sig)
    out[y0:y1, x0:x1] = np.clip(a * 1.6, 0.0, 1.0) * (cv2.dilate(m.astype(np.uint8), disk(max(1, r // 2))) > 0)
    return out


def similar(bgr: np.ndarray, product: np.ndarray, size_px: float, ref: dict, tcfg: dict, lcfg: dict, tol: float = 0.5) -> list[dict]:
    """The magic picker: the blacks on the piece that look like the one he tapped (`ref`: its `outline_features`).
    It looks with the automatic finder, a little looser (smaller and fainter patches count, and no cut to the top six),
    then keeps those about as dark and about as big. `tol` 0..1: how far apart they may be."""
    tol = min(1.0, max(0.0, float(tol)))
    fc = dict(tcfg["find"])
    fc.update(cap=80, min_width=fc["min_width"] * 0.5, min_size=fc["min_size"] * 0.5,
              min_lit_ring=fc["min_lit_ring"] * 0.6, max_core_L=fc["max_core_L"] * 1.2)
    found = touchup.find_reflections(bgr, product, size_px, {**tcfg, "find": fc}, lcfg)
    dark = 0.06 + 0.25 * tol            # how much darker or lighter (share of the lit gold level)
    ratio = 1.5 + 4.0 * tol              # how many times bigger or smaller
    out = []
    for f in found:
        g = f["features"]
        if abs(g["rel_dark"] - ref["rel_dark"]) <= dark and 1 / ratio <= (g["area"] + 1e-9) / (ref["area"] + 1e-9) <= ratio:
            out.append(f)
    return out


def resize_mask(mask: np.ndarray, px: int) -> np.ndarray | None:
    """An outline grown (px > 0) or shrunk (px < 0) by that many pixels; None when nothing is left."""
    k = disk(abs(px))
    out = (cv2.dilate if px > 0 else cv2.erode)(mask.astype(np.uint8), k) > 0
    return out if out.any() else None


def clone(bgr: np.ndarray, weights: np.ndarray, dx: float, dy: float) -> np.ndarray:
    """Clone stamp: where `weights` (0..1) is set, paint with the picture taken `dx`, `dy` pixels away
    (the pixel at (x, y) becomes the one at (x + dx, y + dy)), blended by the weights."""
    ys, xs = np.nonzero(weights > 0.002)
    if not len(ys):
        return bgr
    H, W = weights.shape
    y0, y1, x0, x1 = max(0, ys.min() - 2), min(H, ys.max() + 3), max(0, xs.min() - 2), min(W, xs.max() + 3)
    m = np.float32([[1, 0, -dx], [0, 1, -dy]])
    src = cv2.warpAffine(bgr, m, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
    a = weights[y0:y1, x0:x1, None]
    out = bgr.copy()
    out[y0:y1, x0:x1] = np.clip(bgr[y0:y1, x0:x1] * (1 - a) + src[y0:y1, x0:x1] * a + 0.5, 0, 255).astype(np.uint8)
    return out


def recolour(bgr: np.ndarray, weights: np.ndarray, hue: float = 0.0, sat: float = 0.0, light: float = 0.0) -> np.ndarray:
    """Colour tool: where `weights` (0..1) is set, turn the hue by `hue` degrees, change the colourfulness by `sat` percent
    and the lightness by `light` (Lab L units), blended by the weights."""
    ys, xs = np.nonzero(weights > 0.002)
    if not len(ys):
        return bgr
    H, W = weights.shape
    y0, y1, x0, x1 = max(0, ys.min() - 1), min(H, ys.max() + 2), max(0, xs.min() - 1), min(W, xs.max() + 2)
    sub = bgr[y0:y1, x0:x1].astype(np.float32) / 255
    lab = cv2.cvtColor(sub, cv2.COLOR_BGR2LAB)
    t, k = np.deg2rad(hue), 1.0 + sat / 100.0
    a, b = lab[..., 1].copy(), lab[..., 2].copy()
    new = lab.copy()
    new[..., 1] = (a * np.cos(t) - b * np.sin(t)) * k
    new[..., 2] = (a * np.sin(t) + b * np.cos(t)) * k
    new[..., 0] = np.clip(lab[..., 0] + light, 0, 100)
    back = cv2.cvtColor(new, cv2.COLOR_LAB2BGR)
    w = weights[y0:y1, x0:x1, None]
    out = bgr.copy()
    out[y0:y1, x0:x1] = np.clip((sub * (1 - w) + back * w) * 255 + 0.5, 0, 255).astype(np.uint8)
    return out
