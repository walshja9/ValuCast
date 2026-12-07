"""The interim all-stint formula, as registered, for the comparison in step D.

The translation and the level-factor fit are the registered code itself:
prospects/scout_stints.py and scripts/build_scout_stint_factors.py, the two
files named by hash in the registration. A test pins both. This module only
carries the clean model's stint table to that code and back:

  rows      the lines the formula sees: Single-A to Triple-A, from the verified
            pull, with playing time. The source classes the Mexican League as
            Triple-A, and so does the formula. A line names its league only
            when one club played all of it; the source build stops on a
            one-club line with no team, so that is the registered rule. A count
            the source lacks is None, never zero.
  anchor    the stop that supplies age, level, sample size and starter usage.
  enrolled  the players left out of every reference and factor fit.
  tables    level factors fitted through a season, leaving out any players named.
  vector    the forecaster's inputs, in the registered order.

Two plainer comparisons share the anchor and the input order: "one stop" (the
anchor's own line) and "plain pooling" (every stop added at face value). In
those two, a rate built on a count the source lacks is left missing.
"""
from __future__ import annotations

from collections import defaultdict
from math import log1p, nan

import numpy as np

from prospects.scout_stints import (EVENT_KEYS, LEVELS, VOLUME, build_references, reference_position_eligible,
                                    translate_stints)
from scripts.build_scout_stint_factors import MIN_FIT_SAMPLE, fit_role, historical_rates

REGISTERED = {
    "prospects/scout_stints.py": "f8dc8a0e42285a0d54879c5c7a80740eb3a3cca1810f3204f6f730cb9aafa9b5",
    "scripts/build_scout_stint_factors.py": "7ec0c9555e61dfef8e587f6dfb3f9197ed76a3e725b93e2bd5fbc0eacd4abbd3",
}
SOURCE_LEVEL = {"A": "A", "A+": "A+", "AA": "AA", "AAA": "AAA", "MEX": "AAA"}
ANCHOR_SIZE = {"hitter": ("plate_appearances", 50), "pitcher": ("pitching_outs", 45)}  # 45 outs is 15 innings
ANCHOR_MAX_AGE = 25  # the source's reported age
SETTING = {"hitter": 1, "pitcher": 0}  # the plain estimate for hitters, the controlled one for pitchers
ARMS = ("interim", "plain pooling", "one stop")


def rows(stints, role: str) -> dict:
    """season -> one role's lines in the registered code's form."""
    by_season: dict = defaultdict(list)
    for stint in stints:
        if stint.role != role or not stint.verified or stint.level not in SOURCE_LEVEL or stint.volume <= 0:
            continue
        row = {name: stint.counts.get(source) for name, source in EVENT_KEYS[role].items()}
        if role == "pitcher":
            row.update(pitching_outs=stint.counts["outs"], innings_pitched=stint.counts["outs"] / 3)
        by_season[stint.season].append(dict(
            row, mlbam_id=stint.player_id, role=role, sample_season=stint.season, level=SOURCE_LEVEL[stint.level],
            league_id=stint.league if stint.clubs == 1 and stint.league else None, team_id=None,
            num_teams=stint.clubs, age=stint.reported_age, position=stint.position, source_position=stint.position))
    return dict(by_season)


def anchor(lines, role: str) -> dict | None:
    """The qualifying stop with the most plate appearances or outs; a tie goes to the higher level."""
    size, least = ANCHOR_SIZE[role]
    able = [r for r in lines if r[size] >= least and r["age"] and r["age"] <= ANCHOR_MAX_AGE
            and (role != "hitter" or r["position"] != "P")]
    return max(able, key=lambda r: (r[size], LEVELS.index(r["level"]))) if able else None


def by_player(lines) -> dict:
    grouped: dict = defaultdict(list)
    for row in lines:
        grouped[row["mlbam_id"]].append(row)
    return grouped


