"""Level factors: how far each level's league-average player sits from the MLB average, stat by stat."""
import numpy as np
import pytest

from prospects.scout_clean.context import league_means
from prospects.scout_clean.factors import (FIT_LEVELS, MIN_MOVES, Pair, bootstrap_controlled, build_pairs, factor_tables,
                                           fit_factors)
from prospects.scout_clean.stints import Stint

PLANTED = {"A": 0.060, "A+": 0.045, "AA": 0.030, "AAA": 0.015, "MLB": 0.0}
LADDER = ("A", "A+", "AA", "AAA", "MLB")


def hitter(player_id, season, level, league, strikeouts, pa=400, age=22.4, **flags):
    counts = dict(plateAppearances=pa, atBats=pa - 40, hits=0, doubles=0, triples=0, homeRuns=0, stolenBases=0,
                  caughtStealing=0, baseOnBalls=40, strikeOuts=strikeouts, hitByPitch=0, sacFlies=0, sacBunts=0)
    return Stint(player_id, season, level, league, age, "hitter", counts, **flags)


def pairs_of(stints, cutoff=None):
    return build_pairs(stints, league_means(stints), "hitter", "K%", cutoff)


def mover(**flags):
    """Player 1 goes from Double-A (Texas) to Triple-A (Pacific Coast); players 2 and 3 only set the league means."""
    return [hitter(1, 2025, "AA", "TEX", 100, **flags), hitter(2, 2025, "AA", "TEX", 60),
            hitter(1, 2026, "AAA", "PCL", 120), hitter(3, 2026, "AAA", "PCL", 80)]


def test_a_pair_is_one_player_in_consecutive_seasons_each_measured_against_his_own_league():
    assert pairs_of(mover()) == [Pair(player_id=1, season=2025, level_from="AA", level_to="AAA",
                                      before=pytest.approx(100 / 400 - 160 / 800),
                                      after=pytest.approx(120 / 400 - 200 / 800), weight=400, age=22)]


def test_no_pair_across_a_missing_season():
    stints = [hitter(1, 2019, "AA", "TEX", 100), hitter(1, 2021, "AAA", "PCL", 120)]
    assert pairs_of(stints) == []


@pytest.mark.parametrize("flags", [
    {"pa": 99},                                  # below the minimum sample
    {"clubs": 2},                                # the league cannot be assigned
    {"primary": False},                          # a pitcher's batting line
    {"level_known": False, "clubs": 2},
    {"age_basis": "disputed"},
])
def test_a_line_that_is_too_short_unattributable_or_of_disputed_age_makes_no_pair(flags):
    assert pairs_of(mover(**flags)) == []


def test_a_disputed_age_at_the_second_line_also_makes_no_pair():
    stints = mover()
    stints[2] = hitter(1, 2026, "AAA", "PCL", 120, age_basis="disputed")
    assert pairs_of(stints) == []


def test_two_stops_in_each_season_make_four_comparisons():
    """A pair compares two level-specific season lines, so one player-year can contribute several."""
    stints = [hitter(1, 2025, "A+", "MID", 90), hitter(1, 2025, "AA", "TEX", 100),
              hitter(1, 2026, "AA", "TEX", 95), hitter(1, 2026, "AAA", "PCL", 120),
              hitter(2, 2025, "A+", "MID", 60), hitter(2, 2025, "AA", "TEX", 60),
              hitter(3, 2026, "AA", "TEX", 60), hitter(3, 2026, "AAA", "PCL", 80)]
    assert sorted((p.level_from, p.level_to) for p in pairs_of(stints)) == [
        ("A+", "AA"), ("A+", "AAA"), ("AA", "AA"), ("AA", "AAA")]


def test_rookie_and_short_season_lines_make_no_pair_in_this_batch():
    stints = [hitter(1, 2018, "A-", "NYP", 100), hitter(1, 2019, "A", "MID", 100),
              hitter(2, 2018, "DSL", "DSL", 100), hitter(2, 2019, "A", "MID", 100)]
    assert pairs_of(stints) == []


def test_the_cutoff_drops_pairs_that_end_after_it():
    assert pairs_of(mover(), cutoff=2025) == []
    assert len(pairs_of(mover(), cutoff=2026)) == 1


def test_two_stops_in_the_second_season_make_two_pairs_weighted_by_the_smaller_sample():
    stints = mover() + [hitter(1, 2026, "MLB", "AL", 30, pa=120), hitter(4, 2026, "MLB", "AL", 100)]
    assert sorted((p.level_to, p.weight) for p in pairs_of(stints)) == [("AAA", 400), ("MLB", 120)]


@pytest.mark.parametrize(("age", "group"), [(17.9, 19), (19.0, 19), (22.99, 22), (25.0, 25), (31.2, 28)])
def test_age_group_is_the_completed_age_held_between_19_and_28(age, group):
    assert [p.age for p in pairs_of(mover(age=age))] == [group]


