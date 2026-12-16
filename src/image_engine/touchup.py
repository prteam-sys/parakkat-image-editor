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
from .retouch import _disk, _local_mean, _metal, _metal_lab, _to_linear, _to_srgb


def inside_silhouette(product: np.ndarray) -> np.ndarray:
    """The product with its holes filled: deep reflection cores can match the
    backdrop's colour and drop out of the subject mask."""
    m = (product > 0).astype(np.uint8)
    pad = cv2.copyMakeBorder(m, 1, 1, 1, 1, cv2.BORDER_CONSTANT, value=0)
    outside = pad.copy()
    cv2.floodFill(outside, None, (0, 0), 2)
    return (outside[1:-1, 1:-1] != 2)


def scene_of(bgr: np.ndarray, product: np.ndarray, lcfg: dict) -> dict:
    """What select_reflection works out from the photo as a whole; computed once when many
    spots are tried on one photo (a single tap does without: it works on its own patch)."""
    inside = inside_silhouette(product)
    lab = cv2.cvtColor(bgr.astype(np.float32) / 255.0, cv2.COLOR_BGR2LAB)
    L, metal = _metal_lab(lab, product, lcfg)
    return {"inside": inside, "dist": cv2.distanceTransform(inside.astype(np.uint8), cv2.DIST_L2, 5), "lab": lab, "L": L,
            "metal": metal}


def select_reflection(bgr: np.ndarray, product: np.ndarray, size_px: float, x: int, y: int,
                      tcfg: dict, lcfg: dict, scene: dict | None = None, fine: bool = True) -> tuple[np.ndarray | None, str]:
    """(mask, "") for the reflection under the click, or (None, reason). `fine`: a click may also pick a pinpoint black
    (the automatic finder passes False: it keeps to what it was tuned on)."""
    pinpoint = False
    h, w = product.shape
    inside = scene["inside"] if scene else inside_silhouette(product)
    r = round(tcfg["search_radius"] * size_px)
    x0, y0, x1, y1 = max(0, x - r), max(0, y - r), min(w, x + r + 1), min(h, y + r + 1)
    roi = (slice(y0, y1), slice(x0, x1))
    ins = inside[roi]
    if not ins.any():
        return None, "outside"

    L, metal = (scene["L"][roi], scene["metal"][roi]) if scene else _metal(bgr[roi], product[roi], lcfg)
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
    if dark > tcfg["max_seed_vs_lit"] * lit and not fine:
        return None, "not_dark"
    if dark > tcfg["max_seed_vs_lit"] * lit:
        # A pinpoint black (a few pixels) is washed out by the smoothing above and looks like ordinary metal: look at it
        # at fine scale. The person pointed at it, and it must still be truly black (the same limit), so engraving shadows
        # beside a tap are not taken for it.
        Lf = cv2.GaussianBlur(L, (0, 0), 0.7)
        sf = max(3, round(0.005 * size_px))
        nearf = np.zeros(Ls.shape, np.uint8)
        cv2.circle(nearf, (cx, cy), sf, 1, -1)
        nearf = (nearf > 0) & ins
        if not nearf.any():
            return None, "not_dark"
        seedf = np.unravel_index(np.argmin(np.where(nearf, Lf, np.inf)), Lf.shape)
        df = float(Lf[seedf])
        # Truly black (a 2-3 pixel black measures ~0.35 of the gold at this scale), or clearly darker than the metal right
        # around it: a medium-dark pinpoint is left alone by the automatic speck healing, so he has to be able to pick it.
        ys, xs = np.ogrid[:Ls.shape[0], :Ls.shape[1]]
        d2 = (ys - seedf[0]) ** 2 + (xs - seedf[1]) ** 2
        around = (d2 >= (sf + 2) ** 2) & (d2 <= (sf + 8) ** 2) & ins & (metal > 0.5)
        ring_med = float(np.median(Lf[around])) if around.sum() >= 20 else lit
        if not (df <= tcfg.get("fine_max_seed_vs_lit", 0.45) * lit
                or (df <= tcfg.get("fine_ring_ratio", 0.65) * ring_med and df <= tcfg.get("fine_max_vs_lit", 0.8) * lit)):
            return None, "not_dark"
        Ls, seed, dark = Lf, seedf, df
        pinpoint, lit = True, min(lit, ring_med)  # judged against the metal right around it, not the whole piece

    # Never into the dark rim along the outline: that is the edge, not a reflection.
    dist_out = (scene["dist"] if scene else cv2.distanceTransform(inside.astype(np.uint8), cv2.DIST_L2, 5))[roi]
    cand = (Ls < dark + tcfg["level"] * (lit - dark)) & (dist_out > tcfg["outline_margin"] * size_px)
    cand[seed] = True
    n, labels = cv2.connectedComponents(cand.astype(np.uint8), connectivity=8)
    region = labels == labels[seed]

    ys, xs = np.nonzero(region)
    if (ys.min() == 0 and y0 > 0) or (xs.min() == 0 and x0 > 0) or (ys.max() == region.shape[0] - 1 and y1 < h) \
            or (xs.max() == region.shape[1] - 1 and x1 < w) or max(np.ptp(ys), np.ptp(xs)) > tcfg["max_extent"] * size_px:
        return None, "too_big"
    if pinpoint and max(np.ptp(ys), np.ptp(xs)) > tcfg.get("fine_max_extent", 0.03) * size_px:
        return None, "not_dark"  # not a pinpoint: it is the shading or an engraving, not a black reflection
    lab = scene["lab"][roi] if scene else cv2.cvtColor(bgr[roi].astype(np.float32) / 255.0, cv2.COLOR_BGR2LAB)
    neutral_black = (lab[..., 0] < tcfg["backdrop_L"]) & (np.hypot(lab[..., 1], lab[..., 2]) < tcfg["backdrop_chroma"])
    if neutral_black[region].mean() > tcfg["max_backdrop_share"]:
        return None, "opening"

    # Its soft edge, up to the lit metal.
    grow = max(1, round(tcfg["fringe"] * size_px))
    # a pinpoint's soft skirt is as wide as the dot itself: take more of it, or a faint ring is left behind
    fl = tcfg.get("fine_fringe_level", 0.95) if pinpoint else tcfg["fringe_level"]
    edge = (cv2.dilate(region.astype(np.uint8), _disk(grow)) > 0) & ins & (Ls < fl * lit)
    out = np.zeros((h, w), bool)
    out[roi] = region | edge
    return out, ""


