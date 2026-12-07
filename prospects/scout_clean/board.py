"""Odds for the private board comparison: the frozen clean model as of one date (BOARD-2026-PLAN.md).

The forecasts come from `Study._forecast`, the step D forecaster, on records through the date and nothing
later. Careers are read once, as of the date, to train and to tell who is still a prospect. Nothing is
scored: no forecast here is ever judged against what happened after it.

The draft-year switch (DESIGN.md, 2026-12-06): a first-round pick in the class of his draft year takes the
pick, age and school type forecast instead (the draft-year test found the clean model worse for them).
The zero-game rule (DESIGN.md, 2026-12-07): PPI picks count as first round; a signed first-round or PPI pick
outside the class with no Class A or higher game, and with a known age and school type, takes the same forecast
in his draft year; any other signed pick with no Class A or higher game, first-rounders included, is listed
without a rank, in the draft year and then while under 26 on July 1.

Settings: the frozen rule recreates the classes of seven and six years earlier. For 2026 that is 2019 and
2020, and 2020 had no minor-league season, so the defaults stand.
"""
from __future__ import annotations

from prospects.scout_clean import draftyear
from prospects.scout_clean.context import RATES
from prospects.scout_clean.evaluate import DEFAULT, Study, _AsOf
from prospects.scout_clean.factors import FIT_LEVELS

SETTINGS = DEFAULT  # offset 0.5, penalty 10
HORIZON = 6  # the window that decided step D; DESIGN.md's grade
FIRST = ("1", "PPI")  # the first round, with the prospect-promotion picks made inside it
CLASS_A_UP = frozenset({*FIT_LEVELS, "MLB"})


def forecasts(stints, picks, rejected, judge, year: int, horizon: int = HORIZON, signed=frozenset()) -> tuple:
    """(the date's records, role -> clean Forecast, switched) for the class of `year`, from records through it.

    switched: player id -> the pick, age and school type odds, for this year's first-round and PPI picks in the
    class, and for signed ones outside it with no Class A or higher game since the draft whose age and school type
    are known (the zero-game rule; not, say, a 26-year-old who has pitched at Triple-A). They replace his clean odds, or
    are his only odds. signed: (player id, draft year) pairs with a signing on record.
    """
    if horizon != draftyear.WINDOW:
        raise ValueError("the draft-year switch was tested on six-season odds only")
    known = [s for s in stints if s.season <= year]
    date = _AsOf(known, picks, year, judge(known, [row for row in rejected if int(row["season"]) <= year]))
    made = {role: Study._forecast(date, role, "clean", horizon, *SETTINGS) for role in RATES}
    members = {pid for f in made.values() for pid in f.odds}
    played = {s.player_id for s in known if s.season == year and s.level in CLASS_A_UP}  # since a draft this year
    drafted = {pid: pick for pid, own in picks.items() for pick in own if pick.year == year and pick.round in FIRST
               and (pid in members or ((pid, year) in signed and pid not in played
                                       and pick.age is not None and pick.high_school is not None))}
    if not drafted:
        return date, made, {}
    comparator = draftyear.Comparator(picks, known, date.known, year, False)
    return date, made, {pid: comparator.odds(pick) for pid, pick in drafted.items()}


def unranked(stints, switched, picks, signed, year: int) -> dict:
    """Player id -> pick, for signed picks with no switch and no Class A or higher game since the draft: listed
    without a rank in the draft year, and after it while under 26 on July 1 (DESIGN.md, 2026-12-07). An unknown
    age after the draft year is not under 26. A class member always has such a game this year, so he never
    appears."""
    reached = {(s.player_id, s.season) for s in stints if s.level in CLASS_A_UP}
    return {pid: pick for pid, own in picks.items() for pick in own
            if pick.year <= year and (pid, pick.year) in signed and pid not in switched
            and (pick.year == year or (pick.age is not None and pick.age + (year - pick.year) < 26))
            and not any((pid, season) in reached for season in range(pick.year, year + 1))}


def games_note(stints, player_id: int, seasons) -> str:
    """What the card says about his pro games in those seasons (since his draft), from the stint table."""
    levels = {s.level for s in stints if s.player_id == player_id and s.season in seasons}
    if levels & CLASS_A_UP:
        return "Class A or above"
    return "rookie ball only" if levels else "no pro games recorded"


def grade(odds) -> float:
    """100 x the plain average of the three odds (DESIGN.md)."""
    return 100 * sum(odds) / 3
