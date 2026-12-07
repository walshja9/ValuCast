"""One adjusted line per player-season: every stop against its own reference, on the MLB scale, pooled."""
import pytest

from prospects.scout_clean.stints import Stint
from prospects.scout_clean.translate import build_lines

LEAGUE = {("hitter", 2026, "AA", "TEX"): {"K%": 0.24, "BABIP": 0.31, "SB attempts per 1B+BB+HBP": 0.10},
          ("hitter", 2026, "AAA", "PCL"): {"K%": 0.21, "BABIP": 0.33, "SB attempts per 1B+BB+HBP": 0.10},
          ("hitter", 2026, "MLB", "AL"): {"K%": 0.22, "BABIP": 0.29},
          ("hitter", 2025, "AA", "TEX"): {"K%": 0.25, "BABIP": 0.31},
          ("hitter", 2023, "AA", "TEX"): {"K%": 0.25, "BABIP": 0.31},
          ("pitcher", 2026, "AA", "TEX"): {"K%": 0.23}, ("pitcher", 2025, "AA", "TEX"): {"K%": 0.23}}
LEVEL = {("hitter", 2026, "AA"): {"K%": 0.245, "BABIP": 0.305}, ("hitter", 2026, "AAA"): {"K%": 0.22, "BABIP": 0.32},
         ("hitter", 2026, "A-"): {"K%": 0.23, "BABIP": 0.30}}
NORMS = {("hitter", 2026, "AA"): 24.0, ("hitter", 2026, "AAA"): 26.5, ("hitter", 2026, "MLB"): 28.0,
         ("hitter", 2025, "AA"): 24.0, ("hitter", 2026, "A-"): 21.0, ("pitcher", 2026, "AA"): 24.0}
FACTORS = {"K%": {"AA": {"controlled": 0.04, "plain": 0.06}, "AAA": {"controlled": 0.03, "plain": 0.04}}}


def hitter(season, level, league, strikeouts, pa=400, age=22.4, player_id=1, **flags):
    counts = dict(plateAppearances=pa, atBats=pa - 40, hits=90, doubles=0, triples=0, homeRuns=0, stolenBases=0,
                  caughtStealing=0, baseOnBalls=40, strikeOuts=strikeouts, hitByPitch=0, sacFlies=0, sacBunts=0)
    counts.update(flags.pop("counts", {}))
    return Stint(player_id, season, level, league, age, "hitter", counts, **flags)


def pitcher(season, games, starts, faced=300, outs=210):
    counts = dict(outs=outs, battersFaced=faced, strikeOuts=70, baseOnBalls=25, hits=60, homeRuns=5, hitBatsmen=2,
                  gamesPlayed=games, gamesStarted=starts)
    return Stint(1, season, "AA", "TEX", 23.0, "pitcher", counts)


def line_of(stints, **options):
    return build_lines(stints, "hitter", 2026, LEAGUE, LEVEL, NORMS, FACTORS, **options)[1]


def test_a_stop_is_measured_against_its_league_then_moved_to_the_mlb_scale():
    k = line_of([hitter(2026, "AA", "TEX", 100)]).stats["K%"]
    assert (k.relative, k.par, k.chances) == (pytest.approx(0.01), 0.04, 400)
    assert k.value == pytest.approx(0.05)


@pytest.mark.parametrize(("blend", "par"), [(0.0, 0.04), (0.5, 0.05), (1.0, 0.06)])
def test_blend_moves_the_level_offset_from_the_controlled_to_the_plain_estimate(blend, par):
    assert line_of([hitter(2026, "AA", "TEX", 100)], blend=blend).stats["K%"].par == pytest.approx(par)


def test_stops_in_one_season_are_pooled_by_their_chances():
    k = line_of([hitter(2026, "AA", "TEX", 100), hitter(2026, "AAA", "PCL", 30, pa=100)]).stats["K%"]
    assert k.relative == pytest.approx((400 * 0.01 + 100 * 0.09) / 500)
    assert k.par == pytest.approx((400 * 0.04 + 100 * 0.03) / 500)
    assert k.chances == 500


def test_earlier_seasons_count_five_four_three_and_older_ones_not_at_all():
    line = line_of([hitter(2026, "AA", "TEX", 100), hitter(2025, "AA", "TEX", 120), hitter(2023, "AA", "TEX", 200)])
    k = line.stats["K%"]
    assert k.chances == pytest.approx(400 + 0.8 * 400)
    assert k.relative == pytest.approx((400 * 0.01 + 320 * 0.05) / 720)
    assert line.workload == pytest.approx(720) and line.volume == 400


def test_a_stop_with_several_clubs_is_measured_against_the_level_mean():
    k = line_of([hitter(2026, "AA", "TEX", 100, clubs=2)]).stats["K%"]
    assert k.relative == pytest.approx(0.25 - 0.245)


def test_an_mlb_stop_needs_no_offset():
    k = line_of([hitter(2026, "MLB", "AL", 100)]).stats["K%"]
    assert (k.relative, k.par) == (pytest.approx(0.03), 0.0)


# One eligibility rule: a stop counts toward everything on the line, or toward nothing.
@pytest.mark.parametrize("stint", [
    hitter(2026, "A-", "NYP", 100, clubs=None),              # short-season: no league-relative factor
    hitter(2026, "DSL", "DSL", 100, clubs=None, level_known=False),
    hitter(2026, "AAA", "PCL", 100, clubs=2, level_known=False),
    hitter(2026, "MEX", "MEX", 100),                         # off the ladder
    hitter(2026, "AA", "TEX", 100, primary=False),           # a pitcher's batting line
])
@pytest.mark.parametrize("scale", [1.0, 0.0])
def test_a_stop_that_is_not_eligible_adds_nothing_to_any_part_of_the_line(stint, scale):
    base = [hitter(2026, "AA", "TEX", 100)]
    alone = build_lines(base, "hitter", 2026, LEAGUE, LEVEL, NORMS, FACTORS, scale=scale)[1]
    mixed = build_lines(base + [stint], "hitter", 2026, LEAGUE, LEVEL, NORMS, FACTORS, scale=scale)[1]
    assert mixed == alone


