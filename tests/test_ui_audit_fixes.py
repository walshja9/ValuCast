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


def _board(url):
    return BeautifulSoup(site.app.test_client().get(url).data, "html.parser")


def _stat_columns(query=""):
    """The category columns a hitter board and a pitcher board show, in order."""
    columns = []
    for pool in ("hitter", "pitcher"):
        page = _board(f"/dynasty?pool={pool}" + ("&" + query if query else ""))
        fields = [node["data-sort-field"] for node in page.select(".game-board > thead [data-sort-field^='stat-']")]
        columns += [field.removeprefix("stat-") for field in fields]
    return columns


def test_dynasty_board_shows_the_leagues_own_categories():
    presets = site.DYNASTY_VALUE_PRESETS
    for query, key in (("", "5x5"), ("preset=obp", "obp"), ("preset=7x7", "7x7")):
        assert _stat_columns(query) == list(presets[key]["cats"]) + list(presets[key]["pcats"]), key
    # "Standard 5x5" must not show the two extra categories it does not score.
    assert "OPS" not in _stat_columns()
    # The all-players board sizes its category block to the league as well.
    assert _board("/dynasty").select_one("th.col-production")["colspan"] == "5"
    assert _board("/dynasty?preset=7x7").select_one("th.col-production")["colspan"] == "7"
    # A reader's own category choice still wins over the league preset.
    assert _stat_columns("cats=R,HR,OBP&pcats=K,ERA") == ["R", "HR", "OBP", "K", "ERA"]
    # Points leagues have no categories of their own, so the board keeps its default stat view.
    assert sorted(_stat_columns("preset=points")) == sorted(site.DYNASTY_DEFAULT_CATS + site.DYNASTY_DEFAULT_PCATS)


def test_dynasty_and_redraft_page_past_the_first_200_players():
    for path, query in (("/dynasty", ""), ("/redraft", "teams=10")):
        first = _board(path + ("?" + query if query else ""))
        assert first.select_one(".results-meta span").get_text(strip=True).startswith("Top 200 of ")
        pager = first.select_one("table + nav.board-pager")
        assert [link.get_text(strip=True) for link in pager.select("a")] == ["Next →"]
        assert pager.select_one('input[type="hidden"][name="page"]')["value"] == "1"

        second = _board(path + "?" + "&".join(filter(None, (query, "page=2"))))
        rows = second.select("tr.player-row")
        assert len(rows) == 200
        assert rows[0].select_one("td.col-rank").get_text(" ", strip=True).split()[0] == "201"
        assert second.select_one(".results-meta span").get_text(strip=True).startswith("201–400 of ")
        pager = second.select_one("table + nav.board-pager")
        links = {link.get_text(strip=True): link for link in pager.select("a")}
        assert links["← Previous"]["href"] == path + ("?" + query if query else "")
        assert links["Next →"]["href"] == path + "?" + "&".join(filter(None, (query, "page=3")))
        # Each link also works in place, carrying the rest of the league form with it.
        assert links["Next →"]["hx-get"] == "/rankings" and '"page": "3"' in links["Next →"]["hx-vals"]


def test_paging_survives_the_htmx_url_and_clamps_bad_pages():
    client = site.app.test_client()

    def replaced(query):
        return client.get("/rankings?" + query, headers={"HX-Request": "true"}).headers["HX-Replace-Url"]

    assert replaced("mode=dd_dynasty&page=2") == "/dynasty?page=2"
    assert replaced("mode=dd_dynasty&page=1") == "/dynasty"
    assert replaced("page=3&teams=10") == "/redraft?teams=10&page=3"
    # A page past the end lands on the last real page; a narrowed search falls back to page one.
    last = _board("/dynasty?page=99999")
    assert last.select("tr.player-row")
    assert last.select_one("table + nav.board-pager").find("a", string="Next →") is None
    assert replaced("mode=dd_dynasty&page=2&search=zzzzqq") == "/dynasty?search=zzzzqq"
    assert replaced("mode=dd_dynasty&page=abc") == "/dynasty"
    # The prospect filter is still the Dynasty board, so it pages; VC Scout keeps its own full list.
    prospects = replaced("mode=dd_dynasty&universe=prospect&page=2")
    assert "universe=prospect" in prospects and prospects.endswith("page=2")
    assert _board("/prospects").select_one("nav.board-pager") is None


def test_redraft_league_settings_live_in_one_panel():
    page = _board("/redraft?teams=10&budget=260&mode=roto")
    league = page.select_one("#league-setup #redraft-league")
    # Scoring sits with the league, not in the Filter menu, and is submitted exactly once.
    assert league.select_one('select[name="mode"] option[selected]')["value"] == "roto"
    assert len(page.select('#league-setup [name="mode"]')) == 1
    assert page.select_one('#toolbar-secondary [name="mode"]') is None
    fields = {field["name"]: field for field in league.select('input[type="number"]')}
    assert {name: field["value"] for name, field in fields.items()} == {
        "teams": "10", "budget": "260", "hit_slots": "14", "pit_slots": "9"}
    for field in fields.values():
        assert field["min"] and field["max"] and field.find_parent("label").get_text(strip=True)
    # The block opens and closes with the category panel right below it.
    assert league.find_next_sibling().get("id") == "setup-panel"
    assert ".redraft-league:has(+ #setup-panel.collapsed)" in (ROOT / "static/secondary-boards.css").read_text(encoding="utf-8")
    assert _board("/dynasty").select_one("#redraft-league") is None


def test_a_page_number_never_reaches_share_graphics_or_cards():
    client = site.app.test_client()
    # Share graphics are cached without the page, so they must ignore it.
    assert client.get("/redraft/share-card.svg?page=2").data == client.get("/redraft/share-card.svg").data
    with site.app.test_request_context("/redraft/share-card.png?page=2"):
        paged_key = site._png_cache_key()
    with site.app.test_request_context("/redraft/share-card.png"):
        assert site._png_cache_key() == paged_key
    from werkzeug.datastructures import MultiDict
    context = site._build_context(MultiDict({"page": "2"}))
    assert context["board_pager"] is None
    assert context["results"][0].player.id == context["canonical_results"][0].player.id
    # A player past the first page still opens a card from page two of the board.
    later = context["canonical_results"][250].player.id
    card = client.get(f"/player/{later}?mode=categories&page=2", headers={"HX-Request": "true"})
    assert card.status_code == 200
