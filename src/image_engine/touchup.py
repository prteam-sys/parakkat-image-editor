"""
One-click reflection fix: the camera, lens or photographer mirrored as a
big near-black shape on polished gold.

Why a click and not automatic: no colour, size or shape rule tells such a
reflection from painted eyes, a navel, the creases between lotus petals or
an opening (tried in 0.5.0: 1 right out of 28), and published methods need
either a second photo under other light or a person pointing. So the person
points; the tool does the rest:

1. select_reflection: from the click, the dark area around it: connected
   pixels darker than halfway between the click's darkness and the lit metal
   around, plus their soft edge. It refuses an area that is mostly backdrop
   (an opening), runs into the outline, or keeps going (not a reflection
   but a shadow side).
2. fill_reflection: the area is rebuilt as the smooth surface the
   surrounding lit metal implies (a membrane fill in linear light, so the
   gold is this piece's own), with the metal's own fine grain, blended in
   over a soft edge. That is what Sanal paints in by hand.
3. find_reflections: the likely ones, outlined for the person so they don't
   have to hunt (0.9.0). Measured on Sanal's edits of 14 raws: 2 in 5 of
   its outlines are areas he painted out (both big Ganesha-back shapes
   among them), the rest mostly bangle cut-outs and crevices he kept. That
   is why it outlines and never fixes on its own. What the person fixes and
   leaves is logged, and calibration.learn tunes how much it outlines.
"""

from __future__ import annotations

import cv2
import numpy as np

from .align import subject_mask
from .retouch import _disk, _local_mean, _metal, _to_linear, _to_srgb


def inside_silhouette(product: np.ndarray) -> np.ndarray:
    """The product with its holes filled: deep reflection cores can match the
    backdrop's colour and drop out of the subject mask."""
    m = (product > 0).astype(np.uint8)
    pad = cv2.copyMakeBorder(m, 1, 1, 1, 1, cv2.BORDER_CONSTANT, value=0)
    outside = pad.copy()
    cv2.floodFill(outside, None, (0, 0), 2)
    return (outside[1:-1, 1:-1] != 2)


def select_reflection(bgr: np.ndarray, product: np.ndarray, size_px: float, x: int, y: int,
                      tcfg: dict, lcfg: dict) -> tuple[np.ndarray | None, str]:
    """(mask, "") for the reflection under the click, or (None, reason)."""
    h, w = product.shape
    inside = inside_silhouette(product)
    r = round(tcfg["search_radius"] * size_px)
    x0, y0, x1, y1 = max(0, x - r), max(0, y - r), min(w, x + r + 1), min(h, y + r + 1)
    roi = (slice(y0, y1), slice(x0, x1))
    ins = inside[roi]
    if not ins.any():
        return None, "outside"

    L, metal = _metal(bgr[roi], product[roi], lcfg)
    Ls = cv2.GaussianBlur(L, (0, 0), max(1.0, tcfg["smooth"] * size_px))
    lit_px = Ls[(metal > 0.5) & ins]
    if lit_px.size < 50:
        return None, "no_metal"
    lit = float(np.percentile(lit_px, tcfg["lit_percentile"]))

    # The darkest point inside the silhouette near the click.
    sr = max(2, round(tcfg["seed_radius"] * size_px))
    cx, cy = x - x0, y - y0
    near = np.zeros(Ls.shape, np.uint8)
    cv2.circle(near, (cx, cy), sr, 1, -1)
    near = (near > 0) & ins
    if not near.any():
        return None, "outside"
    seed = np.unravel_index(np.argmin(np.where(near, Ls, np.inf)), Ls.shape)
    dark = float(Ls[seed])
    if dark > tcfg["max_seed_vs_lit"] * lit:
        return None, "not_dark"

    # Never into the dark rim along the outline: that is the edge, not a reflection.
    dist_out = cv2.distanceTransform(inside.astype(np.uint8), cv2.DIST_L2, 5)[roi]
    cand = (Ls < dark + tcfg["level"] * (lit - dark)) & (dist_out > tcfg["outline_margin"] * size_px)
    cand[seed] = True
    n, labels = cv2.connectedComponents(cand.astype(np.uint8), connectivity=8)
    region = labels == labels[seed]

    ys, xs = np.nonzero(region)
    if (ys.min() == 0 and y0 > 0) or (xs.min() == 0 and x0 > 0) or (ys.max() == region.shape[0] - 1 and y1 < h) \
            or (xs.max() == region.shape[1] - 1 and x1 < w) or max(np.ptp(ys), np.ptp(xs)) > tcfg["max_extent"] * size_px:
        return None, "too_big"
    lab = cv2.cvtColor(bgr[roi].astype(np.float32) / 255.0, cv2.COLOR_BGR2LAB)
    neutral_black = (lab[..., 0] < tcfg["backdrop_L"]) & (np.hypot(lab[..., 1], lab[..., 2]) < tcfg["backdrop_chroma"])
    if neutral_black[region].mean() > tcfg["max_backdrop_share"]:
        return None, "opening"

    # Its soft edge, up to the lit metal.
    grow = max(1, round(tcfg["fringe"] * size_px))
    edge = (cv2.dilate(region.astype(np.uint8), _disk(grow)) > 0) & ins & (Ls < tcfg["fringe_level"] * lit)
    out = np.zeros((h, w), bool)
    out[roi] = region | edge
    return out, ""


