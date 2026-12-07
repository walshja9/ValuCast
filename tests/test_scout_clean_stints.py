"""Stint table for the clean VC Scout model: every observed batting and pitching line, nothing repaired."""
import csv
from datetime import date

import pytest

from prospects.scout_clean.stints import LADDER, load_stints

KEYS = ["playerID", "yearID", "level", "league", "clubs", "age", "birthDate", "position", "verified"]
HIT_COLS = KEYS + ["plateAppearances", "atBats", "runs", "hits", "doubles", "triples", "homeRuns", "rbi",
                   "stolenBases", "caughtStealing", "baseOnBalls", "strikeOuts", "hitByPitch", "sacFlies",
                   "sacBunts", "gamesPlayed"]
PIT_COLS = KEYS + ["outs", "battersFaced", "wins", "losses", "saves", "holds", "strikeOuts", "baseOnBalls", "hits",
                   "homeRuns", "earnedRuns", "runs", "hitBatsmen", "gamesPlayed", "gamesStarted"]


def hit(**changes):
    row = dict(playerID=1, yearID=2026, level="AA", league="TEX", clubs=1, age=22, birthDate="", position="CF",
               verified=1, plateAppearances=400, atBats=350, runs=50, hits=95, doubles=20, triples=3, homeRuns=12,
               rbi=50, stolenBases=10, caughtStealing=4, baseOnBalls=40, strikeOuts=90, hitByPitch=5, sacFlies=4,
               sacBunts=1, gamesPlayed=100)
    return {**row, **changes}


def small_hit(pa, **changes):
    """A short batting line whose counts add up to `pa`."""
    line = dict(plateAppearances=pa, atBats=pa - 2, hits=3, doubles=1, triples=0, homeRuns=0, baseOnBalls=2,
                strikeOuts=4, hitByPitch=0, sacFlies=0, sacBunts=0, stolenBases=0, caughtStealing=0)
    return hit(**{**line, **changes})


def pit(**changes):
    row = dict(playerID=2, yearID=2026, level="AA", league="TEX", clubs=1, age=23, birthDate="", position="P",
               verified=1, outs=300, battersFaced=420, wins=6, losses=5, saves=0, holds=0, strikeOuts=110,
               baseOnBalls=35, hits=90, homeRuns=9, earnedRuns=40, runs=45, hitBatsmen=4, gamesPlayed=20,
               gamesStarted=20)
    return {**row, **changes}


def source(tmp_path, hitters=(), pitchers=()):
    for name, cols, rows in (("hitting.csv", HIT_COLS, hitters), ("pitching.csv", PIT_COLS, pitchers)):
        with (tmp_path / name).open("w", newline="", encoding="utf8") as handle:
            writer = csv.DictWriter(handle, fieldnames=cols)
            writer.writeheader()
            writer.writerows(rows)
    return tmp_path


def only(stints, **want):
    found = [s for s in stints if all(getattr(s, k) == v for k, v in want.items())]
    assert len(found) == 1, (want, found)
    return found[0]


def test_a_stint_keeps_full_counts_age_level_and_league(tmp_path):
    stints, rejected, dropped = load_stints(source(tmp_path, [hit()], [pit()]))
    hitter, pitcher = only(stints, role="hitter"), only(stints, role="pitcher")
    assert (hitter.player_id, hitter.season, hitter.level, hitter.league, hitter.age, hitter.position) == (
        1, 2026, "AA", "TEX", 22, "CF")
    assert hitter.counts["plateAppearances"] == 400 and hitter.counts["strikeOuts"] == 90
    assert hitter.volume == 400 and hitter.verified
    assert (pitcher.volume, pitcher.counts["outs"]) == (420, 300)
    assert rejected == [] and not dropped


def test_two_levels_in_one_season_are_two_stints(tmp_path):
    stints, _, _ = load_stints(source(tmp_path, [hit(), small_hit(40, level="AAA", league="PCL")]))
    assert sorted((s.level, s.league, s.volume) for s in stints) == [("AA", "TEX", 400), ("AAA", "PCL", 40)]


# The source's position is the player's present position, not what he did that season.
def test_a_pitching_season_recorded_under_an_outfield_position_is_kept(tmp_path):
    """Trey Ball, 2017 Double-A: 24 starts and 569 batters faced, position OF, no batting."""
    stints, rejected, dropped = load_stints(source(
        tmp_path, pitchers=[pit(playerID=7, yearID=2017, position="OF", gamesPlayed=25, gamesStarted=24,
                                battersFaced=569, outs=372, strikeOuts=101, baseOnBalls=70, hits=146,
                                homeRuns=14, hitBatsmen=6)]))
    ball = only(stints, player_id=7)
    assert (ball.role, ball.volume, ball.primary) == ("pitcher", 569, True)
    assert rejected == [] and not dropped


