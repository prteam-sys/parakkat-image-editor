# UI redesign (owner brief 2026-12-18, decisions finalised the same day)

Goal: automation first, least manual input, perfection and precision. Every manual edit teaches the tool.

## Tabs
1. **Import** (first screen): Import button (folder, photos, drag and drop), auto-start switch, one progress line with time left and Pause,
   a results board with *Original | Edited* side by side filled live (newest first, green/amber confidence badge, *Open in Edit*, click for a big
   before/after), "Saving to ... Open", a short "before you start" list (unreadable files, names without a SKU, camera RAW found while the switch is off),
   an automation chip, a batch-done notification, batch history drawer. When a batch ends: banner with **Clear queue** (clears the board only,
   never deletes a photo or a learning; photos that still need the user stay until handled) and *Open output folder*, *Add SKU labels to this batch*.
2. **Edit** (workbench): inbox on the left (needs input first, with a plain reason; photos opened from Import), big canvas (zoom, pan, hold to peek the
   original, split compare), tools and a "tell the tool" panel (what is wrong, note) and undo history on the right; *Save and finish*, *Send back to the
   tool*, *Skip*. Replaces the Needs-your-eyes tab, the review pop-up, the Fix window, the marking window and the Before/After modal.
3. Reviews & learning, Photo bank, Help, Feedback: unchanged. 4. **Settings**: revamped (below).

## Edit tools
Select: Pick (tap or loop), Magic picker (tap one black, selects the similar ones on the piece; tolerance; wand mode), Brush select, Eraser, add / subtract /
invert / grow / shrink / feather. Fix: Remove, Heal brush, Soften (lighten instead of remove), Blend, Smudge, Keep brush (areas to leave alone),
**Clone stamp** (texture), **Colour** (manual only). Frame: move and resize the piece, floor-reflection strength. View: zoom, hand, before/after, undo/redo, shortcuts.

## Learning (every action is recorded: kind of piece, tool, area as shares of the piece, what the tool had proposed (agree/disagree), before/after of the spot)
- Pick, magic picker, remove and keep marks, frame and floor nudges: feed the existing measured loops (reflection model, framing by kind, floor).
- Saved final = the user's own version of the shot (tool output vs final), feeds the photo-bank comparison.
- Blend, smudge, soften, clone: recorded from day one; shown as learning only once a replay proves it.
- **Colour edits are manual only and are never learned into automatic colour change** (the tool keeps gold colour exactly as shot). Decided 2026-12-18.

## Automation
Auto-finish only when every outline scores >= 95% (`learning.reflections.auto_p`) AND replaying the owner's own decisions has shown the tool right 95% of the
time over >= 30 decisions (`gate_auto`). Until then everything unsure goes to the Edit inbox. Decided 2026-12-18.

## Settings
Folders, Automation, Camera RAW, Storage and clean-up, Components and updates, catalogue check.
- **Clear all work data**: queue, kept copies, held photos, needs-input list, history, error logs. Keeps reviews, learned values, edit records, photo-bank
  studies and folder choices. A separate guarded **Forget what the tool learned** exports a backup first. Sizes shown; export/import learnings.
- **Remove older copies of the tool**: scans the usual places (Applications, ~/Applications, Downloads, Desktop, Documents; old zips and unzipped folders), lists
  each with version, place, size, date; the user ticks; they go to the Trash / Recycle Bin. Never the running app, never the data folder. Decided 2026-12-18.
- **Components and system check**: app version and update check; bundled parts with versions and whether newer exist (Python, OpenCV, NumPy, scikit-image,
  rawpy, pywebview); system support (macOS version, Apple Silicon vs Intel (camera RAW needs Apple Silicon), disk space, folder permissions, WebView);
  *Run self-check* reuses the selftest. A sealed Mac app cannot update parts one by one: they change with a new app release; blind upgrades could shift the
  calibrated results, so releases pin exact versions.

## Build order (each released only on the owner's "Release and push")
1. New Import tab and Edit workbench (today's Pick / Paint / Move + before/after), old screens folded in, Clear queue, Settings revamp.
2. Magic picker, selection tools, Heal, Keep brush, Clone stamp, Colour tool, learning records for every action.
3. Blend, Smudge, Soften, frame and floor nudges, learning from saved finals (measured).