def _pushpull(v: np.ndarray, known: np.ndarray) -> np.ndarray:
    """Scattered-data fill: unknown pixels take the pyramid average of the
    known ones around them (initial guess for the membrane)."""
    levels = [(v * known[..., None], known.astype(np.float32))]
    while min(levels[-1][1].shape) > 4:
        p, k = levels[-1]
        levels.append((cv2.pyrDown(p), cv2.pyrDown(k)))
    p, k = levels[-1]
    val = p / np.maximum(k, 1e-6)[..., None]
    for p, k in reversed(levels[:-1]):
        up = cv2.pyrUp(val, dstsize=(k.shape[1], k.shape[0]))
        a = np.clip(4 * k, 0, 1)[..., None]
        val = a * p / np.maximum(k, 1e-6)[..., None] + (1 - a) * up
    return val


def _membrane(v: np.ndarray, known: np.ndarray, solve: np.ndarray, iters: int) -> np.ndarray:
    """Smooth (harmonic) surface over `solve`, pinned to v on `known`;
    other pixels are left out (the backdrop must not pull the gold down)."""
    val = _pushpull(v, known)
    valid = (known | solve).astype(np.float32)
    k = np.array([[0, 1, 0], [1, 0, 1], [0, 1, 0]], np.float32)
    cnt = np.maximum(cv2.filter2D(valid, -1, k, borderType=cv2.BORDER_CONSTANT), 1e-6)[..., None]
    for _ in range(iters):
        avg = cv2.filter2D(val * valid[..., None], -1, k, borderType=cv2.BORDER_CONSTANT) / cnt
        val[solve] = avg[solve]
    return val


