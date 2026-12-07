"""Stint table for the clean VC Scout model.

One row per player, season, level and league, read from the season-line files
that `source.build_source` writes. Every observed batting and pitching line is
kept: who counts as a hitter or a pitcher for a grade or an average is decided
where the population is chosen, from the flags on each stint. Nothing is
repaired here. A row that cannot be used is rejected and listed.
"""
from __future__ import annotations

import csv
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from pathlib import Path

FIRST_SEASON = 2005
# Low to high. Rookie level is split because its three kinds differ too much to share a label.
LADDER = ("DSL", "CPX", "R+", "A-", "A", "A+", "AA", "AAA", "MLB")
ROOKIE_LEAGUES = {"DSL": "DSL", "VSL": "DSL", "ACL": "CPX", "FCL": "CPX", "AZL": "CPX", "GCL": "CPX",
                  "APP": "R+", "PIO": "R+"}
# The source classes the Mexican League as Triple-A (2005 to 2019). It is not part of the affiliated ladder.
OFF_LADDER_LEAGUES = {"MEX": "MEX"}
LAST_MEXICAN_LEAGUE_SEASON = 2019
VOLUME = {"hitter": "plateAppearances", "pitcher": "battersFaced"}
# Events a line can record with no plate appearance or batter faced: a runner who never batted.
EVENTS_WITHOUT_VOLUME = {"hitter": ("runs", "stolenBases", "caughtStealing"), "pitcher": ()}
KEY_COLUMNS = ("playerID", "yearID", "level", "league", "clubs", "age", "birthDate", "position", "verified")
# Counts the rates, the checks and the role flags read. A blank in any of them rejects the row.
REQUIRED = {
    "hitter": ("plateAppearances", "atBats", "hits", "doubles", "triples", "homeRuns", "stolenBases",
               "caughtStealing", "baseOnBalls", "strikeOuts", "hitByPitch", "sacFlies", "sacBunts"),
    "pitcher": ("outs", "battersFaced", "strikeOuts", "baseOnBalls", "hits", "homeRuns", "hitBatsmen",
                "gamesPlayed", "gamesStarted"),
}


@dataclass(frozen=True)
class Stint:
    player_id: int
    season: int
    level: str
    league: str
    age: float
    role: str
    counts: dict
    position: str = ""  # the source's position tag; it can differ from what he did that season
    clubs: int | None = 1  # clubs he played for at this level that season; None when not recorded
    level_known: bool = True  # False when several clubs could span rookie groups or include the Mexican League
    age_basis: str = "birth date"  # "birth date" (July 1), "reported" (whole years) or "disputed"
    primary: bool = True  # this line is the larger of his batting and pitching workloads that season
    verified: bool = True  # the counts come from a source that shows a missing field as missing
    reported_age: int | None = None  # the source's whole-year age, as given; `age` is the one to use

    @property
    def volume(self) -> int:
        return self.counts[VOLUME[self.role]]

    @property
    def starter_share(self) -> float:
        return self.counts["gamesStarted"] / self.counts["gamesPlayed"]

    @property
    def league_known(self) -> bool:
        """All of this line's volume was played in the named league."""
        return self.clubs == 1 and bool(self.league)

    @property
    def on_ladder(self) -> bool:
        return self.level in LADDER