def test_a_batting_season_recorded_under_a_pitcher_position_is_kept(tmp_path):
    stints, _, dropped = load_stints(source(tmp_path, [small_hit(112, playerID=8, yearID=2021, position="P")]))
    assert (only(stints, player_id=8).role, only(stints, player_id=8).primary) == ("hitter", True)
    assert not dropped


def test_primary_role_compares_the_whole_season_not_one_line(tmp_path):
    """Oscar Campos, 2019: 211 PA in Single-A, 13 PA in Triple-A and 17 batters faced. He is a hitter."""
    stints, _, _ = load_stints(source(
        tmp_path,
        [small_hit(211, playerID=9, yearID=2019, level="A", league="MID"),
         small_hit(13, playerID=9, yearID=2019, level="AAA", league="PCL")],
        [pit(playerID=9, yearID=2019, level="A", league="MID", position="C", outs=12, battersFaced=17,
             strikeOuts=2, baseOnBalls=2, hits=4, homeRuns=0, hitBatsmen=0, gamesPlayed=3, gamesStarted=0)]))
    assert only(stints, role="hitter", level="A").primary
    assert only(stints, role="hitter", level="AAA").primary
    assert not only(stints, role="pitcher").primary


def test_a_two_way_season_keeps_both_lines_and_marks_the_larger_workload_primary(tmp_path):
    stints, _, _ = load_stints(source(tmp_path, [small_hit(300, playerID=5)], [pit(playerID=5)]))
    assert (only(stints, role="pitcher").primary, only(stints, role="hitter").primary) == (True, False)
    assert only(stints, role="hitter").volume == 300


@pytest.mark.parametrize(("league", "label"), [
    ("DSL", "DSL"), ("VSL", "DSL"), ("ACL", "CPX"), ("FCL", "CPX"), ("AZL", "CPX"), ("GCL", "CPX"),
    ("APP", "R+"), ("PIO", "R+")])
def test_rookie_leagues_get_separate_ladder_labels_and_keep_their_league(tmp_path, league, label):
    stints, _, _ = load_stints(source(tmp_path, [hit(level="R", league=league, yearID=2018, age=18)]))
    assert [(s.level, s.league) for s in stints] == [(label, league)]
    assert LADDER.index(label) < LADDER.index("A-") < LADDER.index("A") < LADDER.index("MLB")


def test_unknown_rookie_league_is_rejected_and_listed(tmp_path):
    stints, rejected, _ = load_stints(source(tmp_path, [hit(level="R", league="ZZZ")]))
    assert stints == []
    assert [(r["player_id"], r["reason"]) for r in rejected] == [(1, "unknown rookie league ZZZ")]


def test_mexican_league_line_is_kept_but_sits_off_the_ladder(tmp_path):
    stints, rejected, dropped = load_stints(source(tmp_path, [hit(level="AAA", league="MEX", yearID=2019)]))
    assert [(s.level, s.league, s.on_ladder) for s in stints] == [("MEX", "MEX", False)]
    assert rejected == [] and not dropped


@pytest.mark.parametrize(("league", "season", "level"), [
    ("CAL", 2019, "A+"), ("CAL", 2022, "A"), ("CAR", 2019, "A+"), ("CAR", 2022, "A"),
    ("FSL", 2019, "A+"), ("FSL", 2022, "A"), ("MID", 2019, "A"), ("MID", 2022, "A+"),
    ("SAL", 2019, "A"), ("SAL", 2022, "A+"), ("NWL", 2019, "A-"), ("NWL", 2022, "A+")])
def test_level_comes_from_the_row_never_from_the_league_name(tmp_path, league, season, level):
    stints, _, _ = load_stints(source(tmp_path, [hit(level=level, league=league, yearID=season)]))
    assert [(s.league, s.season, s.level) for s in stints] == [(league, season, level)]


