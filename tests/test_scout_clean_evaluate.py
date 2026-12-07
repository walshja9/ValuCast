"""Step D: dated forecasts, how their settings are chosen, and how the result is judged. Made-up careers only."""
from collections import Counter
from dataclasses import replace
from functools import partial
from math import isnan, log, log1p

import numpy as np
import pytest

from prospects.scout_clean.context import RATES
from prospects.scout_clean.evaluate import (DEFAULT, PENALTIES, SCALES, Forecast, Study, Unavailable, baseline_row,
                                            compare, line_row, members, verdict)
from prospects.scout_clean.labels import Careers, career_outcomes, careers, mlb_totals
from prospects.scout_clean.pedigree import Pick, pedigree_for
from prospects.scout_clean.stints import Stint
from prospects.scout_clean.translate import Adjusted, Line
from scout_clean_madeup import world

STINTS, PICKS = world(seed=3, rookies=100, last=2021)
JUDGE = partial(careers, final=mlb_totals(STINTS))  # the made-up world's own final totals
EVERYONE = ("baseline", "clean", "clean, this season only", "interim", "plain pooling", "one stop")


@pytest.fixture(scope="module")
def study():
    return Study(STINTS, PICKS, judge=JUDGE)


def stop(player_id, level="AA", age=22.0, season=2014, role="hitter", **flags):
    return Stint(player_id, season, level, "TEX", age, role, {}, **flags)


def test_a_class_is_under_26_with_a_full_season_stop_in_his_primary_role_and_not_yet_established():
    known = Careers({(5, 2013): 1, (6, 2014): 1, (7, 2015): 1}, range(2005, 2020))
    stints = [stop(1), stop(2, age=25.99), stop(3, age=26.0), stop(4, age_basis="disputed"),
              stop(5), stop(6), stop(7),                    # established before, in, and after the class season
              stop(8, level="A-"), stop(9, level="MLB"),    # no Single-A to Triple-A stop
              stop(10, primary=False), stop(11, level_known=False), stop(12, role="pitcher"), stop(13, season=2013),
              stop(14, level="A"), stop(14, level="AAA"), stop(15), stop(15, level="A", age_basis="disputed")]
    assert members(stints, "hitter", 2014, known) == [1, 2, 7, 14]


def test_the_baseline_row_reads_the_line_and_the_pick():
    line = Line(1, 2014, "hitter", age_for_level=-1.5, volume=400, highest_level="AAA", stats={}, age=21.5,
                main_level="AA")
    row = baseline_row(line, Pick(2012, 30, "1", True, 18.4))
    assert row == pytest.approx([21.5, -1.5, log1p(400), 0, 0, 1, 0, 0, 1, 0, 0, log(30), 18.4, 1.0, 2.0])
    assert all(isnan(value) for value in baseline_row(line, None)[-4:])           # no draft record found
    unclear = baseline_row(line, Pick(2012, 30, "1", None, None))
    assert unclear[-4] == pytest.approx(log(30)) and isnan(unclear[-3]) and isnan(unclear[-2])  # school type unclear
    pitcher = replace(line, role="pitcher", start_share=0.25, appearances=40)
    assert baseline_row(pitcher, None)[-2:] == pytest.approx([0.25, log1p(40)])


def test_the_line_row_is_each_stat_on_the_mlb_scale_after_shrinking_in_the_stats_own_order():
    line = Line(1, 2014, "hitter", None, 400, "AA", {"K%": Adjusted(0.04, 0.02, 300), "ISO": Adjusted(-0.03, 0.0, 100)})
    row = line_row(line, {stat: 100 for stat in RATES["hitter"]})
    assert list(RATES["hitter"])[:3] == ["K%", "BB%", "ISO"]
    assert row[0] == pytest.approx(0.02 + 0.04 * 300 / 400) and isnan(row[1]) and row[2] == pytest.approx(-0.015)


def test_a_forecast_trains_on_exactly_the_classes_whose_window_has_closed(study):
    assert study.forecast("hitter", "baseline", 2013, 6).trained_on == (2005, 2006, 2007)
    assert study.forecast("hitter", "baseline", 2013, 4).trained_on == (2005, 2006, 2007, 2008, 2009)
    assert study.forecast("pitcher", "clean", 2013, 6).trained_on == (2005, 2006, 2007)
    with pytest.raises(Unavailable, match="no class to train on by 2010"):
        study.forecast("hitter", "baseline", 2010, 6)


def test_careers_are_judged_from_the_records_through_the_forecast_date_only():
    seen = []

    def judge(stints, rejected):
        seen.append(max(s.season for s in stints))
        return JUDGE(stints, rejected)

    Study(STINTS, PICKS, judge=judge).forecast("hitter", "clean", 2013, 6)
    assert seen == [2013]


