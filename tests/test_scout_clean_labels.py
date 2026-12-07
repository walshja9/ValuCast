"""Career outcomes for the clean VC Scout model: established, regular or rotation, star."""
from dataclasses import replace
from fractions import Fraction
from math import ceil

import pytest

from prospects.scout_clean.labels import (FINAL_COUNTS, MIN_LINES, MIN_PA, Careers, career_outcomes, careers,
                                          established_through, load_final_totals, mlb_benchmarks, mlb_totals,
                                          workload_needed, write_final_totals)
from prospects.scout_clean.stints import Stint

ON_FILE = range(2005, 2026)


def bat(player_id, season, pa, ops_parts=(80, 15, 2, 10, 30, 3, 3), level="MLB", primary=True):
    """A batting line with `pa` plate appearances; ops_parts = hits, doubles, triples, HR, BB, HBP, SF per 300 PA."""
    scale = pa / 300
    hits, doubles, triples, homers, walks, hbp, sf = (round(x * scale) for x in ops_parts)
    counts = dict(plateAppearances=pa, atBats=pa - walks - hbp - sf, hits=hits, doubles=doubles, triples=triples,
                  homeRuns=homers, baseOnBalls=walks, hitByPitch=hbp, sacFlies=sf, sacBunts=0, strikeOuts=0,
                  stolenBases=0, caughtStealing=0)
    return Stint(player_id, season, level, "AL" if level == "MLB" else "INT", 25.0, "hitter", counts, primary=primary)


def pitch(player_id, season, outs, earned_runs=None, level="MLB", primary=True):
    counts = dict(outs=outs, battersFaced=outs + outs // 3, strikeOuts=0, baseOnBalls=0, hits=0, homeRuns=0,
                  hitBatsmen=0, gamesPlayed=30, gamesStarted=30,
                  earnedRuns=round(outs / 27 * 4.5) if earned_runs is None else earned_runs)
    return Stint(player_id, season, level, "AL" if level == "MLB" else "INT", 25.0, "pitcher", counts,
                 primary=primary)


def full_season(season, lines=MIN_LINES, scale=150):
    """A complete made-up MLB season: `lines` batting and pitching lines, every batting event met by a pitching one.

    At the default scale each line has 600 plate appearances, so 300 lines a side are a full season's volume.
    """
    batting = {k: v * scale for k, v in dict(plateAppearances=4, atBats=3, hits=1, doubles=0, triples=0, homeRuns=0,
                                             baseOnBalls=1, hitByPitch=0, sacFlies=0, sacBunts=0, strikeOuts=1,
                                             stolenBases=0, caughtStealing=0).items()}
    pitching = {k: v * scale for k, v in dict(outs=2, battersFaced=4, strikeOuts=1, baseOnBalls=1, hits=1, homeRuns=0,
                                              hitBatsmen=0, gamesPlayed=1, gamesStarted=0, earnedRuns=0).items()}
    return ([Stint(80000 + i, season, "MLB", "AL", 27.0, "hitter", dict(batting)) for i in range(lines)]
            + [Stint(90000 + i, season, "MLB", "AL", 27.0, "pitcher", dict(pitching)) for i in range(lines)])


def pitching_side(line):
    """The pitching that a batting line faced, by a made-up pitcher, so the season still balances."""
    c = line.counts
    counts = dict(outs=c["atBats"] - c["hits"], battersFaced=c["plateAppearances"], strikeOuts=c["strikeOuts"],
                  baseOnBalls=c["baseOnBalls"], hits=c["hits"], homeRuns=c["homeRuns"], hitBatsmen=c["hitByPitch"],
                  gamesPlayed=30, gamesStarted=0, earnedRuns=0)
    return Stint(line.player_id + 70000, line.season, "MLB", "AL", 27.0, "pitcher", counts)


def on_file(lines):
    """The seasons on file when the saved final totals are those of these same lines: the other rules alone."""
    return careers(lines, final=mlb_totals(lines)).seasons


