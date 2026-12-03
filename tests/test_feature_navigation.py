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