def select_in_outline(bgr: np.ndarray, product: np.ndarray, size_px: float, outline: np.ndarray,
                      tcfg: dict, lcfg: dict, exact: bool = False) -> tuple[np.ndarray | None, str]:
    """(mask, "") for the black shape inside a loop the person drew around it, or (None, reason).
    With `exact` the shape is what was painted, nothing is judged by its darkness: the person
    decided, the tool only keeps off the outline rim and the openings and adds the soft edge.
    For what a tap cannot get (a shape that runs on, or joins other dark areas): the person
    says where, the tool finds the black inside the loop, as dark as its darkest part and
    up to 0.6 of the way to the lit gold around the loop, never the backdrop-black of an
    opening and never the outline rim."""
    h, w = product.shape
    ys, xs = np.nonzero(outline)
    if not ys.size:
        return None, "too_small"
    m = round((tcfg["context"] + tcfg["fringe"]) * size_px) + 2
    y0, y1, x0, x1 = max(0, ys.min() - m), min(h, ys.max() + m + 1), max(0, xs.min() - m), min(w, xs.max() + m + 1)
    roi = (slice(y0, y1), slice(x0, x1))
    inside = inside_silhouette(product)
    ins, loop = inside[roi], outline[roi]
    dist_out = cv2.distanceTransform(inside.astype(np.uint8), cv2.DIST_L2, 5)[roi]
    lab = cv2.cvtColor(bgr[roi].astype(np.float32) / 255.0, cv2.COLOR_BGR2LAB)
    L, metal = lab[..., 0], _metal_lab(lab, product[roi], lcfg)[1]
    Ls = cv2.GaussianBlur(L, (0, 0), max(1.0, tcfg["smooth"] * size_px))
    region = loop & ins & (dist_out > tcfg["outline_margin"] * size_px)
    # what was painted is what he meant, however small (a pinpoint black is only a few pixels): only a loop or a tap is judged by size
    if region.sum() < (4 if exact else (0.004 * size_px) ** 2):
        return None, "too_small"
    ring = (cv2.dilate(loop.astype(np.uint8), _disk(max(1, round(tcfg["context"] * size_px)))) > 0) & ~loop & ins & (metal > 0.5)
    if ring.sum() < 50:
        return None, "no_metal"
    lit = float(np.percentile(Ls[ring], tcfg["lit_percentile"]))
    dark = float(np.percentile(Ls[region], 5))
    neutral_black = (L < tcfg["backdrop_L"]) & (np.hypot(lab[..., 1], lab[..., 2]) < tcfg["backdrop_chroma"])
    fine = False
    if exact:
        if neutral_black[region].mean() > tcfg["max_backdrop_share"]:
            return None, "opening"
        cand = region & ~neutral_black
    else:
        if dark > tcfg["drawn_max_dark_vs_lit"] * lit:  # a pinpoint black inside the loop is washed out by the smoothing: fine scale, same limit
            Lf = cv2.GaussianBlur(L, (0, 0), 0.7)
            dark_f = float(np.percentile(Lf[region], 1))
            if dark_f > tcfg["drawn_max_dark_vs_lit"] * lit:
                return None, "not_dark"
            Ls, dark, fine = Lf, dark_f, True
        cand = region & (Ls < dark + tcfg["drawn_level"] * (lit - dark)) & ~neutral_black
    # the darkest pixel or two of a black reflection can look like backdrop-black and drop out: they sit inside it, so they go back in
    cand = (cv2.morphologyEx(cand.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8)) > 0) & region
    if cand.sum() < (3 if exact else (0.003 * size_px) ** 2):
        return None, "too_small"
    grow = max(1, round(tcfg["fringe"] * size_px))
    near = cv2.dilate(loop.astype(np.uint8), _disk(grow)) > 0
    # a pinpoint (found at fine scale, or a few painted pixels) has a skirt as wide as the dot itself: take more of it
    fl = tcfg.get("fine_fringe_level", 0.95) if fine or cand.sum() < (0.02 * size_px) ** 2 else tcfg["fringe_level"]
    edge = (cv2.dilate(cand.astype(np.uint8), _disk(grow)) > 0) & ins & near & (Ls < fl * lit) & ~neutral_black
    out = np.zeros((h, w), bool)
    out[roi] = cand | edge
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


