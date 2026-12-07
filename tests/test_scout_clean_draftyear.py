"""First-round picks in their first pro seasons (TEST-PLAN-DRAFT-YEAR.md). Made-up careers only."""
from dataclasses import replace
from functools import partial
from math import log

import numpy as np
import pytest

from prospects.scout_clean import draftyear
from prospects.scout_clean.evaluate import Study
from prospects.scout_clean.labels import career_outcomes, careers, mlb_totals
from prospects.scout_clean.odds import losses
from prospects.scout_clean.pedigree import Pick
from scout_clean_madeup import world

STINTS, PICKS = world(seed=3, rookies=100, last=2021)
JUDGE = partial(careers, final=mlb_totals(STINTS))


def test_every_round_code_of_the_study_drafts_is_mapped_by_year_and_any_other_stops_the_run():
    assert draftyear.round_group("1", 2015) == "first round" and draftyear.round_group("2", 2015) is None
    assert {draftyear.round_group(code, year) for code, year in (("C-A", 2012), ("CB-A", 2013), ("1C", 2018))} == {
        "between the first and second rounds"}
    assert draftyear.round_group("CB-B", 2019) == "competitive balance B"
    assert {draftyear.round_group(code, year) for code, year in (("C-B", 2012), ("2C", 2018), ("SUP", 2015))} == {None}
    for code, year in (("C", 2015), ("C-A", 2013), ("CB-A", 2012), ("1C", 2017)):
        with pytest.raises(ValueError, match="not mapped"):
            draftyear.round_group(code, year)


def test_signing_rests_on_a_draft_year_game_alone():
    seen = {2015: {1, 2}, 2016: {3}}
    clean = {(2015, 1): (0.5, 0.3, 0.1)}
    assert draftyear.group_of(1, 2015, clean, seen) == "A"   # in the clean class
    assert draftyear.group_of(2, 2015, clean, seen) == "B"   # signed: a game that year, any level
    assert draftyear.group_of(3, 2015, clean, seen) == "C"   # signing unknown, though he debuted the next season
    assert draftyear.group_of(4, 2015, clean, seen) == "C"   # signing unknown; never seen


def test_a_later_appearance_changes_only_the_reporting_copy_never_the_frozen_forecasts(tmp_path):
    ghost = max(PICKS) + 1  # an invented 2012 pick with no 2012 games
    picks = {**PICKS, ghost: [Pick(2012, 5, "1", True, 18.0)]}
    later = STINTS + [replace(next(s for s in STINTS if s.season == 2013 and s.level == "A"), player_id=ghost)]
    made = {}
    for name, stints in (("without", STINTS), ("with", later)):
        _, made[name] = draftyear.run(stints, picks, [], JUDGE, {}, tmp_path / f"{name}.json",
                                      drafts=range(2012, 2013), second_year=range(0))
    assert (tmp_path / "without.json").read_bytes() == (tmp_path / "with.json").read_bytes()
    rows = {name: next(r for r in m["rows"] if r["player"] == ghost) for name, m in made.items()}
    assert rows["without"]["group"] == rows["with"]["group"] == "C"
    assert (rows["without"]["debuted_next"], rows["with"]["debuted_next"]) == (False, True)


@pytest.mark.parametrize("second_year", [False, True])
def test_the_comparator_trains_on_closed_drafts_from_2005_picks_1_to_100_eligible_at_their_own_date(second_year):
    date = 2019
    known_stints = [s for s in STINTS if s.season <= date]
    known = JUDGE(known_stints, [])
    model = draftyear.Comparator(PICKS, known_stints, known, date, second_year)
    assert model.drafts == range(2005, date - 6 - second_year + 1)
    expected = []
    for draft in model.drafts:
        start = draft + second_year
        keep = (draftyear.class_members(known_stints, start, known) if second_year  # group D's own rule, at his date
                else {s.player_id for s in known_stints if s.season == draft})      # a draft-year game
        expected += [sum(career_outcomes(pid, start, 6, known)) for pid, own in PICKS.items() for p in own
                     if p.year == draft and p.number <= 100 and pid in keep]
    assert model.size == len(expected) > 40
    assert model.rates == tuple(float(np.mean(np.array(expected) >= k)) for k in (1, 2, 3))
    odds = model.odds(Pick(2015, 5, "1", True, 18.5))
    assert 1 > odds[0] >= odds[1] >= odds[2] >= 0
    with pytest.raises(ValueError, match="after"):
        draftyear.Comparator(PICKS, STINTS, known, date, second_year)


