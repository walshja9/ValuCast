import pytest

from web.public_snapshot_models import PublicSnapshotRow


def prospect(source, context, role="pitcher"):
    return PublicSnapshotRow.from_snapshot({
        "id": f"vc_prospect_1_{role}", "name": "Two Role Test", "mlbam_id": 1, "player_type": "prospect",
        "role": role, "positions": ["P" if role == "pitcher" else "OF"], "rank": 870, "prospect_rank": 315,
        "value": 16.25, "value_scale": "0_100", "value_by_preset": {"5x5": 16.25},
        "updated_at": "2026-12-06", "value_source": "valucast_prospect_rank_curve_v10_1",
        "score_source": source, "context": context,
    })


def curve(rank, role):
    return {"rank": rank, "role": role, "method": "v10_1_prospect_rank_curve",
            "curve_value_by_preset": {"5x5": 16.25}}


@pytest.mark.parametrize("old", ["draft_slot_only", "universal_fallback", "prospect_model_v0_6"])
def test_clean_grade_and_rank_supersede_a_retained_old_card_record(old):
    row = prospect(old, {
        "clean_scout_rank": 3, "clean_scout_forecast": {"grade": 0.0, "forecast_source": "pick, age and school type"},
        "draft_slot_rank": 7, "prospect_model_rank": 65, "prospect_model_score": 15.0,
        "stale_scout_sample_season": 2025, "prospect_model_score_source": old,
        "prospect_curve": curve(3, "pitcher"),
    })
    assert row.scouting_rank == 3 and row.prospect_score == 0.0
    assert not row.is_draft_slot_only and not row.is_estimated_scout_grade
    assert row.draft_estimate_rank is None and row.scout_graded_sample is None
    assert row.fantasy_rank_source("5x5", 16.25) == "pitcher"
    assert "stale_scout_sample_season" not in row.context
    assert row.metadata["context"]["stale_scout_sample_season"] == 2025


@pytest.mark.parametrize(("old_rank_field", "old"), [
    ("prospect_model_rank", "prospect_model_v0_6"), ("draft_slot_rank", "draft_slot_only"),
])
def test_unranked_clean_role_keeps_its_old_pricing_trace_only(old_rank_field, old):
    carried = prospect(old, {"clean_scout_rank": None, old_rank_field: 125, "prospect_model_score": 63.0,
                             "prospect_curve": curve(125, "hitter")}, role="hitter")
    graded = prospect("prospect_model_v0_6", {
        "clean_scout_rank": 189, "clean_scout_forecast": {"grade": 24.5, "forecast_source": "clean"},
        "prospect_model_rank": 125, "prospect_curve": curve(189, "pitcher"),
    })
    assert carried.scouting_rank is None and carried.prospect_score is None
    assert carried.draft_estimate_rank is None and not carried.is_draft_slot_only
    assert carried.fantasy_rank_source("5x5", 16.25) == "hitter"
    assert graded.scouting_rank == 189 and graded.prospect_score == 24.5
    assert graded.fantasy_rank_source("5x5", 16.25) == "pitcher"


def test_unverified_price_does_not_gain_a_clean_explanation():
    row = prospect("prospect_model_v0_6", {
        "clean_scout_rank": 45, "clean_scout_forecast": {"grade": 20.0, "forecast_source": "clean"},
        "prospect_model_rank": 46, "prospect_curve": curve(46, "pitcher"),
    })
    assert row.fantasy_rank_source("5x5", 16.25) is None
