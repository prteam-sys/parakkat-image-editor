"""
Retouch: what the tool changes on the product, and what it must never change.

1. The product's colour is never changed. Gold comes in many shades and
   finishes (22K yellow, rose, antique, two-tone, enamel, stones) and the
   finished photo must show the shade that was shot. Up to 0.3.0 the tool
   copied Sanal's habit of ~14% less saturation and a tone curve; the owner
   ruled that out (2026-12-07): colour must match the uploaded photo.
2. Dark reflections on the metal are lifted. Polished gold mirrors the dark
   studio and the camera, which shows as near-black patches and streaks on
   smooth surfaces. These are found by colour, not by darkness alone: a
   reflection in gold is still gold-tinted down to L* ~4 (measured on the
   first 15 Neuroviz raws: chroma ~1.2-1.5x lightness, hue 70-85 deg), while
   a hole showing the backdrop, a black bead or stone is neutral black, and
   enamel has its own hue. The smooth (low-frequency) tone of those areas
   is raised toward a rich mid-gold, the fine detail riding on it is kept
   (so engraving survives), and the pixel's own colour direction is kept
   exactly: the lift multiplies linear RGB by one factor, which changes
   brightness and nothing else. Only the deepest cores, too dark to carry a
   colour of their own, take the colour of the gold around them.
3. Small black specks on the metal (dust, pits, the lens mirrored in a
   bead) are filled from the gold around them, as Sanal does; texture,
   openings and eyes are not specks (see find_specks).
4. The floor reflection below the product is darkened the way Sanal does it
   (about x0.5 right under the product, x0.2 a tenth of its height lower,
   gone by ~0.4 of its height), as a blend toward the backdrop. A reflection
   already as faint as in Sanal's finished photos (or fainter, e.g. the
   shadow already reduced in Neuroviz) is left as it is: the fade never takes
   it below `reflection_fade.floor_L` (scaled by `strength`).

Every number lives in config.retouch. Pixels the tool doesn't change stay
bit-identical to the input.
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
    lifted_share: float = 0.0  # share of the product's pixels the dark-reflection lift brightened
    specks_healed: int = 0


def reflection_fade(t: np.ndarray, fcfg: dict) -> np.ndarray:
    """Brightness kept at distance t below the floor (in product heights)."""
    keep = fcfg["settles_at"] + (fcfg["at_floor"] - fcfg["settles_at"]) * np.exp(-t / fcfg["decay_body_heights"])
    gone = fcfg["gone_by_body_heights"]
    tail = np.clip((gone - t) / (0.4 * gone), 0, 1)  # last 40% of the reach fades to nothing
    return keep * tail


def _floor_keep(region: np.ndarray, bg: np.ndarray, t: np.ndarray, body_height: float, fcfg: dict) -> np.ndarray:
    """Brightness each reflection pixel keeps at least, so one that is already as faint as
    Sanal's finished photos have it (or fainter, e.g. shadow already reduced in Neuroviz) is
    left alone instead of being darkened twice. Brighter ones are unaffected: this only
    raises the keep where the fixed curve would take the reflection below `floor_L`."""
    strength = fcfg.get("strength", 1.0)
    if strength <= 0:
        return np.zeros((region.shape[0], 1, 1), np.float32)
    pts = np.array(fcfg["floor_L"], np.float64)  # [[distance in body heights, L*], ...]
    L = np.interp(t, pts[:, 0], pts[:, 1]) * strength
    target = np.where(L > 8, ((L + 16) / 116) ** 3, L / 903.3).astype(np.float32)  # linear light
    lin = _to_linear(np.clip(np.round(region), 0, 255).astype(np.uint8))
    bg_lin = _to_linear(np.clip(np.round(bg), 0, 255).astype(np.uint8).reshape(1, 1, 3))[0, 0]
    w = np.array([0.2126, 0.7152, 0.0722], np.float32)  # RGB
    excess = np.maximum(((lin - bg_lin) * w).sum(-1), 1e-6)
    sigma = max(1.0, fcfg.get("floor_blur", 0.004) * body_height)
    excess = np.maximum(cv2.GaussianBlur(excess, (0, 0), sigma), 1e-6)
    gain = np.minimum(1.0, target[:, None] / excess)  # the share of light that may go
    return (gain ** (1 / 2.2))[..., None].astype(np.float32)  # the fade blends in sRGB, so convert


_V = np.arange(256, dtype=np.float64) / 255.0
_LINEAR = np.where(_V <= 0.04045, _V / 12.92, ((_V + 0.055) / 1.055) ** 2.4).astype(np.float32)  # 8-bit sRGB -> linear


def _to_linear(bgr8: np.ndarray) -> np.ndarray:
    """8-bit BGR -> linear-light RGB."""
    return _LINEAR[bgr8[..., ::-1]]


def _to_srgb(lin: np.ndarray) -> np.ndarray:
    lin = np.clip(lin, 0, 1)
    return np.where(lin <= 0.0031308, lin * 12.92, 1.055 * np.power(lin, 1 / 2.4) - 0.055).astype(np.float32)


def _ramp(x, lo, hi):
    """0 below lo, 1 above hi, smooth in between."""
    t = np.clip((x - lo) / (hi - lo), 0, 1)
    return t * t * (3 - 2 * t)


def _local_mean(v: np.ndarray, w: np.ndarray, sigma: float) -> np.ndarray:
    """Blur of v counting only where w > 0 (so the black backdrop around the
    product never drags the metal's local brightness down)."""
    if v.ndim == 3:
        w3 = w[..., None]
        return cv2.GaussianBlur(v * w3, (0, 0), sigma) / np.maximum(cv2.GaussianBlur(w, (0, 0), sigma), 1e-6)[..., None]
    return cv2.GaussianBlur(v * w, (0, 0), sigma) / np.maximum(cv2.GaussianBlur(w, (0, 0), sigma), 1e-6)


def _L_to_Y(L):
    """CIE L* (0-100) to relative luminance."""
    f = (L + 16) / 116
    return np.where(L > 8, f ** 3, L / 903.3)


def _disk(r: int) -> np.ndarray:
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1,) * 2)


