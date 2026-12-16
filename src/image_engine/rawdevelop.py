"""
Camera RAW -> an ordinary 8-bit sRGB picture, in memory (LibRaw, through rawpy). Everything after it is the
normal pipeline, unchanged: align, retouch, reflection check, exports. Nothing is ever written back to the RAW.

Why so little: the engine was calibrated on already-developed photos (colour is kept exactly as it comes), so this
step only has to give a faithful, un-stylised picture: the camera's own white balance, no automatic brightening
(the black backdrop would fool it), the real sRGB curve (LibRaw's default is the Rec.709 curve, which leaves
shadows ~16 levels darker than the sRGB photos the engine was calibrated on). `white_balance` ("camera" | "auto") and
`exposure_ev` are the two knobs, in settings (camera_raw). They have NOT been tuned on real photos from
Sanal's camera yet; docs/camera-raw-plan.md says how to do that.

Nothing here raises: read_image must never raise, and a RAW that cannot be decoded is explained by `explain`.
"""

from __future__ import annotations

import math
import threading
from pathlib import Path

import numpy as np

DEFAULTS = {"enabled": False, "white_balance": "camera", "exposure_ev": 0.0}
EV_RANGE = (-2.0, 3.0)  # LibRaw's exposure shift is 0.25x to 8x
_settings = dict(DEFAULTS)
_gate = threading.BoundedSemaphore(2)  # a 24-100 MP decode needs 0.4 GB+: never more than two at once (thumbnails, batch)


def _section(cfg: dict) -> dict:
    """The camera_raw settings, whatever a hand-edited settings file made of them."""
    sec = cfg.get("camera_raw") if isinstance(cfg, dict) else None
    return sec if isinstance(sec, dict) else {}


def _ev(value) -> float:
    try:
        v = float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return 0.0 if math.isnan(v) else min(max(v, EV_RANGE[0]), EV_RANGE[1])


def configure(cfg: dict) -> None:
    """Take the settings the next decodes use (called wherever a config is loaded or a photo is processed)."""
    global _settings
    _settings = {**DEFAULTS, **_section(cfg)}


def enabled(cfg: dict) -> bool:
    """On in the settings AND this copy of the app can decode (a copied-over setting must not turn RAW files into errors)."""
    return bool(_section(cfg).get("enabled", DEFAULTS["enabled"])) and available()


def available() -> bool:
    """Whether this copy of the app can decode camera RAW at all."""
    try:
        import rawpy  # noqa: F401
    except Exception:  # noqa: BLE001 -- missing, or a library that will not load
        return False
    return True


_LUT = None


def _srgb_lut() -> np.ndarray:
    """16-bit linear -> 8-bit sRGB (the exact IEC 61966-2-1 curve), built once."""
    global _LUT
    if _LUT is None:
        x = np.arange(65536, dtype=np.float32) / 65535
        y = np.where(x <= 0.0031308, x * 12.92, 1.055 * np.power(x, 1 / 2.4) - 0.055)
        _LUT = np.clip(np.rint(y * 255), 0, 255).astype(np.uint8)
    return _LUT


def _decode(path: Path) -> np.ndarray:
    import rawpy
    s = _settings
    ev = _ev(s.get("exposure_ev"))
    auto = s.get("white_balance") == "auto"
    with _gate, open(path, "rb") as f, rawpy.imread(f) as raw:  # a file object: unicode paths work the same on every OS
        lin = raw.postprocess(use_camera_wb=not auto, use_auto_wb=auto, no_auto_bright=True,
                              exp_shift=2.0 ** ev if ev else None, output_bps=16, output_color=rawpy.ColorSpace.sRGB,
                              adjust_maximum_thr=0.0,  # LibRaw's default 0.75 silently re-stretches the white point to the brightest pixel (about +30% on a photo whose brightest pixel is 75-100% of the sensor's white level): a second auto-brightness that no_auto_bright does not stop
                              gamma=(1, 1))  # linear: LibRaw's own curves are Rec.709 / an sRGB approximation, so the exact sRGB curve is applied below
    return np.ascontiguousarray(_srgb_lut()[lin][:, :, ::-1])  # sRGB 8-bit, RGB -> BGR as OpenCV and the rest of the tool have it


def develop(path: Path | str) -> np.ndarray | None:
    """The photo as a BGR uint8 picture, or None if it cannot be decoded (explain says why)."""
    try:
        img = _decode(Path(path))
    except Exception:  # noqa: BLE001 -- unsupported camera, damaged or cut-off file, no rawpy
        return None
    return img if img.size else None


