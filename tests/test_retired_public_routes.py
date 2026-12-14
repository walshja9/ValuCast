"""Retired public views, aliases, and their downloads must stay unreachable."""
from html.parser import HTMLParser
from urllib.parse import urlsplit

import pytest

from app import app


RETIRED_PATHS = (
    "/intelligence", "/scoreboard", "/models", "/glossary", "/methodology/glossary",
    "/scouting", "/discipline-leaders", "/front-office", "/cards", "/trade",
    "/role-watch", "/board", "/board/2026-12-01", "/prospects/archive",
    "/prospects/archive/2026-12-01", "/backfields", "/prospects/backfields",
    "/farms", "/backfields/team/MIL", "/backfields/team/MIL/share-card",
    "/backfields/team/MIL/share-card.png", "/map", "/dynasty/map",
    "/api/value-map-players", "/movers", "/prospects/movers", "/gaps",
    "/methodology/historical-calls/disagreements", "/ledger",
    "/methodology/historical-calls", "/aotc-scorecard.json", "/gaps-ledger.json",
    "/receipts", "/methodology/historical-calls/receipts", "/buys", "/prospects/buys",
) + tuple(
    f"/{feature}/share-card{suffix}"
    for feature in ("trade", "ledger", "receipts", "scoreboard", "discipline-leaders",
                    "farms", "map", "buys", "movers")
    for suffix in ("", ".png")
)


@pytest.mark.parametrize("path", RETIRED_PATHS)
def test_old_link_is_gone_even_with_saved_settings(path):
    response = app.test_client().get(path, query_string={"preset": "points"})
    assert response.status_code == 404
    assert "Location" not in response.headers


def test_scout_record_accepts_existing_bookmarks_without_redirecting_to_the_retired_ledger():
    response = app.test_client().get("/track-record", query_string={"preset": "points"})
    assert response.status_code == 200
    assert "Location" not in response.headers
    assert b"/methodology/historical-calls" not in response.data


class Destinations(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = set()

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if name in {"href", "src", "action", "hx-get"} and value:
                self.urls.add(value)


@pytest.mark.parametrize("path", ("/", "/dynasty", "/prospects", "/redraft", "/methodology",
                                  "/rankings?mode=dd_dynasty", "/rankings?mode=prospects"))
def test_retained_pages_do_not_advertise_old_destinations(path):
    response = app.test_client().get(path)
    assert response.status_code == 200
    parser = Destinations()
    parser.feed(response.get_data(as_text=True))
    for value in parser.urls:
        url = urlsplit(value)
        if url.netloc not in {"", "valucast.app", "www.valucast.app"}:
            continue
        assert url.path not in RETIRED_PATHS
        assert value.lower() != "mailto:valucast.feedback@gmail.com"
