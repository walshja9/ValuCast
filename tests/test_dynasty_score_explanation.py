from types import SimpleNamespace

import app as site
from web.league_settings import LeagueSettings
from web.public_snapshot_models import PublicSnapshotRow


def render(row, preset, score, bid=0):
    explanation = site._dynasty_score_explanation(row, preset, score)
    return site.app.jinja_env.get_template("partials/_dynasty_score_explanation.html").render(
        row=row, score_explanation=explanation, target_season=2027,
        card_prospect_format_label="Points" if preset == "points" else "5×5",
        card_dollars=bid, card_league_settings=LeagueSettings(teams=15, budget=300),
    ).strip()


def test_standard_mlb_trace_keeps_zero_negative_and_adjusted_dollars():
    chain = {"dollars": -1.25, "T": 2.5, "order": 0.0}
    row = SimpleNamespace(is_prospect=False, context={"components": {"chain": chain}})
    html = render(row, "5x5", 4.7)
    assert "<summary>How we got this</summary>" in html and " open" not in html
    assert "2027 projected season value · $-1.25" in html
    assert "Ten-year dynasty value · $2.50" in html and "rank him is $0.00" in html
    assert "4.7/100" in html and "Auction bid in your league · $0" in html
    assert "15 teams · $300" in html
    assert not render(row, "points", 4.7)
    del chain["dollars"]
    html = render(row, "5x5", 4.7, None)
    assert "projected season value · Unavailable" in html and "Auction bid in your league · Unavailable" in html


def test_prospect_explanation_uses_the_selected_formats_actual_winner():
    row = PublicSnapshotRow.from_snapshot({
        "id": "p", "name": "Example", "player_type": "prospect", "rank": 40, "value": 30,
        "value_source": "valucast_prospect_rank_curve_v10_1", "value_scale": "0-100",
        "value_by_preset": {"5x5": 30, "points": 40}, "updated_at": "2026-12-05",
        "context": {"prospect_model_rank": 18, "prospect_curve": {
            "method": "v10_1_prospect_rank_curve", "rank": 18, "role": "pitcher", "t": 0,
            "curve_value_by_preset": {"5x5": 30, "points": 25},
            "mlb_layer_value_by_preset": {"5x5": 25, "points": 40},
        }},
    })
    standard = render(row, "5x5", 30)
    assert "Prospect starting value · $0.00" in standard and "pitchers at VC Scout rank #18" in standard
    assert "30.0/100" in standard and "higher MLB score" not in standard
    points = render(row, "points", 40)
    assert "25.00/100" in points and "40.00/100" in points and "higher MLB score" in points
    assert not render(row, "points", 30)
    assert not render(row, None, None)
    row.context["prospect_curve"]["rank"] = 91
    points = render(row, "points", 40)
    assert "higher MLB score" in points and "VC Scout rank #91" not in points
