"""
Platform-size export. Takes the aligned+retouched master and produces every
size listed in config.export_sizes, named and filed per naming.py -- no
export is ever written with an ad-hoc name.
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from . import naming
from .align import background_color

BACKGROUNDS = {"white": (255, 255, 255), "black": (0, 0, 0)}


def export_all(bgr: np.ndarray, sku: str, seq: str, output_root: Path, cfg: dict) -> list[Path]:
    written: list[Path] = []
    for stage, spec in cfg["export_sizes"].items():
        w, h = spec["size"]
        bg = spec.get("background", "auto")
        fmt = spec["format"]
        quality = spec.get("quality", 90)

        # "auto" pads with the photo's own backdrop, so a black-backdrop shot
        # stays black edge to edge in the taller Instagram size.
        fill = BACKGROUNDS.get(bg) or tuple(int(c) for c in background_color(bgr, cfg["alignment"]["background_sample_border_px"]))
        canvas = _fit_to_size(bgr, w, h, fill)
        filename = naming.build_filename(sku, stage, seq, fmt)
        out_dir = output_root / stage
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / filename

        if fmt.lower() in ("jpg", "jpeg"):
            ok, data = cv2.imencode(".jpg", canvas, [cv2.IMWRITE_JPEG_QUALITY, quality])
        elif fmt.lower() == "png":
            ok, data = cv2.imencode(".png", canvas)
        elif fmt.lower() == "webp":
            ok, data = cv2.imencode(".webp", canvas, [cv2.IMWRITE_WEBP_QUALITY, quality])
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
