"""V10-1 prospect rank values in the committed V9 MLB display unit."""

from copy import deepcopy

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
    # AUDIT: ranks 1..501 -> 1..3000 cover the fitted tail and extrapolation.
    hitters = [snapshot._prospect_curve_t(rank, "hitter") for rank in range(1, 3001)]
    assert all(left > right for left, right in zip(hitters, hitters[1:]))
    for rank, hitter_t in enumerate(hitters, 1):
        assert snapshot._prospect_curve_t(rank, "pitcher") == pytest.approx(0.485 * hitter_t)


@pytest.mark.parametrize("rank,expected", [
    (100, 8.299763059568667),
    (200, 8.299763059568667 * 2 ** -1.024),
    (900, 8.299763059568667 * 9 ** -1.024),
    (1800, 8.299763059568667 * 9 ** -1.024 * 0.5 ** 1.024),
])
def test_curve_tail_anchors_and_extrapolation(rank, expected):
    assert snapshot._prospect_curve_t(rank, "hitter") == pytest.approx(
        expected, rel=0, abs=1e-9,
    )


def test_curve_tail_meets_top100_at_rank100():
    top100_t = 52.609684140697 * 100 ** -0.401
    assert snapshot.PROSPECT_CURVE_TAIL_UNIT == pytest.approx(top100_t, rel=0, abs=1e-9)
    assert snapshot._prospect_curve_t(100, "hitter") == pytest.approx(top100_t, rel=0, abs=1e-9)


@pytest.mark.parametrize("rank", [50, 300, 2000])
def test_pitcher_multiplier_is_unchanged_across_curve_segments(rank):
    assert snapshot._prospect_curve_t(rank, "pitcher") == pytest.approx(
        snapshot._prospect_curve_t(rank, "hitter") * 0.485,
    )


@pytest.mark.parametrize("rank", [0, -1, 1.0, 1.5, "1", None, True])
def test_curve_rejects_invalid_rank(rank):
    with pytest.raises(ValueError):
        snapshot._prospect_curve_t(rank, "hitter")


@pytest.mark.parametrize("rank,segment,extrapolated", [
    (100, "v10_top100", False),
    (101, "v10_1_tail", False),
    (900, "v10_1_tail", False),
    (901, "extrapolated", True),
])
def test_curve_marks_segments_and_only_extrapolates_beyond900(table, rank, segment, extrapolated):
    # AUDIT: rank 101 extrapolated -> fitted tail; only ranks above 900 extrapolate.
    row = {"prospect_rank": rank, "role": "hitter", "value": 55.5, "value_source": "model"}
    snapshot._apply_prospect_rank_curve([row], table)
    assert row["context"]["prospect_curve"]["segment"] == segment
    assert row["context"]["prospect_curve"]["extrapolated"] is extrapolated


def test_curve_preserves_model_score_and_scores_all_presets_from_model_rank(table):
    # AUDIT: visible P#3 -> explicit model rank 8; V10 -> V10-1 context adds its segment.
    row = {
        "rank": 12, "prospect_rank": 3, "role": "pitcher", "value": 55.5,
        "value_source": "prospect_model_v0_6",
        "context": {"other": "kept", "prospect_model_rank": 8},
    }
    snapshot._apply_prospect_rank_curve([row], table)
    expected_t = 52.609684140697 * 8 ** -0.401 * 0.485
    expected = {preset: score(table, preset, expected_t) for preset in PRESETS}
    assert row["value_by_preset"] == expected
    assert len(row["value_by_preset"]) == 7
    assert row["value"] == row["value_by_preset"]["5x5"]
    assert row["value_source"] == "valucast_prospect_rank_curve_v10_1"
    assert row["context"] == {
        "other": "kept",
        "prospect_model_rank": 8,
        "prospect_model_score": 55.5,
        "prospect_model_score_source": "prospect_model_v0_6",
        "prospect_curve": {
            "method": "v10_1_prospect_rank_curve", "rank": 8, "role": "pitcher",
            "t": round(expected_t, 4), "extrapolated": False, "segment": "v10_top100",
            "curve_value_by_preset": expected,
            "mlb_layer_floor": False,
            "mlb_layer_value_by_preset": {},
            "mlb_layer_row_id": None,
        },
    }