def fill_reflection(bgr: np.ndarray, mask: np.ndarray, product: np.ndarray, size_px: float,
                    tcfg: dict, lcfg: dict, seed: int = 0) -> np.ndarray:
    """The masked area rebuilt from the lit metal around it, blended in softly."""
    ys, xs = np.nonzero(mask)
    m = round(tcfg["context"] * size_px) + 4
    y0, y1 = max(0, ys.min() - m), min(mask.shape[0], ys.max() + m + 1)
    x0, x1 = max(0, xs.min() - m), min(mask.shape[1], xs.max() + m + 1)
    roi = (slice(y0, y1), slice(x0, x1))
    sub, msk = bgr[roi], mask[roi]
    ins = inside_silhouette(product)[roi]
    lin = _to_linear(sub)
    # Rebuilt from the gold only: enamel or stones next to it must not tint it.
    known = ins & ~msk & (product[roi] > 0)
    gold = known & (_metal(sub, product[roi], lcfg)[1] > 0.5)
    if gold.sum() >= 50:
        known = gold

    # Solve small (the surface is smooth), then scale back up.
    scale = min(1.0, tcfg["solve_px"] / max(msk.shape))
    sz = (max(2, round(msk.shape[1] * scale)), max(2, round(msk.shape[0] * scale)))
    small = cv2.resize(lin, sz, interpolation=cv2.INTER_AREA)
    k_s = cv2.resize(known.astype(np.float32), sz, interpolation=cv2.INTER_AREA) > 0.99
    m_s = cv2.resize(msk.astype(np.float32), sz, interpolation=cv2.INTER_AREA) > 0.01
    # Pinned to the surrounding metal's smooth tone, not its brightest edge:
    # the rim of a reflection is often the highlight, and Sanal paints the
    # mid-tone gold of the surface instead.
    pin = k_s & ~m_s
    small = _local_mean(small, pin.astype(np.float32), max(1.0, tcfg["tone_blur"] * size_px * scale))
    surf = _membrane(small, pin, m_s, tcfg["iterations"])
    surf = cv2.resize(surf, (msk.shape[1], msk.shape[0]), interpolation=cv2.INTER_CUBIC)

    # Keep a soft dark band where the reflection was (a heavily blurred share
    # of its darkness): the camera's shape goes, the polish stays. A flat
    # fill reads as a matte patch; Sanal and pro retouchers keep the band.
    # Blurred at least as wide as the reflection itself, so its shape never survives.
    width = 2 * float(cv2.distanceTransform(msk.astype(np.uint8), cv2.DIST_L2, 5).max())
    sb = max(1.0, tcfg["shade_blur"] * size_px, width)
    w_in = ins.astype(np.float32)
    lum_o = _local_mean(lin.mean(axis=2), w_in, sb)
    lum_f = _local_mean(np.where(msk, surf.mean(axis=2), lin.mean(axis=2)), w_in, sb)
    surf = surf * (np.clip(lum_o / np.maximum(lum_f, 1e-6), 0.02, 1.0) ** tcfg["keep_shade"])[..., None]

    # The metal's own grain, as a brightness-only ripple (hue stays exact).
    lum = sub.astype(np.float32).mean(axis=2) / 255.0
    hp = lum - cv2.GaussianBlur(lum, (0, 0), 1.5)
    # Robust spread (MAD), so the engraving and edges around don't count as grain.
    grain = 1.4826 * float(np.median(np.abs(hp[known] - np.median(hp[known])))) if known.any() else 0.0
    noise = cv2.GaussianBlur(np.random.default_rng(seed).standard_normal(lum.shape).astype(np.float32), (0, 0), 0.7)
    noise *= tcfg["grain"] * grain / max(float(noise.std()), 1e-6)
    fill = _to_srgb(np.maximum(surf, 0))
    fill = np.clip(fill * (1 + noise / np.maximum(fill.mean(axis=2), 0.05))[..., None], 0, 1)
    fill = np.where(fill <= 0.04045, fill / 12.92, ((fill + 0.055) / 1.055) ** 2.4)

    # Blend over a soft edge that reaches just past the dark rim into the lit metal.
    fr = max(1, round(tcfg["feather"] * size_px))
    a = cv2.GaussianBlur(cv2.dilate(msk.astype(np.uint8), _disk(fr)).astype(np.float32), (0, 0), fr)
    a = np.where(msk, 1.0, a)[..., None]
    out_lin = a * fill + (1 - a) * lin
    out = bgr.copy()
    out[roi] = (_to_srgb(out_lin)[..., ::-1] * 255 + 0.5).astype(np.uint8)
    return out