@pytest.mark.parametrize("role", ["hitter", "pitcher"])
def test_no_forecast_changes_when_every_later_record_does(study, role):
    """Everything after 2013 is thrown away and replaced: half the players become stars in 2014, and all are re-drafted."""
    kept = [s for s in STINTS if s.season <= 2013]
    star = dict(plateAppearances=700, atBats=600, hits=250, doubles=50, triples=5, homeRuns=50, baseOnBalls=90,
                strikeOuts=60, hitByPitch=5, sacFlies=5, sacBunts=0, stolenBases=30, caughtStealing=2)
    ace = dict(outs=600, battersFaced=780, strikeOuts=250, baseOnBalls=40, hits=130, homeRuns=10, hitBatsmen=3,
               gamesPlayed=32, gamesStarted=32, earnedRuns=40)
    ids = sorted({s.player_id for s in kept})
    later = [Stint(i, 2014, "MLB", "AL", 25.0, "hitter" if i < 1_000_000 else "pitcher",
                   star if i < 1_000_000 else ace) for i in ids[::2]]
    picks = {i: PICKS.get(i, []) + [Pick(2014, 1, "1", True, 18.0)] for i in ids}
    changed = Study(kept + later, picks, judge=partial(careers, final=mlb_totals(kept + later)))
    for candidate in EVERYONE:
        assert changed.forecast(role, candidate, 2013, 6).odds == study.forecast(role, candidate, 2013, 6).odds


def test_every_member_gets_three_ordered_odds(study):
    made = study.forecast("pitcher", "clean", 2013, 6)
    assert list(made.odds) == study.as_of(2013).members("pitcher", 2013) and not made.cannot
    assert all(1 > established >= regular >= star > 0 for established, regular, star in made.odds.values())


def test_the_interim_formula_forecasts_only_players_with_a_qualifying_stop_and_says_why_for_the_rest(study):
    made = study.forecast("pitcher", "interim", 2013, 6)
    ids = set(study.as_of(2013).members("pitcher", 2013))
    assert set(made.odds) | set(made.cannot) == ids and not set(made.odds) & set(made.cannot)
    assert made.cannot and set(made.cannot.values()) == {"no qualifying stop"}


def test_the_interim_formula_trains_only_on_classes_it_has_level_factors_for(study):
    """No pair of seasons ends by 2005, so 2005 has no table. From 2006 the whole-league refit has one."""
    made = study.forecast("hitter", "interim", 2013, 6)
    assert made.trained_on == (2006, 2007) and list(made.skipped) == [2005]
    assert "no completed hitter transitions by 2005" in made.skipped[2005]
    assert study.forecast("hitter", "one stop", 2013, 6).trained_on == (2005, 2006, 2007)  # needs no factors
    assert study.forecast("hitter", "interim", 2012, 6).trained_on == (2006,)
    with pytest.raises(Unavailable, match="2005"):
        study.forecast("hitter", "interim", 2011, 6)


def test_the_whole_league_refit_measures_a_class_against_every_line_of_its_season(study):
    date = study.as_of(2013)
    table = date._interim_table("hitter", 2013)
    lines = date._rows("hitter")[2013]
    assert table["roles"]["hitter"]["references"]["AA"]["all"]["plate_appearances"] == sum(
        r["plate_appearances"] for r in lines if r["level"] == "AA")
    assert (table["fit_through"], table["roles"]["hitter"]["last_pair_end"]) == (2013, 2013)


def test_settings_are_chosen_only_when_both_earlier_forecasts_can_be_recreated(study):
    setting, why = study.choose("hitter", "clean", 2017, 6)  # would need a 2010 forecast, which has no class to train on
    assert setting == DEFAULT and "2010" in why
    setting, why = study.choose("hitter", "clean", 2018, 6)
    assert setting[0] in SCALES and setting[1] in PENALTIES and "2011 and 2012" in why
    setting, why = study.choose("hitter", "interim", 2018, 6)  # its 2011 forecast has no class it can train on
    assert setting == DEFAULT and "2011" in why


def test_the_setting_with_the_lowest_loss_on_the_two_earlier_classes_is_the_one_used(study, monkeypatch):
    real = Study.forecast

    def rigged(self, role, candidate, year, horizon, scale=DEFAULT[0], penalty=DEFAULT[1]):
        made = real(self, role, "baseline", year, horizon)
        known = self.as_of(year + horizon).known
        sharp = (scale, penalty) == (1.0, 0.1)
        odds = {i: ((0.9 if career_outcomes(i, year, horizon, known)[0] else 0.1) if sharp else 0.5,) * 3
                for i in made.odds}
        return Forecast(odds, made.trained_on, made.rows, {}, {})

    monkeypatch.setattr(Study, "forecast", rigged)
    assert study.choose("hitter", "clean", 2018, 6)[0] == (1.0, 0.1)