def _metal(bgr: np.ndarray, product: np.ndarray, lcfg: dict):
    """(L*, metal-likeness 0..1) of each pixel's own colour: in the metal hue
    band and clearly tinted for its lightness. Neutral blacks (holes, beads,
    black stones, oxidised silver), enamel and the backdrop score 0."""
    return _metal_lab(cv2.cvtColor(bgr.astype(np.float32) / 255.0, cv2.COLOR_BGR2LAB), product, lcfg)


def _metal_lab(lab: np.ndarray, product: np.ndarray, lcfg: dict):
    """_metal from a Lab image already made (so a caller that needs the Lab too converts once)."""
    L, C = lab[..., 0], np.hypot(lab[..., 1], lab[..., 2])
    hue = np.degrees(np.arctan2(lab[..., 2], lab[..., 1]))
    h_lo, h_hi = lcfg["metal_hue_deg"]
    k = lcfg["min_chroma_per_lightness"]
    metal = (_ramp(hue, h_lo - 5, h_lo + 5) * (1 - _ramp(hue, h_hi - 5, h_hi + 5))
             * _ramp(C / np.maximum(L, 1e-3), 0.5 * k, k) * (product > 0))
    return L, metal


def find_specks(bgr: np.ndarray, product: np.ndarray, size_px: float, scfg: dict, lcfg: dict) -> np.ndarray:
    """Mask of small black specks on the metal: dust, pits, and the camera
    lens mirrored as a black dot in a bead or dome. Sanal heals these (tool
    vs manual, 2026-12-10: the tool left 30-106 per photo, he 19-34).
    A speck is a dot no bigger than max_size of the product, compact (not a
    line: engraving, crevices and eye outlines are lines), sitting inside
    lit metal, and deep: its darkest point at most max_core_vs_ring of the
    metal around it. Fitted on Sanal's own edits of 14 raws: he heals the
    deep dots and leaves the medium-dark ones, which are texture (the gaps
    in granulation, shading between beads); with these settings 91% of what
    the tool heals he healed too. Dots by an opening (black backdrop close
    by) are left: he keeps those, and some are holes."""
    L, metal = _metal(bgr, product, lcfg)
    d = max(3, round(scfg["max_size"] * size_px))
    closed = cv2.morphologyEx(L, cv2.MORPH_CLOSE, _disk(d))
    cand = ((closed - L) > scfg["min_contrast_L"]) & (product > 0)
    n, labels, st, _ = cv2.connectedComponentsWithStats(cand.astype(np.uint8), connectivity=8)
    if n < 2:
        return np.zeros(L.shape, bool)
    bw, bh, area = st[:, cv2.CC_STAT_WIDTH], st[:, cv2.CC_STAT_HEIGHT], st[:, cv2.CC_STAT_AREA]
    ok = ((np.maximum(bw, bh) <= d) & (area >= 2) & (area >= 0.35 * bw * bh)
          & (np.maximum(bw, bh) <= 2.5 * np.minimum(bw, bh)))
    ok[0] = False

    # Around each candidate: the ring just outside must be lit metal, and
    # within ~one speck size there must be (almost) no black backdrop.
    r, keep = max(2, d // 3), np.zeros(n, bool)
    for i in np.flatnonzero(ok):
        x, y, w, h = st[i, :4]
        sl = (slice(max(0, y - 3 * r), y + h + 3 * r), slice(max(0, x - 3 * r), x + w + 3 * r))
        comp = (labels[sl] == i).astype(np.uint8)
        near = (cv2.dilate(comp, _disk(r)) > 0) & (comp == 0)
        wide = (cv2.dilate(comp, _disk(3 * r)) > 0) & (comp == 0)
        Ls = L[sl]
        ring_L = Ls[near].mean()
        keep[i] = (metal[sl][near].mean() >= scfg["ring_metal_share"] and ring_L >= scfg["ring_min_L"]
                   and Ls[comp > 0].min() <= scfg["max_core_vs_ring"] * ring_L
                   and (Ls[wide] < 8).mean() <= scfg["max_backdrop_share"])
    return keep[labels]


def heal_specks(bgr: np.ndarray, product: np.ndarray, size_px: float, scfg: dict, lcfg: dict):
    """(healed image, healed-pixel mask). Each speck, with its soft dark
    fringe, is filled from the metal around it, so it takes that gold's
    own colour and shading."""
    specks = find_specks(bgr, product, size_px, scfg, lcfg)
    if not specks.any():
        return bgr, specks
    grow = max(1, round(scfg["fringe"] * size_px))
    m = cv2.dilate(specks.astype(np.uint8), _disk(grow))
    healed = cv2.inpaint(bgr, m, grow + 2, cv2.INPAINT_TELEA)
    return healed, m > 0


def lift_dark_reflections(bgr: np.ndarray, product: np.ndarray, size_px: float, lcfg: dict):
    """Returns (new linear-light RGB, weight 0..1 of how much each pixel took
    of it). Frequency separation in effect: the smooth tone around each
    pixel decides the lift, so a thin dark line (a crevice, an engraved
    line, a painted eye) sits in a bright neighbourhood and is left alone,
    while a broad dark band of reflection is raised, the detail on it
    included. The lift multiplies linear RGB by one factor per pixel, which
    changes brightness and keeps the colour exactly."""
    lin = _to_linear(bgr)
    L, metal = _metal(bgr, product, lcfg)
    if (metal > 0.5).sum() < 500:
        return lin, np.zeros(L.shape, np.float32)

    base = _local_mean(L, metal, lcfg["tone_blur"] * size_px)
    target = lcfg["lift_to"] * float(np.percentile(L[metal > 0.5], 85))
    d = np.clip(target - base, 0, None)
    new_base = base + lcfg["strength"] * d * d / (d + lcfg["knee"])  # soft knee, then ~strength x the gap
    gain = np.clip(_L_to_Y(new_base) / np.maximum(_L_to_Y(base), 1e-6), 1.0, lcfg["max_gain"]).astype(np.float32)

    out = lin * gain[..., None]
    out = out / np.maximum(out.max(axis=2, keepdims=True), 1.0)  # never clip a channel: dim all three (keeps hue)
    # Only pixels darker than the target take it: bright metal next to a
    # dark band must not glow. And only where the smooth tone is not itself
    # near-black: a broad deep-black area is depth (the glossy floor seen
    # through a ring or a bangle's cut-outs, the inside of a bangle), and
    # lifting it gives a muddy brown haze.
    lo = lcfg["keep_below_L"]
    weight = metal * (1 - _ramp(L, target - 10, target)) * _ramp(base, lo, lo + 10) * _ramp(gain, 1.0, 1.02)

    # The dark rim along the outline is what draws the piece's shape against
    # the backdrop (retouchers keep it): leave a margin next to true black.
    e = max(1.0, lcfg["keep_edge"] * size_px)
    to_black = cv2.distanceTransform((L >= 3).astype(np.uint8), cv2.DIST_L2, 5)
    weight *= _ramp(to_black, 0.5 * e, e)

    # A reflection on polished metal always sits against bright metal; dark
    # gold-tinted glow floating in a ring's hoop does not. Judged per dark
    # region, so a wide reflection is lifted all the way across.
    n, labels = cv2.connectedComponents((weight > 0.02).astype(np.uint8))
    bright = ((metal > 0.5) & (L > target)).astype(np.uint8)
    r = max(1, round(lcfg["near_bright"] * size_px))
    near = cv2.dilate(bright, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1,) * 2)) > 0
    touches = np.bincount(labels[near], minlength=n) > 0
    touches[0] = False
    weight *= touches[labels]
    return out.astype(np.float32), weight.astype(np.float32)


