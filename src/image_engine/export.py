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
        fmt = spec["format"]
        quality = spec.get("quality", 90)

        # "auto" pads with the photo's own backdrop, so a black-backdrop shot
        # stays black edge to edge in the taller Instagram size.
        fill = BACKGROUNDS.get(bg) or tuple(int(c) for c in background_color(bgr, cfg["alignment"]["background_sample_border_px"]))
        canvas = _fit_to_size(bgr, w, h, fill)
        out_dir = dest_dir / spec["folder"]
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"{stem}.{fmt.lower()}"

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

        written.append(out_path)
    return written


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
    height, centred 90% down)."""
    h, w = bgr.shape[:2]
    img = Image.fromarray(np.ascontiguousarray(bgr[..., ::-1]))
    ImageDraw.Draw(img).text((w / 2, lcfg["centre_y"] * h), text, font=_font(max(8, round(lcfg["font_size"] * h))),
                             fill=tuple(lcfg["colour"]), anchor="mm")
    return np.ascontiguousarray(np.asarray(img)[..., ::-1])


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
