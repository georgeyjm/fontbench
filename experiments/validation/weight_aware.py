'''
A standalone experiment, not used by the rest of the pipeline: a weight-aware reference, compared with choosing
whole reference fonts by a darkness window.

reference_fonts() picks one master per family and drops those beyond 1.5× the target's darkness; what is left is
pooled as if every font had the same weight. Here, each family's values are instead moved to the target's darkness
before pooling:
    1. Each master is normalized as usual (robust_z), giving a value per character.
    2. A family with masters on both sides of the target's darkness contributes, per character, the value
       interpolated linearly in log darkness between the two bracketing masters. It then sits at exactly the
       target's weight.
    3. Any other family contributes its master closest in darkness, as is: no extrapolation.
    4. Each family's weight falls off with how far its contribution still is from the target's darkness:
       exp(-(log distance / h)² / 2). Interpolated families have distance 0 and weight 1.
    5. A character's position is the weighted median over families, and its spread the weighted MAD.
Darkness is compared on shared characters (corpus.relative_darkness), as reference_fonts() does.

Variants, all scored like weight_bias.py (every SC master as a target, grouped as light, mid or heavy):
    matched, no limit        one master per family, all families, plain median
    matched ≤ 1.5×           the current default
    interpolated             steps 1–3 with no weighting: every family counts equally
    interpolated, h = 1.5×   steps 1–5, h = log 1.5 (weight 0.61 at 1.5×, 0.23 at 2×)
    interpolated, h = 1.25×  steps 1–5, h = log 1.25 (weight 0.61 at 1.25×, 0.19 at 1.5×, 0.01 at 2×)

    python experiments/validation/weight_aware.py

Writes output/validation/6-weight-aware.csv.
'''

from __future__ import annotations

import math
from typing import Callable

import numpy as np
import pandas as pd
from tqdm import tqdm

import fontbench as fb
from corpus import _CHAR_ORDER, CorpusFont, load_corpus, reference_fonts, relative_darkness
from validate import MODELS, build, evaluate, heading, save
from weight_bias import SPLITS, WEIGHT_BINS, stroke_splits, weight_bin

NORMALIZATION = 'robust_z'
OPTIONS = MODELS['spline k5']
SETTINGS = fb.ReferenceSettings(normalization=NORMALIZATION)
MAD_TO_SD = 1.4826


def main():
    pd.set_option('display.width', 250)
    pd.set_option('display.max_columns', 30)
    corpus = [f for f in load_corpus() if f.region == 'SC']
    normalized = {f.font_id: normalized_vector(f) for f in tqdm(corpus, desc='Normalizing', leave=False)}

    variants: dict[str, Callable[[CorpusFont], tuple[fb.Reference, float]]] = {
        'matched, no limit': lambda t: pooled(reference_fonts(t, corpus, max_darkness_ratio=None)),
        'matched ≤ 1.5×': lambda t: pooled(reference_fonts(t, corpus)),
        'interpolated': lambda t: weight_aware(t, corpus, normalized, bandwidth=None),
        'interpolated, h = 1.5×': lambda t: weight_aware(t, corpus, normalized, bandwidth=math.log(1.5)),
        'interpolated, h = 1.25×': lambda t: weight_aware(t, corpus, normalized, bandwidth=math.log(1.25)),
    }

    rows = []
    for target in tqdm(corpus, desc='Targets'):
        splits = stroke_splits(target)
        for variant, make in variants.items():
            reference, effective_n = make(target)
            comparison = fb.compare(target.measurement, reference, **OPTIONS)
            scored = [d for d in comparison.deviations.values() if d.strokes]
            r = np.corrcoef([d.strokes for d in scored], [d.score for d in scored])[0, 1]
            base = dict(font_id=target.font_id, family=target.group, darkness=target.shape.median,
                        weight=weight_bin(target.shape.median), variant=variant, effective_n=effective_n,
                        stroke_score_r=r,
                        flagged=sum(abs(d.score) >= 3 for d in comparison.deviations.values()) / len(scored))
            for split, (train, test) in splits.items():
                scores = evaluate(target, reference, train, test, OPTIONS)
                if scores:
                    rows.append(dict(base, split=split, **scores))
    df = pd.DataFrame(rows)
    save(df, '6-weight-aware')
    report(df, list(variants))


# References

def pooled(refs: list[CorpusFont]) -> tuple[fb.Reference, float]:
    '''The usual reference: every font counts equally.'''
    return build(refs, NORMALIZATION), float(len(refs))


