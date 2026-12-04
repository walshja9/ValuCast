"""What the inline prospect card can substantiate from a published row."""

import re

import pytest
from app import app
from web.public_snapshot_models import PublicSnapshotRow


def render_card(fantasy_rank=10, final=44.09, source="prospect_model_v0_6", context=None, evidence=None, components=None,
                value_source="valucast_prospect_rank_curve_v10_1"):
    row = PublicSnapshotRow.from_snapshot({
        "id": "test", "name": "Prospect", "player_type": "prospect", "rank": 140,
        "prospect_rank": fantasy_rank, "value": final, "value_by_preset": {"5x5": final},
        "updated_at": "2026-12-04", "value_scale": "0-100",
        "score_source": source, "value_source": value_source, "context": context or {},
        "components": {**(components or {}), "factual_current_context": evidence or {}},
    })
    body = app.jinja_env.get_template("partials/_prospect_rank_explanation.html").render(row=row)
    assert 'aria-label="Why these ranks"' in body
    return " ".join(re.sub(r"<[^>]*>", " ", body).split())


def curve(rank, role, value, mlb=None):
    return {"method": "v10_1_prospect_rank_curve", "role": role, "rank": rank,
            "curve_value_by_preset": {"5x5": value}, "mlb_layer_value_by_preset": {"5x5": mlb}}


def test_salas_uses_one_recorded_line_and_explains_winning_mlb_value():
    context = {"prospect_model_rank": 108, "prospect_model_score": 32.61,
               "prospect_curve": curve(108, "hitter", 20.84, mlb=44.09)}
    evidence = {"role": "hitter", "level": "AA", "source_kind": "current_season",
                "ops_milb": .778, "sample": 300, "sample_unit": "PA"}
    text = render_card(context=context, evidence=evidence, components={
        "model_score": 36.02, "factual_investment_missing_penalty": True, "factual_investment_missing_score": 25})
    for s in ("#108", "32.6", "36.0", "draft pick or signing bonus", ".778 OPS", "300 PA", "AA", "44.09", "20.84", "#10", "0–100"):
        assert s in text
    assert "405" not in text


def test_pitcher_rank_converts_through_pitcher_curve():
    context = {"prospect_model_rank": 5, "prospect_model_score": 62.92,
               "prospect_curve": curve(5, "pitcher", 28.50)}
    text = render_card(29, 28.5, context=context, evidence={
        "role": "pitcher", "level": "A+", "source_kind": "current_season", "era": 4.28, "whip": 1.34})
    for s in ("4.28 ERA", "1.34 WHIP", "pitcher", "#5", "28.50", "#29"):
        assert s in text
    assert "MLB-based" not in text


def test_draft_estimate_has_no_model_grade_and_fallback_is_named():
    draft = render_card(context={"draft_slot_rank": 9}, source="draft_slot_only")
    assert "Draft estimate #9" in draft and "draft position" in draft.lower()
    assert "VC Scout grade of" not in draft
    fallback = render_card(source="universal_fallback", context={"prospect_model_rank": 89, "prospect_model_score": 34.1})
    assert "#89" in fallback and "fallback" in fallback


@pytest.mark.parametrize("trace", [{}, curve(7, "pitcher", 16.0), curve(7, "unknown", 44.09)])
def test_missing_or_unreconciled_inputs_do_not_claim_curve_won(trace):
    text = render_card(context={"prospect_model_rank": 7, "prospect_curve": trace})
    assert "#7" in text and "#10" in text
    assert "historical fantasy earnings" not in text and "MLB-based" not in text
    assert "VC Scout grade of" not in text
    assert "main model scored" not in text and "signing bonus" not in text


def test_old_snapshot_without_fantasy_order():
    text = render_card(fantasy_rank=12, value_source="valucast_prospect_rank_curve_v10")
    assert "#12" in text
    assert "separate 5×5 fantasy rank" in text
