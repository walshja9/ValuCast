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