def weight_aware(target: CorpusFont, corpus: list[CorpusFont], normalized: dict[str, np.ndarray],
                 bandwidth: float | None) -> tuple[fb.Reference, float]:
    '''
    Each other family's values at the target's darkness (see module docs), pooled by weighted median. Returns the
    reference and the effective number of families, (Σw)² / Σw².
    '''
    families: dict[str, list[CorpusFont]] = {}
    for f in corpus:
        if f.group != target.group:
            families.setdefault(f.group, []).append(f)

    values, weights = [], []
    for masters in families.values():
        # Log darkness of each master relative to the target, lightest first
        placed = sorted(((relative_darkness(m, target), m) for m in masters), key=lambda p: p[0])
        below = [p for p in placed if p[0] <= 0]
        above = [p for p in placed if p[0] > 0]
        if below and above:
            (d0, m0), (d1, m1) = below[-1], above[0]
            share = -d0 / (d1 - d0)
            v0, v1 = normalized[m0.font_id], normalized[m1.font_id]
            # Where only one of the pair has the glyph, use that one
            value = np.where(np.isnan(v0), v1, np.where(np.isnan(v1), v0, (1 - share) * v0 + share * v1))
            distance = 0.0
        else:
            d, m = min(placed, key=lambda p: abs(p[0]))
            value, distance = normalized[m.font_id], abs(d)
        values.append(value)
        weights.append(1.0 if bandwidth is None else math.exp(-0.5 * (distance / bandwidth) ** 2))

    names = tuple(families)
    position, spread, n = weighted_median_and_spread(np.array(values), np.array(weights))
    by_char = {char: fb.CharReference(char, float(position[i]), float(spread[i]), int(n[i]), {})
               for i, char in enumerate(_CHAR_ORDER) if n[i] > 0}
    w = np.array(weights)
    return fb.Reference(SETTINGS, names, by_char, {}), float(w.sum() ** 2 / (w ** 2).sum())


def normalized_vector(font: CorpusFont) -> np.ndarray:
    values = fb.normalize(font.measurement, NORMALIZATION, SETTINGS.basis, SETTINGS.min_basis_coverage)
    return np.array([values.get(c, np.nan) for c in _CHAR_ORDER])


def weighted_median_and_spread(values: np.ndarray, weights: np.ndarray):
    '''
    Per column of `values` (families × characters, NaN where missing): the weighted median, the weighted median
    absolute deviation scaled to a standard deviation, and how many families have a value.
    '''
    present = ~np.isnan(values)
    w = np.where(present, weights[:, None], 0.0)
    median = _weighted_median(np.where(present, values, np.inf), w)
    deviation = np.where(present, np.abs(values - median), np.inf)
    spread = MAD_TO_SD * _weighted_median(deviation, w)
    return median, np.where(present.sum(0) > 1, spread, 0.0), present.sum(0)


def _weighted_median(values: np.ndarray, weights: np.ndarray) -> np.ndarray:
    order = np.argsort(values, axis=0)
    sorted_values = np.take_along_axis(values, order, 0)
    cumulative = np.cumsum(np.take_along_axis(weights, order, 0), axis=0)
    total = cumulative[-1]
    first = np.argmax(cumulative >= total / 2, axis=0)
    result = sorted_values[first, np.arange(values.shape[1])]
    return np.where(total > 0, result, np.nan)


# Report

def report(df: pd.DataFrame, order: list[str]):
    bins = list(WEIGHT_BINS)
    per_font = df.drop_duplicates(['font_id', 'variant'])
    heading('Effective number of reference families (mean)')
    print(per_font.pivot_table(index='variant', columns='weight', values='effective_n').loc[order, bins].round(1))
    heading('Correlation of deviation score with stroke count (median over targets; 0 = no stroke bias)')
    print(per_font.pivot_table(index='variant', columns='weight', values='stroke_score_r', aggfunc='median')
          .loc[order, bins].round(3))
    heading('Share of glyphs beyond ±3σ (median over targets)')
    print(per_font.pivot_table(index='variant', columns='weight', values='flagged', aggfunc='median')
          .loc[order, bins].map('{:.2%}'.format))
    for value, title in (('rel_bias', 'Held-out bias, predicted − actual'),
                         ('rel_mae', 'Held-out mean absolute error')):
        for split in SPLITS:
            heading(f'{title}, {split}, % of median coverage (median over targets)')
            table = df[df.split == split].pivot_table(index='variant', columns='weight', values=value,
                                                      aggfunc='median')
            print(table.loc[order, bins].map('{:+.2%}'.format if value == 'rel_bias' else '{:.2%}'.format))


if __name__ == '__main__':
    main()
