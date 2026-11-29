'''
Checks whether choosing references by darkness removes the weight-dependent bias seen in deviations.py: in very
light targets dense glyphs come out darker than expected, and in heavy targets lighter. The suspicion is that light
and heavy targets get mostly mid-weight references, because few families have masters that light or heavy.

Section 4a of validate.py compared reference modes on one mid-weight master per family only. This uses every SC
master as a target, grouped by its darkness, and looks at the glyphs the bias is about:
    dense 10%    train on all but the 10% of glyphs with the most strokes, predict those
    simple 10%   the same for the 10% with the fewest strokes
    L1 → L2–3    the usual split, for overall accuracy
and, from compare() over all glyphs, the correlation between a glyph's deviation score and its stroke count.

    python experiments/validation/weight_bias.py

Writes output/validation/5-weight-bias.csv. Errors are relative to the target's median coverage, as in validate.py;
bias is predicted − actual, so a negative dense bias means dense glyphs are darker than the curve expects.
'''

from __future__ import annotations

import numpy as np
import pandas as pd
from tqdm import tqdm

import fontbench as fb

from corpus import CorpusFont, load_corpus, reference_fonts
from validate import LEVEL_1, LEVELS_2_3, MODELS, build, evaluate, heading, save

NORMALIZATION = 'robust_z'
OPTIONS = MODELS['spline k5']
MIN_REFERENCES = 3
WEIGHT_BINS = {'light (< 0.20)': (0, 0.20), 'mid': (0.20, 0.40), 'heavy (≥ 0.40)': (0.40, 1)}
SPLITS = ('L1 → L2–3', 'dense 10%', 'simple 10%')


def main():
    pd.set_option('display.width', 250)
    pd.set_option('display.max_columns', 30)
    corpus = [f for f in load_corpus() if f.region == 'SC']
    modes = {
        'matched': lambda t: reference_fonts(t, corpus, max_darkness_ratio=None),
        'matched ≤ 1.5×': lambda t: reference_fonts(t, corpus, max_darkness_ratio=1.5),
        'matched ≤ 1.25×': lambda t: reference_fonts(t, corpus, max_darkness_ratio=1.25),
        'all masters ≤ 1.25×': lambda t: reference_fonts(t, corpus, mode='all', max_darkness_ratio=1.25),
    }

    rows = []
    for target in tqdm(corpus, desc='Targets'):
        splits = stroke_splits(target)
        for mode, choose in modes.items():
            refs = choose(target)
            if len(refs) < MIN_REFERENCES:
                continue
            reference = build(refs, NORMALIZATION)
            comparison = fb.compare(target.measurement, reference, **OPTIONS)
            scored = [d for d in comparison.deviations.values() if d.strokes]
            r = np.corrcoef([d.strokes for d in scored], [d.score for d in scored])[0, 1]
            base = dict(font_id=target.font_id, family=target.group, darkness=target.shape.median,
                        weight=weight_bin(target.shape.median), mode=mode, n_refs=len(refs),
                        n_families=len({f.group for f in refs}), stroke_score_r=r,
                        flagged=sum(abs(d.score) >= 3 for d in comparison.deviations.values()) / len(scored))
            for split, (train, test) in splits.items():
                scores = evaluate(target, reference, train, test, OPTIONS)
                if scores:
                    rows.append(dict(base, split=split, **scores))
    df = pd.DataFrame(rows)
    save(df, '5-weight-bias')

    # Compare modes only on targets that every mode could serve, so the bins hold the same fonts throughout
    complete = df.groupby('font_id').mode.nunique() == len(modes)
    common = df[df.font_id.isin(complete[complete].index)]
    dropped = sorted(set(df.font_id) - set(common.font_id))
    print(f'\n{common.font_id.nunique()} of {len(corpus)} targets have ≥ {MIN_REFERENCES} references in every mode.')
    if dropped:
        print('Left out of the tables (too few references in some mode): ' + ', '.join(dropped))

    per_font = common.drop_duplicates(['font_id', 'mode'])
    order = list(modes)
    bins = list(WEIGHT_BINS)
    heading('References per target (mean)')
    print(per_font.pivot_table(index='mode', columns='weight', values='n_refs').loc[order, bins].round(1))
    heading('Correlation of deviation score with stroke count (median over targets; 0 = no stroke bias)')
    print(per_font.pivot_table(index='mode', columns='weight', values='stroke_score_r', aggfunc='median')
          .loc[order, bins].round(3))
    heading('Share of glyphs beyond ±3σ (median over targets)')
    print(per_font.pivot_table(index='mode', columns='weight', values='flagged', aggfunc='median')
          .loc[order, bins].map('{:.2%}'.format))
    for value, title in (('rel_bias', 'Held-out bias, predicted − actual'),
                         ('rel_mae', 'Held-out mean absolute error')):
        heading(f'{title}, % of median coverage (median over targets)')
        table = common.pivot_table(index='mode', columns=['split', 'weight'], values=value, aggfunc='median')
        print(table.reindex(columns=pd.MultiIndex.from_product([SPLITS, bins])).loc[order]
              .map('{:+.2%}'.format if value == 'rel_bias' else '{:.2%}'.format))


def stroke_splits(target: CorpusFont) -> dict[str, tuple[set, set]]:
    glyphs = [g for g in target.measurement.by_char.values() if g.strokes]
    by_strokes = [g.char for g in sorted(glyphs, key=lambda g: (g.strokes, g.char))]
    n = len(by_strokes) // 10
    return {
        SPLITS[0]: (set(LEVEL_1), set(LEVELS_2_3)),
        SPLITS[1]: (set(by_strokes[:-n]), set(by_strokes[-n:])),
        SPLITS[2]: (set(by_strokes[n:]), set(by_strokes[:n])),
    }


def weight_bin(darkness: float) -> str:
    return next(name for name, (low, high) in WEIGHT_BINS.items() if low <= darkness < high)


if __name__ == '__main__':
    main()