def walks(player_id, season, pa):
    """A batting line of nothing but walks, and the pitching side that issued them."""
    batting = dict(plateAppearances=pa, atBats=0, hits=0, doubles=0, triples=0, homeRuns=0, baseOnBalls=pa,
                   hitByPitch=0, sacFlies=0, sacBunts=0, strikeOuts=0, stolenBases=0, caughtStealing=0)
    pitching = dict(outs=0, battersFaced=pa, strikeOuts=0, baseOnBalls=pa, hits=0, homeRuns=0, hitBatsmen=0,
                    gamesPlayed=1, gamesStarted=0, earnedRuns=0)
    return [Stint(player_id, season, "MLB", "AL", 27.0, "hitter", batting),
            Stint(player_id + 70000, season, "MLB", "AL", 27.0, "pitcher", pitching)]


def singles(player_id, at_bats, hits):
    """Singles and outs only, so OPS is exactly twice hits over at-bats."""
    counts = dict(plateAppearances=at_bats, atBats=at_bats, hits=hits, doubles=0, triples=0, homeRuns=0,
                  baseOnBalls=0, hitByPitch=0, sacFlies=0, sacBunts=0, strikeOuts=0, stolenBases=0, caughtStealing=0)
    return Stint(player_id, 2019, "MLB", "AL", 25.0, "hitter", counts)


@pytest.mark.parametrize(("kind", "role", "season", "needed"), [
    ("established", "hitter", 2019, 300), ("regular", "hitter", 2019, 450),
    ("established", "pitcher", 2019, 150), ("regular", "pitcher", 2019, 360),   # 50 and 120 innings, in outs
    ("established", "hitter", 2020, 112), ("regular", "hitter", 2020, 167),     # 60 of 162 games, rounded up
    ("established", "pitcher", 2020, 56), ("regular", "pitcher", 2020, 134),
    ("established", "hitter", 2021, 300)])
def test_workload_needed_is_whole_plate_appearances_or_outs_scaled_for_the_short_season(kind, role, season, needed):
    assert workload_needed(kind, role, season) == needed


@pytest.mark.parametrize(("line", "tier"), [
    (bat(1, 2019, 299), 0), (bat(1, 2019, 300), 1), (bat(1, 2019, 449), 1), (bat(1, 2019, 450), 2),
    (bat(1, 2020, 111), 0), (bat(1, 2020, 112), 1), (bat(1, 2020, 166), 1), (bat(1, 2020, 167), 2),
    (pitch(1, 2019, 149), 0), (pitch(1, 2019, 150), 1), (pitch(1, 2019, 359), 1), (pitch(1, 2019, 360), 2),
    (pitch(1, 2020, 55), 0), (pitch(1, 2020, 56), 1), (pitch(1, 2020, 133), 1), (pitch(1, 2020, 134), 2)])
def test_each_boundary_fails_one_short_and_passes_at_the_threshold(line, tier):
    """League-average lines, so none is a star."""
    league = [bat(900 + i, line.season, 600) for i in range(5)] + [pitch(950 + i, line.season, 540) for i in range(5)]
    assert careers(league + [line]).tiers[(1, line.season)] == tier


def test_star_is_regular_volume_at_ten_percent_better_than_that_seasons_mlb_mean():
    league = [bat(900 + i, 2019, 600) for i in range(20)] + [pitch(950 + i, 2019, 540) for i in range(20)]
    means = mlb_benchmarks(league)
    slugger = bat(1, 2019, 450, ops_parts=(100, 25, 2, 25, 40, 3, 3))
    short = bat(2, 2019, 449, ops_parts=(100, 25, 2, 25, 40, 3, 3))
    ace = pitch(3, 2019, 360, earned_runs=round(360 / 27 * means[("pitcher", 2019)] * 0.89))
    nearly = pitch(4, 2019, 360, earned_runs=round(360 / 27 * means[("pitcher", 2019)] * 0.95))
    tiers = careers(league + [slugger, short, ace, nearly]).tiers
    assert (tiers[(1, 2019)], tiers[(2, 2019)], tiers[(3, 2019)], tiers[(4, 2019)]) == (3, 1, 3, 2)


