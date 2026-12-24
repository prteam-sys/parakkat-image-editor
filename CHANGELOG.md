# Changelog

## 0.20.0 — automatic error reports, Send log, re-edit from Tell the tool (2026-12-24)

- **Errors are logged by themselves** (`logs/feedback_log.jsonl`, `type: error`): every public call, background threads, the
  watcher, the queue worker, the page's own errors and unhandled crashes. A report zip is built in the background after an
  error (at most one a minute, newest 10 kept) in `logs/reports/`: `report.txt`, recent log, small previews (<= 800 px) of the
  original and finished photo, the review, and `settings.local.json`.
- **Send log** button (top bar, Edit tab, and the old Feedback button) builds a fresh report and opens its folder; he sends the
  file by hand. There is no network delivery by design. A **Problem (N)** chip shows errors since the last send (dismissable).
- **Tell the tool now re-edits**: *Save and re-edit* applies the ticked problems (too big/small, too high/low, gold too
  dark/bright, floor too weak/strong) as one-step nudges to that photo's settings, plus the piece outline; opposite ticks cancel.
  A failure to apply them, or a stopped re-edit, is logged. Re-queue also allowed from review status.
- Not proven: any of this on a Mac or in Sanal's hands or the real pywebview window; re-edit quality from nudges on a wide
  range of pieces (checked on synthetic and test photos); nothing is sent over the network. Not logged yet: vault keep
  returning nothing, damaged review.json, empty SKU results, dropped export sizes, the bank copy prompt, update check.

## 0.19.0 — soften, blend, smudge, frame nudge, learning comparison (2026-12-22)

Step 3 of the UI redesign, on top of 0.18.0. Same rules: every tool works on the photo open in the Edit tab, every step
can be undone, every action is written to the learning log.

