"""An expanded card and its shared graphic must describe the same valuation."""
from html import unescape
import re
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from PIL import ImageDraw

import app
from web.public_snapshot_models import PublicSnapshotRow


@pytest.fixture
def card(monkeypatch):
    row = PublicSnapshotRow.from_snapshot({
        "id": "card-fixture", "name": "Card Fixture", "player_type": "mlb", "role": "hitter",
        "positions": ["3B"], "rank": 12, "value": 94.7, "updated_at": "2026-12-03",
        "value_source": "mlb_dynasty", "value_scale": "0-100",
        "value_by_preset": {"5x5": 94.7, "7x7_ops": 86.3},
        "trend_delta": 18.0, "confidence": {"level": "high", "range": {"low": 92, "high": 97}},
        "context": {"value_history": [["2026-12-01", 76.7], ["2026-12-03", 94.7]],
                    "chart_value_history": [["2026-12-02", 92.7], ["2026-12-03", 94.7]]},
    })
    monkeypatch.setattr(app.dd_store, "get_by_id", lambda _: row)
    monkeypatch.setattr(app.dd_store, "get_all", lambda: [row])
    monkeypatch.setattr(app.dd_store, "filter", lambda **kwargs: [row])
    monkeypatch.setattr(type(app.dd_store), "is_available", property(lambda self: True))
    monkeypatch.setattr(app, "_preset_rank_by_id", lambda _: {row.id: 6})
    monkeypatch.setattr(app, "_artifact_context_for_row", lambda _: {})
    return app.app.test_client()


def test_scouting_prose_is_separate_from_workload_evidence(card, monkeypatch):
    monkeypatch.setattr(app.store, "_target_season", 2026)
    monkeypatch.setattr(app.store, "_projection_phase", "in_season_outlook")
    monkeypatch.setattr(app, "find_season_outlook_split", lambda *_: (
        {"hitting": {"PA": 552, "HR": 14}}, {}, {},
    ))
    monkeypatch.setattr(app, "_artifact_context_for_row", lambda _: {
        "scouting_report": {"report": "Contact quality was strong."},
        "role_profile": {"in_house_season": 2026, "projected_volume": 418, "projected_volume_unit": "PA"},
    })
    detail = card.get("/player/card-fixture?mode=dd_dynasty", headers={"HX-Request": "true"})
    assert detail.status_code == 200
    html = detail.get_data(as_text=True)
    assert "Contact quality was strong." not in html  # undated legacy prose
    assert html.index("<h4>Scouting read · Steamer") < html.index("14 HR")
    assert html.index("14 HR") < html.index('<h4>Opportunity <a')
    assert html.index('<h4>Opportunity <a') < html.index("418 PA")
    assert "Remaining 2026 season" in html
    assert 'href="/methodology#opportunity"' in html and 'href="/scouting?' not in html


@pytest.mark.parametrize("preset,score,chart", [("5x5", "94.7", True), ("7x7_ops", "86.3", False)])
def test_expanded_card_and_share_use_same_score_and_history(card, preset, score, chart):
    url = f"/player/card-fixture?mode=dd_dynasty&preset={preset}&fit_cats=OPS"
    fragment = card.get(url, headers={"HX-Request": "true"})
    assert fragment.status_code == 200
    detail = fragment.get_data(as_text=True)
    assert f"</span>{score}</span>" in detail
    assert '<span class="headline-context">Dynasty</span>' not in detail
    assert '<svg class="form-curve"' not in detail
    assert 'short-value-history' not in detail
    standalone = card.get(url).get_data(as_text=True)
    assert ('7 days of history' if chart else 'unavailable for this scoring preset') in standalone
    if chart:
        assert "Range 92" in detail
    else:
        assert 'class="trend-chip ' not in detail
        assert "Range 92" not in detail
    preview_url = unescape(re.search(r'<a class="player-share-link"[^>]*href="([^"]+)"', detail)[1])
    preview = card.get(preview_url)
    assert preview.status_code == 200
    share = preview.get_data(as_text=True)
    score_label = "5x5" if chart else "7x7 OPS"
    assert f"{score_label} dynasty value" in share
    assert f"dynasty value card for {score_label}" in share
    png = urlsplit(unescape(re.search(r'<meta property="og:image" content="([^"]+)"', share)[1]))
    assert parse_qs(png.query) == {"preset": [preset], "fit_cats": ["OPS"]}
    canonical = urlsplit(unescape(re.search(r'<meta property="og:url" content="([^"]+)"', share)[1]))
    assert parse_qs(canonical.query) == parse_qs(png.query)
    painted = []
    draw_text = ImageDraw.ImageDraw.text

    def record_text(draw, xy, text, *args, **kwargs):
        painted.append(str(text))
        return draw_text(draw, xy, text, *args, **kwargs)

    with patch.object(ImageDraw.ImageDraw, "text", record_text), \
         patch.object(app, "_graphic_header", wraps=app._graphic_header) as header, \
         patch.object(app, "_graphic_brand_curve", wraps=app._graphic_brand_curve) as line, \
         patch.object(app, "_card_value_fields", wraps=app._card_value_fields) as fields:
        image = card.get(f"{png.path}?{png.query}")
    assert image.status_code == 200 and image.data.startswith(b"\x89PNG")
    assert card.get(f"{png.path}?{png.query}").data == image.data
    # The Dynasty export shows percentile bubbles and omits the history curve.
    line.assert_not_called()
    header.assert_not_called()
    values = app._card_value_fields(*fields.call_args.args)
    assert values["value"] == float(score)
    assert f"at {score}" in values["read_text"]
    assert values["momentum_label"] == ("UP +2.0 OVER 1D" if chart else "")
    assert score in painted
    assert not any(re.search(r"\b[57][x×][57]\b", text, re.I) for text in painted)