def test_the_star_thresholds_include_exact_equality():
    """.440 in a .400 league is exactly 110% of it, and 2.70 against 3.00 is exactly 90%. Each player is in his league's mean."""
    league = [singles(900, 1000, 191), pitch(950, 2019, 540, earned_runs=64)]
    at_the_line = league + [singles(1, 450, 99), pitch(2, 2019, 360, earned_runs=36)]
    assert mlb_benchmarks(at_the_line) == {("hitter", 2019): Fraction(2, 5), ("pitcher", 2019): Fraction(3)}
    tiers = careers(at_the_line).tiers
    assert (tiers[(1, 2019)], tiers[(2, 2019)]) == (3, 3)
    one_short = careers(league + [singles(1, 450, 98), pitch(2, 2019, 360, earned_runs=37)]).tiers
    assert (one_short[(1, 2019)], one_short[(2, 2019)]) == (2, 2)


def test_the_mlb_mean_counts_every_line_whatever_the_players_main_role():
    """Pitchers bat too. Their lines are part of the season's MLB mean, like everyone else's."""
    regulars = [bat(900 + i, 2019, 600) for i in range(10)]
    pitchers_batting = [bat(950 + i, 2019, 60, ops_parts=(30, 3, 0, 0, 10, 0, 0), primary=False) for i in range(10)]
    position_player_pitching = pitch(900, 2019, 27, earned_runs=27, primary=False)
    staff = [pitch(950 + i, 2019, 540) for i in range(10)]
    means = mlb_benchmarks(regulars + pitchers_batting + staff + [position_player_pitching])
    assert means[("hitter", 2019)] < mlb_benchmarks(regulars)[("hitter", 2019)]
    assert means[("pitcher", 2019)] > mlb_benchmarks(staff)[("pitcher", 2019)]


def test_a_pitching_line_without_earned_runs_stops_the_build():
    """Its outs would count in the league ERA with no runs beside them."""
    line = pitch(1, 2019, 360)
    del line.counts["earnedRuns"]
    with pytest.raises(ValueError, match="earned runs"):
        careers([bat(900, 2019, 600), pitch(950, 2019, 540), line])


def test_a_rejected_mlb_line_stops_the_build():
    """A line the stint table threw out is a season nobody can vouch for. A rejected minor-league line is not."""
    league = [bat(900, 2019, 600), pitch(950, 2019, 540)]
    careers(league, rejected=[{"player_id": 7, "season": 2019, "level": "AA", "reason": "missing age"}])
    with pytest.raises(ValueError, match="rejected"):
        careers(league, rejected=[{"player_id": 7, "season": 2019, "level": "MLB", "reason": "missing age"}])


def test_a_one_pass_iterator_gives_the_same_tiers_as_a_list():
    lines = [bat(900, 2019, 600), pitch(950, 2019, 540), bat(1, 2019, 450), pitch(2, 2019, 360)]
    assert careers(iter(lines)).tiers == careers(lines).tiers
    assert careers(iter(lines)).tiers[(1, 2019)] == 2


def test_the_star_benchmark_is_that_seasons_own_mlb_mean():
    low = [bat(900 + i, 2014, 600, ops_parts=(70, 12, 1, 6, 24, 2, 3)) for i in range(20)]
    high = [bat(900 + i, 2019, 600, ops_parts=(85, 18, 2, 14, 32, 3, 3)) for i in range(20)]
    same_line = dict(ops_parts=(84, 17, 2, 12, 31, 3, 3))
    tiers = careers(low + high + [bat(1, 2014, 500, **same_line), bat(1, 2019, 500, **same_line)]).tiers
    assert (tiers[(1, 2014)], tiers[(1, 2019)]) == (3, 2)


def test_minor_league_lines_never_count():
    assert (1, 2019) not in careers([bat(1, 2019, 600, level="AAA")]).tiers


def test_a_player_is_judged_in_whichever_role_he_holds():
    """A hitting prospect who becomes a pitcher is established once he throws 50 innings."""
    tiers = careers([bat(900, 2019, 600), pitch(950, 2019, 540), bat(1, 2019, 20), pitch(1, 2019, 150)]).tiers
    assert tiers[(1, 2019)] == 1


