"""The interim all-stint formula, carried from the clean model's stint table to the registered code and back."""
import hashlib
from math import isnan, log1p
from pathlib import Path

import pytest

from prospects.scout_clean import interim
from prospects.scout_clean.stints import Stint
from prospects.scout_stints import COMPONENTS, LEVELS, build_references
from scout_clean_madeup import world

ROOT = Path(__file__).resolve().parents[1]


def bat(player_id=1, level="AA", pa=400, age=22, season=2014, league="TEX", clubs=1, position="SS", verified=True,
        **changes):
    counts = dict(plateAppearances=pa, atBats=pa * 88 // 100, hits=pa * 22 // 100, doubles=pa * 4 // 100,
                  triples=pa // 100, homeRuns=pa * 3 // 100, baseOnBalls=pa * 10 // 100, strikeOuts=pa * 20 // 100,
                  hitByPitch=pa // 100, sacFlies=pa // 100, sacBunts=0, stolenBases=pa * 3 // 100, caughtStealing=0)
    return Stint(player_id, season, level, league, age - 0.6, "hitter", {**counts, **changes}, position=position,
                 clubs=clubs, verified=verified, reported_age=age)


def arm(player_id=2, level="AA", outs=300, age=23, season=2014, league="TEX", clubs=1, starts=20, games=20,
        position="P", **changes):
    counts = dict(outs=outs, battersFaced=outs * 14 // 10, strikeOuts=outs * 3 // 10, baseOnBalls=outs // 10,
                  hits=outs * 3 // 10, homeRuns=outs * 3 // 100, hitBatsmen=1, gamesPlayed=games, gamesStarted=starts,
                  earnedRuns=outs * 15 // 100)
    return Stint(player_id, season, level, league, age - 0.6, "pitcher", {**counts, **changes}, position=position,
                 clubs=clubs, reported_age=age)


def flat_table(role, lines, factor=(0.0, 0.0), season=2014):
    """An annual table with one factor pair, (controlled, plain), at every level below Triple-A."""
    factors = {c: {level: [0.0, 0.0] if level == "AAA" else list(factor) for level in LEVELS}
               for c in COMPONENTS[role]}
    return {"fit_through": season, "reference_season": season,
            "roles": {role: {"factors": factors, "references": build_references(lines, role)}}}


def carried(stints, role, season=2014):
    return interim.rows(stints, role)[season]


def test_the_translation_and_the_factor_fit_are_the_registered_files_byte_for_byte():
    for name, digest in interim.REGISTERED.items():
        assert hashlib.sha256((ROOT / name).read_bytes()).hexdigest() == digest, name


def test_rows_are_the_verified_single_a_to_triple_a_lines_with_playing_time():
    lines = carried([bat(1), bat(2, level="A-", league="NYP"), bat(3, verified=False), bat(4, pa=0),
                     bat(5, level="MLB", league="AL"), bat(6, season=2013)], "hitter")
    assert [r["mlbam_id"] for r in lines] == [1]
    assert (lines[0]["level"], lines[0]["plate_appearances"], lines[0]["walks"], lines[0]["age"]) == ("AA", 400, 40, 22)


def test_a_mexican_league_line_is_triple_a_to_the_formula_as_it_is_to_the_source():
    line = carried([bat(1, level="MEX", league="MEX")], "hitter")[0]
    assert (line["level"], line["league_id"]) == ("AAA", "MEX")


def test_a_line_names_its_league_only_when_one_club_played_all_of_it():
    one, two = carried([bat(1), bat(2, clubs=2)], "hitter")
    assert (one["league_id"], one["num_teams"], two["league_id"], two["num_teams"]) == ("TEX", 1, None, 2)


def test_the_age_is_the_sources_reported_age_not_the_birth_date_age():
    assert carried([bat(1, age=22)], "hitter")[0]["age"] == 22  # his July 1 age is 21.4: not yet 22 by the calendar


def test_a_pitching_line_carries_outs_and_innings():
    line = carried([arm(outs=301)], "pitcher")[0]
    assert (line["pitching_outs"], line["innings_pitched"], line["earned_runs"]) == (301, 301 / 3, 45)


@pytest.mark.parametrize(("lines", "level"), [
    ([bat(pa=49)], None), ([bat(pa=50)], "AA"),                              # 50 plate appearances
    ([bat(age=26)], None), ([bat(age=25)], "AA"), ([bat(age=0)], None),       # a reported age of 1 to 25
    ([bat(position="P")], None),                                              # a hitter's anchor is not a pitcher's line
    ([bat(pa=200), bat(level="AAA", pa=300, league="PCL")], "AAA"),           # the most plate appearances
    ([bat(pa=200), bat(level="AAA", pa=200, league="PCL")], "AAA"),           # a tie goes to the higher level
    ([bat(pa=300, age=26), bat(level="A+", pa=60, league="CAL", age=25)], "A+")])  # only a qualifying stop can anchor
def test_the_hitter_anchor_is_the_qualifying_stop_with_the_most_plate_appearances(lines, level):
    found = interim.anchor(carried(lines, "hitter"), "hitter")
    assert (found and found["level"]) == level


@pytest.mark.parametrize(("lines", "level"), [
    ([arm(outs=44)], None), ([arm(outs=45)], "AA"), ([arm(age=26)], None),
    ([arm(outs=100, battersFaced=500), arm(level="AAA", outs=120, battersFaced=130, league="PCL")], "AAA")])
def test_the_pitcher_anchor_goes_by_outs_with_a_minimum_of_fifteen_innings(lines, level):
    found = interim.anchor(carried(lines, "pitcher"), "pitcher")
    assert (found and found["level"]) == level


def test_a_position_player_can_anchor_a_pitching_line():
    """The position rule is for hitters only: Trey Ball pitched under an outfielder's tag."""
    assert interim.anchor(carried([arm(position="OF")], "pitcher"), "pitcher") is not None


def test_the_hitter_inputs_are_in_the_registered_order():
    """One Triple-A stop against the Triple-A reference translates to itself, so every input is his own line."""
    lines = carried([bat(1, level="AAA", league="PCL", clubs=2, pa=400), bat(9, level="AAA", pa=500, clubs=2,
                                                                             strikeOuts=150)], "hitter")
    own = [r for r in lines if r["mlbam_id"] == 1]
    vector = interim.vector(own, "hitter", "interim", flat_table("hitter", lines))
    avg, obp, slg = 88 / 352, (88 + 40 + 4) / (352 + 40 + 4 + 4), (88 + 16 + 2 * 4 + 3 * 12) / 352
    assert vector == pytest.approx([22, log1p(400), 1, 0, 0, 80 / 400, 40 / 400, 12 / 400, 12 / 400,
                                    avg, obp, slg, slg - avg])


def test_the_pitcher_inputs_are_in_the_registered_order_with_the_anchors_sample_and_starter_share():
    """ERA, WHIP and home runs pool the observed counts of every stop; sample size and starter usage stay the anchor's."""
    lines = carried([arm(2, level="AAA", league="PCL", clubs=2, outs=300, starts=20, games=20),
                     arm(2, level="AA", outs=30, starts=0, games=10)], "pitcher")
    vector = interim.vector(lines, "pitcher", "interim", flat_table("pitcher", lines))
    outs, faced = 330, 420 + 42
    assert vector[:5] == pytest.approx([23, log1p(420), 1, 0, 0])
    assert vector[7:] == pytest.approx([(9 + 0) / faced, 27 * (45 + 4) / outs, 3 * (90 + 9 + 30 + 3) / outs, 1.0])


@pytest.mark.parametrize(("role", "line", "added"), [("hitter", bat(clubs=2), 0.03), ("pitcher", arm(clubs=2), 0.01)])
def test_hitters_take_the_plain_estimate_and_pitchers_the_controlled_one(role, line, added):
    """A Double-A line measured against its own level: the strikeout rate moves by the factor and nothing else."""
    league = carried([line, (bat if role == "hitter" else arm)(9, level="AAA", league="PCL")], role)
    own = [r for r in league if r["mlbam_id"] == line.player_id]
    rates = [interim.vector(own, role, "interim", flat_table(role, league, factor))[5] for factor in
             ((0.0, 0.0), (0.01, 0.03))]
    assert rates[1] - rates[0] == pytest.approx(added)


def test_one_stop_is_the_anchors_own_line_and_plain_pooling_adds_the_rest_at_face_value():
    lines = carried([bat(1, pa=400), bat(1, level="A+", pa=100, league="CAL", strikeOuts=40)], "hitter")
    one, pooled = (interim.vector(lines, "hitter", kind) for kind in ("one stop", "plain pooling"))
    assert one[:6] == pytest.approx([22, log1p(400), 0, 1, 0, 80 / 400])
    assert pooled[:6] == pytest.approx([22, log1p(500), 0, 1, 0, 120 / 500])


def test_an_unknown_earned_run_count_leaves_era_missing_in_the_plain_comparisons():
    """ERA is input 8 for pitchers, WHIP input 9. A count the source lacks is unknown, not zero."""
    unknown = arm(2, level="A+", league="CAL", outs=60, starts=0, games=10)
    del unknown.counts["earnedRuns"]
    lines = carried([arm(2), unknown], "pitcher")
    assert [r["earned_runs"] for r in lines if r["level"] == "A+"] == [None]
    pooled = interim.vector(lines, "pitcher", "plain pooling")
    assert isnan(pooled[8]) and pooled[9] == pytest.approx(3 * (90 + 30 + 18 + 6) / 360)
    alone = interim.vector(carried([unknown], "pitcher"), "pitcher", "one stop")
    assert isnan(alone[8]) and not isnan(alone[9])
    assert interim.vector(carried([arm(2)], "pitcher"), "pitcher", "one stop")[8] == pytest.approx(27 * 45 / 300)


def test_a_player_with_no_qualifying_stop_has_no_inputs():
    assert interim.vector(carried([bat(pa=30)], "hitter"), "hitter", "one stop") is None


def test_a_line_the_registered_translation_refuses_is_an_error_not_a_guess():
    lines = carried([bat(1, clubs=2)], "hitter")
    table = flat_table("hitter", lines)
    table["roles"]["hitter"]["references"].pop("AAA", None)
    with pytest.raises(ValueError, match="Triple-A"):
        interim.vector(lines, "hitter", "interim", table)


def test_enrolled_players_are_those_with_an_anchor_in_either_role_in_the_named_seasons():
    by_role = {"hitter": interim.rows([bat(1), bat(2, pa=30), bat(3, season=2013)], "hitter"),
               "pitcher": interim.rows([arm(4), arm(5, age=27)], "pitcher")}
    assert interim.enrolled(by_role, [2014]) == {1, 4}
    assert interim.enrolled(by_role, [2013, 2014]) == {1, 3, 4}


def test_a_table_is_fitted_through_its_own_season_and_a_season_with_no_earlier_pair_has_none():
    stints, _ = world(seed=3, rookies=60, last=2012)
    by_season = interim.rows(stints, "hitter")
    fitted = interim.tables(by_season, "hitter", [2005, 2006, 2011], excluded=set())
    assert "no completed hitter transitions by 2005" in fitted[2005]
    assert (fitted[2006]["fit_through"], fitted[2006]["roles"]["hitter"]["last_pair_end"]) == (2006, 2006)
    assert (fitted[2011]["reference_season"], fitted[2011]["roles"]["hitter"]["last_pair_end"]) == (2011, 2011)
    assert fitted[2011]["roles"]["hitter"]["pairs"] > fitted[2006]["roles"]["hitter"]["pairs"]


def test_excluded_players_are_left_out_of_every_reference_and_of_the_factor_fit():
    stints, _ = world(seed=3, rookies=60, last=2012)
    by_season = interim.rows(stints, "hitter")
    out = {r["mlbam_id"] for r in by_season[2011] if r["mlbam_id"] % 2}
    everyone = interim.tables(by_season, "hitter", [2011], excluded=set())[2011]["roles"]["hitter"]
    rest = interim.tables(by_season, "hitter", [2011], excluded=out)[2011]["roles"]["hitter"]
    kept = sum(r["plate_appearances"] for r in by_season[2011] if r["level"] == "AA" and r["mlbam_id"] not in out)
    assert rest["references"]["AA"]["all"]["plate_appearances"] == kept
    assert rest["references"]["AA"]["all"]["plate_appearances"] < everyone["references"]["AA"]["all"]["plate_appearances"]
    assert rest["identities"] < everyone["identities"]
