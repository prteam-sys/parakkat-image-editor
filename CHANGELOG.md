# Changelog

## 0.1.0 — initial build (2026-12-07)

First working version of the engine, batch pipeline, and app shell. Built
against synthetic test images (see `tests/fixtures/`) since Sanal's real
library isn't reachable from the build environment — **not yet calibrated
against real photos.** See `calibration/claude_review_prompt.md` for the
process to run once real data is available.

### Added
- Core image engine: alignment/crop (`src/image_engine/align.py`), deep-black
  reflection smoothing (`retouch.py`), platform-size export (`export.py`),
  ORB+SSIM catalogue fidelity check (`fidelity.py`).
- Naming convention module + in-app guide content (`naming.py`).
- Crash-safe job queue: SQLite-backed job state, folder watcher, parallel
  worker pool (`src/pipeline/`).
- One-time raw↔final library pairing script using ORB keypoint geometry
  (`src/matching/pair_library.py`).
- Calibration pipeline: grid-search parameter fitting against paired
  before/afters, plus a structured Claude review prompt for the qualitative
  pass (`src/calibration/`).
- Native app shell (pywebview): Dashboard, Exceptions, Feedback, Naming &
  Folders, Settings/Update tabs (`src/app/`).
- Structured feedback/exceptions log + "Share logs" zip export.
- py2app packaging config + GitHub Actions build/release workflow +
  Sparkle appcast template for OTA updates (unsigned/unnotarized, per the
  zero-spend decision — Sanal approves each update once via Gatekeeper).
- Test suite (11 tests) validating the full pipeline end-to-end on
  synthetic fixtures, including two real bugs found and fixed during this
  build (see below).

### Fixed (found by the test suite, not assumed away)
- **Highlight-ceiling bug**: `retouch.smooth_reflections` was clamping
  every pixel's lightness to `white_point_ceiling` (245), including
  untouched white background and the product's own genuine highlights —
  not just the pixels actually lifted out of shadow. Fixed to only cap
  pixels the shadow-lift step touched.
- **Elongated-product fill-ratio bug**: `align.align_and_crop`'s crop math
  assumed a roughly square subject. A wide, short subject (e.g. a chain
  laid out flat) was padded symmetrically by a fractional ratio that
  preserved its original aspect ratio, then forced into the square output
  canvas — which under-filled the short dimension severely and tanked the
  alignment confidence score on a correctly-shaped crop. Fixed to scale
  directly off the bounding box's limiting dimension, so fill_ratio (and
  therefore confidence) is now correct for any product aspect ratio.

### Known gaps before this can run on Sanal's real photos
1. **Not calibrated.** Every numeric default in `config/settings.default.json`
   is a reasonable starting guess, not a value fitted to Sanal's actual
   retouching habits. Run the calibration pipeline (`src/calibration/`)
   against the paired library before trusting auto-apply confidence
   thresholds at real volume.
2. **GitHub repo hosting is unresolved** — see the final report for the two
   options.
3. **Packaging has not been run on an actual Mac** (built and reasoned
   through, but py2app + Sparkle wiring needs a real first build to
   confirm — see `packaging/macos/SPARKLE_SETUP.md`).
4. **Geometric (ORB) matching can confuse visually similar product
   designs.** It reliably told apart differently-shaped test products
   (chain / pendant / idol silhouettes) but was NOT tested against two
   real SKUs that are nearly the same shape (e.g. two very similar chain
   patterns) — a real risk worth watching for in the Exceptions queue and
   the ambiguous-pairs review during the first real calibration pass.
