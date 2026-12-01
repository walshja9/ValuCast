"""Prospect model intervals travel with model scores, never dynasty values."""
from dataclasses import replace
from types import SimpleNamespace

import pytest
from werkzeug.datastructures import MultiDict

import app as app_module
from web.public_snapshot_models import PublicSnapshotRow


@pytest.fixture
def prospect_card(monkeypatch):
    row = PublicSnapshotRow(
        id="interval-prospect", name="Interval Prospect", player_type="prospect",
        positions=("SS",), team="NYY", age=19, rank=101, value=68.55,
        value_scale="0_100_valucast_dynasty_score", value_source="prospect_rank_curve",
        confidence={"level": "medium", "range": {"low": 68.88, "high": 82.88}},
        updated_at="2026-11-29", mlbam_id=None, prospect_rank=7, level="A",
        value_by_preset={"sv_hld": 64.0},
        context={
            "prospect_model_score": 75.88,
            "prospect_model_rank": 12,
            "components": {"uncertainty": {
                "band": "medium", "lower": 68.88, "upper": 82.88, "width": 14.0,
            }},
        },
    )
    monkeypatch.setattr(app_module, "dd_store", SimpleNamespace(
        is_available=True, generated_at="interval-card-test",
        get_by_id=lambda player_id: row if player_id == row.id else None,
        get_all=lambda: [row],
    ))
    monkeypatch.setenv("VALUCAST_DYNASTY_PRESET_VALUE", "1")
    monkeypatch.setattr(app_module.store, "get_all", lambda: [])
    monkeypatch.setattr(app_module, "prospect_pool", {})
    monkeypatch.setattr(app_module, "MILB_SEASON_STATS_BY_MLBAM", {})
    monkeypatch.setattr(app_module, "_load_artifact", lambda _: {})
    monkeypatch.setattr(app_module, "_artifact_context_for_row", lambda _: {})
    monkeypatch.setattr(app_module, "_prospect_player_card_read", lambda *args, **kwargs: "Synthetic prospect.")
    monkeypatch.setattr(app_module, "format_ranks_for", lambda _: [])
    monkeypatch.setattr(app_module, "_pitcher_strike_pct", lambda _: None)
    monkeypatch.setattr(app_module, "_forward_ledger_badge", lambda _: None)
    monkeypatch.setattr(app_module, "_prospect_publication_status", lambda: "ready")
    monkeypatch.setattr(app_module.fg_fv, "get", lambda _: None)
    monkeypatch.setattr(app_module.pitch_discipline_store, "groups_for", lambda _: [])
    monkeypatch.setattr(app_module.aaa_statcast_store, "pitch_shape_for", lambda _: {})
    monkeypatch.setattr(app_module.aaa_statcast_store, "contact_quality_for", lambda _: {})
    monkeypatch.setattr(app_module.rank_history_store, "trend_for", lambda _: {})
    return row


