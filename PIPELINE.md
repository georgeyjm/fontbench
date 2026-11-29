# FontBench pipeline and methodology (as of 2026-11-30)

A briefing for an agent picking this up. CLAUDE.md holds the full record; this summarizes it, plus the state of
the code. Paths are relative to the repo root (`fontbench/`). Use `.venv/bin/python`.

## Goal

A designer draws a Chinese font a few hundred glyphs at a time. For each drawn glyph, FontBench says whether it
is too dark or too light compared with the rest of that font. For each undrawn glyph (e.g. the rest of the 9169
set), it predicts how dark it should be. Darkness is judged against a **reference grayscale**: a canonical
light-to-dark ordering of characters, learned from well-made reference fonts in the same style (黑体 so far).
Predicting darkness from stroke count was considered and rejected; stroke counts are descriptive only.

## Pipeline

1. **Measure** (`fontbench.measure_font`). For each character and master: **coverage** = ink area (overlaps
   removed with skia-pathops) / frame area. The frame is the advance width × descender-to-ascender. It is
   computed from outlines, with no rasterizing (a hard rule). Glyphs that are missing, empty, or have no outline
   are skipped with a `SkipReason`. Results are keyed by character. Sources: `.glyphs` files (master layers) and
   TTF/OTF/TTC (variable fonts: the `fvar` named instances).
2. **Normalize each reference font** (`fb.normalize`), on a scale set by its own distribution over a basis
   (level 1 of the 通用规范汉字表, 3,500 characters):
   - `robust_z` = (coverage − median) / (IQR / 1.349). **Used by every experiment.**
   - `ratio` (divide by the median): predicts almost the same as robust_z.
   - `normal_score` (percentile → Φ⁻¹): still the library default, but worst in the tails; see open decisions.
3. **Choose references** (`reference_fonts` in `experiments/validation/corpus.py`):
   - Never use the target's own design family.
   - From each other family, take the master closest to the target in darkness.
   - Keep only those within **1.5×** of the target's darkness. If fewer than 3 remain, keep the 3 closest.
   - Darkness is compared on **shared characters**: `relative_darkness` = the median over the characters both
     fonts have of log(coverage ratio). This makes partial fonts work; see findings.
4. **Build the reference** (`fb.build_reference`). Per character: position = median of the references'
   normalized values, and spread = 1.4826 × MAD.
5. **Fit the target's tone curve** (`fb.fit_tone_curve`): coverage as a function of reference position, fitted
   on the target's drawn glyphs. The fit is a natural cubic spline, linear beyond its outer knots, with knots at
   Harrell quantiles of the fitted positions. It is robust: IRLS with Huber weights. K knots means K parameters.
   - deviations.py's default `--model auto` uses **k3 when fewer than 100 glyphs** have reference positions,
     and **k5** otherwise.
   - The `smoothing` option is a ridge penalty toward a straight line. It scales with N, so it never fades as
     glyphs are added.
6. **Compare** (`fb.compare`):
   - Residual = actual − expected. Positive means darker than expected.
   - score = residual / robust residual scale. |score| ≥ 3 is "flagged".
   - Characters the target lacks get predicted coverages.
7. **Report** (`experiments/validation/deviations.py`):
   - Writes an HTML page per font: a scatter of coverage against position with the curve, and the most-flagged
     glyphs, each shown next to well-fitting glyphs at the same position.
   - Also writes a CSV of every deviation and prediction.
   - Pages for all 87 corpus masters are in `output/validation/deviations/`, generated with the current
     defaults.

## Corpus and data

- **Corpus:** 87 SC masters in 37 design families from `../各种黑体大全` (outside the repo).
  - Darkness (median coverage over level 1) runs from 0.083 (青花黑 W1) to 0.593 (兰亭黑 Heavy).
  - 12 families have several masters.
  - TC fonts are measured but excluded.
  - Measurements are cached in `experiments/validation/data/corpus.pickle` (gitignored); build it with
    `corpus.py`.
- **Character sets:** `fb.tongyong_guifan(levels)` (3,500 / 3,000 / 1,605) and `fb.chars_9169()`.
- **Stroke counts:** `fb.stroke_count(char, 'mainland'|'irg')`, from Unihan. `fontbench/data/stroke_counts.pickle`
  is gitignored; build it with `tools/build_stroke_tables.py`.

## Validation methodology

- **Error metric:** held-out mean absolute error of predicted coverage, as % of the target's median coverage, so
  weights are comparable. Report the median over targets. Compare models by held-out prediction, never
  in-sample fit.
- **Splits:**
  - L1 → L2–3: train on level 1, predict levels 2–3.
  - 3000 → rest of 9169.
  - Dark / light 10%: hold out the darkest or lightest tenth by reference position.
  - Dense / simple 10%: hold out by stroke count.
- **Weight bins** (target median coverage): light < 0.20, mid 0.20–0.40, heavy ≥ 0.40.
- **Baselines:** recorded experiments pin `max_darkness_ratio=None` where they measure the unlimited baseline,
  so their numbers still reproduce.

Scripts in `experiments/validation/` (output CSVs go to `output/validation/`, which is gitignored):