# Which league and level a line's volume can be assigned to.
@pytest.mark.parametrize(("changes", "league_known", "level_known"), [
    ({}, True, True),                                                    # one club
    ({"clubs": 2}, False, True),                                         # moved inside Double-A
    ({"level": "AAA", "league": "PCL", "yearID": 2019, "clubs": 2}, False, False),  # could include Mexico
    ({"level": "AAA", "league": "PCL", "yearID": 2022, "clubs": 2}, False, True),
    ({"level": "AAA", "league": "MEX", "yearID": 2019, "clubs": 2}, False, False),
    ({"level": "R", "league": "DSL", "clubs": 2}, False, False),         # could include a complex league
    ({"level": "R", "league": "DSL", "clubs": ""}, False, False),        # club count not recorded
    ({"level": "R", "league": "DSL", "clubs": 1}, True, True),
    ({"level": "A-", "league": "NYP", "yearID": 2018, "clubs": ""}, False, True),
    ({"league": ""}, False, True),                                       # one club, but no league named
])
def test_league_and_level_are_known_only_when_the_volume_can_be_assigned(tmp_path, changes, league_known, level_known):
    stint = load_stints(source(tmp_path, [hit(**changes)]))[0][0]
    assert (stint.league_known, stint.level_known) == (league_known, level_known)


@pytest.mark.parametrize(("born", "season", "reported", "age"), [
    ("2004-01-01", 2026, 22, 22 + (date(2026, 7, 1) - date(2026, 1, 1)).days / 365),
    ("1980-07-01", 2005, 25, 25.0),                      # a birthday on July 1 is a completed year
    ("1980-07-02", 2005, 24, 24 + 364 / 365),
    ("2004-02-29", 2026, 22, 22 + (date(2026, 7, 1) - date(2026, 3, 1)).days / 365),
])
def test_age_on_july_1_counts_completed_birthdays_by_the_calendar(tmp_path, born, season, reported, age):
    stint = load_stints(source(tmp_path, [hit(birthDate=born, age=reported, yearID=season)]))[0][0]
    assert stint.age == pytest.approx(age, abs=1e-12)
    assert int(stint.age) == reported and stint.age_basis == "birth date"


def test_without_a_birth_date_the_reported_whole_year_age_is_kept_and_marked(tmp_path):
    stint = load_stints(source(tmp_path, [hit(birthDate="", age=22)]))[0][0]
    assert (stint.age, stint.age_basis) == (22, "reported")


def test_a_birth_date_more_than_a_year_from_the_reported_age_is_marked_disputed(tmp_path):
    stint = load_stints(source(tmp_path, [hit(birthDate="2001-01-01", age=22)]))[0][0]
    assert (stint.age, stint.age_basis) == (22, "disputed")


def test_no_age_and_no_birth_date_is_rejected_and_listed(tmp_path):
    stints, rejected, _ = load_stints(source(tmp_path, [hit(age="")]))
    assert stints == []
    assert rejected == [{"role": "hitter", "player_id": 1, "season": 2026, "level": "AA", "league": "TEX",
                         "reason": "missing age"}]


@pytest.mark.parametrize(("role", "changes", "reason"), [
    ("hitter", {"hits": 351}, "more hits than at-bats"),
    ("hitter", {"plateAppearances": 380}, "plate appearances below at-bats plus walks, hit by pitch and sacrifices"),
    ("hitter", {"doubles": 90}, "more extra-base hits than hits"),
    ("hitter", {"strikeOuts": 351}, "more strikeouts than at-bats"),
    ("hitter", {"hits": 200, "strikeOuts": 200}, "more hits plus strikeouts than at-bats"),
    ("hitter", {"strikeOuts": ""}, "missing count strikeOuts"),
    ("hitter", {"baseOnBalls": -1}, "invalid count baseOnBalls"),
    ("hitter", {"strikeOuts": 90.5}, "invalid count strikeOuts"),
    ("pitcher", {"battersFaced": 200}, "batters faced below strikeouts, walks, hits and hit batters"),
    ("pitcher", {"gamesStarted": 21}, "more starts than games"),
    ("pitcher", {"gamesPlayed": 0, "gamesStarted": 0}, "batters faced without a game"),
    ("pitcher", {"homeRuns": 7, "hits": 5}, "more home runs than hits"),
])
def test_missing_or_impossible_counts_are_rejected_and_listed(tmp_path, role, changes, reason):
    rows = {"hitters": [hit(**changes)]} if role == "hitter" else {"pitchers": [pit(**changes)]}
    stints, rejected, _ = load_stints(source(tmp_path, **rows))
    assert stints == []
    assert [r["reason"] for r in rejected] == [reason]


def test_a_blank_count_never_becomes_a_zero_rate(tmp_path):
    stints, rejected, _ = load_stints(source(tmp_path, [hit(strikeOuts="")]))
    assert stints == [] and len(rejected) == 1