@pytest.mark.parametrize("mode, expected_value, expected_rank, expected_preset", [
    # AUDIT: score headline P#7 -> scouting rank 12; 5x5 value P# stays 7.
    ("prospects", 75.88, 12, None),
    ("dd_dynasty", 64.0, 1, "SV+HLD"),
])
def test_player_detail_explicitly_selects_score_or_dynasty_headline(
    prospect_card, monkeypatch, mode, expected_value, expected_rank, expected_preset,
):
    rendered = {}

    def capture_template(_template, **context):
        rendered.update(context)
        return "synthetic detail"

    monkeypatch.setattr(app_module, "render_template", capture_template)
    response = app_module.app.test_client().get(
        f"/player/{prospect_card.id}?mode={mode}&preset=sv_hld",
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 200
    assert rendered["prospect_score_mode"] is (mode == "prospects")
    assert rendered["headline_value"] == expected_value
    assert rendered["headline_rank"] == expected_rank
    assert rendered["preset_label"] == expected_preset


@pytest.mark.parametrize("mode, expected_label, expected_value", [
    # AUDIT: Prospect Score -> Scouting score; the model score remains 75.88.
    ("prospects", "Scouting score", "75.9"),
    ("dd_dynasty", "ValuCast Value", "64.0"),
])
def test_rendered_player_detail_keeps_interval_only_with_prospect_score(
    prospect_card, mode, expected_label, expected_value,
):
    response = app_module.app.test_client().get(
        f"/player/{prospect_card.id}?mode={mode}&preset=sv_hld",
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    headline = body.split('<span class="headline-value">', 1)[1].split(
        '<span class="headline-context">', 1,
    )[0]
    assert expected_label in headline
    assert f"</span>{expected_value}</span>" in headline
    assert "Medium confidence" in body
    assert "Scouting rank #12" in body
    assert "Scouting score uncertainty" in body
    assert "This medium scouting score range shows confidence in the prospect model" in body
    if mode == "prospects":
        assert "Scouting score range 68.9-82.9" in body
    else:
        for interval_text in ("68.9", "82.9", "68.88", "82.88", "Range 69", "14.0", "plus/minus", "±"):
            assert interval_text not in body


def test_dynasty_share_ignores_a_prospect_mode_query(prospect_card, monkeypatch):
    rendered = {}

    def capture_png(_row, context, mode):
        rendered.update(context)
        assert mode == "dynasty"
        return b"synthetic png"

    monkeypatch.setattr(app_module, "_player_value_card_png", capture_png)
    response = app_module.app.test_client().get(
        f"/dynasty/player-card/{prospect_card.id}.png?mode=prospects&preset=sv_hld",
    )

    assert response.status_code == 200
    assert rendered["prospect_score_mode"] is False
    assert rendered["headline_value"] == 64.0


def test_prospect_score_context_keeps_a_zero_score(prospect_card, monkeypatch):
    row = replace(prospect_card, context={**prospect_card.context, "prospect_model_score": 0.0})
    monkeypatch.setattr(app_module.dd_store, "get_by_id", lambda _: row)

    context = app_module._build_dynasty_player_detail_context(
        row.id, MultiDict(), prospect_score_mode=True,
    )

    assert context["headline_value"] == 0.0


def test_dynasty_share_notes_omit_prospect_interval_bounds(prospect_card, monkeypatch):
    monkeypatch.setattr(app_module, "_dynasty_card_read", lambda *_: "Synthetic dynasty read.")
    fields = app_module._card_value_fields("dynasty", prospect_card, {})

    assert fields["value"] == prospect_card.dynasty_value
    assert fields["value_notes"] == ["Medium confidence", "SV+HLD 64.0"]
    assert app_module._dynasty_confidence_lines(replace(prospect_card, player_type="mlb")) == [
        "Medium confidence", "Range 69-83",
    ]


def test_prospect_png_labels_its_model_score_and_range(prospect_card, monkeypatch):
    from PIL import ImageDraw

    rendered = []
    range_boxes = []
    original_text = ImageDraw.ImageDraw.text

    def capture_text(draw, xy, value, *args, **kwargs):
        rendered.append(str(value))
        if value == prospect_card.prospect_score_range_label:
            bounds = draw.textbbox(xy, value, font=kwargs["font"])
            range_boxes.append(bounds)
        return original_text(draw, xy, value, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", capture_text)
    png = app_module._prospect_player_card_png(prospect_card)

    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    # AUDIT: model score and rank get scouting labels, rather than value-order P#7.
    assert "SCOUTING SCORE" in rendered
    assert "Scouting rank #12" in rendered
    assert "75.9" in rendered
    assert f"{prospect_card.dynasty_value:.1f}" not in rendered
    assert "Scouting score range 68.9-82.9" in rendered
    assert len(range_boxes) == 1
    assert range_boxes[0][2] <= 984
    assert range_boxes[0][3] <= 368


@pytest.mark.parametrize("scouting_rank, rank_text", [
    (12, "Scouting rank #12"),
    (None, "Scouting rank n/a"),
])
def test_prospect_png_keeps_full_dated_rank_receipt_with_consensus_chip(
    prospect_card, monkeypatch, scouting_rank, rank_text,
):
    from PIL import ImageDraw

    row = replace(prospect_card, prospect_rank=scouting_rank, context={
        **prospect_card.context, "prospect_model_rank": scouting_rank,
    })
    caption = "Best #12 (Jun 18) - now #34"
    monkeypatch.setattr(app_module.rank_history_store, "trend_for", lambda _: {"caption": caption})
    rendered = []
    bounds = {}
    original_text = ImageDraw.ImageDraw.text

    def capture_text(draw, xy, value, *args, **kwargs):
        rendered.append(value)
        if value in (caption, rank_text):
            bounds[value] = draw.textbbox(xy, value, font=kwargs["font"])
        return original_text(draw, xy, value, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", capture_text)
    png = app_module._prospect_player_card_png(row)

    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert "CONSENSUS  " in rendered
    assert "outside top 100" in rendered
    assert "RANK  " in rendered
    assert caption in rendered
    assert rank_text in rendered
    assert bounds[caption][2] <= 984
    assert bounds[rank_text][2] <= 984
