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
    response = site.app.test_client().get(f"/player/{row.id}?mode=prospects", headers={"HX-Request": "true"})
    assert response.status_code == 200

    html = response.get_data(as_text=True)
    assert 'class="draft-estimate-label">Draft estimate' in html and "#9" in html
    assert "2026 draft, pick 1 · Chicago White Sox" in html and "begins to count" in html
    assert (".167/.326/.333" in html) is with_stats
    assert ("$10,350,000" in html) is with_stats
    assert ("No pro stats on record yet." in html) is not with_stats
    assert all(marker not in html for marker in ("confidence-chip", "pct-row", "stat-cell", "Scouting score"))
