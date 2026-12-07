"""League and level context: what was normal where and when a stint was played.

A mean is total events over total chances for the group, never an average of
player rates, so a 40 PA line does not count as much as a 500 PA line.

Only a line that belongs sets a reference: the player's primary role that
season, on the affiliated ladder, with a level that is certain. A named league
mean also needs all of the line's volume to have been played in that league.
"""
from __future__ import annotations

from collections import defaultdict

# name -> (events, chances), both read from a stint's counts.
RATES = {
    "hitter": {
        "K%": (lambda c: c["strikeOuts"], lambda c: c["plateAppearances"]),
        # The source has no intentional walks, so they are included.
        "BB%": (lambda c: c["baseOnBalls"], lambda c: c["plateAppearances"]),
        "ISO": (lambda c: c["doubles"] + 2 * c["triples"] + 3 * c["homeRuns"], lambda c: c["atBats"]),
        "HR/contact": (lambda c: c["homeRuns"], lambda c: c["atBats"] - c["strikeOuts"] + c["sacFlies"]),
        "BABIP": (lambda c: c["hits"] - c["homeRuns"],
                  lambda c: c["atBats"] - c["strikeOuts"] - c["homeRuns"] + c["sacFlies"]),
        # A frequency, not a probability: a pinch-runner or a second steal adds an attempt without
        # adding a single, walk or hit by pitch, so it can pass 1.
        "SB attempts per 1B+BB+HBP": (lambda c: c["stolenBases"] + c["caughtStealing"],
                                      lambda c: c["hits"] - c["doubles"] - c["triples"] - c["homeRuns"]
                                      + c["baseOnBalls"] + c["hitByPitch"]),
    },
    "pitcher": {
        "K%": (lambda c: c["strikeOuts"], lambda c: c["battersFaced"]),
        "BB%": (lambda c: c["baseOnBalls"], lambda c: c["battersFaced"]),
        "HR%": (lambda c: c["homeRuns"], lambda c: c["battersFaced"]),
    },
}


def rate(role: str, name: str, counts: dict) -> float | None:
    events, chances = RATES[role][name]
    denominator = chances(counts)
    return events(counts) / denominator if denominator > 0 else None


def sets_level_reference(stint) -> bool:
    return stint.primary and stint.level_known and stint.on_ladder


def sets_league_reference(stint) -> bool:
    return sets_level_reference(stint) and stint.league_known


def _means(stints, key) -> dict:
    totals: dict = defaultdict(lambda: defaultdict(int))
    for stint in stints:
        group = totals[key(stint)]
        for name, value in stint.counts.items():
            group[name] += value
    return {group: {name: rate(group[0], name, counts) for name in RATES[group[0]]}
            for group, counts in totals.items()}


def league_means(stints) -> dict:
    """(role, season, level, league) -> {rate: mean}."""
    return _means((s for s in stints if sets_league_reference(s)), lambda s: (s.role, s.season, s.level, s.league))


def level_means(stints) -> dict:
    """(role, season, level) -> {rate: mean}, pooling the level's leagues and moves inside the level."""
    return _means((s for s in stints if sets_level_reference(s)), lambda s: (s.role, s.season, s.level))


def level_age_norms(stints) -> dict:
    """(role, season, level) -> mean age, weighted by playing time.

    Disputed ages and lines with no plate appearance or batter faced are left out.
    """
    weight: dict = defaultdict(float)
    total: dict = defaultdict(float)
    for stint in stints:
        if sets_level_reference(stint) and stint.age_basis != "disputed" and stint.volume:
            group = (stint.role, stint.season, stint.level)
            weight[group] += stint.volume
            total[group] += stint.age * stint.volume
    return {group: total[group] / weight[group] for group in weight}
