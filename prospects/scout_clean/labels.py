"""Career outcomes: what a forecast is scored against.

    established        a season of 300 PA, or 50 innings
    regular, rotation  a season of 450 PA, or 120 innings
    star               that volume with OPS at least 110% of the season's MLB mean, or ERA at most 90% of it

A player is judged in whichever role he holds: his batting line and his pitching
line are each measured, and the better tier stands. The 2020 season had 60 games
of 162, so its workload thresholds are scaled and rounded up to the first whole
plate appearance or out that meets "at least". Only the workload scales; the
star benchmark is always that season's own MLB mean: every batting line for OPS
and every pitching line for ERA, whoever the player is. The comparison is exact
arithmetic, so a line sitting on the threshold counts.

The same rule decides whether a player was already established before a
forecast and what he went on to do after it.

A "no" needs evidence. A season counts as on file only when its MLB record is
whole: at least 300 batting and 300 pitching lines, a full season's plate
appearances (175,000 for 162 games, scaled for 2020; the real seasons have
179,566 or more on that scale), every batting event met by a pitching one
(plate appearances and batters faced, hits, home runs, walks, strikeouts, hit
batters), and every count the labels use equal to the season's saved final
totals, kept from an independent pull (`write_final_totals`, loaded only under
their SHA-256). A balanced season with one player missing fails only that last
check. Every real season from 2005 to 2025 passes all four. Asking about a season
that is not on file stops the run, and "not yet established" needs every season
from 2005, where the table starts. So does an MLB line the stint table rejected,
an unverified MLB line (the older export wrote 0 for a missing count), or a
pitching line with no earned runs. A season before 2005 is not seen at all.

A scored run grades only the players it forecast, only in their window: `careers`
takes `players` and `window`. League totals and the star benchmark still come
from every MLB line, and a player is graded in both roles.

This module reads MLB lines. Running it on real data is reading career results.
"""
from __future__ import annotations

import csv
import hashlib
from collections import Counter, defaultdict
from fractions import Fraction
from math import ceil
from pathlib import Path

from prospects.scout_clean.stints import FIRST_SEASON

FULL_SEASON = {"established": {"hitter": 300, "pitcher": 150}, "regular": {"hitter": 450, "pitcher": 360}}  # PA; outs
GAMES = {2020: 60}
STAR_OPS, STAR_ERA = Fraction(11, 10), Fraction(9, 10)
MIN_LINES = 300  # batting and pitching lines a season needs before its record counts as whole
MIN_PA = 175_000  # plate appearances in a 162-game season before its record counts as whole; real ones 179,566+
BALANCE = (("plateAppearances", "battersFaced"), ("hits", "hits"), ("homeRuns", "homeRuns"),
           ("baseOnBalls", "baseOnBalls"), ("strikeOuts", "strikeOuts"), ("hitByPitch", "hitBatsmen"))
FINAL_COUNTS = {  # every count the labels read, checked against the saved final totals
    "hitter": ("plateAppearances", "atBats", "hits", "doubles", "triples", "homeRuns", "baseOnBalls", "hitByPitch",
               "sacFlies", "strikeOuts"),
    "pitcher": ("outs", "earnedRuns", "battersFaced", "hits", "homeRuns", "baseOnBalls", "strikeOuts", "hitBatsmen")}


def workload_needed(kind: str, role: str, season: int) -> int:
    """Whole plate appearances (hitters) or outs (pitchers) needed that season."""
    return ceil(FULL_SEASON[kind][role] * GAMES.get(season, 162) / 162)


def _ops(c: dict) -> Fraction | None:
    on_base = c["atBats"] + c["baseOnBalls"] + c["hitByPitch"] + c["sacFlies"]
    if on_base <= 0 or c["atBats"] <= 0:
        return None
    return (Fraction(c["hits"] + c["baseOnBalls"] + c["hitByPitch"], on_base)
            + Fraction(c["hits"] + c["doubles"] + 2 * c["triples"] + 3 * c["homeRuns"], c["atBats"]))


def _era(c: dict) -> Fraction | None:
    return Fraction(27 * c["earnedRuns"], c["outs"]) if c["outs"] > 0 else None


def _mlb_lines(stints) -> list:
    lines = [stint for stint in stints if stint.level == "MLB"]
    for stint in lines:
        if not stint.verified:
            raise ValueError(f"unverified MLB line: player {stint.player_id}, {stint.season}")
        if stint.role == "pitcher" and "earnedRuns" not in stint.counts:
            raise ValueError(f"MLB pitching line without earned runs: player {stint.player_id}, {stint.season}")
    return lines


def mlb_benchmarks(stints) -> dict:
    """(role, season) -> the MLB mean OPS (batting lines) or ERA (pitching lines), from every MLB line."""
    totals: dict = defaultdict(lambda: defaultdict(int))
    for stint in _mlb_lines(stints):
        for name, value in stint.counts.items():
            totals[(stint.role, stint.season)][name] += value
    return {key: (_ops(counts) if key[0] == "hitter" else _era(counts)) for key, counts in totals.items()}