def test_curve_uses_model_rank_without_a_published_rank(table):
    row = {
        "role": "hitter", "value": 55.5,
        "context": {"prospect_model_rank": 8},
    }

    snapshot._apply_prospect_rank_curve([row], table)

    assert row["context"]["prospect_curve"]["rank"] == 8
    assert row["value_by_preset"] == snapshot._prospect_curve_scores(8, "hitter", table)


def test_value_order_uses_model_rank_then_string_id_for_ties():
    rows = [
        {"id": 2, "value": 10.0, "context": {"prospect_model_rank": 3}},
        {"id": 10, "value": 10.0, "context": {"prospect_model_rank": 3}},
        {"id": "early", "value": 10.0, "context": {"prospect_model_rank": 2}},
        {"id": "high", "value": 11.0, "context": {"prospect_model_rank": 9}},
        {"value": 10.0, "context": {"prospect_model_rank": 3}},
    ]

    ordered = snapshot._order_prospects_by_dynasty_value(rows)

    assert [row.get("id") for row in ordered] == ["high", "early", 10, 2, None]
    assert [row["prospect_rank"] for row in ordered] == [1, 2, 3, 4, 5]


def test_repeated_curve_and_value_order_preserve_model_rank_and_score(table):
    rows = [
        {"id": "pitcher", "prospect_rank": 1, "role": "pitcher", "value": 80.0,
         "value_source": "model"},
        {"id": "hitter2", "prospect_rank": 2, "role": "hitter", "value": 70.0,
         "value_source": "model"},
        {"id": "hitter3", "prospect_rank": 3, "role": "hitter", "value": 60.0,
         "value_source": "model"},
    ]
    snapshot._apply_prospect_rank_curve(rows, table)
    ordered = snapshot._order_prospects_by_dynasty_value(rows)
    assert [row["id"] for row in ordered] == ["hitter2", "hitter3", "pitcher"]
    assert [row["context"]["prospect_model_rank"] for row in ordered] == [2, 3, 1]
    assert [row["context"]["prospect_model_score"] for row in ordered] == [70.0, 60.0, 80.0]
    assert {row["context"]["prospect_model_score_source"] for row in ordered} == {"model"}
    first_pass = deepcopy(ordered)

    snapshot._apply_prospect_rank_curve(ordered, table)
    ordered = snapshot._order_prospects_by_dynasty_value(ordered)

    assert ordered == first_pass


@pytest.mark.parametrize("missing_preset", ["points", "5x5"])
def test_retained_callup_mlb_floor_applies_each_preset_independently(table, missing_preset):
    row = {"mlbam_id": 1, "prospect_rank": 3, "role": "hitter", "value": 55.5}
    curve = snapshot._prospect_curve_scores(3, "hitter", table)
    mlb_values = {
        preset: curve[preset] + (5 if index % 2 == 0 else -5)
        for index, preset in enumerate(PRESETS)
        if preset != missing_preset
    }
    mlb_row = {"id": "vc_mlb_1_hitter", "mlbam_id": "1", "value_by_preset": mlb_values}

    snapshot._apply_prospect_rank_curve([row], table, {"1": mlb_row})

    expected = {
        preset: max(curve[preset], mlb_values.get(preset, curve[preset])) for preset in PRESETS
    }
    assert row["value_by_preset"] == expected
    assert row["value"] == expected["5x5"]
    assert row["value_by_preset"]["obp"] == curve["obp"]
    assert row["value_by_preset"][missing_preset] == curve[missing_preset]
    # AUDIT: V10 -> V10-1 metadata; rank 3 remains in the original top-100 segment.
    assert row["context"]["prospect_curve"] == {
        "method": "v10_1_prospect_rank_curve", "rank": 3, "role": "hitter",
        "t": round(snapshot._prospect_curve_t(3, "hitter"), 4), "extrapolated": False,
        "segment": "v10_top100",
        "curve_value_by_preset": curve,
        "mlb_layer_floor": True,
        "mlb_layer_value_by_preset": mlb_values,
        "mlb_layer_row_id": "vc_mlb_1_hitter",
    }