- **Soften** (F): lightens a black part-way toward the gold it would be rebuilt as (a *strength* slider; full strength = Heal).
- **Blend** (L): evens out the area under the brush toward the piece around it; the backdrop never bleeds in.
- **Smudge** (G): drags the picture along the stroke.
- **Frame and floor** panel: nudge the piece up or down, make it bigger or smaller, and make the floor reflection stronger or
  weaker. It redoes the photo from the original with the nudged numbers (only for this photo; *Back to the tool's own* resets),
  and is refused once other fixes exist ("Frame the photo first").
- **Learning**: soften / blend / smudge / frame / final-framing are recorded with `learn: false` (nothing automatic reads them).
  A saved photo logs its final framing; a review with the tool's own and his own version records the gap, shown on the learning
  card as "Your own versions against the tool's" (information only).
- Toolbar fix: the photo height follows the toolbar when it wraps to two rows, so nothing scrolls sideways or hides.
- Not proven: any of this on a Mac or in Sanal's hands; the new brushes and the frame nudge on a wide range of real pieces
  (checked on Sanal's 15 real photos and synthetic pieces only); the real window with the toolbar fix.

## 0.18.0 — hand tools in the Edit tab (2026-12-19)

Step 2 of the UI redesign (spec: `docs/ui-redesign-plan.md`), on top of 0.17.0. Every tool works on the photo
open in the Edit tab and every step can be undone; every action is written to the learning log.

- **Magic picker** (M): tap one black, the blacks on the piece that look like it are outlined and picked too
  (the automatic finder, a little looser, kept to about the same darkness and size; a *look-alike range* slider).
- **Selection**: *Pick all / none / invert*, *Grow / Shrink* the picked outlines, **Eraser** (E) takes a painted part out of
  an outline. (Feathering is not a separate tool: the rebuild already blends its edge.)
- **Heal brush** (J): paint any spot on the piece and it is rebuilt from the gold around it (no judging of darkness).
- **Keep brush** (K): paint what must be left alone; outlines mostly inside it are dropped, nothing there can be picked
  or healed. Shown as a blue dashed area; Undo brings it back.
- **Clone stamp** (S): click the part to copy from (Alt-click picks another source), then paint where it should go.
- **Colour tool** (C): hue, colourfulness and lightness under the brush, by hand. **Manual only: it is logged with
  `learn: false` and is never learned into the automatic colour.**
- **Learning records**: `touchup` log entries gain `actions` (tool, where and how big as shares of the view, the
  settings, how many it picked or dropped). Magic picks and keep areas also feed the existing reflection model through
  the usual `marks` (picked, left alone); heal, clone and the rest are recorded from day one and used only once a replay
  proves them.
- New: `src/image_engine/edittools.py`, `Api.touchup_similar / touchup_adjust / touchup_erase / touchup_keep /
  touchup_heal / touchup_clone / touchup_colour`; `tests/test_edit_tools.py`. Saving counts only steps that changed the
  picture ("Nothing fixed yet" for an outline-only session); the Undo button follows every step.
- Not in this step (step 3): blend, smudge, soften, frame and floor nudges, learning from saved finals.
- Not proven: the tools on a Mac and in Sanal's hands; Heal / Clone / Colour on a wide range of real pieces (checked on
  Sanal's 15 real photos and synthetic pieces only).

## 0.17.0 — Import and Edit tabs, a revamped Settings (2026-12-18)

The owner's UI brief (spec: `docs/ui-redesign-plan.md`). Step 1 of 3: the screens. The editing
itself is unchanged; the new manual tools (magic picker, heal, colour, clone stamp ...) come in
the next steps.

- **Import tab** (was *Edit photos*): the import controls on top, then the results as pairs, the
  original on the left and the edited photo on the right, click a pair to look closer. An
  *automation* chip says what the tool does by itself right now; a *before you start* list,
  a *Saving to* line with *Open*, a done notice and an *earlier photos* drawer
  (`Api.history`) are new. *Clear queue* empties the board after a batch (board only: nothing
  is deleted, `board.since` is stored in the local settings).
- **Edit tab** (replaces *Needs your eyes*, the check pop-up, the Fix window and the marking
  window): an inbox of photos waiting for the reflection check and photos the tool stopped on,
  and one workbench for the photo you open (today's Pick / Paint / Move tools, before / after
  with *Show original*, *Skip for now*, *Tell the tool...*, *Open in Edit* from any finished
  pair). The same code runs behind it, so marks, fixes and reviews are learned exactly as before.
- **Automation** is shown honestly: the tool finishes a photo alone only when every black
  reflection on it is at least 95% sure *and* replaying his own past decisions shows 95% over at
  least 30 of them (`Api._automation`, existing `learning.reflections.auto_p`, `gate_auto`).
- **Settings**: Folders, Automation, Camera RAW, **Storage & clean-up** (*Clear all work data*:
  asks first, shows the size, never touches photos, finished photos, reviews, marks, the photo
  bank, fixes or settings), **Older copies of this tool** (scan Applications / Downloads / Desktop /
  Documents, list with version, size, date, tick, move to the Trash or Recycle Bin; only paths from
  the fresh scan, never the running copy or the data folder) and **Components & system check**
  (Python and every part with its version, writable folders, free disk, newer versions as
  information only, *Run the self-check* through the real engine). `src/app/maintenance.py`,
  `tests/test_maintenance.py`.
- Help text and README rewritten for the new tabs.
- Known and unchanged: a finished photo beside an original that was moved or renamed is picked
  up again as a new photo by the folder check.

## 0.16.1 — minute black reflections can be picked (2026-12-16)

The owner: minute and really small reflections are not getting selected; test and debug the
whole app.

- **Cause (measured, not guessed).** The finder, tap and loop code and their settings are
  unchanged since 0.11.0, so this was not a 0.16.0 regression. The tap smoothed the photo by
  about 2 px, which washes a 3-4 px black out until it looks like ordinary metal ("That spot
  isn't a black reflection"); a loop under ~5 px and a painted dot under ~0.4% of the piece
  were refused as "too small"; the darkest pixel or two of a pinpoint also counted as
  backdrop-black and dropped out of what was painted.
- **Fix.** A tap that finds nothing at the usual scale looks again at fine scale and takes a
  spot that is truly black, or clearly darker than the gold right around it (new
  `touchup.fine_max_seed_vs_lit`, `fine_ring_ratio`, `fine_max_vs_lit`). It is judged against
  that local gold, not the whole piece, and refused if wider than `fine_max_extent` (shading
  or engraving). A loop does the same; a painted area is taken as drawn down to 3 pixels
  (a 3x3 closing puts back the darkest pixels). A pinpoint's soft skirt goes with it
  (`fine_fringe_level` 0.95): the first version left a faint ring after the fill (11-16% of
  the dip on a medium-dark speck), now 2-7%. 3, 4, 6, 8 and 12 px specks are reached by tap,
  loop and paint.
- **Unchanged on purpose:** the automatic finder (`fine=False`) still lists nothing under
  ~16 px: real photos carry 50-250 tiny dark specks each and the pipeline already heals the
  deep ones, so listing them all would bury the real reflections. On Sanal's 15 real photos
  a tap on each listed outline gives exactly the old result (0 changed).
- **Found by checking the first version on the real photos:** a stray tap on plain gold
  could outline a huge area (57,802 px) because the pinpoint was cut against the whole
  piece's brightness; now local and capped (median pick 177 px, nothing above the old path's
  maximum). 17% of random taps on plain metal now outline a tiny dark crevice (before: 4%
  picked something, mostly larger regions); the outline is visible and can be tapped off.
- **Known limits:** a near-black speck inside a broad dark shade is still outlined as the
  whole shade by a tap (old behaviour; paint it or draw a loop); a 3 px speck only slightly
  darker than the gold is not tap-pickable (paint it). Real photos of tiny reflections from
  Sanal's camera were not available: tested on synthetic specks (7+ sizes and depths) and
  on the 15 real photos for regressions.
- **Whole-app QA on this PC:** 126 tests pass; selftest; the real-photo flow (15 photos, no
  errors); 6 page drives at two window sizes; and, new, the **real pywebview window** (real
  WebView2 and js_api bridge) driven end to end: three photos processed, pop-up, tap / paint /
  loop on tiny specks, show-without, undo, finish, tab switching, no page errors.

## 0.16.0 — edit straight from camera RAW (behind a switch); fix the reflections you marked (2026-12-16)

The owner: build the two features left over from 0.15.0, then do a full QA and QC.

- **Camera RAW editing, off until switched on** (*Settings → Camera RAW*). CR2, CR3, NEF, ARW,
  DNG, RAF, ORF, RW2 and the other types in `naming.CAMERA_RAW_EXTENSIONS` are developed in
  memory by LibRaw (`rawpy`, new `image_engine/rawdevelop.py`) to an 8-bit sRGB photo (camera
  white balance, no automatic brightening, optional brightness −2…+3 stops), then go through
  the unchanged engine. Decoded linear and encoded with the exact sRGB curve, and with LibRaw's
  hidden white-point re-stretch (`adjust_maximum_thr`, +30% on a photo whose brightest pixel is
  75–100% of the sensor's white level) switched off, so a patch comes out the same whatever else
  is in the photo (found by the independent review; LibRaw's own default curve was 16 levels too
  dark in the shadows). At most two decodes at once (a 24–100 MP decode needs 0.4 GB+). The RAW file is never modified and is kept as the vault original (large).
  Any other file with the same name beside a RAW (the camera JPEG, a converted DNG, a TIFF
  export) is left alone: the RAW is the one edited, once. A setting copied to a copy of the app
  that cannot decode RAW is ignored instead of turning every RAW into an error.
  A RAW that cannot be decoded is explained in plain words (unsupported camera / damaged or cut
  off / other). Settings: `camera_raw {enabled, white_balance, exposure_ev}`, default **off**
  because the develop step has not been tuned on photos from Sanal's camera (see
  `docs/camera-raw-plan.md`). Switching it on scans the folders at once and says how many RAW
  photos were added. `rawpy` is in `requirements.txt` and the macOS `setup.py` packages; the
  built app's `--selftest` decodes a generated DNG (`camera_raw=` in its output).
- **Fix the reflections I marked.** In the marking window, on a finished photo, once a *black
  reflection* is painted a button *Fix the reflections I marked* saves the marks and opens the
  Fix window with each painted spot already outlined and picked (`Api.touchup_open_marked`);
  the message says how many were found and how many had no black inside. The marks are still
  saved as feedback, so the tool keeps learning from them. Up to 40 marks are acted on (each costs
  about 0.3 s); the picks the tool had learned are kept as well. *Find the original…* can pick a
  RAW.
- **The piece he outlined on the original is no longer lost** when he later marks the finished
  photo (`piece_regions` in the review; before this, marking the finished photo replaced it and a
  redo or Fix then framed the photo differently). Also found by the independent review; it dated
  from 0.13.0 but the new button made it easy to hit.
- **Found by the 0.16.0 QA (page-only bug, no unit test can see it):** the new button opened
  the Fix window while the marking window's busy flag was still set, so *Remove … and save*
  stayed greyed out. Fixed in `eyesSave`. A 0.15.0 test that pinned the old "camera RAW isn't
  edited" wording was updated to the new plain-words explanation.
- Tests: `tests/test_camera_raw.py` (7) and `tests/test_marked_reflections.py` (2).

Not proven: how RAW files from Sanal's own camera look (needs a few RAW files with his finals);
that `rawpy` bundles correctly into the built Mac app (the CI build and its `--selftest` show it);
Intel Macs (no `rawpy` wheel for them).

## 0.15.0 — marking a photo never loses your work; errors in plain words (2026-12-16)

The owner: after highlighting all the areas that need correction the tool showed an error
saying it could not read the image; check the whole tool, every workflow, the UI and how
well it serves the user, and make it efficient. Camera RAW editing is a later update.

- **The error, reproduced and removed.** Everything that came back to a photo later (the
  marking window, review, Fix reflections, Before / After) needed the original at its first
  path. Sanal moves, renames and deletes files; the save then failed with a
  `FileNotFoundError` *after* he had marked, and the marks were lost. Now a copy of each
  original the tool reads, and of each finished photo's Shopify size, is kept in the app's
  own folder (`pipeline/vault.py`, `~/ParakkatImageEditor/.vault`; kept 120 days, waiting and
  stopped photos never pruned; *Settings → Kept copies* shows the size and clears it). The
  job is still keyed by the original's path. Order of lookup: the file where it was, the
  kept copy, the copy in *Needs your eyes*. A missing picture never stops a save: the marks,
  notes and tags (the part that cannot be remade) are always filed.
- **Find the original…** in the marking window, the review pop-up and Before / After for a
  photo edited before this version (no kept copy): point at the file; it must be readable and
  the same shot as the finished photo, and a copy is kept from then on.
- **Never a dead end.** The review pop-up offers *Find the original…* or *Move on to the
  next* when a waiting photo cannot be opened; marks you painted survive a failed save and
  come back when the window is reopened (kept per photo in the page); no broken-image icon.
- **Plain words instead of "Something went wrong".** `read_image` never raises (Pillow
  fallback, empty file handled, colour profile conversion kept); `why_unreadable` says whether
  the file is missing, empty (still copying / iCloud / OneDrive), blocked by macOS
  (*Privacy & Security → Files and Folders*), camera RAW, not a photo type, or damaged / cut
  off. Page calls turn FileNotFound, permission, disk-full, database-locked and out-of-memory
  errors into a sentence and what to do (`_plain_error`), keeping the `{"ok", "why"}` shape.
- **Needs your eyes** shows each stopped photo for what it is: *couldn't open* (no marking,
  *Try again* first), *the tool crashed* (short reason; the technical trace goes to the log,
  not the card), *catalogue check*, *unsure*; *Try all again*; old traceback rows are shown as
  one short sentence.
- **Camera RAW** files (CR2, CR3, NEF, ARW, DNG, RAF, ORF, RW2 and others) are counted and
  named on the home page and left alone instead of being queued and failing; editing from
  them is planned (`docs/camera-raw-plan.md`).
- **UI.** *Photo bank* has its own tab; *Mark areas…* is now *Give feedback…*; the stat tiles
  read *In the queue* / *Your own edits, skipped* ("already finished" no longer counts the
  tool's own work); the fix toast says which folder the sizes were written to; Help explains
  kept copies and moved originals.
- **Found by an independent review of this change, then fixed:** *Try again*, *Save and try
  again* and *Finish them as they are* now also work from the kept copy (they used to read only
  the dead path and stop the photo again); an empty or damaged file in place is passed over for
  the kept copy, which it never overwrites; *Find the original…* compares with the finished or
  the waiting (retouched) photo, and when there is nothing to compare only refuses a file whose
  name names another product (and says it could not compare); a copy is made again when a
  same-size file is saved over the original; Before / After names the real finished file; if a
  photo's whole folder was moved away, fixing reflections or finishing refuses with a plain
  sentence instead of quietly recreating the old folder; the marking window no longer shows the
  check pop-up's buttons, unsaved marks are restored only if the saved marks they were made on
  are unchanged (and just opening a photo writes no draft), the thumbnail redraws after *Find the
  original…*, and a check he put off with *Later* does not pop up again after marking.
- **Fixes found on the way.** The photo-bank summary could stay stale after a change
  (generation counter); a worker crash stored a whole traceback as the photo's reason.
- 19 new tests (vault, moved originals, unreadable files, plain errors, camera RAW, give-up)
  and a vault check in the selftest; 89 tests in all.

## 0.14.0 — the photo bank: learn from Sanal's own RAW, Neuroviz and final photos (2026-12-16)

The owner: Sanal has a lot of RAW photos, Neuroviz output and final retouched photos;
use that data bank for learning, with Claude (Sanal's own login) in the loop, and a
proper structure for the learning and improvement.

- **New card in *Reviews & learning*: Learn from the photo bank.** Three sets (RAW photos,
  Neuroviz output, Final retouched); for each, *Add folders…* (several at once) and *Add
  photos…* (several at once), from anywhere on the Mac or a drive. The photos are only
  read: nothing is moved, copied, renamed or written beside them. The three sets are
  joined by the SKU and shot number in the file name (`RAW PGB21-26-091_3`,
  `PGB21-26-091_3` and `neuroviz-ai_PGB21-26-091_3` are one shot). A name that gives no SKU
  and shot is counted and shown (with examples), never guessed. A Neuroviz-named file in
  the finals folders is left out (not his edit). Tested on 87,000 files: counted in 6 s.
- **Study.** Measures each of his finals on its own (size, position, floor-reflection
  brightness: `learn.framing_detail`) and the tool's own edit of the RAW (or Neuroviz) photo
  of the same shot, made in memory (`queue.edit_photo`, shared with the batch), then reports
  the gap per kind of piece and overall. Sampled and resumable: about 150 photos per press
  (`databank.sample_per_run`), in a fixed shuffled order so any first N is a fair sample;
  remembered per photo and redone only when the photo or the tool's settings change. Stop
  button; runs in the background.
- **The improvement engine.** One product in five (by SKU, so all shots of a product stay
  together) is held back and never used to propose anything. *Size and position per kind of
  piece* are proposed from his finals (30 or more per kind) only if the held-back products
  also come closer. *Floor reflection strength* is tried: the tool re-edits held-back photos
  with a little more and a little less and keeps the value that lands closest to his floors;
  today's value stays unless another is clearly better (on the 14 real pairs it keeps 1.0).
  Proposals appear in the existing *What the tool can change now* list with *Use this* and
  *Undo*; nothing changes by itself.
- **Claude (Sanal's own login), route B.** *Make the pack*: contact sheets (RAW | Neuroviz |
  Tool | Final retouched, the cases furthest from his final first, then a fair sample),
  `REPORT.md`, `cases.json` and `PROMPT.md` (an instruction that only allows what can be seen
  or read, marks guesses *unverified* and bugs *needs Vivek*). *Copy the instruction* puts it on
  the clipboard; he attaches the sheets in Claude and pastes the reply back (*Save Claude's
  answer*); *Send to Vivek…* zips the pack with the answer. The app never calls Claude by itself.
- Internals: `calibration/databank.py` (new), `learn.framing_detail` (framing_of unchanged),
  `queue.edit_photo`, `Api.bank_*`, config `databank` block and `folders.databank`. Selftest
  checks the bank. 10 new tests (75 in all).

## 0.13.0 — mark areas and give feedback, add your own version, and a sturdier Fix reflections (2026-12-15)

Feedback from Sanal (relayed): *Fix reflections* sometimes showed no product, and
*Needs your eyes* gave no way to say what is wrong, point at it, or show his own
retouch of the photo.

- **Give feedback and mark areas.** On a photo in *Needs your eyes* (and via *Mark
  areas…* in a finished photo's window): paint *the whole piece*, *something is wrong
  here*, *a black reflection* or *fine as it is* on the photo (same zoom and brush as
  the reflection window), tick what is wrong (*part of the piece not found*, *crop or
  position is wrong*, *piece is dark or black*, plus the usual size/gold/clean-up
  tags), add a note, *Save feedback*. Saved with the photo (`review.json` `regions`,
  `highlights.jpg`), counted in *Reviews & learning*, and sent in *Send reviews*.
- **The tool uses the piece you outline.** *The whole piece* strokes become the piece
  mask for that photo; *Save and try again* edits it again on your outline (alignment,
  retouch, reflection finder and catalogue check all use it, and so does *Fix
  reflections* afterwards). Tested on a pale piece the tool cannot find alone.
- **Add my version…** is on each *Needs your eyes* card, in the marking window and in the
  compare header. For a photo the tool stopped on there is no tool photo to compare with:
  his version alone sets the size and place target for that kind of piece, and the raw
  and his version are copied into the raw/final library the calibration reads.
- **Fix reflections is sturdier.** Every call from the page is made plain JSON-safe
  (a numpy number or NaN in any answer used to make the whole call fail silently:
  the likely cause of a blank window) and any failure now shows a message and is logged
  (*Share logs*); a missing original photo says so; the *Finish* button can no longer
  fall below the visible window, and the photo no longer depends on `aspect-ratio`.
  The save bar of the check and marking windows stays on screen at the smallest window.
- **Startup.** pywebview was left to walk the whole native object graph of the window
  looking for functions to give the page (seconds on Windows; the Cocoa objects on a
  Mac). The window and job database are now marked so it skips them.
- Tests: 65 (11 new for marks, feedback, versions, outline, JSON safety and the
  startup walk). Driven with real mouse input in Edge and WebKit at 1180×820 and
  940×640, and through the real pywebview window on Windows. Not yet run on a Mac.

## 0.12.0 — reflections blend into the metal, zoom and paint, and the tool learns from Sanal (2026-12-15)

Feedback from Sanal (relayed): a removed reflection came out as a patch, not
blended into the piece; he wants to zoom in and pick the patches himself; and
the tool should learn from his picks, so it removes similar patches next time
without him fixing each one.

- **The fill carries on the metal instead of pasting a patch.** The cause: the
  old fill was a flat matte slab (a membrane pinned to a heavily blurred tone),
  with a hard edge and a dark band that did not fade at the edge. Now the hole is
  rebuilt as a thin plate (`touchup.solver`, `biharmonic`) that carries the
  shading of the metal on into it, matched to the metal's difference at the very
  edge (`edge_decay`), the dark band is tapered to nothing at the edge (`taper`) and
  the blend is wide and distance-based (`feather`, `feather_frac`); the result is
  held inside the range of the metal around it. The change in lightness across the
  fill and its edge is under 3.5 L* per pixel (the black itself stepped by 8). Against
  Sanal's 13 matched repaints the tone error is about the same as before (3.2 L*
  against 3.0), so the gain is in how it reads, checked by eye on a bangle, a
  Ganesha back, an X ring and a trunk. Other dark outlines still waiting do not tint
  a fill (`ignore`).
- **Zoom in and choose the patch yourself.** The window has *Pick*, *Paint* and
  *Move*, a brush size, − / + / Fit and a zoom readout; mouse wheel or pinch
  zooms, Space or *Move* drags the photo (`+ - 0 P B H`, arrows and Esc work too).
  Zoomed in, the photo is sharpened from the full-size crop (`touchup_region`).
  *Paint* takes exactly the area painted, whatever its darkness, plus a soft edge
  (`touchup_paint`, `select_in_outline(exact=True)`); strokes that touch join one
  outline; an opening onto the backdrop is still refused. *Fix reflections* on a
  finished photo now opens this same window for that photo.
- **The tool learns which patches he removes.** Every outline shown (kept or
  removed) and every black he points at is logged with its measurements, and a
  small model (a ridge logistic regression on width, area, darkness, tint,
  neutral-ness, lit ring, shape, place; no new dependency, `calibration/reflection_model.py`)
  learns from them, starting from the 43 outlines of his 14 hand-edited photos.
  A patch he removed (or left) on the same design at the same place outranks the
  model. Outlines that look like ones he removed are **amber** and say so.
- **Trusted only as far as it has proved.** Replaying his decisions in order, the
  tool measures what it would have got right: it may *pick* for him (he can
  untick) once it would have been right 85% of the time over at least 8 of his
  decisions, and *finish a photo without his check* at 95% over 30. Neither is
  turned on by itself: *Reviews & learning* offers each (*Use this*) only when
  earned, and the mode in force falls back if it stops being earned
  (`learning.reflections`). Measured so far on the 14 photos alone, the model
  separates the two kinds (AUC about 0.8) but is right only 50-75% of the time
  at high confidence, so by default it suggests; it learns the rest from his own
  decisions.
- Not built or proven: real Mac pointer capture and trackpad zoom, and the model on
  Sanal's real new photos.

## 0.11.0 — more black reflections found, SKU as a later step, pick the folder (2026-12-14)

Feedback from Sanal (relayed): the tool recognises some black reflections but
many that need removing are missed; the SKU should come after the editing,
when needed; there was no way to pick a folder, so he copied files into the
set folder, which is slow.

- **A better finder.** The cause of the misses was how candidates were made:
  one seed per connected dark patch, so a reflection touching other dark
  areas was lost, however loose the settings (on Sanal's 14 raws, 11 of his 15
  repaints were outlined at best; looser settings even outlined fewer). Now every
  dark low point of the piece is tried the way a tap would be (opening-black and
  no-lit-gold-nearby spots are skipped first), ranked by how much lit gold rings
  the shape, and the top six are shown (`touchup.find.cap`): **13 of 15 repaints
  outlined** (the other two cannot be got by a tap either), 20 of the real
  reflections shown against 13 before, 19 of those 20 within the top five of a
  photo. About 4.5 outlines a photo; the finder takes ~1.5 s a photo (was 0.5).
  `touchup.find.dark_below` is 0.9 (the learning tab still moves it, range 0.5-1).
- **Drag a loop round a black the tap cannot get.** In the pop-up, hold and
  drag round a black: the black inside the loop is outlined and picked
  (`touchup.select_in_outline`; never the backdrop-black of an opening or the
  outline rim). A tap that fails now says to draw a loop.
- **The pop-up opens at once.** The worker keeps the retouched picture and
  outlines of a waiting photo (`pipeline/held.py`, `~/ParakkatImageEditor/.held`),
  so opening no longer redoes the edit (about 2.5 s). Enter finishes the photo.
- **The SKU is a separate step.** Editing never writes it (the Settings switch is
  gone). *Add SKU* on a finished photo, or *Add SKU to finished photos* for all,
  writes copies with the label into a `With SKU` folder next to them; the finished
  photos are not touched, and the label sits under the product in every size,
  Instagram included.
- **Pick the folder on the Home page.** *Choose folder…* (editing starts at
  once) and *Choose photos…* (single photos from anywhere, edited in place), next
  to the status, so nothing needs copying into a set folder. A picker that cannot
  open now says so instead of doing nothing.

## 0.10.0 — the black reflections are shown to Sanal before a photo is finished (2026-12-12)

Sanal said the black reflections were not being outlined, or he could not make
out any outline, so he never got to fix them. The check now comes to him.

- **A pop-up after the retouch.** Each photo is held after it is retouched
  (nothing is exported yet) and a window opens with the photo big and the
  likely black reflections outlined in thick pink, numbered. **Tap an outline
  to pick it** (it turns red); **tap a black the tool missed** and it is
  outlined and picked for him. *Show without them* previews the removal, *Undo*
  takes it back, and the big button removes what is picked and finishes the photo:
  only then are the Shopify, Meta and Instagram sizes written. The next waiting
  photo follows ("Photo 2 of 5"). *Later* closes the window; the photos wait on
  the Home page ("N photos are waiting for your check": *Check them now* or
  *Finish them as they are*) and survive closing the app. Settings has a switch
  to turn the window off (`finish_review.enabled`), which finishes photos
  straight away as before.
- **More outlines.** Most photos showed none: on Sanal's 14 raws today's setting
  outlined nothing on 9 of them. `touchup.find.dark_below` is now 0.65 (was 0.55):
  3 photos show none, 11 of his 15 repaints are outlined (was 7), and about 4 in
  10 outlines are real ones (13 of 32). He is the filter now, so showing more
  costs only a tap not made.
- **Learning gets every photo.** What was outlined and what he picked or left
  is logged for every photo (not only the ones he opened by hand), so
  *Reviews & learning* and a later automatic model learn from all of it.
  A black he taps himself counts as one the tool missed.
- Under the hood: new job status `review`; `process_one(..., hold=True)`;
  `touchup_probe`, `touchup_remove`, `touchup_finish`, `finish_waiting`.

## 0.9.1 — the shadow under the piece is not darkened twice (2026-12-12)

The owner said the floor shadow came out far too faint: Neuroviz photos are
already generated with the shadow reduced, and the tool then darkened it again.
Also "this black really isn't going away" (the big black reflections on the
gold: still outlined for a click, not removed by themselves; see 0.9.0).

- **A faint floor reflection is left alone.** The fade still darkens a bright
  reflection exactly as before, but it never takes any reflection below the
  level Sanal's finished photos show (about L* 7 at the floor, 5 a few percent
  lower, 3.5 at 0.08 of the height, gone by 0.4). A reflection already under
  that level is kept as shot. Measured on Sanal's 13 pairs: error against his
  photos 1.92 -> 2.12 L* (0.2 L*, not visible), bias -0.82 -> -0.04; on the same
  raws with the shadow already reduced to 30% in light, the shadow that is left
  goes from L* 3.1 to 4.6 (15%: 1.9 to 3.6).
- **A shadow knob.** `retouch.reflection_fade.strength` (1.0) scales the whole
  fade: above 1 keeps more shadow, below 1 fades more. The review marks
  *Floor reflection too weak / too strong* (already in the review panel) now
  feed the learning tab: five photos marked the same way propose a 0.15 step,
  to apply or undo like the others.
- 39 tests pass (2 new).

## 0.9.0 — the tool finds the black reflections for you (2026-12-11)

The owner asked for a stronger way to fade and retouch the big black camera
reflections, with more research.

- **Likely reflections are flagged and outlined.** Every finished photo is
  checked for big black reflections still on the gold. A photo with any gets
  a **◐ 2**-style mark in *Recently finished*. The *Fix reflections* button
  says how many were found ("Fix reflections (2 found)"). In the fix view,
  each one has a dashed outline: one click inside fixes it, exactly as
  before. Outlines go as they are fixed and come back with *Undo*. Closing
  the view clears the photo's mark.
- **Never fixed on their own.** Measured on Sanal's edits of 14 raws at
  today's framing:
  - 2 in 5 outlines are areas he painted out. Both big Ganesha-back shapes
    are outlined, plus crescents on ring bars.
  - The rest are areas he kept: bangle cut-outs, dark crevices, a
    ring opening.
  - 7 of his 18 repaints are outlined. A more eager setting outlines 11, but
    flags 12 of 14 photos.
  - An earlier strict rule (2 found, nothing wrong on those 14) still picked
    the dark side of Lakshmi's face, next to her eye, on the owner's
    WhatsApp examples.
  - So a person decides.
- **It learns how much to outline.** Each outline is logged with its
  measurements and whether Sanal fixed it. Each fix he makes outside an
  outline is logged as a miss.
  - Once 5 photos are in, *Reviews & learning* suggests outlining more (he
    keeps finding ones it missed, and its outlines are mostly right) or
    fewer (he leaves most alone). `touchup.find.dark_below` moves by 0.05
    within 0.40-0.75. *Use this* and *Undo* work as for the other changes.
  - The tab shows "X of Y outlines you fixed, Z reflections you found
    yourself".
- **Fill: researched, kept as is.** Against Sanal's 15 hand repaints, the
  current fill is a median 2.8 L* from his result. Two research ideas did
  not beat it:
  - a smoother (biharmonic) fill: 2.7, no better;
  - a gain-and-fill fade that keeps the reflection's detail: 10.0, darker
    than his, because he paints reflections out smoothly.
- **Research (docs/retouching-research.md §8).** No commercial or open tool
  automatically fades dark camera reflections on polished metal while
  keeping designed darks; the vendors say complex cases need a person. AI
  material models are either non-commercial (RGB-X, Careaga & Aksoy) or
  heavy, untested on metal and restricted in use (Marigold, 0.9B). None
  fits the Mac app.
- Checking a photo for reflections adds about 0.2 s, or up to 0.7 s when it
  finds several.

## 0.8.0 — reviews: Sanal teaches the tool (2026-12-11)

The owner asked for an internal review option: Sanal reviews the tool's
photos, gives feedback, adds his own retouched version, and the tool learns
from all of it.

- **Review any finished photo** (open it from *Recently finished*): press
  *Good as it is*, or mark what's wrong (size and place, gold, clean-up,
  floor and backdrop), add a note, and press *Save review*. *Add my
  version…* takes his own retouch of the same shot; it is checked to be the
  same photo and shown beside the tool's. Reviewed photos get a ✓ or ✎ in
  the gallery.
- **Every review is kept** (`~/ParakkatImageEditor/reviews/`): the raw, the
  tool's photo as he saw it, his version, and what he said.
- **The tool learns** (*Reviews & learning* tab, `calibration/learn.py`):
  - Framing per kind of piece: his versions are measured directly; *Too
    big / small / high / low* move the tool's value one step; any other
    review says it was right.
  - Lift of dark reflections on the gold: from *Gold too dark / bright*.
    Not measured from his versions: the lift moves the gold's overall
    brightness by 2 L* at most, while his versions differ by 4-5 L* in
    overall tone, which is not copied (colour stays as shot).
  - Once 5 reviews of a kind agree (`config.learning`), the change is
    proposed with its evidence. *Use this* applies it to this Mac
    (settings.local.json); *Undo the last change* takes it back. Nothing
    changes without a press.
  - The tab also shows how many photos were good as they were, per
    version, so each update can be judged on Sanal's own verdicts.
- **Send reviews** zips every review with its photos for the next update:
  `python src/calibration/learn.py <folder>` reads it on any machine.
- Checked on the 13 test photos with Sanal's finals as his versions: each
  is matched and measured in 0.4 s; the idol versions (median 0.59)
  agree with the framing set in 0.7.0, so nothing is proposed.

## 0.7.0 — each kind of piece framed like Sanal frames it (2026-12-11)

Sanal doesn't size every piece the same. Measured with the tool's own
detection on his live store photos: rings 0.50 of the height (25 photos),
earrings 0.52 (20), idols 0.59 (20, plus 9 from the test set), necklaces
0.77, sitting higher at 0.43 (20), bangles 0.65 (20). Until now the tool
framed everything at 0.64.

- **Framing by kind** (`alignment.by_kind`): the SKU in the file name picks
  the kind (idols `PID…`; rings `PSR`, `PGR`, `PSGR`, `PGGR`, `PMSR`,
  `PMRNNR`, `PER`; earrings `P…ST`; necklaces `P…NS/NL/NM`). No SKU or
  another kind keeps 0.64, which fits bangles. Checked against 106 store
  SKUs and their product types: no mistakes. `PSRST` (earrings) is not
  read as `PSR` (ring).
- The batch and *Fix reflections* use the same framing, so a touched-up
  photo is never re-sized.
- **Result on the 13 test photos:** the median gap to Sanal's framing went
  from 0.051 to 0.024 (worst from 0.156 to 0.100).

## 0.6.0 — one-click fix for big black camera reflections (2026-12-10)

The owner asked for a real fix for the big black camera and photographer
reflections on mirror-polished gold (the back of the Ganesha idol), the
one gap 0.5.0 left open.

- **Fix reflections.** Open a finished photo (*Recently finished*), press
  *Fix reflections* and click inside each black reflection. Each click
  fixes one in about half a second; *Undo* takes back the last; *Save*
  rewrites every size (Shopify, Meta, Instagram, with the SKU label if
  it's on). The view is cropped to the piece, so small reflections are
  easy to hit.
- **What a click does** (`src/image_engine/touchup.py`, settings in
  `config.touchup`):
  - From the darkest point near the click, it takes the connected area
    darker than halfway to the lit metal around it, plus its soft edge.
  - It refuses a spot that isn't near-black (real reflections are 1–24%
    of the lit metal's lightness), an area that runs on past 35% of the
    piece's height (shading, not a reflection), an opening (mostly neutral
    black: the backdrop shows through) and the outline's dark rim.
  - The area is rebuilt as the smooth surface the lit gold around it
    implies (a membrane fill in linear light), from gold pixels only, so
    enamel beside it never tints it. A soft shadow of the old darkness is
    kept (blurred at least as wide as the reflection itself, `keep_shade`
    1.6): the camera's shape goes, the polish stays, as Sanal and
    professional retouchers do it.
- **Checked against Sanal's own repaints** on 14 raws: clicking each area
  he painted over gives a result 1–10 L* from his (median about 3) on 13
  of 15; the tool alone was 23–52 L* off. The 2 misses: a click on the
  base's bottom band (the selection ran along the base) and a tiny spot.
  The Ganesha back takes two clicks. On the real raw: about 1.7 s to open
  a photo, 0.5–0.7 s per click, 0.7 s to save every size.
- **Why a click and not automatic:** no published method tells a camera
  reflection from painted eyes, a navel, petal creases or openings in a
  single photo; industrial inspection uses a second photo under other
  light, or a person pointing. Clicking every dark blob automatically
  erased eyes and left pale patches in drapery folds.
- **Each fix is logged** (`touchup` in `feedback_log.jsonl`: where, and
  whether it was taken), so Sanal's clicks become examples for a later
  automatic version.

## 0.5.0 — black specks healed, framing like Sanal's latest, optional SKU label (2026-12-10)

From comparing 6 tool outputs with Sanal's manual edits of the same photos
(2026-12-10). The owner's rulings: each piece keeps its own colour (no
house gold); the SKU label is optional, added when the user switches it on.