def planted_pairs(n, seed, promote_on_last_years_line):
    """Pairs from a known answer: after = 0.6 x before + planted gap + an age effect + noise (strikeout rate)."""
    rng = np.random.default_rng(seed)
    pairs = []
    for player_id in range(n):
        start, age, before = int(rng.integers(0, 4)), int(rng.integers(19, 29)), rng.normal(0, 0.04)
        if promote_on_last_years_line:
            step = 1 if before < -0.02 else (-1 if before > 0.03 else 0)  # few strikeouts earn a promotion
        else:
            step = int(rng.integers(-1, 2))
        end = min(max(start + step, 0), 4)
        after = (0.6 * before + PLANTED[LADDER[start]] - PLANTED[LADDER[end]] + 0.002 * (age - 23)
                 + rng.normal(0, 0.02))
        pairs.append(Pair(player_id, 2015, LADDER[start], LADDER[end], before, after, 300, age))
    return pairs


def test_both_estimates_recover_planted_gaps_when_moves_ignore_performance():
    fitted = fit_factors(planted_pairs(40000, 1, promote_on_last_years_line=False))
    for level in FIT_LEVELS:
        assert fitted[level]["controlled"] == pytest.approx(PLANTED[level], abs=0.003)
        assert fitted[level]["plain"] == pytest.approx(PLANTED[level], abs=0.003)


def test_when_promotion_follows_last_years_line_plain_change_overstates_and_the_controlled_fit_does_not():
    fitted = fit_factors(planted_pairs(40000, 2, promote_on_last_years_line=True))
    for level in FIT_LEVELS:
        assert fitted[level]["controlled"] == pytest.approx(PLANTED[level], abs=0.003)
        assert fitted[level]["plain"] > PLANTED[level] * 1.2


def test_a_year_of_aging_is_not_counted_as_a_level_gap():
    """Young players are promoted more often and also improve with age; the age terms keep the two apart."""
    rng = np.random.default_rng(5)
    pairs = []
    for player_id in range(40000):
        start, age, before = int(rng.integers(0, 4)), int(rng.integers(19, 29)), rng.normal(0, 0.04)
        end = start + int(rng.random() < (0.7 if age <= 22 else 0.2))
        after = (0.6 * before + PLANTED[LADDER[start]] - PLANTED[LADDER[end]] + 0.006 * (age - 23)
                 + rng.normal(0, 0.02))
        pairs.append(Pair(player_id, 2015, LADDER[start], LADDER[end], before, after, 300, age))
    fitted = fit_factors(pairs)
    for level in FIT_LEVELS:
        assert fitted[level]["controlled"] == pytest.approx(PLANTED[level], abs=0.003)
        assert fitted[level]["plain"] == pytest.approx(PLANTED[level], abs=0.003)


def test_a_level_with_no_chain_of_moves_to_mlb_gets_no_factor():
    """Plenty of moves between Single-A and High-A say nothing about either level's distance from MLB."""
    upper = [p for p in planted_pairs(12000, 6, False) if "A" not in (p.level_from, p.level_to)
             and "A+" not in (p.level_from, p.level_to)]
    lower = [Pair(80000 + i, 2015, "A", "A+", 0.0, 0.015, 300, 22) for i in range(MIN_MOVES + 50)]
    fitted = fit_factors(upper + lower)
    assert fitted["A"] == {"controlled": None, "plain": None, "moves": MIN_MOVES + 50}
    assert fitted["A+"] == {"controlled": None, "plain": None, "moves": MIN_MOVES + 50}
    assert fitted["AA"]["controlled"] == pytest.approx(PLANTED["AA"], abs=0.006)


def test_a_level_with_too_few_moves_gets_no_factor():
    pairs = [p for p in planted_pairs(12000, 3, False) if "A" not in (p.level_from, p.level_to)]
    stayers = [Pair(90000 + i, 2015, "A", "A", 0.01, 0.01, 300, 22) for i in range(500)]
    movers = [Pair(95000 + i, 2015, "A", "A+", 0.0, 0.015, 300, 22) for i in range(MIN_MOVES - 1)]
    fitted = fit_factors(pairs + stayers + movers)
    assert fitted["A"] == {"controlled": None, "plain": None, "moves": MIN_MOVES - 1}
    assert fitted["AA"]["controlled"] == pytest.approx(PLANTED["AA"], abs=0.006)


def test_bootstrap_resamples_players_and_brackets_the_planted_gap():
    pairs = planted_pairs(6000, 4, promote_on_last_years_line=False)
    bands = bootstrap_controlled(pairs, draws=40, seed=7)
    assert bands == bootstrap_controlled(pairs, draws=40, seed=7)
    for level in FIT_LEVELS:
        low, high = bands[level]
        assert low < PLANTED[level] < high and high - low < 0.02


def test_tables_are_keyed_by_cutoff_and_use_only_pairs_that_end_by_it():
    stints = []
    for player_id in range(1, 9):
        for season in (2016, 2017, 2018):
            stints.append(hitter(player_id, season, "AA", "TEX", 80 + 5 * player_id))
    tables = factor_tables(stints, "hitter", cutoffs=(2017, 2018), stats=("K%",))
    assert (tables[2017]["K%"]["pairs"], tables[2018]["K%"]["pairs"]) == (8, 16)
    assert tables[2018]["K%"]["levels"]["AA"] == {"controlled": None, "plain": None, "moves": 0}
