'''
Seed-set learning curve: how well a tone curve fitted on the first N glyphs of a font predicts the rest, depending
on N, on which glyphs were drawn first, and on how much shape the curve is allowed to learn from them.

Each SC corpus master plays a font in progress. Its seed set is N glyphs from level 1 of the 通用规范汉字表:
    random           uniformly
    simple-leaning   with probability ∝ 1 / strokes², roughly how a designer starts (一二人口 before 鬣)
    spread           one glyph from each of N equal bins of reference position, light to dark
and the curve predicts the font's glyphs outside level 1 (the same test glyphs for every seed).

Curve models, all on robust_z positions from the default references (reference_fonts):
    linear          coverage = a + b · position: the references' own shape, shifted and scaled. Reference
                    positions are the median of the references' robust_z values, so the references' average
                    curve against them is a straight line (checked: slopes 0.96–1.03 across the range). A "fixed
                    curve per weight class" is therefore this model, with the weight class set by the darkness-
                    matched references.
    spline k3, k5   natural cubic splines with knots at quantiles of the seed's positions (k5 is the default):
                    the font learns its own shape. K knots are K parameters (2 for the line, K - 2 bends).
    k5 → linear, n0 a k5 spline whose bends are shrunk toward the line by a penalty worth n0 glyphs: "start from
                    the references' curve and learn as glyphs are added". With few seed glyphs it stays close to
                    linear; once N is well past n0 the font's own shape takes over. (The library's `smoothing`
                    scales with N, so it never fades; here a fixed penalty is passed as smoothing = strength / N.)

References are chosen from the complete target font, for speed; choosing from the seed gives nearly the same ones
(see CLAUDE.md, darkness for partial fonts).

    python experiments/validation/learning_curve.py            # all SC masters, about 2 minutes
    python experiments/validation/learning_curve.py --targets 20

Writes output/validation/7-learning-curve.csv. Errors are relative to the target's median coverage, as in
validate.py; dark / light tail are the test glyphs in the font's darkest / lightest 10% of reference positions.
'''

from __future__ import annotations

import argparse
import random
import zlib

import numpy as np
import pandas as pd
from tqdm import tqdm

import fontbench as fb
from fontbench.reference import _KNOT_QUANTILES, _design_matrix  # to size the prior penalty in glyphs
from corpus import CorpusFont, load_corpus, reference_fonts
from validate import LEVEL_1, build, heading, save
from weight_bias import WEIGHT_BINS, weight_bin

NORMALIZATION = 'robust_z'
SIZES = (50, 100, 300, 1000, 3000)
STRATEGIES = ('random', 'simple-leaning', 'spread')
PRIOR_STRENGTHS = (300, 1000)
MODELS = ('linear', 'spline k3', 'spline k5', *(f'k5 → linear, {n0}' for n0 in PRIOR_STRENGTHS))


def main():
    args = parse_args()
    pd.set_option('display.width', 250)
    pd.set_option('display.max_columns', 30)
    corpus = [f for f in load_corpus() if f.region == 'SC']
    targets = corpus if args.targets is None else random.Random(0).sample(corpus, args.targets)

    rows = []
    for target in tqdm(targets, desc='Targets'):
        reference = build(reference_fonts(target, corpus), NORMALIZATION)
        rows += learning_rows(target, reference, args.repeats)
    df = pd.DataFrame(rows)
    save(df, '7-learning-curve')
    report(df)


# Seeds and fits

def learning_rows(target: CorpusFont, reference: fb.Reference, repeats: int) -> list[dict]:
    m = target.measurement
    positions = reference.positions()
    known = sorted(m.by_char.keys() & positions.keys())
    pool = sorted(LEVEL_1 & set(known))
    actual = {c: m.by_char[c].coverage for c in known}
    ordered = sorted(known, key=positions.get)
    tenth = len(ordered) // 10
    light_tail, dark_tail = set(ordered[:tenth]), set(ordered[-tenth:])
    # Mean square of the spline's bending columns is computed over every reference character
    all_positions = np.array(list(positions.values()))
    # The same test glyphs for every seed: those outside level 1, i.e. what a designer working through level 1
    # first would be predicting
    fixed_test = [c for c in known if c not in LEVEL_1]
    darkness = target.shape.median
    rows = []
    for strategy in STRATEGIES:
        for size in SIZES:
            if size > 0.9 * len(pool):
                continue
            for repeat in range(repeats):
                rng = np.random.default_rng([zlib.crc32(target.font_id.encode()), size, repeat,
                                             STRATEGIES.index(strategy)])
                seed = choose_seed(strategy, pool, size, m, positions, rng)
                test = fixed_test
                x = np.array([positions[c] for c in test])
                y = np.array([actual[c] for c in test])
                dark = np.array([c in dark_tail for c in test])
                light = np.array([c in light_tail for c in test])
                for model, curve in fit_models(m, reference, seed, positions, all_positions):
                    errors = curve.predict(x) - y
                    rows.append(dict(
                        font_id=target.font_id, darkness=darkness, weight=weight_bin(darkness), strategy=strategy,
                        size=size, repeat=repeat, model=model,
                        seed_mean_strokes=np.mean([m.by_char[c].strokes or 0 for c in seed]),
                        rel_mae=np.abs(errors).mean() / darkness,
                        rel_mae_dark=np.abs(errors[dark]).mean() / darkness,
                        rel_mae_light=np.abs(errors[light]).mean() / darkness,
                        rel_bias_dark=errors[dark].mean() / darkness,
                    ))
    return rows