- **Small black specks on the gold are healed.** Dust, pits and the camera
  lens mirrored as a black dot in a bead or dome are filled with the gold
  around them. The tool left 30–106 per photo, Sanal 19–34. A speck is
  compact (not a line), at most 2% of the product's height across, sits on
  lit metal, and is deep: its darkest point is at most 30% of the lightness
  around it. The rule was fitted on Sanal's own edits of 14 raws. He heals
  the deep dots and leaves medium-dark ones, which are texture
  (granulation, shading between beads). 91% of the dots the tool heals, he
  healed too. Kept: dots at the edge of an opening, granulation, engraving,
  eyes. Each photo's result records `specks_healed`. Settings are in
  `config.retouch.speck_heal`.
- **Framing follows Sanal's latest edits:**
  - the product fills 64% of the height (was 60%; his range 61–66%);
  - its body is centred 49% down (was 50%).
- **Optional SKU label.** The switch *Write the SKU under the product*
  prints the SKU from the file name in small white letters under the
  piece, on every export. The size and position were measured on Sanal's
  photos. It is off by default. A file name with no SKU gets no label.
  `RAW PIDRMG116-053 2.webp` (a space before the shot number) also works.
- **Not done:** filling the big black camera and photographer silhouettes
  on mirror-polished surfaces (the back of the Ganesha idol). It was tried
  and dropped. On the 15 raws only 1 of 28 areas it picked was such a
  reflection; the rest were painted eyes, a navel, the creases between
  lotus petals and a ring's openings. Lifting darks harder doesn't help
  either: on average the tool's darks already match Sanal's, the gap is
  these silhouettes. They are best fixed at the shoot (white card with a
  lens hole) or touched up by hand. Details: `docs/retouching-research.md`.

