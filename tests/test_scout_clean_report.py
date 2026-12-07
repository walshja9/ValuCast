"""Reported-only statistics for step D. They describe the forecasts; they never decide the verdict."""
import numpy as np
import pytest

from prospects.scout_clean.report import auc, brier, calibration, coverage, groups, players_needed


def row(player, outcome, year=2015, **odds):
    return {"player": player, "class": year, "outcome": (outcome, False, False),
            **{name: None if p is None else (p, 0.0, 0.0) for name, p in odds.items()}}


def test_brier_is_the_mean_squared_miss():
    assert brier([row(1, True, clean=0.8), row(2, False, clean=0.3)], "clean") == pytest.approx((0.04 + 0.09) / 2)


def test_area_under_the_curve_counts_correctly_ordered_pairs_and_a_tie_as_half():
    rows = [row(1, False, clean=0.1), row(2, False, clean=0.4), row(3, True, clean=0.35), row(4, True, clean=0.8)]
    assert auc(rows, "clean") == pytest.approx(0.75)
    assert auc([row(1, False, clean=0.5), row(2, True, clean=0.5)], "clean") == pytest.approx(0.5)
    assert auc([row(1, True, clean=0.5)], "clean") is None


def test_calibration_splits_the_forecasts_into_ten_groups_from_lowest_to_highest():
    rows = [row(i, i % 3 == 0, clean=(i + 0.5) / 100) for i in reversed(range(100))]
    tenths = calibration(rows, "clean")
    assert [t["forecasts"] for t in tenths] == [10] * 10
    assert tenths[0]["forecast"] == pytest.approx(np.mean([(i + 0.5) / 100 for i in range(10)]))
    assert tenths[0]["observed"] == pytest.approx(4 / 10)  # players 0, 3, 6 and 9
    assert [t["forecast"] for t in tenths] == sorted(t["forecast"] for t in tenths)


def test_a_row_without_a_forecast_is_left_out_of_every_statistic():
    rows = [row(1, True, clean=0.9), row(2, False, clean=None), row(3, False, clean=0.2)]
    assert brier(rows, "clean") == pytest.approx((0.01 + 0.04) / 2)
    assert auc(rows, "clean") == 1.0
    assert sum(t["forecasts"] for t in calibration(rows, "clean")) == 2


def test_players_needed_scales_the_players_by_the_square_of_the_interval_against_two_percent():
    result = {"players": 400, "low": -0.03, "high": -0.01, "against": 0.5}
    assert players_needed(result) == 400   # a half-width of 0.01 is exactly 2% of a loss of 0.5
    assert players_needed({**result, "low": -0.04, "high": 0.0}) == 1600
    assert players_needed(None) is None


def test_groups_compare_two_models_within_each_group_on_the_forecasts_both_made():
    rows = [dict(row(i, i % 2 == 0, clean=0.6 if i % 2 == 0 else 0.4, baseline=0.5), level="AA" if i < 30 else "A")
            for i in range(50)]
    rows[0]["baseline"] = None
    found = groups(rows, "level", "clean", "baseline", resamples=50)
    assert sorted(found) == ["A", "AA"]
    assert (found["AA"]["forecasts"], found["A"]["forecasts"]) == (29, 20)
    assert found["AA"]["difference"] < 0


def test_coverage_counts_each_class_eligible_scored_and_missed_with_the_reasons():
    rows = [row(i, False, clean=0.5, interim=0.5 if i < 7 else None) for i in range(10)]
    rows.append(row(20, False, year=2012, clean=0.5, interim=None))
    record = {("clean", 2015): {"forecasts": 10, "why_not": {}},
              ("interim", 2015): {"forecasts": 7, "why_not": {"no qualifying stop": 3}},
              ("clean", 2012): {"forecasts": 1, "why_not": {}},
              ("interim", 2012): {"forecast": None, "why": "no class to train on by 2012"}}
    table = coverage(rows, record, ("clean", "interim"))
    assert table[(2015, "interim")] == {"eligible": 10, "scored": 7, "missed": {"no qualifying stop": 3}}
    assert table[(2012, "interim")] == {"eligible": 1, "scored": 0, "missed": {"no class to train on by 2012": 1}}
    assert table[(2015, "clean")] == {"eligible": 10, "scored": 10, "missed": {}}
