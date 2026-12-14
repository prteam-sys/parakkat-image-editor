"""
Platform-size export. Takes the aligned+retouched photo and writes every
size in config.export_sizes, each into its own subfolder of `dest_dir`
("" = dest_dir itself), named as Sanal names finished photos (SKU_n).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .align import background_color

BACKGROUNDS = {"white": (255, 255, 255), "black": (0, 0, 0)}


def export_all(bgr: np.ndarray, stem: str, dest_dir: Path, cfg: dict) -> list[Path]:
    written: list[Path] = []
    for spec in cfg["export_sizes"].values():
        w, h = spec["size"]
        bg = spec.get("background", "auto")

        # "auto" pads with the photo's own backdrop, so a black-backdrop shot
        # stays black edge to edge in the taller Instagram size.
        fill = BACKGROUNDS.get(bg) or tuple(int(c) for c in background_color(bgr, cfg["alignment"]["background_sample_border_px"]))
        canvas = _fit_to_size(bgr, w, h, fill)
        out_dir = dest_dir / spec["folder"]
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"{stem}.{spec['format'].lower()}"

        write_image(out_path, canvas, spec)
        written.append(out_path)
    return written


def write_image(out_path: Path, canvas: np.ndarray, spec: dict) -> None:
    """Encodes `canvas` as the export spec says and writes it (atomically)."""
    fmt = spec["format"]
    quality = spec.get("quality", 90)
    # Colour must come out as shot. Lossy WebP is always 4:2:0 and moved
    # product colour by dE2000 ~1.3-1.9 on average (p95 ~4-5) on the real
    # raws; lossless WebP is exact at ~200-360 KB per 1024 photo. JPEG
    # keeps full colour resolution (4:4:4) instead of the default 4:2:0.
    if fmt.lower() in ("jpg", "jpeg"):
        ok, data = cv2.imencode(".jpg", canvas, [cv2.IMWRITE_JPEG_QUALITY, quality, cv2.IMWRITE_JPEG_SAMPLING_FACTOR,
                                                 cv2.IMWRITE_JPEG_SAMPLING_FACTOR_444])
    elif fmt.lower() == "png":
        ok, data = cv2.imencode(".png", canvas)
    elif fmt.lower() == "webp":
        # OpenCV: a quality above 100 means lossless.
        ok, data = cv2.imencode(".webp", canvas, [cv2.IMWRITE_WEBP_QUALITY, 101 if spec.get("lossless") else quality])
    else:
        raise ValueError(f"Unsupported export format in config: {fmt}")
    if not ok:
        raise IOError(f"could not encode {out_path.name}")
    # Write-then-rename: a crash mid-write never leaves a half-written
    # image in output/ that could get uploaded.
    tmp = out_path.with_name(out_path.name + ".partial")
    tmp.write_bytes(data.tobytes())
    tmp.replace(out_path)


@lru_cache(maxsize=8)
def _font(size: int):
    """Arial or Helvetica, as on Sanal's labels; Pillow's own font if neither
    is installed."""
    for name in ("Arial.ttf", "arial.ttf", "Helvetica.ttc", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def add_sku_label(bgr: np.ndarray, text: str, lcfg: dict) -> np.ndarray:
    """The SKU in small white letters, centred under the product, as on
    Sanal's catalogue photos (measured 2026-12-10: letters 1.87% of the
    height, centred 90% down). Placed in the square the photo was fitted
    into, so a taller size (Instagram) gets the label under the product too."""
    h, w = bgr.shape[:2]
    side = min(h, w)
    img = Image.fromarray(np.ascontiguousarray(bgr[..., ::-1]))
    ImageDraw.Draw(img).text((w / 2, (h - side) / 2 + lcfg["centre_y"] * side), text,
                             font=_font(max(8, round(lcfg["font_size"] * side))), fill=tuple(lcfg["colour"]), anchor="mm")
    return np.ascontiguousarray(np.asarray(img)[..., ::-1])


def add_sku_to_exports(written: list[Path], dest_dir: Path, text: str, cfg: dict) -> list[Path]:
    """The finished photos stay as they are; a copy of each size with the SKU
    under the product goes into the label folder (same subfolders)."""
    specs = {(dest_dir / s["folder"]).resolve(): s for s in cfg["export_sizes"].values()}
    out = []
    for p in written:
        img = cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)
        spec = specs.get(p.parent.resolve())
        if img is None or spec is None:
            continue
        target = dest_dir / cfg["sku_label"]["folder"] / p.relative_to(dest_dir)
        target.parent.mkdir(parents=True, exist_ok=True)
        write_image(target, add_sku_label(img, text, cfg["sku_label"]), spec)
        out.append(target)
    return out


def _fit_to_size(bgr: np.ndarray, target_w: int, target_h: int, fill: tuple) -> np.ndarray:
    h, w = bgr.shape[:2]
    scale = min(target_w / w, target_h / h)
    new_w, new_h = int(w * scale), int(h * scale)
    resized = cv2.resize(bgr, (new_w, new_h), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)

    canvas = np.empty((target_h, target_w, 3), dtype=np.uint8)
    canvas[:] = fill
    ox, oy = (target_w - new_w) // 2, (target_h - new_h) // 2
    canvas[oy:oy + new_h, ox:ox + new_w] = resized
    return canvas