## 0.4.0 — colour stays as shot, dark reflections on the gold lifted (2026-12-07)

The owner's three asks after 0.3.0: better retouching, the deep black camera
reflections on the metal fixed so the piece looks premium, and no colour
change (many finishes and shades; the result must match the upload).
Research and measurements: `docs/retouching-research.md`.

- **Colour is never changed.** 0.3.0 copied Sanal's ~14% saturation cut
  and tone curve (about dE2000 1.5–2.5, visible side by side). Both are
  gone. On all 15 real raws, every product pixel the tool doesn't
  deliberately lift comes out bit-identical (dE 0.00).
- **Dark reflections on the gold are lifted.** The studio and camera
  mirrored in polished gold show as brown-black bands. They are found by
  colour: a reflection in gold stays gold-tinted, while holes, black beads
  and stones are neutral, and enamel has its own hue. Their smooth tone is
  raised about halfway toward a rich mid-gold, keeping the engraving on
  them and their exact hue (measured change 0.2–0.4°, which is rounding).
  Kept as shot:
  - fine lines and painted eyes;
  - the dark rim along the outline;
  - deep areas: the floor seen through a ring, the inside of a bangle;
  - enamel, stones and the floor reflection.
  It touches 1–12% of each product, and the darkest 5% of a product moves
  at most +1.8 L*, so the polish and form stay. Each photo's result
  records `reflections_lifted`. Strength is set in
  `config.retouch.reflection_lift` (0 = off).
