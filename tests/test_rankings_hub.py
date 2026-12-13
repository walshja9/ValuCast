from types import SimpleNamespace
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
import pytest

import app as site


def test_hub_uses_each_published_date_and_preserves_rankings_links(monkeypatch):
    monkeypatch.setattr(site, "dd_store", SimpleNamespace(generated_at="2026-12-08T23:45:00-05:00"))
    monkeypatch.setattr(site.store, "_as_of", "2026-12-06")
    monkeypatch.setattr(site, "SCOUT_MANIFEST", {"release_date": "2026-12-07", "launch_date": "2026-12-01"})
    monkeypatch.setitem(site.app.extensions, "public_scout", SimpleNamespace(
        prices={"snapshot_generated_at": "2026-12-09T10:00:00Z"}, board={"grading_season": 2025}))
    client = site.app.test_client()
    response = client.get("/boards")
    assert response.status_code == 200
    doc = BeautifulSoup(response.data, "html.parser")
    assert "Redraft values use" not in doc.select_one("#footer-provenance").get_text()
    assert doc.select_one('a[href="/scout/distribution"]')
    cards = {card["data-board"]: card for card in doc.select("a.rankings-card[data-board]")}
    assert {name: card["href"] for name, card in cards.items()} == {name: "/" + name for name in ("dynasty", "prospects", "redraft")}
    assert cards["dynasty"]["data-edition"].startswith("2026-12-09T04:45:00")
    assert cards["prospects"]["data-edition"] == "2026-12-07"
    assert "Graded through the 2025 season" in cards["prospects"].get_text()
    assert [time["datetime"] for time in cards["prospects"].select("time")] == ["2026-12-07", "2026-12-09"]
    assert cards["redraft"]["data-edition"] == "2026-12-06"
    assert all(card.select_one("[data-new-edition]")["hidden"] == "" for card in cards.values())
    assert doc.select_one('nav a[href="/boards"][aria-current="page"]')
    redirect = client.get("/rankings?mode=dd_dynasty&format=obp", headers={"Accept": "text/html"})
    assert redirect.status_code == 302 and urlsplit(redirect.location).path == "/dynasty"
    assert "format=obp" in redirect.location


@pytest.mark.parametrize("value", [None, "", "2026-02-31", "2026-12-01T19:30:00", "not a date"])
def test_missing_and_ambiguous_board_dates_do_not_offer_badges(monkeypatch, value):
    monkeypatch.setattr(site.store, "_as_of", value)
    doc = BeautifulSoup(site.app.test_client().get("/boards").data, "html.parser")
    redraft = doc.select_one('a[data-board="redraft"]')
    assert not redraft.get("data-edition") and not redraft.select_one("time")
    assert "Date unavailable" in redraft.get_text(" ", strip=True)


def test_legacy_prospects_uses_its_snapshot_without_scout_dates(monkeypatch):
    monkeypatch.setattr(site, "SCOUT_MANIFEST", None)
    monkeypatch.delitem(site.app.extensions, "public_scout", raising=False)
    monkeypatch.setattr(site, "dd_store", SimpleNamespace(generated_at="2026-03-05T13:30:00Z"))
    doc = BeautifulSoup(site.app.test_client().get("/boards").data, "html.parser")
    prospect = doc.select_one('a[data-board="prospects"]')
    assert prospect["data-edition"] == "2026-03-05T13:30:00+00:00"
    assert len(prospect.select("time")) == 1
    assert "Snapshot updated" in prospect.get_text() and "Scout edition" not in prospect.get_text()


def test_only_whole_board_pages_record_visits():
    client = site.app.test_client()
    for page in ("dynasty", "prospects", "redraft"):
        response = client.get("/" + page)
        assert response.status_code == 200
        doc = BeautifulSoup(response.data, "html.parser")
        script = doc.select_one('script[src$="/rankings-visits.js"]')
        assert script and script.get("data-board") == page and script.get("data-edition")
    for path in ("/scout/organizations", "/missing-rankings-page", "/rankings?mode=categories"):
        response = client.get(path, headers={"HX-Request": "true"})
        assert b"rankings-visits.js" not in response.data