def _read(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def _counts(role: str, row: dict) -> tuple[dict, str | None]:
    """The row's counts as whole numbers, and why they cannot be read (or None)."""
    counts: dict = {}
    for name, value in row.items():
        if name in KEY_COLUMNS:
            continue
        if value == "":
            if name in REQUIRED[role]:
                return counts, f"missing count {name}"
        elif not value.isdigit():
            return counts, f"invalid count {name}"
        else:
            counts[name] = int(value)
    return counts, None


def _problem(role: str, c: dict) -> str | None:
    """Why these counts cannot be a real line, or None."""
    if role == "hitter":
        if c["hits"] > c["atBats"]:
            return "more hits than at-bats"
        if c["strikeOuts"] > c["atBats"]:
            return "more strikeouts than at-bats"
        if c["hits"] + c["strikeOuts"] > c["atBats"]:
            return "more hits plus strikeouts than at-bats"
        if c["doubles"] + c["triples"] + c["homeRuns"] > c["hits"]:
            return "more extra-base hits than hits"
        if c["plateAppearances"] < c["atBats"] + c["baseOnBalls"] + c["hitByPitch"] + c["sacFlies"] + c["sacBunts"]:
            return "plate appearances below at-bats plus walks, hit by pitch and sacrifices"
        return None
    if c["battersFaced"] < c["strikeOuts"] + c["baseOnBalls"] + c["hits"] + c["hitBatsmen"]:
        return "batters faced below strikeouts, walks, hits and hit batters"
    if c["homeRuns"] > c["hits"]:
        return "more home runs than hits"
    if not c["gamesPlayed"]:
        return "batters faced without a game"
    if c["gamesStarted"] > c["gamesPlayed"]:
        return "more starts than games"
    return None


def _birthday(birth: date, year: int) -> date:
    try:
        return birth.replace(year=year)
    except ValueError:  # born on February 29
        return date(year, 3, 1)


def age_on_july_1(season: int, birth: date) -> float:
    """Completed birthdays by the calendar, plus the fraction of the way from the last birthday to the next."""
    day = date(season, 7, 1)
    last = _birthday(birth, season)
    if last > day:
        last = _birthday(birth, season - 1)
    return last.year - birth.year + (day - last).days / (_birthday(birth, last.year + 1) - last).days


def _age(season: int, reported: str, birth_date: str) -> tuple[float, str] | None:
    """Age on July 1 of the season and what it rests on, or None with nothing to go on.

    Completed birthdays are counted by the calendar; the fraction runs from the last birthday to the next.
    """
    whole = int(float(reported)) if reported else None
    if birth_date:
        exact = age_on_july_1(season, date.fromisoformat(birth_date))
        if whole is not None and abs(int(exact) - whole) > 1:
            return whole, "disputed"
        return exact, "birth date"
    return (whole, "reported") if whole is not None else None


def _level_known(source_level: str, season: int, clubs: int | None) -> bool:
    if source_level == "R":  # a move between a summer league and a complex league stays inside the source's level
        return clubs == 1
    if source_level == "AAA":  # a second club could be a Mexican League club
        return clubs == 1 or season > LAST_MEXICAN_LEAGUE_SEASON
    return True


def load_stints(source_dir, through_season: int | None = None) -> tuple[list[Stint], list[dict], Counter]:
    """Stints through a season end, the rows rejected as unusable, and counts of rows that are not stints."""
    source_dir = Path(source_dir)
    kept: list[dict] = []
    rejected: list[dict] = []
    dropped: Counter = Counter()
    for role, name in (("hitter", "hitting.csv"), ("pitcher", "pitching.csv")):
        # The season cutoff comes first, so nothing after it can touch an earlier read.
        rows = [row for row in _read(source_dir / name)
                if FIRST_SEASON <= int(row["yearID"]) <= (through_season or int(row["yearID"]))]
        ids = [int(row["playerID"]) if row["playerID"].isdigit() and int(row["playerID"]) else None for row in rows]
        seen = Counter((player_id, row["yearID"], row["level"]) for player_id, row in zip(ids, rows))
        for player_id, row in zip(ids, rows):
            season, league, source_level = int(row["yearID"]), row["league"], row["level"]
            level = OFF_LADDER_LEAGUES.get(league) or (
                ROOKIE_LEAGUES.get(league, "R") if source_level == "R" else source_level)
            if row[VOLUME[role]] == "0" and not any(
                    row[name] not in ("", "0") for name in EVENTS_WITHOUT_VOLUME[role]):
                dropped["no playing time"] += 1
                continue
            counts, reason = _counts(role, row)
            if player_id is None:
                reason = "invalid player id"
            elif seen[(player_id, row["yearID"], row["level"])] > 1:
                reason = "duplicate row"
            elif reason is None and level == "R":
                reason = f"unknown rookie league {league}"
            elif reason is None and level not in LADDER and level not in OFF_LADDER_LEAGUES.values():
                reason = f"unknown level {level}"
            age = None if reason else _age(season, row["age"], row["birthDate"])
            reason = reason or (None if age else "missing age") or _problem(role, counts)
            if reason:
                rejected.append({"role": role, "player_id": row["playerID"] if player_id is None else player_id,
                                 "season": season,
                                 "level": level, "league": league, "reason": reason})
                continue
            clubs = int(row["clubs"]) if row["clubs"] else None
            kept.append(dict(player_id=player_id, season=season, level=level, league=league,
                             age=age[0], role=role, counts=counts, position=row["position"], clubs=clubs,
                             level_known=_level_known(source_level, season, clubs), age_basis=age[1],
                             verified=row["verified"] == "1",
                             reported_age=int(float(row["age"])) if row["age"] else None))
    # Primary role: the larger of the player's whole-season batting and pitching workloads, same rows, same cutoff.
    workload: dict = defaultdict(lambda: {"hitter": 0, "pitcher": 0})
    for line in kept:
        workload[(line["player_id"], line["season"])][line["role"]] += line["counts"][VOLUME[line["role"]]]
    stints = []
    for line in kept:
        season_load = workload[(line["player_id"], line["season"])]
        pitcher_season = season_load["pitcher"] > season_load["hitter"]
        stints.append(Stint(**line, primary=(line["role"] == "pitcher") == pitcher_season))
    return stints, rejected, dropped
