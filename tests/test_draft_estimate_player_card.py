"""A draft estimate may precede both a pro stat line and an earned model rank."""
from types import SimpleNamespace

import pytest

import app as site


@pytest.mark.parametrize("with_stats", [True, False])
def test_draft_card_displays_only_recorded_facts(monkeypatch, with_stats):
    row = SimpleNamespace(
        id="vc_prospect_123456_hitter",
        name="Test Hitter",
        prospect_rank=9,
        draft_estimate_rank=8,
        is_prospect=True,
        is_draft_slot_only=True,
        context={"observed_sample": {"level": "A+", "pa": 46}} if with_stats else {},
        prospect_components={"slot_start": {
            "draft_year": 2026, "pick": 1, "draft_team": "Chicago White Sox",
            "signing_bonus": 10350000 if with_stats else None,
        }},
        stat_line={"avg": .167, "obp": .326, "slg": .333} if with_stats else None,
    )
    store = SimpleNamespace(is_available=True, get_by_id=lambda identifier: row)
    monkeypatch.setattr(site, "dd_store", store)
    monkeypatch.setattr(site, "_prospect_valuation", lambda args: {
        "rows": {row.id: {"rank": 9, "overall": 131}}, "preset": "5x5", "label": "5×5",
        "fantasy_pool_size": 3226, "fantasy_pool_label": "prospect entries",
        "overall_pool_size": 4496, "overall_pool_label": "player entries",
    })
    response = site.app.test_client().get(f"/player/{row.id}?mode=prospects", headers={"HX-Request": "true"})
    assert response.status_code == 200

    html = response.get_data(as_text=True)
    assert "#9" in html and "of 3,226 prospect entries" in html
    assert "His fantasy rank among prospects." in html
    assert "<details" not in html and "<summary" not in html
    secondary = html.split("<dt>Overall Dynasty</dt>", 1)[1].split("</dl>", 1)[0]
    assert html.index("Dynasty Prospect (5×5)") < html.index("<dt>Overall Dynasty</dt>")
    assert "#131" in secondary and "of 4,496 player entries" in secondary
    assert "His fantasy rank among all players, majors and minors." in secondary
    assert 'href="/methodology#draft-estimate">Based on draft position</a>' in html
    assert not any(label in html for label in ("Draft estimate", "#8"))
    assert "2026 draft, pick 1 · Chicago White Sox" in html
    assert (".167/.326/.333" in html) is with_stats
    assert ("$10,350,000" in html) is with_stats
    assert ("No pro stats on record yet." in html) is not with_stats
    assert all(marker not in html for marker in ("confidence-chip", "pct-row", "stat-cell", "Scouting score"))


def test_draft_estimate_explanation_on_player_route_uses_points_and_league_budget(monkeypatch):
    row = SimpleNamespace(
        id="pick1", name="Drafted Hitter", is_prospect=True, is_draft_slot_only=True,
        draft_estimate_rank=8, prospect_components={"slot_start": {"pick": 1}},
        context={"prospect_curve": {"method": "v10_1_prospect_rank_curve", "rank": 8, "role": "hitter",
                                  "t": 22.85, "curve_value_by_preset": {"points": 51.34}}},
    )
    monkeypatch.setattr(site, "dd_store", SimpleNamespace(is_available=True, get_by_id=lambda _: row))
    monkeypatch.setattr(site, "_prospect_valuation", lambda args: {
        "rows": {row.id: {"rank": 9, "overall": 100, "value": 51.34}},
        "preset": "points", "label": "Points",
    })

    def metadata(settings, preset):
        assert settings.budget == 400 and preset == "points"
        return {row.id: 12}, {}

    monkeypatch.setattr(site, "_dynasty_metadata", metadata)
    html = site.app.test_client().get("/player/pick1?mode=prospects&format=points&budget=400",
                                      headers={"HX-Request": "true"}).get_data(as_text=True)
    assert "Draft estimate · $22.85" in html and "hitters taken at pick 1" in html
    assert "Dynasty score (Points) · 51.3/100" in html and "Auction bid in your league · $12" in html
    assert "12 teams · $400" in html