def smooth_reflections(bgr: np.ndarray, cfg: dict, floor_y: int | None = None,
                       body_height: int = 0, subject: np.ndarray | None = None) -> RetouchResult:
    """`subject`: the piece's mask when Sanal outlined it (align's `subject`); otherwise it is found here."""
    rcfg = cfg["retouch"]
    mask = subject_mask(bgr, cfg) if subject is None else subject.copy()
    if cv2.countNonZero(mask) < 100:
        return RetouchResult(image=bgr, confidence=0.0, notes="no_subject_mask")

    out = bgr.astype(np.float32)
    touched = np.zeros(mask.shape, bool)

    # 1. On the metal (body only, never the floor reflection): heal small
    # black specks, then lift dark reflections.
    lcfg, scfg = rcfg["reflection_lift"], rcfg["speck_heal"]
    lifted_share, specks = 0.0, 0
    product = mask.copy()
    if floor_y is not None:
        product[floor_y:] = 0
    x, y, w, h = cv2.boundingRect(product)
    size = body_height or max(w, h)
    pad = round(max(lcfg["keep_edge"], scfg["max_size"]) * size) + 4  # so the outline margin sees the backdrop
    roi = (slice(max(0, y - pad), y + h + pad), slice(max(0, x - pad), x + w + pad))
    work = bgr[roi]
    if w and h and scfg["enabled"]:
        work, healed = heal_specks(work, product[roi], size, scfg, lcfg)
        if healed.any():
            out[roi][healed] = work[healed]
            touched[roi] |= healed
            specks = cv2.connectedComponents(healed.astype(np.uint8))[0] - 1
    if w and h and lcfg["strength"] > 0:
        new_lin, wt = lift_dark_reflections(work, product[roi], size, lcfg)
        lifted = wt > 0.002
        if lifted.any():
            k = wt[lifted][:, None]
            mixed = _to_linear(work)[lifted] * (1 - k) + new_lin[lifted] * k
            out[roi][lifted] = _to_srgb(mixed)[:, ::-1] * 255.0
            touched[roi] |= lifted
            lifted_share = round(float((wt > 0.5).sum()) / max(1, cv2.countNonZero(product)), 3)

    # 2. Darken the floor reflection toward the backdrop.
    faded = floor_y is not None and body_height > 0 and floor_y < bgr.shape[0]
    if faded:
        bg = background_color(bgr, cfg["alignment"]["background_sample_border_px"]).astype(np.float32)
        t = (np.arange(floor_y, bgr.shape[0]) - floor_y) / body_height
        fcfg = rcfg["reflection_fade"]
        keep = np.minimum(1.0, reflection_fade(t, fcfg) * fcfg.get("strength", 1.0))[:, None, None]
        keep = np.maximum(keep, _floor_keep(out[floor_y:], bg, t, body_height, fcfg))
        out[floor_y:] = bg + (out[floor_y:] - bg) * keep
        touched[floor_y:] = True

    result = np.where(touched[..., None], np.clip(np.round(out), 0, 255).astype(np.uint8), bgr)
    return RetouchResult(image=result, confidence=1.0, reflection_faded=faded, lifted_share=lifted_share,
                         specks_healed=specks)
