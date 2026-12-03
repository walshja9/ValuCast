import csv
import io
import re
from urllib.parse import urlsplit

import pytest
from werkzeug.routing import RequestRedirect


@pytest.mark.parametrize(("old", "canonical", "endpoint"), [
    ("/movers", "/prospects/movers", "movers"),
    ("/backfields", "/prospects/backfields", "backfields"),
    ("/buys", "/prospects/buys", "buys"),
    ("/receipts", "/methodology/historical-calls/receipts", "receipts"),
    ("/gaps", "/methodology/historical-calls/disagreements", "gaps"),
    ("/ledger", "/methodology/historical-calls", "ledger"),
    ("/track-record", "/methodology/historical-calls", "ledger"),
    ("/glossary", "/methodology/glossary", "glossary"),
    ("/board", "/prospects/archive", "board_time_machine"),
    ("/board/2026-12-01", "/prospects/archive/2026-12-01", "board_time_machine"),
    ("/map", "/dynasty/map", "value_map"),
])
def test_saved_feature_route_permanently_lands_on_its_original_view(old, canonical, endpoint):
    from app import app

    adapter = app.url_map.bind("localhost")
    query = "preset=points&teams=15&window=14&give=A&give=B&get=C&q=R%26D"

    with pytest.raises(RequestRedirect) as info:
        adapter.match(old, method="GET", query_args=query)
    assert info.value.code == 308
    target = urlsplit(info.value.new_url)
    assert (target.path, target.query) == (canonical, query)
    view, values = adapter.match(target.path, method="GET")
    assert view == endpoint
    assert values == ({"date": "2026-12-01"} if old.endswith("2026-12-01") else {})


@pytest.mark.parametrize(("url", "endpoint"), [
    ("/trade", "trade"),
    ("/methodology", "methodology"),
    ("/farms", "farms"),
    ("/backfields/team/MIL", "backfields_team"),
    ("/trade/share-card.png", "trade_share_card_png"),
    ("/receipts/share-card.png", "receipts_share_card_png"),
    ("/ledger/share-card.png", "ledger_share_card_png"),
    ("/api/value-map-players", "value_map_players_api"),
    ("/gaps-ledger.json", "gaps_ledger_json"),
])
def test_unchanged_links_to_reference_teams_and_exports(url, endpoint):
    from app import app

    assert app.url_map.bind("localhost").match(url, method="GET")[0] == endpoint

@pytest.mark.parametrize(("url", "heading"), [
    pytest.param("/trade?give=A&give=B&get=C", "<h1>Trade calculator", id="saved-trade"),
    ("/movers?window=7", "PROSPECT MOVERS"),
    ("/backfields", 'id="call-up-desk"'),
    ("/buys", "Ahead of the Curve"),
    ("/receipts", "CALL-UP RECEIPTS"),
    ("/gaps", "<h1>Historical calls</h1>"),
    ("/ledger", "<h1>Historical calls</h1>"),
    ("/track-record", "<h1>Historical calls</h1>"),
    ("/glossary", "ValuCast Glossary"),
    ("/board/2019-01-01", "2019-01-01"),
    ("/map", "Dynasty rankings"),
    ("/methodology", 'aria-label="Reference"'),
    ("/farms", "Farm-System Rankings"),
])
def test_saved_feature_opens_its_own_page(url, heading):
    from app import app

    response = app.test_client().get(url, follow_redirects=True)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert heading in html
    assert html.count('id="vc-theme-toggle"') == 1
    assert 'data-vc-shell' in html and '<span class="vc-menu-label">Menu</span>' in html
    assert html.count('aria-label="Primary navigation"') == 1
    assert '<nav class="horizon-tabs"' not in html


def test_saved_archive_picker_preserves_selected_date_and_filters(monkeypatch):
    import app as site

    monkeypatch.setattr(site.board_time_machine_store, "available_dates", lambda: ["2026-12-01"])
    client = site.app.test_client()
    first = client.get("/board?date=2026-12-01&team=NYM&team=MIL")
    assert first.status_code == 308
    second = client.get(first.location)
    assert second.status_code == 302
    assert second.location == "/prospects/archive/2026-12-01?team=NYM&team=MIL"


@pytest.mark.parametrize(("url", "target", "fragment"), [
    ("/methodology/historical-calls/disagreements", "/methodology/historical-calls", ""),
    ("/dynasty/map", "/dynasty", ""),
    ("/map/share-card", "/dynasty", ""),
    ("/intelligence", "/methodology", ""),
    ("/front-office", "/methodology", ""),
    ("/models", "/methodology", "#model-verdicts"),
    ("/cards", "/dynasty", ""),
])
@pytest.mark.parametrize("query", ["", "?team=MIL&team=NYM&q=R%26D"])
def test_retired_page_redirects_temporarily(url, target, fragment, query):
    from app import app

    response = app.test_client().get(url + query)
    assert response.status_code == 302
    assert response.location == target + query + fragment