def enrolled(rows_by_role: dict, seasons) -> set:
    """Players with an anchor, in either role, in any of `seasons`."""
    return {player_id for role, by_season in rows_by_role.items() for season in seasons
            for player_id, lines in by_player(by_season.get(season, ())).items() if anchor(lines, role)}


def tables(by_season: dict, role: str, seasons, excluded) -> dict:
    """season -> the annual table fitted through it, or the reason (a string) there is none.

    Excluded players are in no reference and no factor pair. A table for season T uses pairs ending by T,
    which is what the registered translation requires of the season it grades.
    """
    excluded = set(excluded)
    references = {season: build_references(lines, role, exclude_ids=excluded) for season, lines in by_season.items()}
    history = [r for lines in by_season.values() for r in lines
               if r[VOLUME[role]] >= MIN_FIT_SAMPLE[role] and r["mlbam_id"] not in excluded
               and reference_position_eligible(r, role)]

    def pairs_through(season=None):
        return historical_rates([r for r in history if season is None or r["sample_season"] <= season],
                                role, excluded, references)

    try:
        every_pair = pairs_through()
    except ValueError:  # a later season has a line with no reference; earlier seasons can still be fitted
        every_pair = None
    fitted = {}
    for season in seasons:
        try:
            config = fit_role(pairs_through(season) if every_pair is None else every_pair, season, role)
        except ValueError as reason:
            fitted[season] = str(reason)
            continue
        fitted[season] = {"fit_through": season, "reference_season": season,
                          "roles": {role: {**config, "references": references.get(season, {})}}}
    return fitted


def _ratio(top, bottom) -> float:
    return top / bottom if bottom > 0 else nan


def vector(lines, role: str, arm: str, table: dict | None = None) -> list | None:
    """One player's season as the forecaster's inputs, or None when no stop qualifies as the anchor.

    lines are his rows for one role and season. "interim" needs that season's table and raises ValueError
    when the registered translation refuses the line.
    """
    first = anchor(lines, role)
    if first is None:
        return None
    volume = VOLUME[role]

    def head(exposure):
        return [first["age"], log1p(exposure)] + [float(first["level"] == level) for level in ("AAA", "AA", "A+")]

    if arm == "interim":
        graded = translate_stints(first, lines, table, role=role, season=first["sample_season"],
                                  setting=SETTING[role], all_stints=True)
        rates = [graded["k_pct"] / 100, graded["bb_pct"] / 100, graded["home_runs"] / graded[volume]]
        if role == "hitter":
            rates += [graded["stolen_bases"] / first[volume], graded["avg"], graded["obp"], graded["slg"], graded["iso"]]
        else:
            rates += [graded["era"], graded["whip"], _ratio(first["games_started"], first["games_played"])]
        return head(first[volume]) + rates
    chosen = lines if arm == "plain pooling" else [first]
    total = {name: nan if any(row.get(name) is None for row in chosen) else sum(row[name] for row in chosen)
             for name in EVENT_KEYS[role]}
    if role == "pitcher":
        total["pitching_outs"] = sum(row["pitching_outs"] for row in chosen)
    n = total[volume]
    rates = [total["strikeouts"] / n, total["walks"] / n, total["home_runs"] / n]
    if role == "hitter":
        avg = _ratio(total["hits"], total["at_bats"])
        slg = _ratio(total["hits"] + total["doubles"] + 2 * total["triples"] + 3 * total["home_runs"], total["at_bats"])
        on_base = total["at_bats"] + total["walks"] + total["hit_by_pitch"] + total["sac_flies"]
        rates += [total["stolen_bases"] / n, avg, _ratio(total["hits"] + total["walks"] + total["hit_by_pitch"], on_base),
                  slg, slg - avg]
    else:
        outs = total["pitching_outs"]
        rates += [_ratio(27 * total["earned_runs"], outs), _ratio(3 * (total["hits"] + total["walks"]), outs),
                  _ratio(total["games_started"], total["games_played"])]
    return head(n) + rates
