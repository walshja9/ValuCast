"""What step D reports beside the verdict. None of it decides whether the clean model passes.

Every function takes the scored rows from `Study.evaluate` and leaves out a row
where the model made no forecast. `outcome` picks established (0), regular or
rotation (1) or star (2).
"""
from __future__ import annotations

from collections import Counter, defaultdict
from math import ceil

import numpy as np

from prospects.scout_clean.evaluate import RESAMPLES, SEED, TARGET, compare


def _scored(rows, model, outcome):
    made = [row for row in rows if row.get(model) is not None]
    return (np.array([float(row["outcome"][outcome]) for row in made]),
            np.array([row[model][outcome] for row in made], dtype=float))


def brier(rows, model, outcome=0) -> float:
    results, odds = _scored(rows, model, outcome)
    return float(np.mean((odds - results) ** 2))


def auc(rows, model, outcome=0) -> float | None:
    """The chance a player who got there was given better odds than one who did not; a tie counts half."""
    results, odds = _scored(rows, model, outcome)
    yes, no = odds[results == 1], odds[results == 0]
    if not len(yes) or not len(no):
        return None
    wins = sum(np.sum(p > no) + 0.5 * np.sum(p == no) for p in yes)
    return float(wins / (len(yes) * len(no)))


def calibration(rows, model, outcome=0, groups=10) -> list:
    """The forecasts sorted and cut into ten groups of equal size: each group's average odds and how many got there."""
    results, odds = _scored(rows, model, outcome)
    order = np.argsort(odds, kind="stable")
    return [{"forecasts": len(part), "forecast": float(odds[part].mean()), "observed": float(results[part].mean())}
            for part in np.array_split(order, groups) if len(part)]


def players_needed(result, target=TARGET) -> int | None:
    """Players a comparison would have needed for a true 2% difference to clear its interval.

    The interval narrows with the square root of the number of players, so the players scale with the square
    of its half-width over 2% of the loss compared against.
    """
    if result is None:
        return None
    half = (result["high"] - result["low"]) / 2
    return ceil(result["players"] * (half / (target * result["against"])) ** 2 - 1e-9)


def groups(rows, key, model, against, outcome=0, resamples=RESAMPLES, seed=SEED) -> dict:
    """group -> `compare` of the two models on the rows in that group."""
    by_group = defaultdict(list)
    for row in rows:
        by_group[row[key]].append(row)
    return {group: compare(members, model, against, outcome, resamples, seed) for group, members in by_group.items()}


def coverage(rows, record, candidates) -> dict:
    """(class, candidate) -> players eligible, forecasts scored, and the players missed by reason."""
    eligible = Counter(row["class"] for row in rows)
    table = {}
    for year, count in eligible.items():
        for candidate in candidates:
            used = record[(candidate, year)]
            scored = sum(1 for row in rows if row["class"] == year and row.get(candidate) is not None)
            missed = {used["why"]: count} if used.get("forecast", True) is None else dict(used.get("why_not", {}))
            table[(year, candidate)] = {"eligible": count, "scored": scored, "missed": missed}
    return table