def test_a_scored_run_gives_every_member_an_outcome_and_records_what_each_candidate_used(study):
    rows, record = study.forecasts("hitter", [2012, 2013], 6, ("baseline", "clean", "interim"))
    assert all("outcome" not in r for r in rows)
    scored = study.score(rows, "hitter", 6)
    assert all("outcome" not in r for r in rows)                          # the forecasts themselves are untouched
    date = study.as_of(2013)
    assert [r["player"] for r in scored if r["class"] == 2013] == date.members("hitter", 2013)
    final = JUDGE(STINTS)
    assert all(r["outcome"] == career_outcomes(r["player"], r["class"], 6, final) for r in scored)
    assert 0 < sum(r["outcome"][0] for r in scored) < len(scored)
    assert record[("clean", 2012)]["offset"] == 0.5 and "defaults" in record[("clean", 2012)]["settings"]
    assert record[("baseline", 2012)]["trained_on"] == (2005, 2006)
    assert (record[("interim", 2012)]["trained_on"], record[("interim", 2013)]["trained_on"]) == ((2006,), (2006, 2007))
    assert record[("interim", 2013)]["cannot"] == sum(r["interim"] is None for r in rows if r["class"] == 2013) > 0
    assert record[("interim", 2013)]["why_not"] == {"no qualifying stop": record[("interim", 2013)]["cannot"]}
    assert set(verdict(scored, resamples=200)) >= {"A", "B", "passes", "gain"}


def test_each_forecast_row_says_how_the_reports_group_him_as_known_at_the_forecast_date(study):
    rows, _ = study.forecasts("pitcher", [2013], 6, ("baseline",))
    first = study.as_of(2013).first
    stops = Counter(s.player_id for s in STINTS
                    if s.season == 2013 and s.role == "pitcher" and s.level in ("A", "A+", "AA", "AAA"))
    for r in rows:
        assert r["stops"] == ("one stop" if stops[r["player"]] == 1 else "several stops")
        assert r["drafted"] == (pedigree_for(PICKS, r["player"], first[r["player"]], known_by=2013) is not None)
        assert r["age band"] in ("under 21", "21 or 22", "23 to 25") and r["level"] in ("A", "A+", "AA", "AAA", "MLB")
    assert {r["stops"] for r in rows} == {"one stop", "several stops"} and {r["drafted"] for r in rows} == {True, False}


@pytest.mark.parametrize(("role", "classes", "horizon"), [
    ("pitcher", [2021], 4), ("pitcher", [2020], 4), ("pitcher", [2011], 6), ("pitcher", [2009], 4),
    ("pitcher", [2014], 5), ("pitcher", [2013, 2020], 4), ("pitcher", [], 6), ("pitcher", [2013, 2013], 6),
    ("hitter", [2022], 4), ("pitcher", [2022], 6), ("pitcher", [2019, 2022], 4), ("pitcher", [2022, 2022], 4),
    ("pitcher", [2023], 4)])
def test_forecasts_and_scores_take_only_the_approved_classes_and_windows_and_judge_nothing_first(role, classes, horizon):
    """The only batch after 2019 is the sealed one: the 2022 pitchers over four seasons, on their own."""
    calls = []

    def judge(*args, **only):
        calls.append(1)
        return JUDGE(*args, **only)

    with pytest.raises(ValueError, match="approved"):
        Study(STINTS, PICKS, judge=judge).forecasts(role, classes, horizon)
    if len(set(classes)) == len(classes):   # rows name each class once per player, so a class cannot repeat
        with pytest.raises(ValueError, match="approved"):
            Study(STINTS, PICKS, judge=judge).score([{"player": 1, "class": year} for year in classes], role, horizon)
    assert calls == []


def test_no_class_after_2019_but_the_sealed_2022_can_be_forecast_or_have_its_settings_chosen():
    """2021 has been looked at twice. Earlier classes may still see MLB seasons after 2019. Nothing is judged first."""
    calls = []

    def judge(*args, **only):
        calls.append(1)
        return JUDGE(*args, **only)

    study = Study(STINTS, PICKS, judge=judge)
    for year in (2020, 2021, 2023):
        for attempt in (lambda: study.forecast("pitcher", "baseline", year, 4),
                        lambda: study.choose("pitcher", "baseline", year, 4), lambda: study.as_of(year)):
            with pytest.raises(ValueError, match="2019"):
                attempt()
    assert calls == []


