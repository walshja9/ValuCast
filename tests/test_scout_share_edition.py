"""The user's filtered Scout order and share exports use the same ranked edition."""
from types import SimpleNamespace

import pytest

import app as site


@pytest.fixture
def client(monkeypatch):
    def player(pid, name, rank):
        return dict(mlbam_id=pid, name=name, clean_rank=rank, listed_role=None,
                    forecast_role="hitter" if rank else None, listing_state="ranked" if rank else "signed_unranked",
                    grade=58.5 if rank else None)

    rows = [player(1101, "Example Hitter", 44), player(1102, "Example Draftee", None)]
    edition = SimpleNamespace(board=dict(players=rows, grading_season=2026, forecast_window=[2027, 2032]),
                              by_id={r["mlbam_id"]: r for r in rows}, details={}, dynasty_by_id={},
                              prices=dict(players={}, formats=["5x5"], dynasty=[]))
    monkeypatch.setattr(site, "SCOUT_MANIFEST", {"release_date": "2026-12-08"})
    monkeypatch.setitem(site.app.extensions, "public_scout", edition)
    monkeypatch.setitem(site.app.config, "SCOUT_FACT_SOURCES", lambda: ({}, {}))
    return site.app.test_client()


def test_filtered_graphic_keeps_global_rank(client):
    response = client.get("/prospects/share-card.svg?search=Example+Hitter")
    assert response.status_code == 200
    assert b"Example Hitter" in response.data and b">#44</text>" in response.data
    assert b">#1</text>" not in response.data
    assert b"Rank numbers are local" not in response.data


def test_unranked_player_is_shareable_without_an_invented_rank(client):
    response = client.get("/prospects/share-card.svg?search=Example+Draftee&state=signed_unranked")
    assert response.status_code == 200
    assert b"Example Draftee" in response.data and b">#1</text>" not in response.data
    preview = client.get("/prospects/player-card/vc_prospect_1102_scout")
    assert preview.status_code == 200 and b"Example Draftee" in preview.data
    image = client.get("/prospects/player-card/vc_prospect_1102_scout.png")
    assert image.status_code == 200 and image.data.startswith(b"\x89PNG")