def find_reflections(bgr: np.ndarray, product: np.ndarray, size_px: float, tcfg: dict, lcfg: dict) -> list[dict]:
    """Likely black reflections, to be shown for a person to fix with one
    press: dark islands sitting inside lit gold. Not applied on their own
    (see the module note: nothing in one photo tells them from eyes or
    openings for sure). Each: {"mask", "x", "y"} where mask is exactly what
    a click at (x, y) would fix; features are logged with what the person
    did, to learn from.

    Fitted on Sanal's repaints (2026-12-11, 13 raws): the areas he paints
    out are dark (core L* <= max_core_L), still gold-tinted at the core
    (C/L >= min_tint: painted eyes are neutral), not mostly backdrop-black
    (max_neutral: openings), wide enough (min_width: creases and engraving
    are thin), clear of the outline (max_outline) and ringed by lit gold
    (min_lit_ring)."""
    fc = tcfg["find"]
    if not product.any():
        return []
    # Measured around the piece only (most of the frame is backdrop).
    bx, by, bw, bh = cv2.boundingRect(product)
    pad = round(0.03 * size_px) + 4
    oy, ox = max(0, by - pad), max(0, bx - pad)
    box = (slice(oy, by + bh + pad), slice(ox, bx + bw + pad))
    lab = cv2.cvtColor(bgr[box].astype(np.float32) / 255.0, cv2.COLOR_BGR2LAB)
    L, C = lab[..., 0], np.hypot(lab[..., 1], lab[..., 2])
    _, metal = _metal(bgr[box], product[box], lcfg)
    if (metal > 0.5).sum() < 500:
        return []
    ins = inside_silhouette(product[box])
    lit = float(np.percentile(L[metal > 0.5], 85))
    base = _local_mean(L, (ins & (product[box] > 0)).astype(np.float32), lcfg["tone_blur"] * size_px)
    dark = (ins & (base < fc["dark_below"] * lit)).astype(np.uint8)
    dark = cv2.morphologyEx(dark, cv2.MORPH_OPEN, _disk(max(1, round(0.003 * size_px))))
    n, labels, st, _ = cv2.connectedComponentsWithStats(dark, connectivity=8)
    dist_out = cv2.distanceTransform(ins.astype(np.uint8), cv2.DIST_L2, 5)
    rr, er = max(2, round(0.02 * size_px)), max(1, round(0.004 * size_px))
    found, taken = [], np.zeros(product.shape, bool)
    for i in np.argsort(-st[:, cv2.CC_STAT_AREA]):
        if i == 0 or st[i, cv2.CC_STAT_AREA] < (fc["min_size"] * size_px) ** 2:
            continue
        x, y, w, h = st[i, :4]
        sl = (slice(max(0, y - rr), y + h + rr), slice(max(0, x - rr), x + w + rr))
        reg = labels[sl] == i
        ring = (cv2.dilate(reg.astype(np.uint8), _disk(rr)) > 0) & ~reg
        core = cv2.erode(reg.astype(np.uint8), _disk(er)) > 0
        if core.sum() < 20:
            core = reg
        Ls, Cs = L[sl], C[sl]
        f = {"width": cv2.distanceTransform(reg.astype(np.uint8), cv2.DIST_L2, 5).max() / size_px,
             "core_L": np.median(Ls[core]), "tint": np.median(Cs[core] / np.maximum(Ls[core], 1)),
             "neutral": ((Ls[reg] < 4) & (Cs[reg] < 3)).mean(), "outline": (dist_out[sl][ring] < 0.006 * size_px).mean(),
             "lit_ring": ((metal[sl][ring] > 0.5) & (Ls[ring] > 0.6 * lit)).mean()}
        if not (f["width"] >= fc["min_width"] and f["core_L"] <= fc["max_core_L"] and f["tint"] >= fc["min_tint"]
                and f["neutral"] < fc["max_neutral"] and f["outline"] <= fc["max_outline"]
                and f["lit_ring"] >= fc["min_lit_ring"]):
            continue
        sy, sx = np.unravel_index(np.argmin(np.where(reg, base[sl], np.inf)), reg.shape)
        sx, sy = int(sx + sl[1].start + ox), int(sy + sl[0].start + oy)
        mask, _ = select_reflection(bgr, product, size_px, sx, sy, tcfg, lcfg)
        if mask is None or (mask & taken).sum() > 0.3 * mask.sum():
            continue
        taken |= mask
        found.append({"mask": mask, "x": sx, "y": sy, "features": {k: round(float(v), 3) for k, v in f.items()}})
    return found


def product_and_size(image: np.ndarray, cfg: dict, floor_y: int | None, body_height: int) -> tuple[np.ndarray, float]:
    """The product (above the floor line) and its size, as the fix works on them."""
    product = subject_mask(image, cfg)
    if floor_y is not None:
        product[floor_y:] = 0
    x, y, w, h = cv2.boundingRect(product)
    return product, float(body_height or max(w, h))