- **Exports keep colour exactly.** Lossy WebP shifted product colour by
  dE ~1.3–1.9 on average (p95 ~4–5) on its own. The Shopify WebP is now
  lossless (exact, ~200–360 KB per photo). Meta and Instagram JPEGs are
  now full colour resolution (4:4:4) at q95.
- **Colour profiles are honoured.** A photo carrying one (iPhone and Mac
  photos are usually Display P3) is converted to sRGB on the way in
  instead of coming out duller. Untagged photos, like all Neuroviz raws,
  are read as-is.
- **Grey backdrops** are set to black around the product only. A global
  Levels also shifted the product's own colour.
- **Calibration** no longer measures or proposes colour changes, only
  framing and the floor reflection.
- Help: a new "What the tool changes" section.
- Retouch runs on the product's box only: about 0.5–0.8 s per photo.

## 0.3.0 — works in Sanal's own folders, any file names, new look (2026-12-07)

- **Point it at your own folder.** No more incoming/output folders to copy
  photos into: choose the folder the Neuroviz photos already live in.
  Subfolders are included and the tool works through them in order
  (folder, then name, so `_9` comes before `_10`).
- **Any file name works.** In 0.2.0 a photo not named `RAW <SKU>_1` went
  straight to Exceptions. Now every photo is edited; the name only picks the
  finished photo's name (`RAW PGB21-26-091_1` → `PGB21-26-091_1.webp`,
  `IMG_1234.jpg` → `IMG_1234 edited.webp`) and whether the result can be
  double-checked against a catalogue photo. Photos 0.2.0 sent to Exceptions
  for their name are picked up again after the update.
