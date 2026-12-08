"""Prospect model intervals travel with model scores, never dynasty values."""
import json
import re
from dataclasses import replace
from types import SimpleNamespace

import pytest
from werkzeug.datastructures import MultiDict

import app as app_module
from web.public_snapshot_models import PublicSnapshotRow


def _rank_tiles(body):
    tiles = re.search(r'<dl class="card-rank-tiles prospect-rank-tiles">(.*?)</dl>', body, re.S)
    assert tiles
    return re.findall(r'<div(?: [^>]*)?><dt><a[^>]*>([^<]+)</a></dt><dd>([^<]+)', tiles[1])


@pytest.fixture
def prospect_card(monkeypatch):
    row = PublicSnapshotRow(
        id="interval-prospect", name="Interval Prospect", player_type="prospect",
        positions=("SS",), team="NYY", age=19, rank=101, value=68.55,
        value_scale="0_100_valucast_dynasty_score", value_source="prospect_rank_curve",
        confidence={"level": "medium", "range": {"low": 68.88, "high": 82.88}},
        updated_at="2026-11-29", mlbam_id=None, prospect_rank=7, level="A",
        value_by_preset={"sv_hld": 64.0},
        value_history=(("2026-11-28", 61.0), ("2026-11-29", 68.55)),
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
        get_all=lambda: [row], filter=lambda **kwargs: [row], schema_version="1.1",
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
    monkeypatch.setattr(app_module.pitch_discipline_store, "groups_for", lambda _: [])
    monkeypatch.setattr(app_module.aaa_statcast_store, "pitch_shape_for", lambda _: {})
    monkeypatch.setattr(app_module.aaa_statcast_store, "contact_quality_for", lambda _: {})
    monkeypatch.setattr(app_module.rank_history_store, "trend_for", lambda _: {})
    return row


@pytest.mark.parametrize("sources,receipt,median,count", [
    ({}, {}, None, 0),
    ({"hkb": 531, "pipeline": 721, "cfr": 572, "pl": -1, "sts": True},
     {"consensus_rank": 584, "board_count": 1}, None, 1),
    ({"hkb": 531, "pipeline": 583}, {"consensus_rank": 584}, 557, 2),
    ({"hkb": 531, "pipeline": 583},
     {"consensus_rank": 445, "board_count": 3, "divergence": -434}, 445, 3),
])
def test_public_player_card_shows_only_qualified_consensus(
    prospect_card, monkeypatch, sources, receipt, median, count,
):
    from PIL import ImageDraw

    monkeypatch.setitem(app_module.app.config, "TESTING", True)
    archived_call = dict(valucast_rank=11, divergence=434, days_ahead=73, ahead_since="2026-02-01")
    archived_call.update(receipt)
    row = replace(prospect_card, source_ranks=sources, source_divergence=137,
                  context={**prospect_card.context, "ahead_of_consensus": archived_call})
    monkeypatch.setattr(app_module.dd_store, "get_by_id", lambda _: row)
    monkeypatch.setattr(app_module.dd_store, "get_all", lambda: [row])
    monkeypatch.setattr(app_module, "_artifact_context_for_row",
                        lambda _: {"ahead_of_consensus": archived_call})
    fangraphs = {"fv": "PRIVATE-FV", "fv_num": 40, "fg_top100": 91, "org": "TEST-ORG",
                 "fg_org_rank": 28, "hit_grades": {"Hit": "PRIVATE-TOOL"}}
    monkeypatch.setattr(app_module, "fg_fv", SimpleNamespace(get=lambda _: fangraphs), raising=False)
    client = app_module.app.test_client()
    prohibited = ("PRIVATE-FV", "PRIVATE-TOOL", "TEST-ORG", "FG #91", "org #28",
                  "#531", "#583", "#721", "#584", "outside top 100",
                  "Ahead of the field for", "days early")
    label = f"{count} board" if count == 1 else f"{count} boards"
    for mode in ("prospects", "dd_dynasty"):
        for headers in ({}, {"HX-Request": "true"}):
            response = client.get(f"/player/{row.id}?mode={mode}", headers=headers)
            assert response.status_code == 200
            body = response.get_data(as_text=True)
            assert ('<article class="player-page"' in body) == (not headers)
            assert "VC Scout rank" in body
            if count:
                assert "scouting reference only, never used in ValuCast rank or value" in body
            for text in (*prohibited, "Individual external boards", "public-board-details",
                         "spread-strip", "spread-dot", "spread-bounds", "source-spread",
                         "FanGraphs Scouting", "spots ahead of the field", "spots behind the field",
                         "source-ahead-chip"):
                assert text not in body
            if median is None:
                assert "~#" not in body
            else:
                assert f"~#{median}" in body
            if count:
                assert label in body
                assert 'class="source-summary-rank">#12</span>' in body

    words = []
    draw_text = ImageDraw.ImageDraw.text

    def capture_text(draw, xy, text, *args, **kwargs):
        words.append(str(text))
        return draw_text(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", capture_text)
    response = client.get(f"/prospects/player-card/{row.id}.png")
    assert response.status_code == 200
    assert response.data.startswith(b"\x89PNG\r\n\x1a\n")
    painted = "\n".join(words)
    for text in (*prohibited, "FANGRAPHS", "ahead of field", "vs field"):
        assert text.casefold() not in painted.casefold()
    if count:
        assert label in painted
    else:
        assert "CONSENSUS  " not in words
    if median is None:
        assert "~#" not in painted
    else:
        assert f"#{median}" in painted


def test_prospect_card_preview_bypasses_legacy_png_cache(prospect_card, monkeypatch):
    from collections import OrderedDict
    from unittest.mock import Mock

    monkeypatch.setitem(app_module.app.config, "TESTING", False)
    monkeypatch.setattr(app_module, "_png_cache_generation", lambda: "unchanged-snapshot")
    path = f"/prospects/player-card/{prospect_card.id}.png"
    client = app_module.app.test_client()
    preview = client.get(path.removesuffix(".png"))
    assert preview.status_code == 200
    versioned = f"{path}?v={app_module._PROSPECT_CARD_VERSION}"
    assert versioned in preview.get_data(as_text=True)
    legacy_key = ("unchanged-snapshot", path, ())
    old_value = (b"legacy image", {"Content-Type": "image/png"})
    cached = OrderedDict({
        legacy_key: old_value,
        ("unchanged-snapshot", path, (("card_version", "aggregate-1"),)): old_value,
        ("unchanged-snapshot", path, (("card_version", "current-skills-1"),)): old_value,
    })
    monkeypatch.setattr(app_module, "_PNG_CACHE", cached)
    render = Mock(wraps=app_module._prospect_player_card_png)
    monkeypatch.setattr(app_module, "_prospect_player_card_png", render)
    cold = client.get(path)
    warm = client.get(versioned)
    assert cold.status_code == warm.status_code == 200
    assert cold.mimetype == warm.mimetype == "image/png"
    assert cold.data.startswith(b"\x89PNG\r\n\x1a\n")
    assert cold.data == warm.data
    render.assert_called_once()
    assert render.call_args.args == (prospect_card,)
    assert render.call_args.kwargs["card_position_rank"] == 1
    valuation = render.call_args.kwargs["valuation"]
    assert valuation["preset"] == "5x5" and valuation["rows"][prospect_card.id]["rank"] == 7


@pytest.mark.parametrize("mode,headers", [("prospects", {"HX-Request": "true"}), ("dd_dynasty", {})])
def test_card_explains_mlb_value_used_for_fantasy_rank(prospect_card, monkeypatch, mode, headers):
    row = replace(prospect_card, value=44.08, value_by_preset={"5x5": 44.08}, prospect_rank=10,
                  role="hitter", mlb_stat_line={"pa": 40},
                  context={"prospect_model_rank": 75, "prospect_curve": {
                      "method": "v10_1_prospect_rank_curve", "rank": 75, "role": "hitter",
                      "curve_value_by_preset": {"5x5": 23.14},
                      "mlb_layer_value_by_preset": {"5x5": 44.08},
                  }})
    monkeypatch.setattr(app_module.dd_store, "get_by_id", lambda _: row)
    monkeypatch.setattr(app_module.dd_store, "get_all", lambda: [row])
    response = app_module.app.test_client().get(f"/player/{row.id}?mode={mode}", headers=headers)
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert _rank_tiles(body) == [("VC Scout", "#75"), ("Dynasty Prospect (5×5)", "#10"), ("Overall Dynasty", "#101")]
    note = re.search(r'<p class="profile-note prospect-rank-read">([^<]+)</p>', body)
    assert note and "His fantasy rank uses his projected ten-year MLB value." in note[1]


@pytest.mark.parametrize("curve,mlb,final", [
    (23.14, 23.14, 23.14), (23.14, 18, 23.14), (23.14, 44.08, 29),
    (None, 44.08, 44.08), (23.14, None, 44.08), (23.14, 44.08, None),
    (float("nan"), 44.08, 44.08), (23.14, float("inf"), float("inf")), (0, True, True),
])
def test_fantasy_rank_source_needs_complete_winning_5x5_evidence(prospect_card, curve, mlb, final):
    # A floor in points can set the shared flag independently of 5×5.
    row = replace(prospect_card, value_by_preset={"5x5": final}, context={"prospect_curve": {
        "method": "v10_1_prospect_rank_curve", "role": "hitter", "rank": 12,
        "curve_value_by_preset": {"5x5": curve, "points": 4},
        "mlb_layer_value_by_preset": {"5x5": mlb, "points": 10}, "mlb_layer_floor": True,
    }})
    assert row.fantasy_rank_source("5x5", final) != "mlb"


@pytest.mark.parametrize("mode, expected_value, expected_rank, expected_preset", [
    # AUDIT: score headline P#7 -> VC Scout rank 12; 5x5 value P# stays 7.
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


@pytest.mark.parametrize("mode", ["prospects", "dd_dynasty"])
def test_rendered_player_detail_keeps_interval_only_with_prospect_score(
    prospect_card, mode,
):
    response = app_module.app.test_client().get(
        f"/player/{prospect_card.id}?mode={mode}&preset=sv_hld",
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert '<span class="headline-value"><span>SV+HLD dynasty value</span>64.0</span>' in body
    assert _rank_tiles(body) == [("VC Scout", "#12"), ("Dynasty Prospect (SV+HLD)", "#1"), ("Overall Dynasty", "#1")]
    assert "prospect-rank-read" not in body
    assert "Medium confidence" in body
    assert "VC Scout grade uncertainty" in body
    assert "This medium VC Scout grade range shows confidence in the prospect model" in body
    for interval_text in ("68.9", "82.9", "68.88", "82.88", "Range 69", "14.0", "plus/minus", "±"):
        assert interval_text not in body
    if mode == "prospects":
        assert 'class="card-chip">Prospect tier ' not in body  # Published bands belong to standard 5×5.
        assert f'href="/prospects/player-card/{prospect_card.id}?format=sv_hld"' in body
        assert 'class="detail-section form-curve-section"' not in body
    else:
        assert f'href="/dynasty/player-card/{prospect_card.id}?preset=sv_hld"' in body


def test_standard_fantasy_card_keeps_its_published_prospect_tier(prospect_card):
    response = app_module.app.test_client().get(
        f"/player/{prospect_card.id}?mode=prospects&rank_by=fantasy&format=5x5",
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert '<span class="card-chip">Prospect tier 1</span>' in response.get_data(as_text=True)


@pytest.mark.parametrize("curve_value, latest, preset, chart", [
    (68.55, 68.55, "5x5", True), (55.0, 68.55, "5x5", False), (68.55, 75.88, "5x5", False),
    (68.55, 68.55, "sv_hld", False), (68.55, 68.55, "ops_7x7", False),
])
def test_prospect_history_uses_only_comparable_dated_dynasty_values(prospect_card, monkeypatch, curve_value, latest, preset, chart):
    row = replace(prospect_card, value_history=tuple(
        (f"2026-11-{day}", latest) for day in range(23, 30)
    ), context={**prospect_card.context, "prospect_curve": {
        "method": "v10_1_prospect_rank_curve", "curve_value_by_preset": {"5x5": curve_value},
    }})
    monkeypatch.setattr(app_module.dd_store, "get_by_id", lambda _: row)
    body = app_module.app.test_client().get(
        f"/player/{row.id}?mode=prospects&preset={preset}", headers={"HX-Request": "true"},
    ).get_data(as_text=True)
    assert ('<svg class="form-curve"' in body) is chart
    assert ("Dated VC Scout ranks priced on the current 5×5 dynasty curve" in body) is chart
    assert "short-value-history" not in body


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


@pytest.mark.parametrize(("scout_update", "public_rank"), [
    ({"stale_scout_sample_season": 2024}, None),
    ({"scout_list_rank": 11}, 11),
    ({}, 12),
])
def test_both_share_images_use_the_public_scout_status(prospect_card, monkeypatch, tmp_path, scout_update, public_rank):
    from PIL import ImageDraw
    from web.rank_history_store import RankHistoryStore

    monkeypatch.setitem(app_module.app.config, "TESTING", True)
    row = replace(prospect_card, mlbam_id=123, context={**prospect_card.context, **scout_update})
    monkeypatch.setattr(app_module.dd_store, "get_by_id", lambda _: row)
    monkeypatch.setattr(app_module.dd_store, "get_all", lambda: [row])
    history = tmp_path / "history.json"
    history.write_text(json.dumps({"players": {"123": {"series": [
        ["2026-11-28", 18], ["2026-11-29", public_rank or 12],
    ]}}}), encoding="utf-8")
    monkeypatch.setattr(app_module, "rank_history_store", RankHistoryStore(
        history, withheld_ids=[123] if public_rank is None else [],
    ))

    painted = []
    draw_text = ImageDraw.ImageDraw.text

    def capture_text(draw, xy, value, *args, **kwargs):
        painted.append(str(value))
        return draw_text(draw, xy, value, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", capture_text)
    client = app_module.app.test_client()
    for surface in ("dynasty", "prospects"):
        painted.clear()
        response = client.get(f"/{surface}/player-card/{row.id}.png")
        assert response.status_code == 200 and response.data.startswith(b"\x89PNG\r\n\x1a\n")
        text = " ".join(painted)
        assert painted
        if public_rank is None:
            assert "now #" not in text and "Scouting rank #" not in text and "VC Scout rank #" not in text
        elif surface == "dynasty":
            assert f"Scouting rank #{public_rank}" in text
        else:
            assert f"VC Scout rank #{public_rank}" in text and f"#{public_rank} on Nov 29, 2026" in text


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
    assert fields["value_notes"] == ["Medium confidence"]
    assert "5×5" not in fields["subtitle"]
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
    read = "J.D. hit .305 in St. Louis. xSLG rose. His contact held. Later detail."
    monkeypatch.setattr(app_module, "_prospect_player_card_read", lambda *args, **kwargs: read)
    png = app_module._prospect_player_card_png(prospect_card)

    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    # AUDIT: model score and rank get scouting labels, rather than value-order P#7.
    assert "VC SCOUT GRADE" in rendered
    assert read.removesuffix(" Later detail.") in " ".join(rendered)
    assert "Later detail." not in " ".join(rendered)
    assert not any(text.startswith(("FORM  ", "VALUE  ")) for text in rendered)
    assert "VC Scout rank #12" in rendered
    assert "Dynasty Prospect Rank (5×5) #7" in rendered
    assert "75.9" in rendered
    assert f"{prospect_card.dynasty_value:.1f}" not in rendered
    assert "VC Scout grade range 68.9-82.9" in rendered
    assert len(range_boxes) == 1
    assert range_boxes[0][2] <= 984
    assert range_boxes[0][3] <= 368


@pytest.mark.parametrize("scouting_rank, rank_text", [
    (12, "VC Scout rank #12"),
    (None, "VC Scout rank n/a"),
])
def test_prospect_png_keeps_full_dated_rank_receipt_with_consensus_chip(
    prospect_card, monkeypatch, scouting_rank, rank_text,
):
    from PIL import ImageDraw

    row = replace(prospect_card, prospect_rank=scouting_rank, source_ranks={"hkb": 30, "pipeline": 40}, context={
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
    assert any("#35" in label and "2 boards" in label for label in rendered)
    assert "RANK  " in rendered
    assert caption in rendered
    assert rank_text in rendered
    assert bounds[caption][2] <= 984
    assert bounds[rank_text][2] <= 984
