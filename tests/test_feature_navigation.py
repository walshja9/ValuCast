import pytest


@pytest.mark.parametrize(("alias", "canonical"), [
    ("/movers", "/prospects/movers"),
    ("/backfields", "/prospects/backfields"),
    ("/buys", "/prospects/buys"),
    ("/receipts", "/methodology/historical-calls/receipts"),
    ("/gaps", "/methodology/historical-calls/disagreements"),
    ("/ledger", "/methodology/historical-calls"),
    ("/track-record", "/methodology/historical-calls"),
    ("/glossary", "/methodology/glossary"),
    ("/board", "/prospects/archive"),
    ("/board/2026-12-01", "/prospects/archive/2026-12-01"),
    ("/map", "/dynasty/map"),
])
def test_retired_bookmarks_and_canonical_pages_are_gone(alias, canonical):
    from app import app

    client = app.test_client()
    query = "preset=points&teams=15&team=NYM&team=MIL&q=R%26D"
    for url in (alias, canonical):
        response = client.get(url, query_string=query, follow_redirects=False)
        assert response.status_code == 404, url
        assert "Location" not in response.headers


@pytest.mark.parametrize("url", [
    "/trade?give=A&give=B&get=C", "/farms", "/backfields/team/MIL",
    "/trade/share-card.png", "/receipts/share-card.png", "/ledger/share-card.png",
    "/api/value-map-players", "/gaps-ledger.json",
])
def test_retired_pages_images_and_exports_have_no_public_view(url):
    from app import app

    assert app.test_client().get(url, follow_redirects=False).status_code == 404


@pytest.mark.parametrize(("url", "endpoint"), [
    ("/", "index"), ("/dynasty", "index"), ("/prospects", "index"), ("/redraft", "index"),
    ("/methodology", "methodology"), ("/compare", "compare"), ("/rankings", "rankings"),
    ("/prospects/share-card.png", "prospects_share_card_png"),
    ("/dynasty/share-card.png", "dynasty_share_card_png"),
    ("/redraft/share-card.png", "redraft_share_card_png"),
])
def test_board_reference_and_share_links_keep_their_original_views(url, endpoint):
    from app import app

    assert app.url_map.bind("localhost").match(url, method="GET")[0] == endpoint


def test_methodology_keeps_board_shell_and_readable_card_definitions():
    from app import app

    response = app.test_client().get("/methodology")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert '<nav class="methodology-index" aria-label="On this page">' in html
    assert 'href="#card-definitions"' in html
    assert 'id="card-definitions"' in html
    assert html.count('id="vc-theme-toggle"') == 1
    assert html.count('aria-label="Primary navigation"') == 1
    assert '<nav class="horizon-tabs"' not in html


@pytest.mark.parametrize("method, uses_all_stints", [
    (None, False), ("hitter_all_stints_primary_level_v1", True),
])
def test_methodology_describes_the_published_hitter_sample(monkeypatch, method, uses_all_stints):
    import app as site

    monkeypatch.setattr(site.public_snapshot_store, "prospect_performance_sample_method", method)
    html = site.app.test_client().get("/methodology").get_data(as_text=True)
    assert ("each stint counts in proportion to its plate appearances" in html) == uses_all_stints
    assert "Pitcher grades use the largest qualifying stint" in html