- **Finished photos go next to the originals**, named the way Sanal names
  them, with the Meta and Instagram sizes in `Meta/` and `Instagram/`
  subfolders. Or choose *One separate folder*, which copies the subfolders.
- **Already-finished photos are skipped**: a photo whose finished version
  sits beside it (Sanal's own edit, or the tool's) is left alone, so pointing
  the tool at a folder of old work changes nothing. Delete a finished photo
  to have it redone.
- **Starts by itself**: new photos dropped in the folder are picked up within
  seconds (switchable). **Pause** finishes the photo in hand and stops.
- **New screen**: live progress with time left, the queue in order, recent
  results as thumbnails with a before/after view, and a *Needs your eyes*
  tab with Try again / Done, I fixed it.

Tested on copies of the 15 real raws: in Sanal's mixed raw + final folder,
14 were recognised as already finished; renamed to 15 inaccurate names
(`photo 1.webp`, `IMG_0042.webp`, `RAW PGB21-26-091 (2).webp`…), all 15 were
edited, 0 exceptions.

## 0.2.0 — fixes from the first real-photo test, calibrated on Sanal's edits (2026-12-07)

Tested on 16 real products from parakkatjewels.com (bangles, necklace sets,
earrings, rings, idols, bracelet, anklet, mangalsutra), made into tilted,
off-centre "raws". 0.1.0 finished **0 of 16** correctly; 0.2.0 finishes
**15 of 16**. The remaining one was tilted right at the 8° limit and is
correctly sent to Exceptions.

