# Retouching research: jewellery metal, gold colours, reflections (2026-12-07)

Why this exists: the owner asked for three things after 0.3.0.

1. Better retouching.
2. The deep black camera reflections on the metal fixed, so the piece looks premium and not like a reflection.
3. No colour change: there are many finishes and shades, and the result must match the uploaded photo.

This note collects what the research and the measurements on the 15 real Neuroviz raws found, and how 0.4.0 acts on it. The research was done on the web and the sources are linked. Points no source confirmed are marked *unverified*.

## 1. How professional retouchers treat reflections on gold

- **Polished metal has no look of its own; it mirrors the room.** The skill is choosing reflections, not erasing them. Dark edges and bands are what make metal read as round and polished; without them it looks like a flat sheet. ([Ivan Moshe guide](https://courses.ivanmoshe.com/guides/controlling-reflections-jewelry-photography/))
- **Premium polished gold has three parts:**
  - a bright highlight;
  - a smooth light-to-dark gradient across each curve;
  - dark edges or bands.
  It has no stray coloured spots, streaks or camera shapes. (same source)
- **Remove foreign objects, keep the form.** The camera, lens and photographer go; the dark bands that carry the shape stay. ([graphicxer](https://graphicxer.com/tips/photo-editing/jewelry-photo-retouching/), [pixelretouching](https://pixelretouching.com/jewelry-retouching-in-photoshop))
- **The Indian studio method for black spots on high polish.** ([imageworkindia](https://imageworkindia.com/remove-black-spots-high-polish-jewelry-reflections/))
  - Sample the bright metal next to the spot.
  - Paint at low opacity to rebuild the light-to-dark gradient, or use frequency separation: blur the tone layer and push neighbouring light across.
  - Add 1–2% grain back.
  - Cloning copies hard edges, and painted patches look artificially smooth.
- **Treat only pixels darker than their surroundings** (Blend If / luminosity masks), so the highlights are never touched. (pixelretouching, imageworkindia)
- **The commonest failure:** even a light clean-up left polished metal "matte and not very metal like". Lifting darks without keeping contrast kills the polish. ([Adobe forum](https://community.adobe.com/t5/photoshop-ecosystem-discussions/retouching-small-jewellery/m-p/13096904))
- **What makes jewellery look cheap or fake.** ([colorclipping](https://www.colorclipping.com/blog/why-jewelry-photos-fail-to-convert))
  - Blown highlights make gold look like brass.
  - Heavy smoothing looks like plastic.
  - Too much warmth turns yellow gold copper.
  - Over-sharpening halos the stones.
  - Fake sparkle overlays.
  - Inconsistent brightness across a catalogue.
- **Never change** the metal colour, the stones, the enamel or the design. Colour accuracy decides returns: a sapphire that "photographs purple" gets sent back. (colorclipping; [rewarx](https://www.rewarx.com/blogs/amazon-main-image-rules-for-jewelry-sellers))
- **The shoot is the real fix for the camera reflection.** ([Ivan Moshe guide](https://courses.ivanmoshe.com/guides/controlling-reflections-jewelry-photography/), [Fstoppers](https://fstoppers.com/commercial/how-photograph-jewelry-catalogs-35913))
  - Move the camera so its reflection falls on a part that is dark anyway.
  - Put a white card with a lens hole around the lens.
  - Close every gap in the set.
  - Use white bounce cards, plus a silver card for punch.
  For Neuroviz, this is worth passing on.

## 2. Gold colours and finishes

- **Shades are a family, not one colour.** ISO 8654:2018 defines gold colour grades 0N–5N (pale yellow to red); 3N is yellow, 4N pink and 5N red. The same karat can be any of them. The standard's L\*a\*b\* values are behind a paywall. ([iteh summary](https://standards.iteh.ai/catalog/standards/iso/6f0aad7c-ce6d-4930-a0cd-3361fd8f5728/iso-8654-2018), [Hen & Mills](https://www.henandmills.com/bench/the-standard-says-5n-is-red-and-pink))
- **No reliable published L\*a\*b\* exists for 22K or 24K.** The tool doesn't need one: "colour must not change" means comparing each result with its own upload.
- **White metals are graded by yellowness.** For 18K white gold the published values are L\* 84, a\* 0, b\* 9.5; for platinum, L\* 85, a\* 0, b\* 4.5. ([Platinum Metals Rev. 2013](https://pdfs.semanticscholar.org/6827/3b0d5e354f737147aa629b818c9d62dc4e71.pdf), [MJSA/WGC index](https://www.ganoksin.com/article/new-mjsawgc-white-gold-color-index/))
- **Finishes where dark is intentional.** ([Bluestone](https://blog.bluestone.com/antique-vs-oxidised-gold-jewellery-whats-the-difference/), [Pernia's](https://www.perniaspopupshop.com/about-jewellery/oxidised))
  - Antique and oxidised gold have dark recesses on purpose.
  - Temple jewellery is often an "antique matte gold" finish.
  - Black rhodium is grey-black by design.
  - Oxidised silver is meant to be dark.
  None of these may be "lifted".
- **Meenakari enamel** is saturated red, green or blue: exactly the colours a saturation cut and chroma subsampling damage most.
- **Rose gold** has a deliberate red tint (positive a\*). An auto white balance or "neutralise warmth" step pushes it toward yellow.

## 3. Colour accuracy

- **ΔE2000 thresholds:** below 1 is invisible to an expert comparing side by side; below 3 is acceptable to a typical viewer. Luxury brands ask for ΔE ≤ 1. ([BenQ](https://www.benq.com/en-us/knowledge-center/knowledge/definition-of-accurate-colors-on-a-photographer-monitor.html), [Konica Minolta](https://sensing.konicaminolta.eu/mi-en/colourblogtop/colour-blog/whatisdeltae))
- **Up to 0.3.0 the tool cut saturation by ~14% and applied a tone curve,** copied from Sanal's edits. That is roughly ΔE 1.5–2.5 on gold and enamel: visible side by side, and it matches the owner's complaint.
- **Lossy WebP is always 4:2:0** (colour at half resolution), and `sharp_yuv` only reduces the damage. ([libwebp](https://groups.google.com/a/webmproject.org/g/webp-discuss/c/ndtfez5-ZfM/m/zLX_KhEbnKkJ), [ctrl.blog](https://www.ctrl.blog/entry/webp-sharp-yuv/))
- **Measured here on the real raws, ΔE2000 on product pixels after one encode:**

  | Export | mean | p95 | size per 1024² photo |
  |---|---|---|---|
  | WebP q92 (0.3.0) | 1.3–1.9 | 3.6–5.0 | 38–93 KB |
  | WebP q92 + sharp_yuv | the same | | |
  | **WebP lossless (0.4.0)** | **0.00** | **0.00** | 190–360 KB |
  | JPEG q90 4:2:0 (0.3.0) | 1.5–2.3 | | |
  | JPEG q90 4:4:4 | 1.1–1.7 | | |

- **Untagged photos are shown as sRGB** by Safari and Chrome. A photo with a Display P3 profile (iPhone, Mac) that loses its profile looks duller. OpenCV ignores profiles, so the tool must convert on the way in. ([WebKit](https://webkit.org/?p=6682), [WordPress #60889](https://core.trac.wordpress.org/ticket/60889)) All 15 Neuroviz raws are untagged.

## 4. Algorithms (automatic, OpenCV + NumPy)

- **Metals have no diffuse colour.** A reflection in gold takes the gold's colour, so a dark studio reflection is dim, gold-tinted light. A hole showing the backdrop, a black bead or a black stone is neutral. ([Filament docs](https://www.mintlify.com/google/filament/materials/shading-models)) Dichromatic "specular removal" methods assume non-metals and don't apply. ([Klinker 1987](https://www.campar.in.tum.de/pub/klinker1987iccv/klinker1987iccv.pdf))
- **Measured on the 15 raws:**
  - Darks inside the metal stay gold-tinted down to L\* ≈ 4, with chroma about 1.2–1.8 times their lightness and a hue of 55–85°.
  - Pure black (L\* < 4) inside a piece is mostly holes.
  - Enamel sits at other hues (pink about 24°).
  - The deepest darks (L\* < 12) are thin lines: crevices, outlines and the painted eyes. The "camera reflection" look is the broader brown-black bands at L\* 25–45 on smooth surfaces.
- **Edit the smooth tone and keep the detail** (frequency separation). A thin line in a bright neighbourhood stays as it is, and a broad dark band is raised with its engraving. ([darktable tone equalizer](https://docs.darktable.org/usermanual/4.6/en/module-reference/processing-modules/tone-equalizer/), [guided filter](https://people.csail.mit.edu/kaiming/eccv10/index.html))
- **Hue-exact brightening.** Multiply linear RGB by one factor per pixel. In Oklab this scales L, a and b together, so hue and saturation-for-lightness stay exact. Never clip one channel: on gold, red clips first and the colour drifts to yellow, then white. Dim all three instead. ([Oklab](https://bottosson.github.io/posts/oklab/), [gamut clipping](https://bottosson.github.io/posts/gamutclipping/))
- **No vendor publishes its method.** Pixelz uses human specialists plus automation. No open-source jewellery retoucher was found. ([Pixelz](https://www.pixelz.com/sem/retouching-jewelry/))

## 5. What 0.4.0 does with this

| Rule | How |
|---|---|
| Colour never changes | Saturation cut and tone curve removed. Untouched product pixels are bit-identical (ΔE 0.00 on all 15 raws). |
| Lift dark reflections, keep form | The smooth tone of gold-tinted dark areas is raised halfway toward a rich mid-gold (0.72 × the metal's bright level). Fine lines and engraving ride along unchanged. |
| Only real reflections | Pixel must be gold-hued and clearly tinted. Its area must touch bright metal. Deep-black areas (smooth tone L\* < 15: the floor seen through a ring, the inside of a bangle) are kept as depth. The dark rim along the outline is kept. |
| Hue exact | One gain on linear RGB per pixel, capped so no channel clips. Measured hue change on lifted pixels: 0.2–0.4° mean (8-bit rounding). |
| Keep real darks | The darkest 5% of the product moved at most +1.8 L\*. |
| Exact export colour | Shopify WebP is lossless; Meta and Instagram JPEGs are 4:4:4, q95. |
| Colour profiles | A tagged photo (Display P3 etc.) is converted to sRGB on read. |
| Grey backdrops | The black point is set on the backdrop only, not on the product. |

All of these settings live in `config.retouch.reflection_lift`. `strength` sets how much of the gap to the target is closed; 0 turns the lift off.

**Not done, and why:**
- **Full removal (repainting) of reflections.** The research is clear that removing every dark makes gold flat and matte. Partial lifting keeps the polish.
- **Added grain.** The lift multiplies the existing grain rather than smoothing it, so nothing looks painted.
- **A white-background variant for Amazon and Google Shopping.** Amazon requires pure white for the main image, and Google asks for one white or light image. This is worth doing when the store lists on either.

## 6. 0.5.0: tool vs manual (2026-12-10)

Six tool outputs were compared with Sanal's manual edits of the same
photos. Gaps found:
- **Small black specks on the metal.** Sanal heals them; the tool left
  30–106 per photo, he 19–34.
- **Framing.** Sanal frames slightly bigger (61–66% of the height, vs the
  tool's 60%) and a little higher (centred 49% down).
- **SKU label.** Sanal adds the SKU under the product.
- **House gold.** Sanal moves every piece toward one gold. The owner kept
  the rule instead: each piece keeps its own colour.

**Speck rule, fitted on Sanal's own edits of 14 raws:**
- Each candidate dot was labelled healed or kept by comparing his final
  with the tool's image put through the same downscale (his finals are
  1024 px; without that correction, blur alone makes small light dots look
  healed).
- Darkness relative to the surrounding metal separates them:
  - healed dots have their darkest point at a median 26% of the
    surrounding lightness;
  - kept dots sit at a median 54%: granulation gaps and shading between
    beads.
- Dots by an opening (black backdrop close by) are kept.
- Size limit 2% of the product height; lines are excluded.
- Result: 91% of the dots the tool heals, Sanal healed too. Bangles:
  he healed almost nothing, and neither does the tool now (0–2 per photo).

**Tried and dropped: filling broad black reflections.**
- **The problem.** The camera and photographer mirrored on a polished
  back (Ganesha idol) are gold-tinted near-black, lightness ~5. Lifting
  them by brightness would need a ~40x gain, plus its noise, so Sanal
  paints them out.
- **What was tried.** A fill from the surrounding lit metal (push-pull
  interpolation in linear light). It needed several rules: enclosed by
  metal, away from the backdrop, not near-black, no more dark nearby.
- **The result.** On the 15 raws it chose 28 areas. Only one was a
  reflection. The rest:
  - painted eyes on every idol (their tint overlaps: chroma 0.6–1.5× the
    lightness, vs 1.2–2.2 for reflections);
  - the navel;
  - creases between lotus petals;
  - a ring's openings.
- **Verdict.** No colour, size or smoothness rule separated them, so it
  was dropped. Erasing an eye is worse than leaving a reflection.
- **What works instead.** Fix at the shoot (section 1), or touch up by
  hand.
- **Lifting the darks harder doesn't close the gap either.** The tool's
  darkest 10% of the metal already matches Sanal's finals on average
  (L* 37.6 vs 37.2 over 14 photos). The difference is concentrated in
  those silhouettes.

**Watch on real use:**
- Antique and oxidised finishes: their recesses are gold-tinted and may get lifted.
- Rose and red gold: by estimate their hue (about 50–65°) is inside the band. Not yet checked on a real photo.
- Oxidised silver and white gold: they are neutral, so their reflections are left alone.
- Small painted-black eyes on a small figure (under 2% of the product's height) could be taken for specks.

## 7. 0.6.0: the big black camera reflections (2026-12-10)

**What Sanal actually paints over.** His finals were registered on the
14 raws and every area he made more than 18 L* lighter was listed. He
repaints dark reflection shapes on smooth, plain polished surfaces: the
Ganesha back, the trunk curl, ring shanks, a pendant's bail, petal faces.
Of all large dark areas (L* < 22), he repainted only those; openings,
gaps, outlines, eyes and creases he kept. His overall tone already matches
the tool's (per lightness band within 3–6 L*), so the gap is these shapes,
not a tone curve.

**Research (19 searches).**
- No published method segments environment reflections on polished metal
  apart from dark design in one photo. Single-image reflection removal is
  for glass. Highlight detectors (SHIQ, research-only licence) find bright
  spots, and admit they can't tell bright material from highlight.
  Industrial inspection of shiny parts uses several photos under changing
  light (photometric stereo, deflectometry).
- Professional retouchers rebuild a camera reflection as a designed
  gradient that keeps dark tones; a flat fill "looks a bit flat".
- Commercial services (Pixelz from $0.95/image, FixThePhoto from $6) do it
  by hand.
- Fill methods for a Mac CPU: membrane/biharmonic fills suit smooth metal;
  LaMa (Apache-2.0, 37–208 MB) and MI-GAN (MIT) are untested on gold and
  not needed for smooth surfaces.
- Shoot side: a convex mirror's image shrinks as R/(R+2d), so doubling the
  camera distance (with a longer lens for the same framing) roughly halves
  the camera's reflection; raising the camera slides it off the front;
  polarisers don't help on metal; a lens-hole card still reflects its hole.

**Built: the one-click fix** (section 0.6.0 of the changelog). Checked by
clicking each area Sanal repainted: 1–10 L* from his result (median ~3)
on 13 of 15, against 23–52 for the tool alone. Sanal keeps a darker band
where the reflection was; matching it took keeping a soft shadow
(`keep_shade` 1.6), blurred at least as wide as the reflection so its
shape never survives (a fixed blur kept a wide reflection's black core). Tried and rejected on the way: the
fill's grain measured as a plain standard deviation (the engraving around
made it sandy; now a robust MAD, halved); pinning the fill to the
reflection's rim (the rim is often the highlight, so the fill came out
pale; now pinned to the smoothed tone of the gold around); enamel as a
source (a green scarf tinted the fill; now gold pixels only).

**Not automatic.** A test that clicked every near-black blob on the
owner's WhatsApp examples erased Lakshmi's eyes and left pale patches in
the Ram pendant's drapery. The clicks Sanal makes are logged; enough of
them could train an automatic version later.

## 8. 0.9.0: finding the big black reflections (2026-12-11)

**The request.** The owner asked for a stronger way to fade the big black
reflections and retouch them better, with more research.

**What Sanal does (measured on his edits of 13 raws).**
- Every dark area on the metal was listed and labelled with how much he
  lightened it (189 areas).
- He paints out:
  - near-black shapes on smooth gold (the Ganesha back, L* 6 → +51);
  - dark crescents along ring bars (+30 to +50).
- He partly lifts dark crevices on the idols (+11 to +18).
- He keeps:
  - eyes;
  - ring and bangle openings;
  - most crevices;
  - the dark sides of the piece.
- Pixel by pixel he does **not** lift the darks more than the tool overall.
  The medians per darkness band are within a few L*. The gap is these
  shapes, as found in 0.6.0.

**What separates them, and what doesn't.**
- Painted eyes are neutral at the core (C/L 0.4-0.7). Reflections stay
  gold-tinted (1.35-1.5). This rule is reliable.
- Ring crescents are as black as the backdrop (L* 0-3), exactly like the
  openings next to them. No colour, size, outline or texture rule tested
  here separates them.
- Best rule set (outlined when the core is dark, still gold-tinted, not
  mostly backdrop-black, at least 0.6% of the height wide, clear of the
  outline and ringed by lit gold):
  - 2 in 5 of its outlines are Sanal's repaints;
  - it outlines 7 of his 18 repaints;
  - the wrong ones are mostly bangle cut-outs.
- A strict variant (core L* >= 3, < 10% neutral) found only the two Ganesha
  shapes on the 13 raws. On the owner's WhatsApp examples it still took the
  dark side of Lakshmi's face next to her eye. That is not safe to apply
  unseen.

**Research (15 searches, a research agent).**
- **Commercial tools.** No tool automatically fades dark camera reflections
  on metal while keeping designed darks.
  - Retouch4me (Dodge & Burn, Clean) is for skin and backdrops.
  - Orbitvu's AI Retoucher (2026) removes "unwanted reflections" and says
    complex cases need manual touch-ups.
  - Photoroom lists "reflection cleanup" with no detail.
  - Known risk: automatic clean-up turns polished pieces satin.
- **Material and intrinsic models** (they would tell dark-because-reflected
  from dark paint):
  - RGB-X: Adobe research licence, non-commercial; needs a 12 GB GPU.
  - Careaga & Aksoy: academic use only.
  - Marigold-IID Appearance: 0.9B parameters, trained on synthetic indoor
    scenes, no metal examples, use-restricted licence.
  - None fits the Mac app. A mirror reflecting black looks locally the same
    as black paint, so they would be weakest exactly here.
- **Shadow-removal methods** (a smooth gain toward the fill keeps the
  detail; Shor & Lischinski 2008, Liu & Gleicher 2008). Tried as a
  gain-and-fill fade: it keeps the reflection's own structure, so it was
  darker than Sanal's smooth repaints (median 10.0 L* off vs 2.8 for the
  current fill). Not used.
- **Biharmonic fill.** Tried with skimage: median 2.7 L* vs 2.8. No better
  on his repaints. Not used.
- **Small vision models.** DINOv2-small patch features plus a tiny
  classifier is the most promising next step once labels exist:
  - about 85 MB, or about 22 MB int8;
  - Apache-2.0 licence;
  - cv2.dnn compatibility unproven.

**Built.** The tool finds and outlines; a person fixes (one click each).
Every outline is logged with its measurements and whether Sanal fixed it.
Every fix he makes elsewhere is logged as a miss. Those labels tune how much
it outlines (calibration.learn.propose_finder). Later they are the training
set for a real classifier, and for an automatic mode once its precision is
measured on his own decisions.
