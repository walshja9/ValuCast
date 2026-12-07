"""How far a sample is pulled toward the league baseline.

shrunk = observed x chances / (chances + N), measured against the player's
league references, so the baseline is a league-average player at his mix of
stops. N is the number of chances at which the sample and the baseline count
equally. It is fitted per stat and role as the amount that best predicts the
same player's next season.

Age for level was tried as the baseline and added nothing (step C), so the
baseline is zero. Pedigree is not tested yet.

The next season is compared on the MLB scale, so a change of level between the
two seasons is not an error. One constant per completed age is allowed for the
usual change from one season to the next, as in the level-factor fit.
"""
from __future__ import annotations

import numpy as np

from prospects.scout_clean.factors import AGES

GRID = tuple(sorted({int(round(10 ** (k / 8))) for k in range(8, 33)}))  # 10 to 10,000, even steps in ratio


def shrunk_relative(adjusted, n: float) -> float:
    return adjusted.relative * adjusted.chances / (adjusted.chances + n)


def _pairs(current: dict, following: dict, stat: str, sample) -> tuple:
    rows = [(line.stats[stat].relative, line.stats[stat].chances if sample is None else sample(line),
             following[player_id].stats[stat].value - line.stats[stat].par, following[player_id].stats[stat].chances,
             -1 if line.age is None else min(max(int(line.age), AGES[0]), AGES[-1]))
            for player_id, line in current.items()
            if stat in line.stats and player_id in following and stat in following[player_id].stats]
    return tuple(np.array(column, dtype=float) for column in zip(*rows)) if rows else (np.array([]),) * 5


def errors(current: dict, following: dict, stat: str, amounts, sample=None) -> dict:
    """N -> weighted root-mean-square error predicting next season, weighted by next season's chances.

    sample(line) replaces the stat's own chances in the shrink ratio: a fixed workload rule such as
    "200 plate appearances" uses the line's workload whatever the stat.
    """
    relative, size, target, weight, age = _pairs(current, following, stat, sample)
    groups = [age == value for value in np.unique(age)]
    result = {}
    for n in amounts:
        miss = target - relative * size / (size + n) if n else target - relative
        for group in groups:
            miss[group] -= np.average(miss[group], weights=weight[group])
        result[n] = float(np.sqrt(np.average(miss ** 2, weights=weight)))
    return result


def fit_n(current: dict, following: dict, stat: str, grid=GRID) -> dict:
    """{"n": the best amount on the grid, "rmse": its error, "pairs": players in both seasons with the stat}.

    current maps player id to this season's Line; following maps it to next season's, built from that
    season alone.
    """
    scored = errors(current, following, stat, grid)
    best = min(scored, key=scored.get)
    return {"n": best, "rmse": scored[best], "pairs": len(_pairs(current, following, stat, None)[0])}
