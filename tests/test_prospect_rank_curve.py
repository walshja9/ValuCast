"""V10 prospect rank values in the committed V9 MLB display unit."""

import pytest

from mlb.value_table import PRESETS, cached_value_table, score
from quality.finite import NonFiniteValueError
from scripts import build_public_dynasty_snapshot as snapshot


@pytest.fixture(scope="module")
def table():
    return cached_value_table()


@pytest.mark.parametrize("rank,role,expected", [
    (1, "hitter", 68.55),
    (1, "pitcher", 47.93),
    (3, "hitter", 55.09),
    (2, "pitcher", 40.72),
    (10, "hitter", 43.21),
    (10, "pitcher", 24.28),
    (100, "hitter", 21.72),
    (100, "pitcher", 15.34),
])
def test_curve_scores_on_committed_v9_table(table, rank, role, expected):
    assert snapshot._prospect_curve_scores(rank, role, table)["5x5"] == expected


def test_curve_t_decreases_with_rank_and_discounts_pitchers():
    hitters = [snapshot._prospect_curve_t(rank, "hitter") for rank in range(1, 502)]
    assert all(left > right for left, right in zip(hitters, hitters[1:]))
    for rank, hitter_t in enumerate(hitters, 1):
        assert snapshot._prospect_curve_t(rank, "pitcher") == pytest.approx(0.485 * hitter_t)


@pytest.mark.parametrize("rank", [0, -1, 1.0, 1.5, "1", None, True])
def test_curve_rejects_invalid_rank(rank):
    with pytest.raises(ValueError):
        snapshot._prospect_curve_t(rank, "hitter")


@pytest.mark.parametrize("rank,extrapolated", [(1, False), (100, False), (101, True)])
def test_curve_marks_only_ranks_beyond_fit_window(table, rank, extrapolated):
    row = {"prospect_rank": rank, "role": "hitter", "value": 55.5, "value_source": "model"}
    snapshot._apply_prospect_rank_curve([row], table)
    assert row["context"]["prospect_curve"]["extrapolated"] is extrapolated


def test_curve_preserves_model_score_and_scores_all_presets_from_visible_rank(table):
    row = {
        "rank": 12, "prospect_rank": 3, "role": "pitcher", "value": 55.5,
        "value_source": "prospect_model_v0_6", "context": {"other": "kept"},
    }
    snapshot._apply_prospect_rank_curve([row], table)
    expected_t = 52.609684140697 * 3 ** -0.401 * 0.485
    assert row["value_by_preset"] == {preset: score(table, preset, expected_t) for preset in PRESETS}
    assert len(row["value_by_preset"]) == 7
    assert row["value"] == row["value_by_preset"]["5x5"]
    assert row["value_source"] == "valucast_prospect_rank_curve_v10"
    assert row["context"] == {
        "other": "kept",
        "prospect_model_score": 55.5,
        "prospect_model_score_source": "prospect_model_v0_6",
        "prospect_curve": {
            "method": "v10_prospect_rank_curve", "rank": 3, "role": "pitcher",
            "t": round(expected_t, 4), "extrapolated": False,
        },
    }


def test_graduation_floor_raises_low_presets_and_keeps_higher_values(table):
    floor_t = 0.75 * (1 - 0.2) * 52.609684140697 * 8 ** -0.401 * 0.485
    floors = {preset: score(table, preset, floor_t) for preset in PRESETS}
    original = {
        preset: floors[preset] + (5 if index % 2 else -5)
        for index, preset in enumerate(PRESETS)
    }
    mlb_row = {"mlbam_id": "1", "value": original["5x5"], "value_by_preset": original.copy()}
    graduate = {
        "mlbam_id": "1", "rank": 8, "prospect_rank": 2, "role": "pitcher", "value": 55.5,
        "context": {"graduation_context": {"ratio": 0.2}},
    }
    assert snapshot._apply_graduation_transition_floor([mlb_row], [graduate], table=table) == 1
    assert mlb_row["value_by_preset"] == {
        preset: max(original[preset], floors[preset]) for preset in PRESETS
    }
    assert mlb_row["value"] == mlb_row["value_by_preset"]["5x5"]
    assert mlb_row["graduation_transition"]["floor_t"] == round(floor_t, 4)
    assert mlb_row["graduation_transition"]["floor_rank"] == 8
    assert mlb_row["graduation_transition"]["floor_rank_source"] == "board_rank"


@pytest.mark.parametrize("model_score", [None, float("nan"), float("inf"), "unknown"])
def test_unranked_graduate_rejects_missing_or_nonfinite_model_score(table, model_score):
    graduate = {"mlbam_id": "1", "role": "hitter", "value": model_score}
    with pytest.raises(NonFiniteValueError, match=r"1\.prospect_model_score"):
        snapshot._apply_graduation_transition_floor([], [graduate], table=table)


def test_curve_rejects_nonfinite_t(monkeypatch):
    monkeypatch.setattr(snapshot, "PROSPECT_CURVE_A", float("nan"))
    with pytest.raises(NonFiniteValueError):
        snapshot._prospect_curve_t(1, "hitter")


def test_curve_rejects_nonfinite_preset_score(table, monkeypatch):
    monkeypatch.setattr(snapshot, "table_score", lambda *_: float("inf"))
    with pytest.raises(NonFiniteValueError):
        snapshot._prospect_curve_scores(1, "hitter", table)
