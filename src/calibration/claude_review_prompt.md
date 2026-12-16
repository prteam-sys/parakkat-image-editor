# Calibration review prompt — for Sanal's Claude session

> Since 0.14.0 the app makes the pack and the instruction itself: *Reviews & learning* →
> *Learn from the photo bank* → *Make the pack* (contact sheets of his RAW, Neuroviz, the
> tool's edit and his final, plus numbers). This older prompt is for reading a library
> folder directly.

Run this whenever the library (library/raw + library/final) grows meaningfully,
or when feedback_log.jsonl shows a recurring complaint. Paste this prompt into
your own Claude session (same org, no extra cost) with the repo connected.

---

I've attached / you have repo access to `library/raw/` and `library/final/`
(and `pairs.json` showing which raw matches which final). These are real
before-and-after product photos — the "before" is straight out of Neuroviz,
the "after" is Sanal's own finished Photoshop edit.

Look at a representative sample across product categories (chains, idols,
pendants, bridal sets — whatever's present) and tell me, in plain terms:

1. **Shadow/reflection handling**: how aggressively does Sanal lift the deep
   black camera reflections? Does this differ by category (e.g. does a
   resin idol get treated differently than a gold chain)?
2. **What he does NOT touch**: anything in the raw image that's clearly left
   alone (so I don't over-correct it in the automated version).
3. **Alignment/framing conventions**: how tightly cropped, centered, is
   there a consistent margin — anything that looks like a deliberate habit
   rather than incidental.
4. **Anything inconsistent**: cases where two similar products were
   finished differently, worth flagging rather than averaging over.

Write your findings as a short structured note (bullet points per category
is fine). Do not write code or touch `config/settings.local.json` yet — this
pass is about understanding Sanal's actual judgment, which then narrows what
`src/calibration/calibrate.py`'s grid search needs to check. Save your note
to `calibration/notes/<date>.md` in the repo.

If something here looks like a real bug in the engine rather than a tuning
question, flag it clearly as "needs Vivek" rather than trying to fix it
yourself — structural changes still go through him per the project's rules.