def test_a_missing_count_the_model_does_not_use_is_left_missing(tmp_path):
    stint = load_stints(source(tmp_path, [hit(rbi="")]))[0][0]
    assert "rbi" not in stint.counts


def test_duplicate_rows_for_one_player_season_and_level_are_rejected(tmp_path):
    stints, rejected, _ = load_stints(source(tmp_path, [hit(), hit(league="EAS"), hit(playerID=3)]))
    assert [s.player_id for s in stints] == [3]
    assert [r["reason"] for r in rejected] == ["duplicate row", "duplicate row"]


def test_the_same_player_id_written_two_ways_is_still_a_duplicate(tmp_path):
    stints, rejected, _ = load_stints(source(tmp_path, [hit(playerID="007"), hit(playerID="7")]))
    assert stints == []
    assert [(r["player_id"], r["reason"]) for r in rejected] == [(7, "duplicate row"), (7, "duplicate row")]


@pytest.mark.parametrize("player_id", ["abc", "0", "-5", ""])
def test_a_player_id_that_is_not_a_positive_whole_number_is_rejected(tmp_path, player_id):
    stints, rejected, _ = load_stints(source(tmp_path, [hit(playerID=player_id)]))
    assert stints == []
    assert [(r["player_id"], r["reason"]) for r in rejected] == [(player_id, "invalid player id")]


NOTHING = dict(atBats=0, hits=0, doubles=0, baseOnBalls=0, strikeOuts=0, runs=0, rbi=0)


def test_rows_with_no_recorded_events_are_not_stints(tmp_path):
    stints, rejected, dropped = load_stints(source(
        tmp_path, [small_hit(0, **NOTHING)], [pit(battersFaced=0, outs=0, strikeOuts=0, baseOnBalls=0, hits=0,
                                                 homeRuns=0, hitBatsmen=0, earnedRuns=0, runs=0)]))
    assert stints == [] and rejected == []
    assert dropped == {"no playing time": 2}


def test_a_runner_who_never_batted_keeps_his_steal_attempts(tmp_path):
    """Robbie Garvey, 2015 Double-A: 24 games, no plate appearances, 11 steals, caught 7 times."""
    stints, rejected, dropped = load_stints(source(tmp_path, [small_hit(
        0, **{**NOTHING, "runs": 9}, playerID=11, yearID=2015, stolenBases=11, caughtStealing=7, gamesPlayed=24)]))
    garvey = only(stints, player_id=11)
    assert (garvey.volume, garvey.counts["stolenBases"], garvey.counts["caughtStealing"]) == (0, 11, 7)
    assert garvey.primary and rejected == [] and not dropped


def test_through_season_gives_the_table_as_of_that_season_end(tmp_path):
    rows = [hit(yearID=year) for year in (2004, 2018, 2019, 2021)]
    src = source(tmp_path, rows)
    assert sorted(s.season for s in load_stints(src, through_season=2019)[0]) == [2018, 2019]
    assert sorted(s.season for s in load_stints(src)[0]) == [2018, 2019, 2021]


def test_a_malformed_later_season_cannot_break_or_change_an_earlier_read(tmp_path):
    src = source(tmp_path, [small_hit(300, playerID=5, yearID=2019)],
                 [pit(playerID=5, yearID=2019, battersFaced=100, strikeOuts=20, baseOnBalls=10, hits=25,
                      hitBatsmen=1, homeRuns=2, outs=70, gamesPlayed=10, gamesStarted=0),
                  pit(playerID=5, yearID=2021, battersFaced="not a number")])
    stints, rejected, _ = load_stints(src, through_season=2019)
    assert only(stints, role="hitter").primary and rejected == []


def test_starter_share_is_games_started_over_games(tmp_path):
    stints, _, _ = load_stints(source(tmp_path, pitchers=[pit(gamesPlayed=20, gamesStarted=5)]))
    assert stints[0].starter_share == 0.25


def test_counts_from_a_source_that_cannot_show_missing_fields_are_marked_unverified(tmp_path):
    assert not load_stints(source(tmp_path, [hit(verified=0)]))[0][0].verified


def test_the_sources_whole_year_age_is_kept_beside_the_birth_date_age(tmp_path):
    """The interim formula is registered on the source's reported age, which can sit a year from the July 1 age."""
    born = load_stints(source(tmp_path, [hit(birthDate="2003-10-15", age=23)]))[0][0]
    assert (int(born.age), born.age_basis, born.reported_age) == (22, "birth date", 23)
    assert load_stints(source(tmp_path, [hit(birthDate="2003-10-15", age="")]))[0][0].reported_age is None