def explain(path: Path | str) -> str:
    """In plain words, why this camera RAW file could not be decoded (tries once more to find out)."""
    if not available():
        return "Camera RAW isn't supported in this copy of the app. Export the photo as JPEG, PNG, TIFF or WebP."
    try:
        _decode(Path(path))
    except Exception as e:  # noqa: BLE001
        name = type(e).__name__
        if "Unsupported" in name:
            return ("The tool can't decode RAW files from this camera yet. Export the photo as JPEG, PNG, TIFF or WebP, "
                    "and send the file to Vivek so it can be added.")
        if any(k in name for k in ("Data", "IO", "Truncated", "Corrupt")):
            return "The RAW file is damaged or cut off (it may not have finished copying). Copy it again from the camera or card, then Try again."
        return f"The tool couldn't decode this RAW file ({name}). Export the photo as JPEG, PNG, TIFF or WebP, or send the file to Vivek."
    return "The RAW file decoded this time. Press Try again."


def write_test_dng(path: Path | str, bgr: np.ndarray, gains: tuple = (1.0, 1.0)) -> None:
    """A minimal valid 12-bit Bayer (RGGB) DNG made from an ordinary picture, with no other library: the self-test
    (also inside the built app) and the tests decode it, to prove LibRaw works there. `gains` = (red, blue) gains
    the 'camera' applied, which the file's as-shot white balance then undoes: decoding with the camera's white
    balance gives the picture back."""
    import struct
    h, w = bgr.shape[0] - bgr.shape[0] % 2, bgr.shape[1] - bgr.shape[1] % 2
    c = bgr[:h, :w, ::-1].astype(np.float32) / 255
    lin = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)  # RGB, linear (the sRGB curve undone)
    mos = np.zeros((h, w), np.float32)
    mos[0::2, 0::2], mos[0::2, 1::2] = lin[0::2, 0::2, 0] / gains[0], lin[0::2, 1::2, 1]
    mos[1::2, 0::2], mos[1::2, 1::2] = lin[1::2, 0::2, 1], lin[1::2, 1::2, 2] / gains[1]
    pixels = np.clip(mos * 4095, 0, 4095).astype("<u2").tobytes()
    cm = [3.2406, -1.5372, -0.4986, -0.9689, 1.8758, 0.0415, 0.0557, -0.2040, 1.0570]  # XYZ -> linear sRGB
    cm_b = b"".join(struct.pack("<ii", round(v * 10000), 10000) for v in cm)
    neutral = [1.0 / gains[0], 1.0, 1.0 / gains[1]]
    an_b = b"".join(struct.pack("<II", round(v * 10000), 10000) for v in neutral)
    name = b"Synthetic\x00"
    tags = [(254, 4, 1, 0), (256, 4, 1, w), (257, 4, 1, h), (258, 3, 1, 16), (259, 3, 1, 1), (262, 3, 1, 32803),
            (273, 4, 1, None), (277, 3, 1, 1), (278, 4, 1, h), (279, 4, 1, len(pixels)), (284, 3, 1, 1),
            (33421, 3, 2, (2, 2)), (33422, 1, 4, (0, 1, 1, 2)), (50706, 1, 4, (1, 4, 0, 0)), (50707, 1, 4, (1, 1, 0, 0)),
            (50708, 2, len(name), name), (50717, 4, 1, 4095), (50721, 10, 9, cm_b), (50728, 5, 3, an_b), (50778, 3, 1, 21)]
    ifd_size = 2 + 12 * len(tags) + 4
    extra, cursor = b"", 8 + ifd_size  # values that do not fit in 4 bytes go after the IFD, then the pixels
    entries = b""
    for code, typ, count, val in tags:
        if isinstance(val, bytes) and len(val) > 4:
            slot, extra, cursor = struct.pack("<I", cursor), extra + val + (b"\x00" if len(val) % 2 else b""), cursor + len(val) + len(val) % 2
        elif isinstance(val, bytes):
            slot = val.ljust(4, b"\x00")
        elif isinstance(val, tuple):
            slot = struct.pack("<%d%s" % (len(val), "H" if typ == 3 else "B"), *val).ljust(4, b"\x00")
        elif val is None:
            slot = b"\x00\x00\x00\x00"  # StripOffsets: filled in below
        else:
            slot = struct.pack("<H" if typ == 3 else "<I", val).ljust(4, b"\x00")
        entries += struct.pack("<HHI", code, typ, count) + slot
    data_off = 8 + ifd_size + len(extra)
    entries = entries.replace(struct.pack("<HHI", 273, 4, 1) + b"\x00\x00\x00\x00", struct.pack("<HHI", 273, 4, 1) + struct.pack("<I", data_off))
    Path(path).write_bytes(b"II*\x00" + struct.pack("<I", 8) + struct.pack("<H", len(tags)) + entries + b"\x00\x00\x00\x00" + extra + pixels)
