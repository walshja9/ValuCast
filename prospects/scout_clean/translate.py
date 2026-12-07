"""One adjusted line per player-season.

Every eligible stop is measured against its own league that season (the level
mean when the league cannot be assigned), moved onto the MLB scale with the
level factor, and pooled with the player's other stops. Events and chances are
pooled before dividing, so a stop with events and no chances still counts.
Earlier seasons count for less.

One eligibility rule decides what a stop contributes, and it is all or nothing:
the player's primary role that season, a certain level, and a level from
Single-A to MLB. Rookie and short-season stops, the Mexican League and
unresolved levels add nothing to any part of the line. Changing the size of
the offset changes the offsets and nothing else.

Six stats are translated. The rest are carried league-relative with no level
offset, because their level factors are not usable.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from prospects.scout_clean.context import RATES
from prospects.scout_clean.factors import FIT_LEVELS
from prospects.scout_clean.stints import LADDER

TRANSLATED = {"hitter": ("K%", "BB%", "ISO", "HR/contact"), "pitcher": ("K%", "BB%")}
ELIGIBLE_LEVELS = FIT_LEVELS + ("MLB",)
SEASON_WEIGHTS = (1.0, 0.8, 0.6)  # this season, last season, the one before: 5/4/3. Refitted in step D.


@dataclass(frozen=True)
class Adjusted:
    relative: float  # pooled rate minus the pooled reference
    par: float  # what a league-average player with the same stops shows on the MLB scale
    chances: float  # chances behind it, after the season weights

    @property
    def value(self) -> float:
        """The rate relative to the MLB average."""
        return self.relative + self.par


@dataclass(frozen=True)
class Line:
    player_id: int
    season: int
    role: str
    age_for_level: float | None  # this season, weighted by playing time; None when the age is disputed
    volume: int  # this season's plate appearances or batters faced
    highest_level: str | None  # highest level reached this season, however briefly
    stats: dict  # stat -> Adjusted
    age: float | None = None  # this season, weighted by playing time; None when disputed
    main_level: str | None = None  # the level with the most playing time this season
    workload: float = 0.0  # plate appearances or batters faced over the pooled seasons, after the season weights
    innings: float = 0.0  # pitchers: innings over the pooled seasons, after the season weights
    appearances: int = 0  # pitchers: games this season
    start_share: float | None = None  # pitchers: share of this season's games that were starts


def eligible(stint, role: str) -> bool:
    return (stint.role == role and stint.primary and stint.on_ladder and stint.level_known
            and stint.level in ELIGIBLE_LEVELS)


def _reference(stint, league: dict, level: dict) -> dict:
    named = league.get((stint.role, stint.season, stint.level, stint.league)) if stint.league_known else None
    return named or level.get((stint.role, stint.season, stint.level)) or {}


def _offset(factors: dict, stat: str, level: str, blend: float) -> float:
    if level == "MLB":
        return 0.0
    cell = factors.get(stat, {}).get(level)
    if not cell or cell["controlled"] is None:
        raise ValueError(f"no {stat} factor for {level}")
    return cell["controlled"] + blend * (cell["plain"] - cell["controlled"])


def build_lines(stints, role: str, season: int, league: dict, level: dict, norms: dict, factors: dict,
                blend: float = 0.0, season_weights=SEASON_WEIGHTS, scale: float = 1.0) -> dict:
    """player id -> Line for every player with an eligible stop in `season`.

    league and level are `league_means` and `level_means`; norms is `level_age_norms`;
    factors is one role's table for one cutoff: stat -> level -> {"controlled", "plain"}.
    blend 0 uses the controlled estimate, 1 the plain-change estimate.
    scale multiplies the level offset: 1 all of it, 0.5 half, 0 none (the league-relative version).
    """
    by_player: dict = defaultdict(list)
    for stint in stints:
        if eligible(stint, role) and 0 <= season - stint.season < len(season_weights):
            by_player[stint.player_id].append(stint)
    lines = {}
    for player_id, own in by_player.items():
        current = [s for s in own if s.season == season]
        if not current:
            continue
        sums: dict = defaultdict(lambda: [0.0, 0.0, 0.0])  # events above the reference, par x chances, chances
        workload = innings = 0.0
        for stint in own:
            reference = _reference(stint, league, level)
            weight = season_weights[season - stint.season]
            workload += weight * stint.volume
            innings += weight * stint.counts.get("outs", 0) / 3
            for stat, (events, chances) in RATES[role].items():
                mean = reference.get(stat)
                if mean is None:
                    continue
                n = chances(stint.counts)
                offset = scale * _offset(factors, stat, stint.level, blend) if scale and stat in TRANSLATED[role] else 0.0
                total = sums[stat]
                total[0] += weight * (events(stint.counts) - n * mean)
                total[1] += weight * n * offset
                total[2] += weight * n
        aged = [s for s in current if s.age_basis != "disputed" and s.volume and (role, season, s.level) in norms]
        played = sum(s.volume for s in aged)
        games = sum(s.counts.get("gamesPlayed", 0) for s in current) if role == "pitcher" else 0
        by_level: dict = defaultdict(int)
        for s in current:
            by_level[s.level] += s.volume
        lines[player_id] = Line(
            player_id, season, role,
            age_for_level=(sum(s.volume * (s.age - norms[(role, season, s.level)]) for s in aged) / played
                           if played else None),
            volume=sum(s.volume for s in current),
            highest_level=max(by_level, key=LADDER.index),
            stats={stat: Adjusted(total[0] / total[2], total[1] / total[2], total[2])
                   for stat, total in sums.items() if total[2] > 0},
            age=sum(s.volume * s.age for s in aged) / played if played else None,
            main_level=max(by_level, key=lambda name: (by_level[name], LADDER.index(name))),
            workload=workload, innings=innings, appearances=games,
            start_share=sum(s.counts["gamesStarted"] for s in current) / games if games else None)
    return lines