def test_a_player_with_only_ineligible_stops_has_no_line():
    stints = [hitter(2026, "A-", "NYP", 100, clubs=None)]
    assert build_lines(stints, "hitter", 2026, LEAGUE, LEVEL, NORMS, FACTORS) == {}


@pytest.mark.parametrize(("scale", "par"), [(0.0, 0.0), (0.5, 0.02), (1.0, 0.04)])
def test_the_three_offset_sizes_are_none_half_and_all_of_the_controlled_estimate(scale, par):
    """A four-point controlled offset gives 0, 2 and 4 points. Blend is a different dial: toward the plain estimate."""
    assert line_of([hitter(2026, "AA", "TEX", 100)], scale=scale).stats["K%"].par == pytest.approx(par)


def test_turning_offsets_off_changes_only_the_offset():
    stints = [hitter(2026, "AA", "TEX", 100), hitter(2026, "AAA", "PCL", 30, pa=100), hitter(2025, "AA", "TEX", 120)]
    on, off = line_of(stints), line_of(stints, scale=0.0)
    assert (off.volume, off.workload, off.age_for_level, off.highest_level) == (
        on.volume, on.workload, on.age_for_level, on.highest_level)
    for stat, adjusted in on.stats.items():
        assert (off.stats[stat].relative, off.stats[stat].chances) == (adjusted.relative, adjusted.chances)
        assert off.stats[stat].par == 0.0


def test_a_missing_factor_for_an_eligible_level_stops_the_build():
    with pytest.raises(ValueError, match="no K% factor for AA"):
        build_lines([hitter(2026, "AA", "TEX", 100)], "hitter", 2026, LEAGUE, LEVEL, NORMS, {"K%": {}})


def test_an_untranslated_stat_is_carried_against_its_league_with_no_offset():
    babip = line_of([hitter(2026, "AA", "TEX", 100)]).stats["BABIP"]
    assert babip.par == 0.0
    assert babip.relative == pytest.approx(90 / (360 - 100) - 0.31)


def test_steal_attempts_at_a_stop_with_no_time_on_first_still_count_in_the_pooled_line():
    """Events and chances are pooled before dividing; a rate needs chances somewhere on the line."""
    name = "SB attempts per 1B+BB+HBP"
    runner = dict(plateAppearances=0, atBats=0, hits=0, baseOnBalls=0, strikeOuts=0, stolenBases=6, caughtStealing=2)
    stints = [hitter(2026, "AA", "TEX", 100, counts=dict(stolenBases=10, caughtStealing=3)),
              hitter(2026, "AAA", "PCL", 0, counts=runner)]
    steals = line_of(stints).stats[name]
    assert steals.chances == 130
    assert steals.relative == pytest.approx((13 + 8) / 130 - 0.10)
    assert name not in line_of([hitter(2026, "AAA", "PCL", 0, counts=runner),
                                hitter(2026, "AA", "TEX", 100, primary=False)]).stats


def test_age_for_level_weights_this_seasons_stops_by_playing_time():
    line = line_of([hitter(2026, "AA", "TEX", 100), hitter(2026, "AAA", "PCL", 30, pa=100),
                    hitter(2025, "AA", "TEX", 120, age=21.4)])
    assert line.age_for_level == pytest.approx((400 * (22.4 - 24.0) + 100 * (22.4 - 26.5)) / 500)
    assert line.age == pytest.approx(22.4) and line.volume == 500


def test_highest_level_reached_and_main_level_are_kept_apart():
    """Nine plate appearances at Triple-A make it the highest level reached; Double-A is where he played."""
    line = line_of([hitter(2026, "AA", "TEX", 80, pa=333),
                    hitter(2026, "AAA", "PCL", 3, pa=9, counts=dict(atBats=8, baseOnBalls=1, hits=2))])
    assert (line.highest_level, line.main_level) == ("AAA", "AA")


def test_a_disputed_age_gives_no_age_for_level():
    line = line_of([hitter(2026, "AA", "TEX", 100, age_basis="disputed")])
    assert line.age_for_level is None and line.age is None


def test_a_pitcher_line_carries_this_seasons_appearances_start_share_and_weighted_innings():
    line = build_lines([pitcher(2026, 20, 5), pitcher(2025, 10, 10)], "pitcher", 2026, LEAGUE, LEVEL, NORMS,
                       FACTORS, scale=0.0)[1]
    assert (line.appearances, line.start_share) == (20, 0.25)
    assert line.innings == pytest.approx(70 + 0.8 * 70) and line.workload == pytest.approx(300 + 0.8 * 300)


def test_a_player_with_no_stop_this_season_has_no_line():
    assert build_lines([hitter(2025, "AA", "TEX", 120)], "hitter", 2026, LEAGUE, LEVEL, NORMS, FACTORS) == {}


def test_with_no_offset_asked_for_no_factor_is_needed():
    """The pedigree baseline reads age, level and playing time from the line. It must not wait on a factor table."""
    k = build_lines([hitter(2026, "AA", "TEX", 100)], "hitter", 2026, LEAGUE, LEVEL, NORMS, {}, scale=0.0)[1].stats["K%"]
    assert (k.relative, k.par) == (pytest.approx(0.01), 0.0)