def test_everything_is_forecast_written_and_read_back_before_any_outcome_and_each_window_judged_once(tmp_path):
    study = Study(STINTS, PICKS, judge=JUDGE)
    clean = {(year, pid): (0.5, 0.3, 0.1) for year in (2012, 2013) for role in ("hitter", "pitcher")
             for pid in study.as_of(year).members(role, year) if year == 2013 or pid % 2}  # 2012's even ids: group B
    events = []

    def judge(known, rejected, players=None, window=None):
        last = max(s.season for s in known)
        events.append(("as of", last) if players is None else ("final", last, frozenset(players), tuple(window)))
        return JUDGE(known, rejected, players=players, window=window)

    real_read = draftyear.frozen.read
    draftyear.frozen.read = lambda path, sha256: events.append(("read",)) or real_read(path, sha256)
    try:
        digest, made = draftyear.run(STINTS, PICKS, [], judge, clean, tmp_path / "f.json",
                                     drafts=range(2012, 2014), second_year=range(2012, 2013))
    finally:
        draftyear.frozen.read = real_read
    rows = made["rows"]
    assert [event[:2] for event in events] == [("as of", 2012), ("as of", 2013), ("read",), ("final", 2018),
                                               ("final", 2019)]
    for event in events[3:]:
        date = event[1] - 6
        assert event[2:] == (frozenset(row["player"] for row in rows if row["forecast_after"] == date),
                             tuple(range(date + 1, date + 7)))
    first = {(row["draft"], row["player"]) for row in rows if row["group"] != "D"}
    assert first == {(p.year, pid) for pid, own in PICKS.items() for p in own if p.year in (2012, 2013)}
    assert {"A", "B", "C", "D"} <= {row["group"] for row in rows}
    assert all((row["clean"] is not None) == (row["group"] in "AD") for row in rows)
    assert all(row["debuted_next"] in (False, True) and (row["group"] == "C" or not row["debuted_next"]) for row in rows)
    assert all(row["draft"] + (row["group"] == "D") == row["forecast_after"] for row in rows)
    assert all(row["group"] != "D" or (2013, row["player"]) in clean for row in rows)
    everything = JUDGE(STINTS, [])
    assert all(tuple(row["outcome"]) == career_outcomes(row["player"], row["forecast_after"], 6, everything)
               for row in rows)
    assert [(c["forecast_after"], c["second_year"]) for c in made["comparators"]] == [(2012, False), (2013, False),
                                                                                         (2013, True)]
    assert all(len(c["fitted"]) == 3 for c in made["comparators"])
    assert all(tuple(row["base"]) == tuple(made["comparators"][(row["forecast_after"] - 2012) + (row["group"] == "D")]
                                           ["rates"]) for row in rows)


