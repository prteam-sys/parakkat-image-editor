# Editing straight from camera RAW (built in 0.16.0, off by default, not tuned)

The owner asked (2026-12-16) for the tool to edit the whole photo from the camera's own RAW file.

**Status (0.16.0).** Built behind *Settings → Camera RAW → Edit camera RAW files* (default off):
`image_engine/rawdevelop.py` (rawpy / LibRaw → 8-bit sRGB in memory, camera white balance, no
auto-brightness, `exposure_ev` −2…+3), `queue.read_image`, `watcher._images`, vault keeps the RAW,
plain-words failures, selftest decodes a generated DNG. Proven with generated DNG files through the
real LibRaw and the real window; **not** proven on photos from Sanal's camera, so the look and
brightness are untuned (the *Not known* list below still stands), nor inside the built Mac app
(CI), nor on Intel Macs. What stays to do: items 1–4 under *Not known*, then plan step 1 (measure)
and 4 (check on real photos) before switching the default on.
Before 0.16.0 the tool only counted camera RAW files and left them alone
(`naming.CAMERA_RAW_EXTENSIONS`, `watcher.scan_once` → `camera_raw`, shown on the home page); that is
still what happens while the switch is off.

## What the tool edits today

The "RAW" photos in the calibration set (`RAW PGB21-26-091_3.webp`) are already-developed
8-bit photos (webp / jpg / png / tif), not camera files. The whole engine (framing, floor
reflection, gold colour kept exactly, reflection finder, learned values) was calibrated on
those. Colour is deliberately *not* changed by the tool.

## Checked facts

- `rawpy` (LibRaw) 0.28.0 is on PyPI with wheels for Windows and macOS **Apple Silicon**
  (`macosx_11_0_arm64`, cp311–cp315), and no Intel-Mac wheel. The CI build runs on
  `macos-latest` (Apple Silicon) with Python 3.11, so decoding is possible there. An Intel Mac
  would need an Intel build or a different decoder. Sanal's Mac model is still not known.
- It decodes and demosaics; it does not by itself give the *look* the engine was calibrated on.

## Not known (needed from the owner before building)

1. Which camera(s) and RAW format(s) (CR2/CR3, NEF, ARW, DNG, RAF …).
2. A handful of real camera RAW files, each with the **final** photo Sanal made from it, and
   the Neuroviz output of the same shot if it exists.
3. What happens to the RAW today: who develops it (white balance, exposure, crop, colour),
   in which program, and whether the tool should replace that step or sit after it.
4. Whether the colour of the gold must match a reference (a colour card, a fixed white
   balance) or just the camera's own rendering.

Without 2 and 3 any develop recipe would be a guess; the first phase is measuring, not writing.

## Plan

1. **Measure.** Decode the sample RAWs with fixed settings (camera white balance, no
   auto-brightness, 16-bit linear, sRGB) and compare with Sanal's finals the way the photo
   bank does: where the piece, size, floor and colour differ.
2. **Develop step** (`image_engine/develop.py`): RAW → 8-bit sRGB image in memory, tuned from
   those measurements with the knobs in `config` (exposure, white balance source, tone curve);
   everything after it is the existing engine, unchanged, so what is already calibrated is not
   disturbed. A RAW that fails to decode goes to *Needs your eyes* with a plain reason.
3. **Wire in**: let `watcher` queue the camera RAW extensions; `queue.read_image` calls the
   develop step for them; the vault keeps the original RAW (large: show the size in
   *Settings → Kept copies*, and offer keeping only the developed copy).
4. **Check on real photos with Sanal's own finals** (photo bank study) before release; ship
   behind a setting at first.
5. Add `rawpy` to `requirements.txt` and the PyInstaller spec; confirm the built `.app`
   `--selftest` decodes a bundled sample.

Risks: gold colour drift from a wrong develop step (the most expensive failure here), file size
(RAW files are tens of MB each), and the Intel-Mac gap above.