Then calibrated on the first real set: 15 Neuroviz raws and Sanal's
finished edits (13 usable pairs, 5 products). On those raws the tool now
finishes **14 of 15**, matching his framing, reflection and colour; the
15th is held because Sanal's own final of it (PSR306W-12-021_3) has a grey
box in the backdrop, so it can't vouch for the match.

### Calibrated (what Sanal actually does, measured pixel-for-pixel)
- **Floor reflection**: Neuroviz shoots on a glossy floor. Sanal keeps the
  reflection but darkens it hard (about x0.5 under the product, x0.2 a
  tenth of its height lower). The tool now finds the floor line (13 of 13
  within 8 px of his) and does the same. The old deep-black lift is gone:
  it changed nothing measurable on his pairs at any setting.
- **Framing**: product body (not body + reflection) centred, longer side at
  0.60 of the frame (was 0.72 of body + reflection).
- **Colour**: about 14% less saturation and a gentle tone curve; cuts the
  colour difference from his finals by about a quarter.
- **Reflection running off the bottom** of the raw (11 of 15) no longer
  counts as a clipped product (it sent almost every raw to Exceptions).
- **Near-black backdrops** (2 of 15 raws came in grey, at 2 and 9) are set
  to true black.
- **Fidelity coverage** is measured on the product body, not its
  reflection (how much reflection a final keeps varies).
