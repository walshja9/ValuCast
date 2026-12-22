"""Dynasty badge ranks must follow the same player-role and preset as exports."""
from types import SimpleNamespace

from bs4 import BeautifulSoup
import pytest

import app as site


def test_rank_is_role_specific_and_missing_preset_is_not_standard():
    def player(role, points):
        return SimpleNamespace(mlbam_id=1, role=role, is_prospect=True, prospect_rank=9,
                               context={"fantasy_prospect_rank_by_preset": {"5x5": 9, "points": points}})

    bat, arm = player("hitter", 5), player("pitcher", 13)
    assert site._dynasty_prospect_rank(bat, "points") == 5
    assert site._dynasty_prospect_rank(arm, "points") == 13
    assert site._dynasty_prospect_rank(arm, "obp") is None
    arm.context = {}
    assert site._dynasty_prospect_rank(arm, "points") is None
    assert site._dynasty_prospect_rank(arm, None) == 9
    assert site._dynasty_prospect_rank(arm, "5x5") == 9
    bat.is_prospect = False
    assert site._dynasty_prospect_rank(bat, "points") is None


def test_filtered_dynasty_rows_keep_format_ranks(monkeypatch):
    monkeypatch.setenv("VALUCAST_DYNASTY_PRESET_VALUE", "1")
    if not site.dd_store.is_available:
        pytest.skip("Public Dynasty snapshot unavailable")
    prospects = [r for r in site.dd_store.get_all() if r.is_prospect]
    player = next(r for r in prospects if not r.is_draft_slot_only and
                  (r.context or {}).get("fantasy_prospect_rank_by_preset", {}).get("points")
                  not in (None, r.prospect_rank))
    ranks = player.context["fantasy_prospect_rank_by_preset"]
    client = site.app.test_client()
    for preset in ("5x5", "points", "5x5"):
        response = client.get("/dynasty", query_string={"preset": preset, "search": player.name,
                                                        "universe": "prospect"})
        assert response.status_code == 200
        row = BeautifulSoup(response.data, "html.parser").find("tr", attrs={"data-player-id": player.id})
        assert row.select_one(".prospect-rank-badge").get_text(strip=True) == f"P#{ranks[preset]}"
        assert row["data-dynasty-rank"] == row.select_one(".col-rank").get_text(strip=True).replace(",", "")