def test_value_map_png_is_retired():
    from app import app

    assert app.test_client().get("/map/share-card.png").status_code == 404


def test_retained_map_and_ledger_feeds_serve_json():
    from app import app

    client = app.test_client()
    players = client.get("/api/value-map-players")
    assert players.status_code == 200 and players.is_json
    payload = players.get_json()
    assert payload["count"] == len(payload["players"])
    ledger = client.get("/gaps-ledger.json")
    assert ledger.status_code == 200 and ledger.is_json
    assert "claims" in ledger.get_json()
    assert ledger.cache_control.max_age == 600


@pytest.mark.parametrize("url", [
    "/", "/dynasty", "/prospects", "/redraft", "/trade", "/methodology",
    "/methodology/glossary", "/methodology/historical-calls", "/prospects/backfields", "/scouting",
])
def test_kept_pages_have_no_retired_links(url):
    from app import app

    response = app.test_client().get(url)
    assert response.status_code == 200
    hrefs = re.findall(r"""<a\b[^>]*?\shref\s*=\s*["']([^"']*)["']""", response.get_data(as_text=True), re.I)
    retired = {
        "/gaps", "/methodology/historical-calls/disagreements", "/intelligence", "/front-office",
        "/models", "/map", "/dynasty/map", "/map/share-card", "/map/share-card.png", "/cards",
    }
    assert not retired.intersection(hrefs)


@pytest.mark.parametrize("url", ["/prospects/backfields", "/backfields/team/MIL"])
def test_backfields_retires_early_calls_section_and_tab(url):
    from app import app

    response = app.test_client().get(url)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'id="ahead-of-consensus"' not in html
    assert 'href="#ahead-of-consensus"' not in html
    assert ">Early Calls</a>" not in html


@pytest.mark.parametrize("query", [
    "rank_by=league&preset=ops_7x7",
    "rank_by=league&preset=roto_5x5",
    "rank_by=league&cats=HR,SB&pcats=K",
])
def test_saved_prospect_league_order_uses_default_board(query):
    from app import app

    client = app.test_client()
    default = client.get("/prospects")
    saved = client.get("/prospects?" + query)
    assert default.status_code == saved.status_code == 200
    html = saved.get_data(as_text=True)
    player_id = r'<tr\b[^>]*\sdata-player-id="([^"]+)"'
    default_ids = re.findall(player_id, default.get_data(as_text=True))
    assert default_ids
    assert re.findall(player_id, html) == default_ids
    assert "Your League #" not in html
    assert "league fit" not in html.lower()
    assert not re.search(r'class="[^"]*\bcoverage-notice\b', html)


def test_prospects_toolbar_has_one_filter_and_no_order_controls():
    from app import app

    response = app.test_client().get("/prospects")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    for retired in ('id="prospect-preset"', 'name="rank_by"', 'id="prospect-category-fit"',
                    'id="setup-panel"', 'Category fit'):
        assert retired not in html
    assert re.findall(r'<button\b[^>]*\saria-controls="toolbar-secondary"[^>]*>(.*?)</button>',
                      html, re.S) == ["Filter"]


def test_prospects_csv_ignores_saved_league_order():
    from app import app

    client = app.test_client()
    url = "/export?mode=prospects"
    default = client.get(url)
    saved = client.get(url + "&rank_by=league&preset=ops_7x7")
    assert default.status_code == saved.status_code == 200
    assert default.mimetype == saved.mimetype == "text/csv"
    rows = list(csv.reader(io.StringIO(default.get_data(as_text=True))))
    assert len(rows) > 1
    assert "League Rank" not in rows[0]
    assert list(csv.reader(io.StringIO(saved.get_data(as_text=True)))) == rows


def test_prospect_detail_retires_format_ranks_and_card_png_still_renders():
    from app import app, dd_store

    if not dd_store.is_available:
        pytest.skip("DD feed not available")
    row = next((r for r in dd_store.get_all() if r.is_prospect), None)
    if row is None:
        pytest.skip("No prospect rows available")
    client = app.test_client()
    detail = client.get(f"/player/{row.id}?mode=prospects", headers={"HX-Request": "true"})
    assert detail.status_code == 200
    assert "ranks by format" not in detail.get_data(as_text=True).lower()
    png = client.get(f"/prospects/player-card/{row.id}.png")
    assert png.status_code == 200
    assert png.mimetype == "image/png"
    assert png.data.startswith(b"\x89PNG\r\n\x1a\n")


def test_redraft_keeps_league_settings_button():
    from app import app

    response = app.test_client().get("/redraft")
    assert response.status_code == 200
    assert re.search(r'<button\b[^>]*\saria-controls="setup-panel"[^>]*>League settings</button>',
                     response.get_data(as_text=True))
