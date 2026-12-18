from pathlib import Path

from bs4 import BeautifulSoup

import app as site

ROOT = Path(__file__).resolve().parents[1]


def test_phone_dynasty_board_keeps_the_clubs_tab():
    page = BeautifulSoup(site.app.test_client().get("/").data, "html.parser")
    tabs = [link.get_text(strip=True) for link in page.select(".site-nav > a.site-nav-link")]
    assert tabs == ["Dynasty", "Prospects", "Redraft", "Clubs"]
    # The phone menu hides its Clubs link, so the board must not hide the tab as well.
    css = (ROOT / "static/dynasty-board.css").read_text(encoding="utf-8")
    assert ".site-nav-link:nth-of-type" not in css


def test_roster_labels_keep_league_acronyms():
    assert site._format_context_label("active_mlb_roster") == "Active MLB Roster"
    assert site._format_context_label("milb_il") == "MiLB IL"
    assert site._format_context_label("everyday_regular") == "Everyday Regular"
    assert site._format_context_label("") is None


def test_empty_search_names_the_query_and_offers_to_clear_it():
    client = site.app.test_client()
    for board in ("/dynasty", "/redraft"):
        page = BeautifulSoup(client.get(board, query_string={"search": "zzzzqq"}).data, "html.parser")
        empty = page.select_one(".no-results")
        assert "zzzzqq" in empty.get_text()
        assert empty.select_one("button").get_text(strip=True) == "Clear search"


def test_error_page_footer_does_not_describe_a_board():
    page = BeautifulSoup(site.app.test_client().get("/no-such-page").data, "html.parser")
    footer = page.select_one(".site-footer").get_text(" ", strip=True)
    assert "Redraft" not in footer
    assert page.select_one('.site-footer a[href="/methodology"]')
