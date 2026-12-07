"""Level factors: the amount to add to a league-relative rate to put it on the MLB scale.

A hitter who strikes out 2 points more than his Double-A league, with a
Double-A factor of +0.03, reads as 5 points above the MLB average.

Fitted from the same player in consecutive seasons. A pair compares two
level-specific season lines, so a player with two qualifying stops in each
season contributes four comparisons. Both lines must set a league reference
(primary role, one club, a certain level), reach the minimum sample and have an
undisputed age. A year of aging is separated out with one term per age.

Each factor is estimated two ways, and the two rest on different assumptions:
  controlled  conditions on last year's line with a flexible slope. It is too
              small when clubs promote on talent the line does not show.
  plain       is the plain year-to-year change. It is too large when players
              are promoted after their best seasons and then fall back.
The distance between them is not a bound on the truth: when players who start
badly at the new level never reach the minimum sample, both come out too small.

Rookie and short-season levels are not fitted in this batch: their saved lines
have no club count, so they set no league reference.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

import numpy as np

from prospects.scout_clean.context import RATES, league_means, rate, sets_league_reference

FIT_LEVELS = ("A", "A+", "AA", "AAA")  # MLB is the reference level
MIN_VOLUME = {"hitter": 100, "pitcher": 120}  # plate appearances, batters faced
MIN_MOVES = 200  # pairs that change level into or out of a level before its factor is reported
AGES = tuple(range(19, 29))
AGE_REFERENCE = 23


@dataclass(frozen=True)
class Pair:
    player_id: int
    season: int  # the first of the two seasons
    level_from: str
    level_to: str
    before: float  # league-relative rate in the first season
    after: float  # league-relative rate in the second
    weight: float  # the smaller of the two samples
    age: int  # completed age on July 1 of the first season, held between 19 and 28


def _relative(stint, means: dict, stat: str) -> float | None:
    own = rate(stint.role, stat, stint.counts)
    league = means.get((stint.role, stint.season, stint.level, stint.league), {}).get(stat)
    return None if own is None or league is None else own - league


def build_pairs(stints, means: dict, role: str, stat: str, cutoff: int | None = None) -> list[Pair]:
    """Consecutive-season pairs for one stat. `means` is `league_means(stints)`; no pair ends after `cutoff`."""
    levels = FIT_LEVELS + ("MLB",)
    seasons_by_player: dict = defaultdict(lambda: defaultdict(list))
    for stint in stints:
        if (stint.role == role and stint.level in levels and stint.volume >= MIN_VOLUME[role]
                and sets_league_reference(stint)):
            seasons_by_player[stint.player_id][stint.season].append(stint)
    pairs = []
    for player_id, seasons in seasons_by_player.items():
        for season, first_year in seasons.items():
            if cutoff is not None and season + 1 > cutoff:
                continue
            for a in first_year:
                for b in seasons.get(season + 1, ()):
                    if "disputed" in (a.age_basis, b.age_basis):
                        continue
                    before, after = _relative(a, means, stat), _relative(b, means, stat)
                    if before is not None and after is not None:
                        pairs.append(Pair(player_id, season, a.level, b.level, before, after,
                                          min(a.volume, b.volume), min(max(int(a.age), AGES[0]), AGES[-1])))
    return pairs


def _design(pairs: list[Pair], controlled: bool):
    """Weighted least-squares pieces; `first` is the column of the first level factor."""
    before = np.array([p.before for p in pairs])
    after = np.array([p.after for p in pairs])
    start = np.array([p.level_from for p in pairs])
    end = np.array([p.level_to for p in pairs])
    age = np.array([p.age for p in pairs])
    columns = [np.ones(len(pairs))]
    if controlled:
        columns += [before, before ** 2] + [before * (start == level) for level in FIT_LEVELS]
    first = len(columns)
    columns += [(start == level).astype(float) - (end == level) for level in FIT_LEVELS]
    columns += [(age == a).astype(float) for a in AGES if a != AGE_REFERENCE]
    target = after if controlled else after - before
    return np.column_stack(columns), target, np.array([p.weight for p in pairs], dtype=float), first


def _solve(design, target, weight, first) -> np.ndarray:
    root = np.sqrt(weight)
    coefficients = np.linalg.lstsq(design * root[:, None], target * root, rcond=None)[0]
    return coefficients[first:first + len(FIT_LEVELS)]


def _linked_to_mlb(pairs: list[Pair]) -> set:
    """Levels joined to MLB by a chain of level-changing pairs. Only those have a distance from MLB."""
    links: dict = defaultdict(set)
    for p in pairs:
        if p.level_from != p.level_to:
            links[p.level_from].add(p.level_to)
            links[p.level_to].add(p.level_from)
    reached, frontier = {"MLB"}, ["MLB"]
    while frontier:
        for level in links[frontier.pop()] - reached:
            reached.add(level)
            frontier.append(level)
    return reached


def fit_factors(pairs: list[Pair]) -> dict:
    """level -> {"controlled", "plain", "moves"}.

    Both estimates are None when too few pairs change level there or no chain of moves joins the level to MLB.
    """
    moves = {level: sum(1 for p in pairs if p.level_from != p.level_to and level in (p.level_from, p.level_to))
             for level in FIT_LEVELS}
    linked = _linked_to_mlb(pairs)
    controlled = _solve(*_design(pairs, controlled=True)) if pairs else None
    plain = _solve(*_design(pairs, controlled=False)) if pairs else None
    fitted = {}
    for i, level in enumerate(FIT_LEVELS):
        usable = moves[level] >= MIN_MOVES and level in linked
        fitted[level] = {"controlled": float(controlled[i]) if usable else None,
                         "plain": float(plain[i]) if usable else None, "moves": moves[level]}
    return fitted


def bootstrap_controlled(pairs: list[Pair], draws: int = 200, seed: int = 1) -> dict:
    """level -> (2.5th, 97.5th percentile) of the controlled estimate, resampling whole players.

    The qualifying sample and the league references are taken as given.
    """
    design, target, weight, first = _design(pairs, controlled=True)
    rows_by_player: dict = defaultdict(list)
    for row, pair in enumerate(pairs):
        rows_by_player[pair.player_id].append(row)
    players = [np.array(rows) for rows in rows_by_player.values()]
    rng = np.random.default_rng(seed)
    results = []
    for _ in range(draws):
        rows = np.concatenate([players[i] for i in rng.integers(0, len(players), len(players))])
        results.append(_solve(design[rows], target[rows], weight[rows], first))
    low, high = np.percentile(np.array(results), [2.5, 97.5], axis=0)
    return {level: (float(low[i]), float(high[i])) for i, level in enumerate(FIT_LEVELS)}


def factor_tables(stints, role: str, cutoffs, stats=None) -> dict:
    """cutoff -> stat -> {"pairs", "levels"}. A table uses no pair that ends after its cutoff."""
    means = league_means(stints)
    tables: dict = {cutoff: {} for cutoff in cutoffs}
    for stat in stats or RATES[role]:
        pairs = build_pairs(stints, means, role, stat, max(cutoffs))
        for cutoff in cutoffs:
            used = [p for p in pairs if p.season + 1 <= cutoff]
            tables[cutoff][stat] = {"pairs": len(used), "levels": fit_factors(used)}
    return tables