def test_scoring_judges_each_class_only_through_its_window_and_grades_only_its_enrolled_players(study):
    calls = []

    def judge(stints, rejected, players=None, window=None):
        known = JUDGE(stints, rejected, players=players, window=window)
        calls.append((max(s.season for s in stints), players, list(window), set(known.tiers)))
        return known

    rows, _ = study.forecasts("hitter", [2012, 2013], 4, ("baseline",))
    Study(STINTS, PICKS, judge=judge).score(rows, "hitter", 4)
    assert [last for last, *_ in calls] == [2016, 2017]
    for (last, players, window, graded), year in zip(calls, (2012, 2013)):
        enrolled = {r["player"] for r in rows if r["class"] == year}
        assert players == enrolled and window == list(range(year + 1, year + 5))
        assert graded and {p for p, _ in graded} <= enrolled and {s for _, s in graded} <= set(window)


def made_up(n=4000, seed=1, **sharpness):
    """Outcomes follow a hidden signal. Each candidate sees it with its own sharpness: 0 is the base rate, 1 the truth.

    A (sharpness, blur) pair adds noise of that size to what the candidate sees.
    """
    rng = np.random.default_rng(seed)
    signal = rng.normal(0, 1, n)
    truth = 1 / (1 + np.exp(-(-1.5 + 1.2 * signal)))
    outcome = rng.random(n) < truth
    base = np.log(truth.mean() / (1 - truth.mean()))
    rows = [{"player": i, "class": 2015, "outcome": (bool(outcome[i]), False, False)} for i in range(n)]
    for name, sharp in sharpness.items():
        sharp, blur = sharp if isinstance(sharp, tuple) else (sharp, 0.0)
        seen = signal + rng.normal(0, 1, n) * blur
        odds = 1 / (1 + np.exp(-(base * (1 - sharp) - 1.5 * sharp + 1.2 * sharp * seen)))
        for row, p in zip(rows, odds):
            row[name] = (float(p), 0.0, 0.0)
    return rows


def test_a_model_that_beats_the_baseline_still_fails_when_interim_pooling_is_shown_better():
    result = verdict(made_up(baseline=0.0, clean=0.5, interim=1.0), resamples=500)
    assert (result["A"], result["B"], result["passes"]) == ("wins", "shown worse", False)
    assert result["gain"] > 0.02 and result["interim"]["low"] > 0


def test_a_model_that_beats_the_baseline_and_is_not_shown_worse_than_interim_pooling_passes():
    better = verdict(made_up(baseline=0.0, clean=1.0, interim=0.5), resamples=500)
    assert (better["A"], better["B"], better["passes"]) == ("wins", "shown better", True)
    close = verdict(made_up(n=600, seed=2, baseline=0.0, clean=(1.0, 0.3), interim=(1.0, 0.3)), resamples=500)
    assert (close["A"], close["B"], close["passes"]) == ("wins", "difference uncertain", True)
    assert close["interim"]["low"] < 0 < close["interim"]["high"]


def test_a_real_but_small_gain_misses_the_two_percent_target():
    result = verdict(made_up(n=20000, baseline=0.0, clean=0.04, interim=0.04), resamples=300)
    assert 0 < result["gain"] < 0.02 and result["baseline"]["high"] < 0
    assert (result["A"], result["passes"]) == ("misses the 2% target", False)


def test_a_gain_over_two_percent_whose_interval_spans_zero_is_not_shown():
    result = verdict(made_up(n=200, baseline=0.0, clean=(0.5, 1.0), interim=(0.5, 1.0)), resamples=500)
    assert result["gain"] > 0.02 and result["baseline"]["low"] < 0 < result["baseline"]["high"]
    assert (result["A"], result["passes"]) == ("improvement not shown", False)


def test_with_no_forecast_on_both_sides_the_comparison_is_unavailable_and_cannot_pass():
    rows = made_up(baseline=0.0, clean=1.0)
    assert compare(rows, "clean", "interim") is None
    result = verdict(rows, resamples=200)
    assert (result["A"], result["B"], result["passes"]) == ("wins", "comparison unavailable", False)
    for row in rows:
        row["interim"] = None
    assert verdict(rows, resamples=200)["B"] == "comparison unavailable"


def test_only_forecasts_both_methods_made_are_compared():
    rows = made_up(n=1000, baseline=0.0, clean=1.0, interim=1.0)
    for row in rows[:400]:
        row["interim"] = None
    result = compare(rows, "clean", "interim", resamples=100)
    assert (result["forecasts"], result["players"]) == (600, 600)


def test_uncertainty_resamples_whole_players_not_single_forecasts():
    """One player holds 300 forecasts the model wins; 300 others hold one each that it loses narrowly."""
    rows = [{"player": 0, "outcome": (True, False, False), "clean": (0.9, 0, 0), "baseline": (0.6, 0, 0)}] * 300
    rows += [{"player": i, "outcome": (True, False, False), "clean": (0.55, 0, 0), "baseline": (0.6, 0, 0)}
             for i in range(1, 301)]
    result = compare(rows, "clean", "baseline", resamples=500)
    assert result["difference"] < 0 and result["low"] < 0 < result["high"]
    assert (result["forecasts"], result["players"]) == (600, 301)