def _surface(small: np.ndarray, pin: np.ndarray, hole: np.ndarray, tcfg: dict) -> np.ndarray:
    """The smooth surface the lit metal around the hole implies. Biharmonic (thin plate)
    by default: it carries the metal's gradient on into the hole, where the plain membrane
    flattens it into a matte slab that reads as a patch. The result is kept within the
    range of the metal around it so it can't overshoot."""
    if tcfg.get("solver", "biharmonic") != "biharmonic":
        return _membrane(small, pin, hole, tcfg["iterations"])
    from skimage.restoration import inpaint_biharmonic
    img = np.where(pin[..., None], small, 0).astype(np.float64)
    surf = inpaint_biharmonic(img, hole | ~pin, channel_axis=-1).astype(np.float32)
    lo, hi = np.percentile(small[pin], 1, axis=0), np.percentile(small[pin], 99, axis=0)
    return np.clip(surf, lo * 0.9, hi * 1.05)


def fill_reflection(bgr: np.ndarray, mask: np.ndarray, product: np.ndarray, size_px: float,
                    tcfg: dict, lcfg: dict, seed: int = 0, ignore: np.ndarray | None = None) -> np.ndarray:
    """The masked area rebuilt from the lit metal around it, blended in softly.
    `ignore`: other dark shapes still to be removed (or kept), which must not tint this fill."""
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
    if ignore is not None:
        known &= ~(ignore[roi] & ~msk)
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
    # mid-tone gold of the surface instead. Lightly smoothed, so the slope at
    # the edge is still the metal's own.
    pin = k_s & ~m_s
    small = _local_mean(small, pin.astype(np.float32), max(1.0, tcfg["tone_blur"] * size_px * scale))
    surf = _surface(small, pin, m_s, tcfg)
    surf = cv2.resize(surf, (msk.shape[1], msk.shape[0]), interpolation=cv2.INTER_CUBIC)

    # No jump at the edge: how far the real neighbours are from the surface fades in over the
    # first stretch of the hole, so the fill meets the metal exactly where the black stopped.
    d_in = cv2.distanceTransform(msk.astype(np.uint8), cv2.DIST_L2, 5)
    half = float(d_in.max())
    ring = (cv2.dilate(msk.astype(np.uint8), _disk(max(2, round(tcfg["ring"] * size_px)))) > 0) & ~msk & known
    diff = np.where(ring[..., None], lin - surf, 0).astype(np.float32)
    sig = max(1.0, tcfg["edge_sigma"] * size_px)
    den = cv2.GaussianBlur(ring.astype(np.float32), (0, 0), sig)
    corr = cv2.GaussianBlur(diff, (0, 0), sig) / np.maximum(den, 1e-6)[..., None]
    surf = surf + corr * (np.clip(den * 4, 0, 1) * np.exp(-d_in / max(1.0, tcfg["edge_decay"] * size_px)))[..., None]

    # Keep a soft dark band where the reflection was (a heavily blurred share
    # of its darkness): the camera's shape goes, the polish stays. A flat
    # fill reads as a matte patch; Sanal and pro retouchers keep the band.
    # Blurred at least as wide as the reflection itself, so its shape never survives,
    # and faded to nothing at its edge so no outline shows.
    sb = max(1.0, tcfg["shade_blur"] * size_px, 2 * half)
    w_in = ins.astype(np.float32)
    lum_o = _local_mean(lin.mean(axis=2), w_in, sb)
    lum_f = _local_mean(np.where(msk, surf.mean(axis=2), lin.mean(axis=2)), w_in, sb)
    shade = np.clip(lum_o / np.maximum(lum_f, 1e-6), 0.02, 1.0) ** tcfg["keep_shade"]
    t = np.clip(d_in / max(1.0, tcfg["taper"] * half), 0, 1)
    surf = surf * (1 - (1 - shade) * t * t * (3 - 2 * t))[..., None]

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

    # Blend over a soft edge that reaches out into the lit metal, wider for a bigger shape.
    fw = max(tcfg["feather"] * size_px, tcfg["feather_frac"] * half)
    d_out = cv2.distanceTransform((~msk).astype(np.uint8), cv2.DIST_L2, 5)
    f = np.clip(1 - d_out / fw, 0, 1)
    a = np.where(msk, 1.0, f * f * (3 - 2 * f))[..., None]
    out_lin = a * fill + (1 - a) * lin
    out = bgr.copy()
    out[roi] = (_to_srgb(out_lin)[..., ::-1] * 255 + 0.5).astype(np.uint8)
    return out