def test_the_paired_score_averages_the_three_log_losses_and_the_grade_level_sets_forecast_beside_achievement():
    rows = [{"player": 1, "outcome": (1, 1, 0), "a": (0.9, 0.6, 0.2), "b": (0.5, 0.3, 0.1)},
            {"player": 2, "outcome": (0, 0, 0), "a": (0.2, 0.1, 0.05), "b": (0.5, 0.3, 0.1)},
            {"player": 3, "outcome": (1, 0, 0), "a": None, "b": (0.5, 0.3, 0.1)}]
    result = draftyear.paired(rows, "a", "b", resamples=200)
    mean = lambda m: np.mean([losses([r["outcome"][k] for r in rows[:2]], [r[m][k] for r in rows[:2]])  # noqa: E731
                              for k in range(3)])
    assert result["loss"] == pytest.approx(mean("a")) and result["against"] == pytest.approx(mean("b"))
    assert result["difference"] == pytest.approx(mean("a") - mean("b")) and result["players"] == 2
    assert result["low"] <= result["difference"] <= result["high"]
    level = draftyear.grade_level(rows, "a", resamples=200)
    assert level["predicted"] == pytest.approx(100 * np.mean([np.mean(r["a"]) for r in rows[:2]]))
    assert level["achieved"] == pytest.approx(100 * np.mean([2 / 3, 0])) and level["players"] == 2
    assert level["gap"] == pytest.approx(level["predicted"] - level["achieved"])
    assert draftyear.paired(rows[2:], "a", "b") is None and draftyear.grade_level(rows[2:], "a") is None
    assert draftyear.verdict(None) == "comparison unavailable"
    assert draftyear.verdict({"low": 0.01, "high": 0.05}) == "clean shown worse"
    assert draftyear.verdict({"low": -0.05, "high": -0.01}) == "clean shown better"
    assert draftyear.verdict({"low": -0.01, "high": 0.01}) == "uncertain"


def test_the_features_are_log_pick_age_and_school_type_with_missing_kept_missing():
    assert draftyear.features(Pick(2015, 12, "1", True, 18.2)) == [log(12), 18.2, 1.0]
    assert np.isnan(draftyear.features(Pick(2015, 12, "1", None, None))[1:]).all()


@pytest.mark.parametrize("drafts, second_year", [(range(2019, 2021), range(2012, 2013)), (range(2012, 2013), range(2019, 2020)),
                                                 (range(2011, 2012), range(0)), (range(2012, 2013), range(2011, 2012)),
                                                 (range(0), range(0)), ([2012.0], range(0)), ([2012], [2012.0])])
def test_a_forecast_date_outside_the_approved_2012_to_2019_classes_is_refused_before_anything_is_read(tmp_path, drafts,
                                                                                                    second_year):
    def judge(*args, **kwargs):
        raise AssertionError("a career was read")

    with pytest.raises(ValueError, match="2012 to 2019"):
        draftyear.run(STINTS, PICKS, [], judge, {}, tmp_path / "f.json", drafts=drafts, second_year=second_year)
    assert not (tmp_path / "f.json").exists()


def test_one_shot_inputs_are_read_once_so_the_guard_and_the_run_see_the_same_drafts_and_rejected_rows(tmp_path):
    made = {}
    for name, drafts in (("list", [2012]), ("generator", (year for year in (2012,)))):
        made[name] = draftyear.run(STINTS, PICKS, [], JUDGE, {}, tmp_path / f"{name}.json", drafts=drafts,
                                   second_year=iter(()))
    assert made["list"][0] == made["generator"][0] and made["list"][1]["rows"]
    lost = ({"season": "2014", "level": "MLB"} for _ in range(1))  # an MLB line the stint table rejected
    with pytest.raises(ValueError, match="rejected"):
        draftyear.run(STINTS, PICKS, lost, JUDGE, {}, tmp_path / "lost.json", drafts=[2012], second_year=[])


def test_an_existing_forecast_file_stops_the_run_before_anything_is_read(tmp_path):
    (tmp_path / "f.json").write_bytes(b"x")

    def judge(*args, **kwargs):
        raise AssertionError("a career was read")

    with pytest.raises(FileExistsError):
        draftyear.run(STINTS, PICKS, [], judge, {}, tmp_path / "f.json", drafts=[2012], second_year=[])
    assert (tmp_path / "f.json").read_bytes() == b"x"