- **Calibration** (`--calibrate`) rewritten: it lays each raw exactly over
  its final and reads the framing, curve, saturation and reflection off the
  pixels; re-running it on this set reproduces the shipped values.
- **Shopify export is 1024x1024 .webp**, what Sanal delivers (was 2048 jpg,
  which only enlarged the 1024 Neuroviz raws). Meta and Instagram stay 1080 jpg.
- **Team file names**: `RAW PGB21-26-091_1.webp` raws and `SKU_n.webp`
  catalogue photos (per shot) work as-is; `.webp` is read and written.

### Fixed
- **Black backdrops**: Parakkat's photos are gold on pure black, but the
  engine assumed white. It pasted every product as a black box on a white
  canvas, filled rotated corners with white (which broke the crop), lifted
  the black backdrop to grey (84% of the frame) and exported on white.
  The backdrop colour is now measured from each photo's border and used
  for the canvas, rotation fill, retouch mask and export padding (`auto`).
- **Missing pieces**: the crop kept only the largest piece, dropping one
  earring of every pair and the earrings of every necklace set, all with
  high confidence. It now keeps every significant piece.
- **Fidelity check passed broken output**: it counted raw descriptor matches
  (300+ on wrong crops), and ran SSIM on a flattened pixel list. It now
  counts geometrically consistent matches, measures SSIM over the product
  area, and checks **coverage** of the catalogue photo's silhouette, which
  catches a missing piece.
- **Product detection threshold** rose with the amount of gold in frame,
  which erased fine chains, and a chain running off a catalogue photo's
  edge erased the whole product. It is now set from the backdrop's own noise.
- **Real SKUs rejected**: Shopify SKUs contain hyphens and dots
  (`PGB27-22-091`, `PGGBR4-20.5-094`). Every one was a "bad filename".
- **Every photo processed twice**: workers re-claimed jobs other workers
  were still on. Claiming is now one atomic UPDATE; interrupted jobs are
  re-queued only when a new batch starts.
- **Exceptions invisible**: nothing ever wrote to the log the Exceptions tab
  reads, and nothing was put in `exceptions/`. Both happen now, with
  plain-language reasons.
- **App crashed on launch** (`No module named 'pipeline'`) from its own
  entry point, and the Mac bundle would have looked for its settings
  outside the bundle. py2app now includes the engine's packages.
- **Settings**: the first launch copied every default into
  `settings.local.json`, which would have pinned old values forever and
  crashed on any setting added later. The local file is now layered over
  the shipped defaults.
- Retouch rewrote untouched pixels through a lossy colour round trip; it now
  writes back only the pixels it lifts. Exports are written then renamed,
  so a crash can't leave a half-written image in `output/`.

### Changed
- Batch workers are threads, not processes (OpenCV releases the GIL; avoids
  multiprocessing's fragile re-launch inside a frozen .app).
- Updates: the never-wired Sparkle/appcast plan (placeholder build steps,
  feed URL on the wrong GitHub account) is replaced by a GitHub Releases
  check with a download button. Needs releases readable without a login.
- macOS build workflow moved to `.github/workflows/`. It runs tests, builds,
  ad-hoc signs and self-tests the built `.app`, and releases on tags.
- App: the Dashboard loads on open and updates live, Run batch can't be
  started twice, there are buttons to open folders, the Naming guide is
  formatted (it showed raw markdown) and says to use the real Shopify SKU.
- Calibration is now one command (`cli.py --calibrate RAW FINAL OUT`). It
  also aligns pairs before comparing them, which the old steps never did,
  and measures Sanal's framing. Verified on the 16 test pairs: all paired
  correctly. Store photos fill ~68% of the frame (placeholder was 72%).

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