def outline_features(mask: np.ndarray, scene: dict, product: np.ndarray, size_px: float, lit: float | None = None) -> dict:
    """What a black patch looks like, as plain numbers (all relative to the piece's size, so a
    photo's scale doesn't matter): how wide, how big, how dark and how neutral its core is, how
    much lit gold rings it, how close to the outline it sits, its shape and where on the piece
    it is. The finder's gates, the learning from what Sanal removes, and the learned model all
    read these."""
    rr, er = max(2, round(0.02 * size_px)), max(1, round(0.004 * size_px))
    H, W = mask.shape
    ys, xs = np.nonzero(mask)
    sl = (slice(max(0, ys.min() - rr), min(H, ys.max() + rr + 1)), slice(max(0, xs.min() - rr), min(W, xs.max() + rr + 1)))
    reg = mask[sl]
    metal = scene["metal"][sl]
    lab = scene["lab"][sl]
    Ls = lab[..., 0]
    Cs = np.hypot(lab[..., 1], lab[..., 2])
    if lit is None:
        lit = float(np.percentile(scene["L"][scene["metal"] > 0.5], 85)) if (scene["metal"] > 0.5).any() else 50.0
    ring = (cv2.dilate(reg.astype(np.uint8), _disk(rr)) > 0) & ~reg
    core = cv2.erode(reg.astype(np.uint8), _disk(er)) > 0
    if core.sum() < 20:
        core = reg
    bx, by, bw, bh = cv2.boundingRect(product)
    (_, _), (rw, rh), _ = cv2.minAreaRect(np.stack([xs, ys], axis=1).astype(np.float32))
    f = {"width": cv2.distanceTransform(reg.astype(np.uint8), cv2.DIST_L2, 5).max() / size_px,
         "core_L": np.median(Ls[core]), "tint": np.median(Cs[core] / np.maximum(Ls[core], 1)),
         "neutral": ((Ls[reg] < 4) & (Cs[reg] < 3)).mean(), "outline": (scene["dist"][sl][ring] < 0.006 * size_px).mean(),
         "lit_ring": ((metal[ring] > 0.5) & (Ls[ring] > 0.6 * lit)).mean(), "area": reg.sum() / size_px ** 2,
         "rel_dark": np.median(Ls[core]) / max(lit, 1.0), "elong": min(rw, rh) / max(rw, rh, 1.0),
         "cx": (xs.mean() - bx) / max(bw, 1), "cy": (ys.mean() - by) / max(bh, 1)}
    return {k: round(float(v), 3) for k, v in f.items()}