| Script | Question | Run time |
|---|---|---|
| `validate.py` | normalization × model × split; reference choice and count; split-half reliability | ~4 min |
| `weight_bias.py` | do darkness limits on references remove the weight-dependent stroke bias? | ~1 min |
| `weight_aware.py` | standalone: interpolate references to the target's darkness (not in the pipeline) | ~1 min |
| `learning_curve.py` | error vs number and choice of seed glyphs, per curve model | ~1 min |
| `deviations.py` | HTML/CSV report for one font (corpus id or `--font`) | ~2 s |

`experiments/strokes/export_strokes.py` exports stroke counts for a character set as CSV or XLSX.

## Key findings

- **Accuracy floor:** about 2.2–2.4% error. Reference positions are very reliable: split-half correlation 0.997.
  So the remaining error is the target's own glyph-level design, not reference noise.
- **Normalization matters more than the model**, mostly in the tails. normal_score squeezes tails (e.g. 一 gets
  the same position in every font). robust_z with spline k5: dark 10% 2.8%, light 10% 2.0%.
- **References:**
  - Error falls from 3.3% with 1 family to 2.5% with 8 and 2.4% with all 36.
  - For mid-weight targets, the choice of references barely matters.
- **The ideal ordering depends on weight.** Within one family, the correlation between flag score and stroke
  count drifts from about +0.27 at Thin to −0.08 at Bold (IBM Plex; 苹方 and 德赛黑 are similar).
  - With unlimited references, light targets get mostly mid-weight references, and their dense glyphs are
    predicted 2.7% too light (6% for the thinnest).
  - The 1.5× window cuts this to 0.9%, and was never worse than no limit for any weight.
  - For heavy targets, what remains is mostly family style (兰亭黑 and 德赛黑 thin their dense glyphs).
- **Partial fonts:** judging a WIP font by its own median makes it look 12–27% too light, because early glyphs
  are simple. Comparing on shared characters is unbiased. Mean, median and ratio of medians were all about equal,
  and the median was chosen.
- **Weight-aware reference** (interpolating within families): adds nothing by itself. Very light and heavy
  targets have only 3–4 families with masters on both sides of their darkness. Darkness weighting works like the
  1.5× window and is not clearly better. The limit is the shortage of extreme-weight masters, not the method.
- **Tone curve (learning curve):**
  - It is cheap to learn: k3 gives 2.41% at 50 glyphs, 2.33% at 100 and 2.29% at 300, then levels off.
  - Fonts need their own tail shape. Linear (the references' shape, shifted and scaled, which is what "a fixed
    curve per weight class" amounts to) stays at about 3.1% on the dark tail at any N. Splines reach about 2.8%.
    Heavy fonts need it most: 3.12% vs 2.09% at N = 300.
  - k5 overfits slightly below about 100 glyphs; at 300 and above, k3 = k5.
  - Simple-leaning seeds hurt the linear model but not the splines.
  - A prior shrinking toward the references' curve never beat plain k3.
- **Flags cluster by component and are font-specific.** No character is flagged in more than 11 of 37 families.
  Examples:
  - 門 darker in 苹方 and 思源.
  - 髟 and 雨 lighter in 兰亭黑.
  - 钅/鸟/贝 lighter in iLiHei.
  - MiSans, HarmonyOS Sans, 阿里巴巴普惠体 and 汉仪旗黑 share most of their flags.

## Decisions taken (by the user)

1. References are limited to 1.5× darkness, with at least 3 kept (2026-11-27).
2. Darkness is compared on shared characters, by the median per-character ratio (2026-11-28).
3. deviations.py uses spline k3 below 100 glyphs and k5 otherwise (2026-11-30). The library default stays at
   knots=5.
4. The weight-aware reference stays a standalone experiment. Don't integrate it unless asked.

## Open questions and caveats

- **Default normalization:** the library default is normal_score, but validation favors robust_z, which all the
  scripts use. Not yet decided.
- **Flexible curves hide font-wide trends.** A spline treats a smooth font-wide trend (e.g. all dense glyphs a
  bit dark) as style, not as flags. Whether such trends should be flagged is a design question that hasn't been
  settled.
- **Extreme weights rest on few references:** very light targets keep only 3. Only more extreme-weight reference
  fonts would fix this.
- **learning_curve.py simplifications:** it chooses references from the complete target, not from the seed
  (nearly the same, per the partial-font check), and draws seeds only from level 1.
- **Not done yet:**
  - Deviation scores aggregated by component, which needs IDS decomposition data that isn't in the repo.
  - A "clumping" metric, on hold.
- **No measuring CLI:** `experiments/grayscale/measure.py` was deleted with the old experiments in commit 5478992.
  Measure with `fb.measure_font(fb.open_font(path), master)` or deviations.py `--font`. The old experiments
  (grayscale, sidebearings) are in `../fontbench (backup)/experiments/`, and Glyphs sources in `../Glyphs Files/`.

## Working rules

- The library is narrow and returns plain Python objects. File formats, caching, plotting and UI belong in
  scripts.
- Numerics use numpy only (no scipy). Use fontTools and glyphsLib directly unless a wrapper encodes a decision.
- Never rasterize (no vips).
- Model and reference choices are the user's to make. Present comparisons with numbers, not verdicts.
- Don't commit unless asked.
- Record findings, with dates and numbers, in the Validation section of CLAUDE.md.