def test_a_season_is_on_file_only_with_enough_lines_a_side_and_every_batting_event_met_by_a_pitching_one():
    whole = full_season(2019)
    assert on_file(whole) == {2019}
    regular = bat(1, 2019, 450)
    assert on_file([regular, pitching_side(regular)]) == set()   # one line a side is not a season
    assert on_file(full_season(2019, MIN_LINES - 1)) == set()
    assert on_file(whole[1:]) == set()                           # one batting line missing
    assert on_file(whole[:-1]) == set()                          # one pitching line missing
    assert on_file(whole + [regular]) == set()                   # a batting line nobody pitched to
    assert on_file(whole + [regular, pitching_side(regular)]) == {2019}
    assert on_file(whole + full_season(2018)[1:]) == {2019}      # each season stands on its own


def test_a_season_missing_one_player_is_unknown_though_it_still_balances_and_clears_the_floors():
    """Sol's case: 301 lines a side and 180,600 plate appearances; a 600-PA hitter and the pitching he faced go
    missing. The 300 lines a side and 180,000 plate appearances left pass every other rule."""
    whole = full_season(2019, MIN_LINES + 1)
    saved = mlb_totals(whole)
    gone = whole[1:MIN_LINES + 1] + whole[MIN_LINES + 2:]
    assert on_file(gone) == {2019}                                       # balance and floors alone pass it
    assert careers(whole, final=saved).tiers[(80000, 2019)] == 2
    assert careers(gone, final=saved).seasons == set()
    with pytest.raises(ValueError, match="2019"):
        career_outcomes(80000, 2018, 1, careers(gone, final=saved))      # not turned into a "never established"


def test_without_saved_final_totals_no_season_is_on_file():
    assert careers(full_season(2019)).seasons == set()
    assert careers(full_season(2019), final=mlb_totals(full_season(2018))).seasons == set()


def test_the_saved_totals_cover_every_count_the_labels_read():
    """Workload, OPS, ERA and the balance: plate appearances, outs and every part of the two rates."""
    assert set(FINAL_COUNTS["hitter"]) == {"plateAppearances", "atBats", "hits", "doubles", "triples", "homeRuns",
                                           "baseOnBalls", "hitByPitch", "sacFlies", "strikeOuts"}
    assert set(FINAL_COUNTS["pitcher"]) == {"outs", "earnedRuns", "battersFaced", "hits", "homeRuns", "baseOnBalls",
                                            "strikeOuts", "hitBatsmen"}


@pytest.mark.parametrize(("role", "count"), [(role, count) for role, counts in FINAL_COUNTS.items() for count in counts])
def test_every_saved_total_must_match(role, count):
    whole = full_season(2019)
    saved = mlb_totals(whole)
    saved[(2019, role)][count] += 1
    assert careers(whole, final=saved).seasons == set()


def test_the_saved_final_totals_load_only_under_their_full_hash(tmp_path):
    totals = mlb_totals(full_season(2018) + full_season(2019))
    digest = write_final_totals(tmp_path / "totals.csv", totals)
    assert len(digest) == 64 and load_final_totals(tmp_path / "totals.csv", digest) == totals
    with pytest.raises(ValueError, match="SHA-256"):
        load_final_totals(tmp_path / "totals.csv", digest[:-1] + ("0" if digest[-1] != "0" else "1"))
    with pytest.raises(FileExistsError):
        write_final_totals(tmp_path / "totals.csv", totals)


def test_only_the_players_and_seasons_asked_for_are_graded_in_either_role_against_the_whole_league():
    """A hitter who turns pitcher is credited for his pitching; the benchmark still comes from every MLB line."""
    league = full_season(2018) + full_season(2019)
    star = singles(1, 450, 250)   # OPS 1.111 against a league near .833; alone he would be his own mean
    others = [bat(2, 2019, 600), bat(3, 2018, 600)]
    lines = league + [pitch(1, 2018, 150), star, pitching_side(star)] + [x for o in others for x in (o, pitching_side(o))]
    everyone = careers(lines, final=mlb_totals(lines))
    asked = careers(lines, final=mlb_totals(lines), players={1}, window=range(2018, 2019))
    assert asked.tiers == {(1, 2018): 1} and asked.seasons == everyone.seasons
    assert careers(lines, final=mlb_totals(lines), players={1}, window=range(2019, 2020)).tiers == {
        (1, 2019): everyone.tiers[(1, 2019)]} == {(1, 2019): 3}