def choose_seed(strategy: str, pool: list[str], size: int, m: fb.FontMeasurement, positions: dict[str, float],
                rng: np.random.Generator) -> set[str]:
    if strategy == 'random':
        return set(rng.choice(pool, size, replace=False))
    if strategy == 'simple-leaning':
        weights = np.array([1 / max(m.by_char[c].strokes or 10, 1) ** 2 for c in pool])
        return set(rng.choice(pool, size, replace=False, p=weights / weights.sum()))
    ordered = sorted(pool, key=positions.get)
    bins = np.array_split(np.arange(len(ordered)), size)
    return {ordered[rng.choice(b)] for b in bins}


def fit_models(m: fb.FontMeasurement, reference: fb.Reference, seed: set[str], positions: dict[str, float],
               all_positions: np.ndarray):
    '''Yields (model name, fitted curve); models that cannot be fitted on this seed are skipped.'''
    plain = [('linear', dict(model='linear')), ('spline k3', dict(model='spline', knots=3)),
             ('spline k5', dict(model='spline', knots=5))]
    for name, options in plain:
        try:
            yield name, fb.fit_tone_curve(m, reference, chars=seed, **options)
        except ValueError:
            pass
    seed_x = np.array([positions[c] for c in seed])
    knots = np.quantile(seed_x, _KNOT_QUANTILES[5])
    # A penalty of n0 × (mean square of a bending column) weighs as much as n0 glyphs holding the bends at zero
    bend_scale = float((_design_matrix(all_positions, 'spline', knots)[:, 2:] ** 2).mean())
    for n0 in PRIOR_STRENGTHS:
        try:
            yield f'k5 → linear, {n0}', fb.fit_tone_curve(m, reference, model='spline', knots=5, chars=seed,
                                                          smoothing=n0 * bend_scale / len(seed_x))
        except ValueError:
            pass


# Report

def report(df: pd.DataFrame):
    # Average repeats first, so each target counts once per cell
    per = df.groupby(['font_id', 'weight', 'strategy', 'size', 'model'], as_index=False).mean(numeric_only=True)
    for value, title in (('rel_mae', 'all held-out glyphs'), ('rel_mae_dark', 'dark tail'),
                         ('rel_mae_light', 'light tail')):
        for strategy in STRATEGIES:
            heading(f'Mean absolute error, {title}, {strategy} seeds (% of median coverage, median over targets)')
            table = per[per.strategy == strategy].pivot_table(index='model', columns='size', values=value,
                                                              aggfunc='median')
            print(table.reindex(MODELS).map('{:.2%}'.format))
    heading('Bias in the dark tail, predicted − actual, simple-leaning seeds (median over targets)')
    table = per[per.strategy == 'simple-leaning'].pivot_table(index='model', columns='size', values='rel_bias_dark',
                                                             aggfunc='median')
    print(table.reindex(MODELS).map('{:+.2%}'.format))
    heading('Mean absolute error at N = 300, simple-leaning seeds, by target weight')
    subset = per[(per.strategy == 'simple-leaning') & (per['size'] == 300)]
    for value in ('rel_mae', 'rel_mae_dark'):
        print(value)
        print(subset.pivot_table(index='model', columns='weight', values=value, aggfunc='median')
              .reindex(MODELS)[list(WEIGHT_BINS)].map('{:.2%}'.format))
    heading('Mean strokes of the seed glyphs')
    print(per.drop_duplicates(['font_id', 'strategy', 'size']).pivot_table(
        index='strategy', columns='size', values='seed_mean_strokes').round(1))


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--targets', type=int, help='Use a random sample of this many target fonts')
    parser.add_argument('--repeats', type=int, default=3, help='Random seed sets per strategy and size')
    return parser.parse_args()


if __name__ == '__main__':
    main()
