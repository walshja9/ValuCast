"""Contract checks for the public Scout tools and their links to current boards."""
import csv
import io
import json
from hashlib import sha256
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
import pytest

import app as site
from web import track_record


@pytest.fixture
def client():
    return site.app.test_client()


def page(client, url):
    response = client.get(url, follow_redirects=True)
    assert response.status_code == 200
    return BeautifulSoup(response.data, "html.parser")


def test_preview_links_to_current_cards(client, monkeypatch):
    monkeypatch.setattr(track_record, "APPROVED_SCOUT", None)
    doc = page(client, "/track-record?q=807739")
    assert "Forecast preview" in doc.text and "Locked on" not in doc.text
    rows = doc.select("tbody tr")
    assert len(rows) == 1
    assert rows[0].select_one("th a")["href"] == "/scout/players/807739"
    assert [cell.text for cell in rows[0].select("td")] == ["68%", "26%", "5%", "1%"]
    card = page(client, rows[0].select_one("th a")["href"])
    assert "subject to change" in card.select_one("[data-track-record]").text
    assert card.select_one("[data-track-record] a")["href"].endswith("q=807739")
    assert "ValuCast H+P" in card.text and "Steamer" in card.text
    assert client.get("/track-record?edition=other").status_code == 404


def test_preview_follows_board_and_ignores_saved_files(client, tmp_path, monkeypatch):
    monkeypatch.setattr(track_record, "APPROVED_SCOUT", None)
    monkeypatch.setattr(track_record, "ARCHIVES", tmp_path)
    (tmp_path / "2026-scout.json").write_text('{"calls":[]}')
    row = site.app.extensions["public_scout"].by_id[807739]
    monkeypatch.setitem(row, "p_star", 0.21)
    doc = page(client, "/track-record?q=807739")
    assert doc.select_one("tbody td").text == "21%"
    assert "Forecast preview" in doc.text
    assert [p.name for p in tmp_path.iterdir()] == ["2026-scout.json"]


def test_approved_example_stays_fixed_on_refresh_and_fails_closed(client, tmp_path, monkeypatch):
    # Fabricated edition to exercise pinning without choosing an actual baseline.
    monkeypatch.setattr(track_record, "ARCHIVES", tmp_path)
    path = tmp_path / "example.json"
    data = json.dumps({"date": "2026-12-01", "window": [2027, 2032], "calls": [
        {"id": 807739, "rank": 42, "name": "Example", "milestones": [0.80, 0.60, 0.12]}]}).encode()
    monkeypatch.setattr(track_record, "APPROVED_SCOUT", (path.name, sha256(data).hexdigest()))
    assert "withheld" in page(client, "/track-record").text
    path.write_bytes(data)
    row = site.app.extensions["public_scout"].by_id[807739]
    for change in (0.18, 0.22):
        monkeypatch.setitem(row, "p_star", change)
        doc = page(client, "/track-record?q=807739")
        assert doc.select_one("tbody td").text == "12%"
        assert "Locked on" in doc.text and "#42" in doc.text
        assert "Official Scout forecast" in page(client, "/scout/players/807739").text
    path.write_bytes(b'{"calls":[]}')
    assert "withheld" in page(client, "/track-record").text
    assert track_record.card_record(807739, "pitcher", True) is None


def test_club_directory_distinguishes_whole_club_and_global_top_100(client):
    doc = page(client, "/scout/organizations")
    rows = doc.select("tbody tr")
    assert len(rows) >= 30
    total = 0
    for row in rows:
        club = parse_qs(urlsplit(row.select_one("th a")["href"]).query)
        assert list(club) == ["org"]
        count = int(row.select_one("td").get_text(strip=True).split("→")[0])
        total += count
        link = row.select_one("td a")
        assert bool(link) == bool(count)
        if count:
            assert parse_qs(urlsplit(link["href"]).query) == {
                **club, "rank_min": ["1"], "rank_max": ["100"]}
    assert total == 100
    first = rows[0]
    shortlist = page(client, first.select_one("td a")["href"])
    players = shortlist.select("li[data-mlbam-id]")
    assert len(players) == int(first.select_one("td").get_text(strip=True).split("→")[0])
    assert all(1 <= int(row["data-scout-rank"]) <= 100 for row in players)
    assert client.get("/scout/organizations.png").data.startswith(b"\x89PNG")


def test_search_keeps_position_in_club_and_draft_views(client):
    for filters in ("org=SEA", "draft_year=2026", "role=pitcher&callups=undebuted"):
        urls = "/scout/export.csv?" + filters
        rows = list(csv.DictReader(io.StringIO(client.get(urls).get_data(as_text=True))))
        second = rows[1]
        assert second["list_position"] == "2"
        query = filters + "&q=" + second["mlbam_id"]
        result = page(client, "/prospects?" + query)
        row = result.select_one("li[data-mlbam-id]")
        assert row["data-mlbam-id"] == second["mlbam_id"]
        assert "#2" in row.select_one(".rank-text").text
        match = list(csv.DictReader(io.StringIO(client.get("/scout/export.csv?" + query).get_data(as_text=True))))
        assert match == [second]
        image = client.get("/prospects/share-card.svg?limit=10&" + query)
        assert image.status_code == 200 and b"#2" in image.data
        preview = page(client, "/prospects/share-card?limit=10&" + query)
        saved = parse_qs(urlsplit(preview.select_one("a[download]")["href"]).query)
        for key, value in parse_qs(query).items():
            assert saved[key] == value



def test_displayed_milestones_reconcile_with_four_outcomes():
    from web.scout_rehearsal_views import board_odds, outcome_labels, outcome_percentages

    for full in (0, .001, .005, .125, .895, .894, .999, 1):
        for impact in (0, full / 2, full):
            part = (1 + full) / 2
            bands = outcome_percentages(part, full, impact)
            assert min(bands) >= 0 and sum(bands) == 100
            assert sum(bands[:2]) == int(f"{full:.0%}"[:-1])
            assert bands[0] == int(f"{impact:.0%}"[:-1])
            row = dict(grade=10, p_established=part, p_regular=full, p_star=impact)
            assert board_odds(row)[1][0] == outcome_labels(part, full, impact)[0]
    assert outcome_labels(.99, .894, .378) == ["38%", "51%", "10%", "1%"]
    assert outcome_labels(.6, .002, .001)[:2] == ["<1%", "<1%"]
    with pytest.raises(ValueError):
        outcome_percentages(.92, .4, .41)


def test_preseason_edition_includes_only_reviewed_ranks(client):
    doc = track_record.read_edition()
    assert doc["date"] == "2026-12-12" and doc["window"] == [2027, 2032]
    assert doc["source"]["revision"] == "99995ba9590b0e43fbc4fc7949f672b4d59a0d6e"
    assert len(doc["by_player"]) == len(doc["calls"]) == 3194
    assert [row["rank"] for row in doc["calls"]] == list(range(1, 3195))
    for row in doc["calls"]:
        part, full, impact = row["milestones"]
        assert 0 <= impact <= full <= part <= 1
        assert row["role"] in {"hitter", "pitcher"}
        assert len(row["display"]) == 4
    page_ = page(client, "/track-record?q=816113")
    assert [td.text for td in page_.select("tbody td")] == ["38%", "51%", "10%", "1%"]
    assert "Locked on" in page_.text and "#7" in page_.text
    assert "CHW" in page(client, "/track-record?q=807743").select_one("tbody th").text