def mlb_totals(stints) -> dict:
    """(season, role) -> the season's MLB total of each count in FINAL_COUNTS."""
    totals: dict = {}
    for stint in stints:
        if stint.level == "MLB":
            side = totals.setdefault((stint.season, stint.role), dict.fromkeys(FINAL_COUNTS[stint.role], 0))
            for count in side:
                side[count] += stint.counts.get(count, 0)
    return totals


def write_final_totals(path, totals) -> str:
    """Save the final totals once; return the file's SHA-256. An existing file is never replaced."""
    rows = [["season", "role", "count", "total"]] + [
        [season, role, count, value] for (season, role), side in sorted(totals.items()) for count, value in side.items()]
    body = "".join(",".join(map(str, row)) + "\n" for row in rows).encode("utf8")
    with open(path, "xb") as handle:
        handle.write(body)
    return hashlib.sha256(body).hexdigest()


def load_final_totals(path, sha256: str) -> dict:
    """The saved final totals, only if the file's SHA-256 is exactly the one given."""
    body = Path(path).read_bytes()
    found = hashlib.sha256(body).hexdigest()
    if found != sha256:
        raise ValueError(f"{path}: SHA-256 {found}, expected {sha256}")
    totals: dict = {}
    for row in csv.DictReader(body.decode("utf8").splitlines()):
        totals.setdefault((int(row["season"]), row["role"]), {})[row["count"]] = int(row["total"])
    return totals


def complete_seasons(lines, final) -> set:
    """Seasons whose MLB record is whole: enough lines and volume, batting and pitching totals agree, and every
    count matches the saved final totals."""
    totals: dict = defaultdict(lambda: {"hitter": Counter(), "pitcher": Counter()})
    count: Counter = Counter()
    for stint in lines:
        totals[stint.season][stint.role].update(stint.counts)
        count[(stint.season, stint.role)] += 1
    final = final or {}
    return {season for season, side in totals.items()
            if min(count[(season, "hitter")], count[(season, "pitcher")]) >= MIN_LINES
            and side["hitter"]["plateAppearances"] >= ceil(MIN_PA * GAMES.get(season, 162) / 162)
            and all(side["hitter"][batting] == side["pitcher"][pitching] for batting, pitching in BALANCE)
            and all(side[role][name] == final.get((season, role), {}).get(name)
                    for role, names in FINAL_COUNTS.items() for name in names)}


class Careers:
    """Season tiers from the MLB lines on file, and which seasons those lines cover."""

    def __init__(self, tiers: dict, seasons):
        self.tiers = tiers  # (player id, season) -> 0 none, 1 established, 2 regular or rotation, 3 star
        self.seasons = frozenset(seasons)  # seasons whose MLB record is whole
        self.first: dict = {}  # player id -> his first established season
        for (player_id, season), tier in tiers.items():
            if tier >= 1:
                self.first[player_id] = min(season, self.first.get(player_id, season))

    def need(self, seasons) -> None:
        missing = [season for season in seasons if season not in self.seasons]
        if missing:
            raise ValueError(f"no complete MLB record for {missing}: those seasons are unknown, not a 'no'")


def careers(stints, rejected=(), final=None, players=None, window=None) -> Careers:
    """Tiers from the MLB lines in `stints`; `rejected` is the list `load_stints` returns beside them.

    final is the saved final totals; without them no season is on file. With players and window, only those
    players are graded, only in those seasons.
    """
    lost = [row for row in rejected if row["level"] == "MLB"]
    if lost:
        raise ValueError(f"{len(lost)} MLB lines were rejected by the stint table; their seasons cannot be judged")
    lines = _mlb_lines(stints)
    benchmarks = mlb_benchmarks(lines)
    tiers: dict = {}
    for stint in lines:
        role, season = stint.role, stint.season
        if (players is not None and stint.player_id not in players) or (window is not None and season not in window):
            continue
        volume = stint.counts["plateAppearances"] if role == "hitter" else stint.counts["outs"]
        tier = (volume >= workload_needed("established", role, season)) + (
            volume >= workload_needed("regular", role, season))
        mean = benchmarks[(role, season)]
        own = _ops(stint.counts) if role == "hitter" else _era(stint.counts)
        if tier == 2 and mean is not None and own is not None and (
                own >= STAR_OPS * mean if role == "hitter" else own <= STAR_ERA * mean):
            tier = 3
        key = (stint.player_id, season)
        tiers[key] = max(tiers.get(key, 0), tier)
    return Careers(tiers, complete_seasons(lines, final))


def established_through(player_id: int, season: int, known: Careers) -> bool:
    """Had he already had an established MLB season by the end of `season`?"""
    known.need(range(FIRST_SEASON, season + 1))
    return known.first.get(player_id, season + 1) <= season


def career_outcomes(player_id: int, class_season: int, window: int, known: Careers) -> tuple[bool, bool, bool]:
    """(established, regular or rotation, star) within `window` seasons after the class season."""
    seasons = range(class_season + 1, class_season + window + 1)
    known.need(seasons)
    best = max(known.tiers.get((player_id, season), 0) for season in seasons)
    return best >= 1, best >= 2, best >= 3