def test_retained_callup_lower_mlb_presets_keep_curve(table):
    row = {"mlbam_id": "1", "prospect_rank": 3, "role": "pitcher", "value": 55.5}
    curve = snapshot._prospect_curve_scores(3, "pitcher", table)
    mlb_values = {preset: value - 5 for preset, value in curve.items()}
    mlb_row = {"id": "vc_mlb_1_pitcher", "value_by_preset": mlb_values}

    snapshot._apply_prospect_rank_curve([row], table, {"1": mlb_row})

    assert row["value_by_preset"] == curve
    assert row["value"] == curve["5x5"]
    context = row["context"]["prospect_curve"]
    assert context["mlb_layer_floor"] is False
    assert context["curve_value_by_preset"] == curve
    assert context["mlb_layer_value_by_preset"] == mlb_values
    assert context["mlb_layer_row_id"] == "vc_mlb_1_pitcher"


@pytest.mark.parametrize("mlb_rows_by_id", [None, {}, {"2": {"value_by_preset": {"5x5": 99}}}, {"1": {}}])
def test_missing_mlb_row_or_presets_keep_curve(table, mlb_rows_by_id):
    row = {"mlbam_id": "1", "prospect_rank": 3, "role": "hitter", "value": 55.5}
    curve = snapshot._prospect_curve_scores(3, "hitter", table)

    snapshot._apply_prospect_rank_curve([row], table, mlb_rows_by_id)

    assert row["value_by_preset"] == curve
    assert row["value"] == curve["5x5"]
    context = row["context"]["prospect_curve"]
    assert context["mlb_layer_floor"] is False
    assert context["curve_value_by_preset"] == curve
    assert context["mlb_layer_value_by_preset"] == {}
    assert context["mlb_layer_row_id"] is None


@pytest.mark.parametrize("mlb_value", [None, float("nan"), float("inf"), "unknown"])
def test_mlb_floor_rejects_missing_or_nonfinite_preset(table, mlb_value):
    row = {"mlbam_id": "1", "prospect_rank": 3, "role": "hitter", "value": 55.5}
    mlb_row = {"id": "vc_mlb_1_hitter", "value_by_preset": {"5x5": mlb_value}}

    with pytest.raises(NonFiniteValueError, match=r"vc_mlb_1_hitter\.value_by_preset\.5x5"):
        snapshot._apply_prospect_rank_curve([row], table, {"1": mlb_row})


@pytest.mark.parametrize("active_roster", [False, True])
def test_snapshot_retained_prospect_uses_suppressed_mlb_floor(active_roster):
    generated_at = "2026-11-30T12:00:00+00:00"
    mlb_values = {preset: 90.0 for preset in PRESETS}
    payload = snapshot.build_snapshot(
        {
            "generated_at": generated_at,
            "board": [{
                "mlbam_id": 1, "name": "Synthetic Callup", "role": "hitter", "rank": 1,
                "score": 55.5, "level": "MLB" if active_roster else "AAA",
            }],
        },
        mlb_layer={
            "generated_at": generated_at,
            "players": [{
                "id": "vc_mlb_1_hitter", "mlbam_id": 1, "name": "Synthetic Callup",
                "role": "hitter", "rank": 700, "value": 90.0, "value_by_preset": mlb_values,
            }],
        },
        mlb_roster_status={"profiles": [{"mlbam_id": 1, "active_mlb_roster": active_roster}]},
        generated_at=generated_at,
        mlb_value_history_archive_dir=None,
        prospect_value_history_archive_dir=None,
    )

    assert len(payload["players"]) == 1
    retained = payload["players"][0]
    assert retained["player_type"] == "prospect"
    assert retained["prospect_rank"] == 1
    assert retained["value_by_preset"] == mlb_values
    assert retained["value"] == 90.0
    assert retained["context"]["prospect_curve"]["mlb_layer_floor"] is True
    assert retained["context"]["prospect_curve"]["mlb_layer_row_id"] == "vc_mlb_1_hitter"
    assert payload["validation"]["mlb_projection_rows_suppressed_by_prospect_count"] == int(not active_roster)


def test_graduation_floor_raises_low_presets_and_keeps_higher_values(table):
    floor_t = 0.75 * 52.609684140697 * 8 ** -0.401 * 0.485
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
        preset: round(value + 0.8 * max(0, floors[preset] - value), 2)
        for preset, value in original.items()
    }
    assert mlb_row["value"] == mlb_row["value_by_preset"]["5x5"]
    assert mlb_row["graduation_transition"]["floor_t_at_debut"] == round(floor_t, 4)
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