def find_reflections(bgr: np.ndarray, product: np.ndarray, size_px: float, tcfg: dict, lcfg: dict) -> list[dict]:
    """Likely black reflections, to be shown for a person to pick (never applied on their
    own: see the module note). Each: {"mask", "x", "y", "features"}, where mask is exactly
    what a tap at (x, y) selects.

    It tries what a person would: every dark low point of the piece is "tapped" (the same
    select_reflection), not just one point per dark patch. (0.9.0-0.10.0 took one seed per
    connected dark area, so a reflection touching other dark areas was lost: on Sanal's 14
    photos 11 of his 15 repaints were outlined, however loose the settings; tapping the
    low points gets 13, the other two are not reachable by a tap either.) Spots in an
    opening (backdrop-black around) or not ringed by lit gold are skipped before the
    expensive step. What comes out is ranked by how much lit gold rings it (on those 14
    photos 19 of the 20 real ones are in the top five of a photo) and cut to find.cap.
    The loose gates only drop the obvious: thin creases, tiny dots, areas mostly black
    backdrop, shapes on the outline."""
    fc = tcfg["find"]
    if not product.any():
        return []
    # Measured around the piece only (most of the frame is backdrop).
    bx, by, bw, bh = cv2.boundingRect(product)
    pad = round(0.03 * size_px) + 4
    oy, ox = max(0, by - pad), max(0, bx - pad)
    box = (slice(oy, by + bh + pad), slice(ox, bx + bw + pad))
    scene = scene_of(bgr, product, lcfg)
    lab, metal = scene["lab"][box], scene["metal"][box]
    L, C = lab[..., 0], np.hypot(lab[..., 1], lab[..., 2])
    if (metal > 0.5).sum() < 500:
        return []
    ins = scene["inside"][box]
    lit = float(np.percentile(L[metal > 0.5], 85))
    base = _local_mean(L, (ins & (product[box] > 0)).astype(np.float32), lcfg["tone_blur"] * size_px)

    # The dark low points: the darkest spot of each neighbourhood, not in an opening, ringed by lit gold.
    def share(m, frac):
        k = max(3, round(frac * size_px)) | 1
        return cv2.blur(m.astype(np.float32), (k, k))
    in_opening = share((L < 4) & (C < 3), 0.01) >= fc["seed_open"]
    ringed = share((metal > 0.5) & (L > 0.6 * lit), fc["seed_ring_reach"]) > fc["seed_ring"]
    low = cv2.erode(np.where(ins, base, 1e9).astype(np.float32), _disk(max(2, round(fc["spacing"] * size_px))))
    lows = ((base <= low + 1e-6) & ins & (base < fc["dark_below"] * lit) & ~in_opening & ringed).astype(np.uint8)
    labels = cv2.connectedComponents(lows, connectivity=8)[1]  # a flat low is one spot
    ys, xs = np.nonzero(labels)
    order = np.argsort(base[ys, xs])  # darkest first; the first pixel of each spot is its lowest
    first = np.sort(np.unique(labels[ys[order], xs[order]], return_index=True)[1])[:fc["max_seeds"]]
    seeds = np.stack([ys[order][first], xs[order][first]], axis=1)

    found, taken = [], np.zeros(ins.shape, bool)
    for sy, sx in seeds:
        x, y = int(sx + ox), int(sy + oy)
        if taken[sy, sx]:
            continue
        mask, _ = select_reflection(bgr, product, size_px, x, y, tcfg, lcfg, scene, fine=False)
        if mask is None:
            continue
        m = mask[box]
        if (m & taken).sum() > 0.3 * m.sum():
            continue
        f = outline_features(mask, scene, product, size_px, lit)
        if not (f["width"] >= fc["min_width"] and f["area"] >= fc["min_size"] ** 2 and f["core_L"] <= fc["max_core_L"]
                and f["tint"] >= fc["min_tint"] and f["neutral"] < fc["max_neutral"] and f["outline"] <= fc["max_outline"]
                and f["lit_ring"] >= fc["min_lit_ring"]):
            continue
        taken |= m
        found.append({"mask": mask, "x": x, "y": y, "features": f})
    found.sort(key=lambda d: -d["features"]["lit_ring"])
    return found[:fc["cap"]]


def product_and_size(image: np.ndarray, cfg: dict, floor_y: int | None, body_height: int,
                     subject: np.ndarray | None = None) -> tuple[np.ndarray, float]:
    """The product (above the floor line) and its size, as the fix works on them (`subject`: as outlined by Sanal)."""
    product = subject_mask(image, cfg) if subject is None else subject.copy()
    if floor_y is not None:
        product[floor_y:] = 0
    x, y, w, h = cv2.boundingRect(product)
    return product, float(body_height or max(w, h))
