"""League and level context for the clean VC Scout model."""
import pytest

from prospects.scout_clean.context import league_means, level_age_norms, level_means, rate
from prospects.scout_clean.stints import Stint

SHORT = dict(plateAppearances=100, atBats=90, hits=20, doubles=2, triples=0, homeRuns=1, baseOnBalls=8,
             strikeOuts=10, hitByPitch=1, sacFlies=1, sacBunts=0)


def hitter(player_id=1, season=2026, level="AA", league="TEX", age=22, flags=None, **counts):
    base = dict(plateAppearances=400, atBats=350, hits=95, doubles=20, triples=3, homeRuns=12, stolenBases=10,
                caughtStealing=4, baseOnBalls=40, strikeOuts=90, hitByPitch=5, sacFlies=4, sacBunts=1)
    flags = dict(flags or {})
    return Stint(player_id, season, level, flags.pop("league", league), age, "hitter", {**base, **counts}, **flags)


def pitcher(player_id=2, season=2026, level="AA", league="TEX", age=23, **counts):
    base = dict(outs=300, battersFaced=420, strikeOuts=110, baseOnBalls=35, hits=90, homeRuns=9, hitBatsmen=4,
                gamesPlayed=20, gamesStarted=20)
    return Stint(player_id, season, level, league, age, "pitcher", {**base, **counts})


def test_hitter_rates_use_the_stated_chances():
    counts = hitter().counts
    assert rate("hitter", "K%", counts) == 90 / 400
    assert rate("hitter", "BB%", counts) == 40 / 400
    assert rate("hitter", "ISO", counts) == (20 + 2 * 3 + 3 * 12) / 350
    assert rate("hitter", "HR/contact", counts) == 12 / (350 - 90 + 4)
    assert rate("hitter", "BABIP", counts) == (95 - 12) / (350 - 90 - 12 + 4)


def test_the_steal_measure_is_a_frequency_per_single_walk_or_hit_by_pitch_and_can_pass_one():
    counts = {**hitter().counts, "stolenBases": 70, "caughtStealing": 20, "hits": 30, "doubles": 20,
              "triples": 3, "homeRuns": 5, "baseOnBalls": 10, "hitByPitch": 0}
    assert rate("hitter", "SB attempts per 1B+BB+HBP", counts) == 90 / 12


def test_pitcher_rates_are_per_batter_faced():
    counts = pitcher().counts
    assert rate("pitcher", "K%", counts) == 110 / 420
    assert rate("pitcher", "BB%", counts) == 35 / 420
    assert rate("pitcher", "HR%", counts) == 9 / 420


def test_a_rate_without_chances_is_none():
    assert rate("hitter", "ISO", {**hitter().counts, "atBats": 0}) is None


def test_league_mean_is_total_events_over_total_chances():
    means = league_means([hitter(1), hitter(2, **SHORT)])
    assert means[("hitter", 2026, "AA", "TEX")]["K%"] == pytest.approx(100 / 500)


def test_leagues_at_the_same_level_get_their_own_means():
    stints = [hitter(1, level="AAA", league="PCL", strikeOuts=80), hitter(2, level="AAA", league="INT", strikeOuts=120)]
    means = league_means(stints)
    assert means[("hitter", 2026, "AAA", "PCL")]["K%"] == 80 / 400
    assert means[("hitter", 2026, "AAA", "INT")]["K%"] == 120 / 400


def test_hitters_and_pitchers_have_separate_means():
    means = league_means([hitter(), pitcher()])
    assert means[("hitter", 2026, "AA", "TEX")]["K%"] == 90 / 400
    assert means[("pitcher", 2026, "AA", "TEX")]["K%"] == 110 / 420


@pytest.mark.parametrize("flags", [
    {"clubs": 2},                       # several clubs: the league cannot be assigned
    {"clubs": None},                    # club count not recorded
    {"league": ""},                     # one club, but no league named
    {"primary": False},                 # a pitcher's batting line
    {"level_known": False, "clubs": 2},
])
def test_a_line_that_cannot_be_assigned_never_sets_a_named_league_mean(flags):
    means = league_means([hitter(1), hitter(2, strikeOuts=350, flags=flags)])
    assert means[("hitter", 2026, "AA", "TEX")]["K%"] == 90 / 400


def test_a_runner_who_never_batted_adds_his_attempts_to_the_league_and_nothing_to_the_age_norm():
    runner = hitter(2, age=30, plateAppearances=0, atBats=0, hits=0, doubles=0, triples=0, homeRuns=0,
                    baseOnBalls=0, strikeOuts=0, hitByPitch=0, sacFlies=0, sacBunts=0, stolenBases=11,
                    caughtStealing=7)
    name = "SB attempts per 1B+BB+HBP"
    assert rate("hitter", name, runner.counts) is None
    assert league_means([hitter(1), runner])[("hitter", 2026, "AA", "TEX")][name] == (14 + 18) / 105
    assert level_age_norms([hitter(1, age=20), runner])[("hitter", 2026, "AA")] == 20
    assert level_age_norms([runner]) == {}


def test_an_off_ladder_league_gets_no_mean():
    assert league_means([hitter(level="MEX", league="MEX")]) == {}
    assert level_means([hitter(level="MEX", league="MEX")]) == {}


def test_level_means_pool_the_leagues_of_a_level():
    stints = [hitter(1, level="MLB", league="AL", strikeOuts=80), hitter(2, level="MLB", league="NL", strikeOuts=120)]
    assert level_means(stints)[("hitter", 2026, "MLB")]["K%"] == 200 / 800


def test_level_mean_counts_a_move_inside_the_level_but_not_an_unresolved_level_or_a_secondary_line():
    stints = [hitter(1), hitter(2, strikeOuts=110, flags={"clubs": 2}),
              hitter(3, strikeOuts=350, flags={"clubs": 2, "level_known": False}),
              hitter(4, strikeOuts=350, flags={"primary": False})]
    assert level_means(stints)[("hitter", 2026, "AA")]["K%"] == 200 / 800


def test_level_age_norm_is_weighted_by_playing_time():
    stints = [hitter(1, age=20), hitter(2, age=24, **SHORT)]
    assert level_age_norms(stints)[("hitter", 2026, "AA")] == pytest.approx((20 * 400 + 24 * 100) / 500)


def test_level_age_norm_leaves_out_disputed_ages():
    stints = [hitter(1, age=20), hitter(2, age=30, flags={"age_basis": "disputed"})]
    assert level_age_norms(stints)[("hitter", 2026, "AA")] == 20