def test_a_balanced_season_short_of_a_full_seasons_plate_appearances_is_not_on_file():
    """A pull taken part way through a season balances too; its volume gives it away. 2020 is scaled to 60 games."""
    needed = ceil(MIN_PA * 60 / 162)
    small = full_season(2020, scale=1)                                   # 1,200 plate appearances
    assert on_file(small + walks(1, 2020, needed - 1200)) == {2020}
    assert on_file(small + walks(1, 2020, needed - 1201)) == set()
    assert on_file(full_season(2019, scale=1)) == set()


def test_an_unverified_mlb_line_stops_the_run():
    """The older export wrote 0 for a missing count, so its MLB lines can neither say 'no' nor set a benchmark."""
    with pytest.raises(ValueError, match="unverified"):
        careers([replace(pitch(1, 2019, 360), verified=False)])
    with pytest.raises(ValueError, match="unverified"):
        careers([replace(bat(1, 2019, 300), verified=False)])
    assert careers([replace(bat(1, 2019, 300, level="AA"), verified=False)]).tiers == {}


@pytest.mark.parametrize("count", ["plateAppearances", "hits", "homeRuns", "baseOnBalls", "strikeOuts", "hitByPitch"])
def test_a_season_off_by_one_in_any_balanced_count_is_not_on_file(count):
    whole = full_season(2019)
    whole[0].counts[count] += 1
    assert on_file(whole) == set()


def test_outcomes_cover_exactly_the_seasons_after_the_class_season_up_to_the_window():
    known = Careers({(1, 2013): 2, (2, 2014): 1, (3, 2019): 2, (4, 2020): 3, (5, 2015): 3}, ON_FILE)
    assert career_outcomes(1, 2013, 6, known) == (False, False, False)   # the class season itself is not the future
    assert career_outcomes(2, 2013, 6, known) == (True, False, False)
    assert career_outcomes(3, 2013, 6, known) == (True, True, False)     # the sixth season counts
    assert career_outcomes(4, 2013, 6, known) == (False, False, False)   # the seventh does not
    assert career_outcomes(3, 2013, 4, known) == (False, False, False)   # a four-season window ends in 2017
    assert career_outcomes(5, 2013, 6, known) == (True, True, True)


def test_a_window_that_runs_past_the_seasons_on_file_is_unknown_not_a_failure():
    known = Careers({(1, 2014): 1}, range(2005, 2020))
    assert career_outcomes(2, 2013, 6, known) == (False, False, False)   # 2014 to 2019 are all on file
    with pytest.raises(ValueError, match="2020"):
        career_outcomes(2, 2014, 6, known)                               # 2020 is not: he is not a "no"
    with pytest.raises(ValueError, match="2020"):
        career_outcomes(1, 2014, 6, known)                               # nor is a known "yes" scored on half a window


def test_already_established_uses_the_same_rule_through_the_class_season():
    known = Careers({(1, 2012): 1, (2, 2013): 1, (3, 2014): 1, (4, 2012): 0}, ON_FILE)
    assert [established_through(i, 2013, known) for i in (1, 2, 3, 4)] == [True, True, False, False]


def test_already_established_needs_every_season_on_file_through_the_class_season():
    with pytest.raises(ValueError, match="2012"):
        established_through(1, 2013, Careers({}, [2010, 2011, 2013]))
    with pytest.raises(ValueError, match="2014"):
        established_through(1, 2014, Careers({}, [2010, 2011, 2012, 2013]))


def test_already_established_needs_every_season_from_2005_even_when_the_first_ones_are_missing():
    with pytest.raises(ValueError, match="2005"):
        established_through(1, 2013, Careers({(1, 2012): 1}, range(2008, 2014)))


def test_the_short_season_counts_toward_establishment_at_its_own_threshold():
    players = [bat(1, 2020, 112), bat(2, 2020, 111)]
    complete = [line for year in range(2020, 2026) for line in full_season(year)]
    lines = complete + players + [pitching_side(line) for line in players]
    known = careers(lines, final=mlb_totals(lines))
    assert career_outcomes(1, 2019, 6, known) == (True, False, False)
    assert career_outcomes(2, 2019, 6, known) == (False, False, False)
