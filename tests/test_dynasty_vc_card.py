from bs4 import BeautifulSoup
import pytest

import app as vc
from league_values.models import PlayerProjection


def projection(mlbam_id, pool, stats):
    return PlayerProjection.from_dict({
        "id": f"mlbam_{mlbam_id}_{pool}", "name": "Fixture", "pool": pool,
        "stats": stats, "metadata": {"mlbam_id": str(mlbam_id)},
    })


def card(monkeypatch, player, matches, inline=True):
    steamer = {"hitting": {"PA": 625.663}, "pitching": {"IP": 70} if player.endswith("two_way") else None}
    actual = {"hitting": {"PA": 482}, "pitching": {"IP": 44} if player.endswith("two_way") else None}
    monkeypatch.setattr(vc, "context_season", lambda: 2026)
    monkeypatch.setattr(vc.store, "_projection_phase", "preseason_full_season")
    monkeypatch.setattr(vc.store, "_target_season", 2027)
    monkeypatch.setattr(vc, "_dynasty_vc_projections", lambda _: matches)
    monkeypatch.setattr(vc, "find_season_outlook_split", lambda *_: (steamer, actual, {}))
    with vc.app.test_client() as client:
        response = client.get(f"/player/{player}?mode=dd_dynasty",
                              headers={"HX-Request": "true"} if inline else {})
    assert response.status_code == 200
    return BeautifulSoup(response.data, "html.parser")


@pytest.mark.parametrize("inline", [True, False])
def test_vc_is_the_default_and_steamer_expands_separately(monkeypatch, inline):
    page = card(monkeypatch, "vc_mlb_665742_hitter",
                [projection(665742, "hitter", {"PA": 512.5, "HR": 30})], inline)
    section = page.select_one(".season-comparison")
    first = section.select_one("tbody tr")
    assert first.th.get_text(strip=True) == "2027 VC projection"
    assert first.select_one('[data-stat="PA"]').get_text(strip=True) == "512.5"
    actual = section.find("th", string="2026 actual").parent
    assert actual.select_one('[data-stat="PA"]').get_text(strip=True) == "482"
    comparison = section.select_one("details")
    assert not comparison.has_attr("open") and "Steamer" in comparison.summary.get_text()
    assert comparison.select_one('td[data-stat="PA"]').get_text(strip=True) == "625.7"
    opportunity = next(h.parent for h in page.select("h4") if h.get_text(strip=True).startswith("Opportunity"))
    assert "512.5 PA" in opportunity.get_text(" ", strip=True) and "VC" in opportunity.get_text()
    assert "147 PA" not in opportunity.get_text() and "Steamer" not in opportunity.get_text()


def test_missing_vc_hitter_uses_no_substitute(monkeypatch):
    page = card(monkeypatch, "vc_mlb_665742_hitter", [])
    section = page.select_one(".season-comparison")
    assert "No 2027 VC projection" in section.get_text(" ", strip=True)
    assert section.select_one("details").select_one('td[data-stat="PA"]').get_text(strip=True) == "625.7"
    assert section.find("th", string="2026 actual")
    assert not section.find("th", string="2027 VC projection")


def test_two_way_card_preserves_missing_vc_side_and_comparison(monkeypatch):
    page = card(monkeypatch, "vc_mlb_660271_two_way",
                [projection(660271, "starter", {"IP": 107, "K": 123, "GS": 20})])
    section = page.select_one(".season-comparison")
    assert "No 2027 VC projection" in section.get_text(" ", strip=True)
    assert section.select('td[data-stat="IP"]')[0].get_text(strip=True) == "107.0"
    comparison = section.select_one("details")
    assert comparison.select_one('td[data-stat="PA"]') and comparison.select_one('td[data-stat="IP"]')
