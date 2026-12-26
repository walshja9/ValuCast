"""List and export exercise the same active Scout rows with invented players."""
import csv
import io
from types import SimpleNamespace

from bs4 import BeautifulSoup
import pytest

from web import scout_rehearsal_views as views


@pytest.fixture
def list_client(monkeypatch):
    def player(pid, name, role, rank):
        return dict(mlbam_id=pid, name=name, forecast_role=role, listed_role=role,
                    clean_rank=rank, grade=60 if rank else None, p_established=.9 if rank else None,
                    p_regular=.6 if rank else None, p_star=.3 if rank else None, counted_stints="",
                    other_stints_2024_2026="", games_since_draft=None, draft_picks=None, injury_note=None,
                    listing_state="ranked" if rank else "signed_unranked")

    players = [player(11, "First Player", "hitter", 44), player(12, "Second Player", "pitcher", 76),
               player(13, "Unsigned Role", None, None)]
    prices = {"players": {"11": "a", "12": "b"}, "formats": ["5x5", "obp"],
              "snapshot_generated_at": "2026-12-08"}
    def role_prices(key, pid, role, standard, obp):
        return {"id": key, "mlbam_id": pid, "role": role, "prices": {fmt: {"repriced": dict(prospect_rank=rank, dynasty_rank=rank+10,
                                                               value=value, source="Clean Scout rank", source_rank=rank)}
                                         for fmt, (rank, value) in (("5x5", standard), ("obp", obp))}}
    board = dict(grading_season=2026, forecast_window=[2027, 2032], counts={"ranked": 2}, players=players)
    prices["dynasty"] = [role_prices("a", 11, "hitter", (2, 10), (1, 23.45)),
                        role_prices("b", 12, "pitcher", (1, 15.75), (2, 0))]
    ed = SimpleNamespace(board=board, prices=prices, details={}, by_id={r["mlbam_id"]: r for r in players},
                         dynasty_by_id={item["id"]: item for item in prices["dynasty"]})
    app = views.create_app(SimpleNamespace(get=lambda: ed))
    app.config.update(TESTING=True, SCOUT_DEBUTED_IDS=lambda: {"12"},
                      SCOUT_PUBLICATION=lambda: ("preliminary", "Preliminary — test blocker"))
    def facts(_, row, role=None):
        pid = row["mlbam_id"]
        return dict(positions={11: ("SS",), 12: ("P",), 13: ()}[pid], age={11: 18, 12: 22, 13: None}[pid],
                    level="AA" if pid < 13 else None, eta="2027" if pid == 11 else None,
                    team="BOS" if pid < 13 else None, young_for_level=pid == 11,
                    call_up_label="In MLB" if pid == 12 else "", call_up_note="On the MLB roster." if pid == 12 else "",
                    age_listed=pid == 12, pending_team_level=pid == 13, has_debuted=pid == 12, player_id=None)
    monkeypatch.setattr(views, "player_facts", facts, raising=False)
    return app.test_client()


def addresses(body):
    return [int(r["data-mlbam-id"]) for r in body.select("li[data-mlbam-id]")]


def test_failed_filter_retries_the_same_board_read(list_client):
    import sys
    from urllib.parse import urlsplit
    api = pytest.importorskip("playwright.sync_api")
    requests = []
    failures = [503]

    def serve(route):
        url = urlsplit(route.request.url)
        if url.hostname != "localhost":
            route.abort()
            return
        headers = {k: v for k, v in route.request.headers.items() if k.startswith("hx-")}
        if route.request.resource_type == "xhr":
            if url.path != "/" or route.request.method != "GET":
                route.fulfill(status=500, body="Other action failed")
                return
            requests.append(route.request.url)
            if failures:
                route.fulfill(status=failures.pop(), content_type="text/html",
                              body='<div class="notice" role="alert">Board is refreshing.</div>')
                return
        response = list_client.get(url.path + ("?" + url.query if url.query else ""), headers=headers)
        route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.data)

    with api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(channel="msedge" if sys.platform == "win32" else None)
        except api.Error as error:
            pytest.skip(f"Browser unavailable: {error}")
        page = browser.new_page(viewport={"width": 360, "height": 800}, service_workers="block")
        page.route("**/*", serve)
        page.goto("http://localhost/", wait_until="networkidle")
        search = page.locator("#search-input")
        retry = page.get_by_role("button", name="Retry", exact=True)
        retry_control = page.locator("#board-request-error button")
        api.expect(retry_control).to_have_count(0)
        search.fill("First")
        api.expect(retry).to_be_visible(timeout=3500)
        api.expect(page.get_by_role("alert").filter(has_text="Board is refreshing.")).to_be_visible()
        assert retry.bounding_box()["height"] >= 44
        retry.press("Enter")
        api.expect(page.locator("#rankings-container li[data-mlbam-id]")).to_have_count(1)
        assert len(requests) == 2 and requests[0] == requests[1]
        api.expect(retry).to_be_hidden()
        api.expect(retry_control).to_have_count(0)
        api.expect(page.locator("#rankings-container")).to_be_focused()
        failures.append(500)
        search.fill("Second")
        api.expect(retry).to_be_visible()
        pending = []
        page.route("**/*search=Second*", lambda route: pending.append(route))
        with page.expect_request(lambda req: "search=Second" in req.url):
            retry.press("Enter")
        search.fill("Unsigned")
        api.expect(retry).to_be_hidden(timeout=200)
        api.expect(page.locator("#rankings-container li[data-mlbam-id='13']")).to_be_visible()
        # The earlier retry completes after the new query. It must not replace the newer list.
        with page.expect_request_finished(lambda req: "search=Second" in req.url):
            serve(pending.pop())
        api.expect(page.locator("#rankings-container li[data-mlbam-id='13']")).to_be_visible()
        api.expect(retry).to_be_hidden()
        for verb, path in (("POST", "/"), ("GET", "/other")):
            page.evaluate("([v,u])=>htmx.ajax(v,u,{target:'#rankings-container'})", [verb, path])
            api.expect(page.locator("#htmx-error-notice")).to_be_visible()
            api.expect(retry).to_be_hidden()
        browser.close()


@pytest.mark.parametrize("args, expected", [
    ("pool=pitcher", [12]), ("position=P", [12]), ("position=SP", [12]), ("position=RP", [12]), ("position=SS", [11]),
    ("role=bogus&state=bogus&format=bogus", [11, 12, 13]),
    ("rank_by=fantasy&format=5x5", [12, 11, 13]), ("rank_by=fantasy&format=obp", [11, 12, 13]),
    ("rank_by=league", [11, 12, 13]), ("callups=debuted", [12]), ("search=13", [13]),
])
def test_ranked_filter_order_and_download(list_client, args, expected):
    html = list_client.get("/?" + args)
    assert html.status_code == 200
    assert addresses(BeautifulSoup(html.data, "html.parser")) == expected
    response = list_client.get("/export.csv?" + args)
    assert response.status_code == 200
    rows = list(csv.DictReader(io.StringIO(response.get_data(as_text=True))))
    assert [int(row["mlbam_id"]) for row in rows] == expected
    for row in rows:
        assert row["scout_rank"] == {"11": "44", "12": "76", "13": ""}[row["mlbam_id"]]
        assert row["Publication Status"] == "preliminary"
        assert row["Publication Note"] == "Preliminary — test blocker"


@pytest.mark.parametrize("query,active,heading,order,ranks,values", [
    ("", "default", "Grade / 100", [11, 12, 13], ["#44", "#76", None], ["0.00", "60.00", "—"]),
    ("rank_by=fantasy&format=5x5", "fantasy", "5×5 value", [12, 11, 13], ["#1", "#2", None], ["15.75", "10.00", "—"]),
    ("rank_by=fantasy&format=obp", "fantasy", "OBP value", [11, 12, 13], ["#1", "#2", None], ["23.45", "0.00", "—"]),
    ("rank_by=fantasy&format=custom", "default", "Grade / 100", [11, 12, 13], ["#44", "#76", None], ["0.00", "60.00", "—"]),
])
def test_visible_rank_and_value_match_order_and_download(list_client, query, active, heading, order, ranks, values):
    edition = list_client.application.extensions["scout_rehearsal"].get()
    edition.by_id[11]["grade"] = 0
    for headers in ({}, {"HX-Request": "true", "HX-Target": "rankings-container"}):
        response = list_client.get("/?" + query, headers=headers)
        assert response.status_code == 200
        doc = BeautifulSoup(response.data, "html.parser")
        assert bool(doc.find("html")) == (not headers)
        assert addresses(doc) == order
        fantasy = active == "fantasy"
        if not headers:
            assert [r["value"] for r in doc.select('#league-setup input[name=rank_by][checked]')] == [active]
            chip = doc.select_one('input[type=radio][name=rank_by][value=fantasy]')
            assert chip.has_attr("disabled") == ("format=custom" in query)
            if chip.has_attr("disabled"):
                assert doc.select_one("#league-setup #" + chip["aria-describedby"]).text == "Fantasy ranks are unavailable for this scoring format."
        assert doc.select_one(".rank-topline")["data-scout-order"] == active
        assert doc.select_one(".rank-label").text == ("Fantasy rank" if fantasy else "Rank")
        assert doc.select_one(".rank-head .player-label").text == "Player"
        assert doc.select_one(".rank-head .grade-text").text == heading
        for row, rank, value in zip(doc.select("li[data-mlbam-id]"), ranks, values, strict=True):
            displayed = row.select_one(".rank-text").get_text(" ", strip=True)
            if rank is None:
                assert not any(c.isdigit() for c in displayed)
            else:
                assert displayed.endswith(rank)
            number = row.select_one(".grade-text")
            assert number.select_one(".grade-number").get_text(strip=True) == value
            spoken = number.get_text(" ", strip=True)
            if fantasy:
                assert "Fantasy value" in spoken and "Scout grade" not in row.get_text()
            elif rank is None:
                assert "No Scout grade" in spoken
            else:
                assert spoken == f"Scout grade {value} out of 100"
        download = doc.find("a", string="Download CSV")
        response = list_client.get(download["href"])
        assert response.status_code == 200
        rows = list(csv.DictReader(io.StringIO(response.get_data(as_text=True))))
        assert [int(r["mlbam_id"]) for r in rows] == order
        field = "fantasy_prospect_rank" if fantasy else "scout_rank"
        assert [r[field] for r in rows] == [r.lstrip("#") if r else "" for r in ranks]
        assert {r["mlbam_id"]: r["grade"] for r in rows} == {"11": "0", "12": "60", "13": ""}


def test_pager_counts_filtered_scout_ranks_before_paging(list_client, monkeypatch):
    monkeypatch.setattr(views, "PAGE_SIZE", 1)
    # The second player still has a fantasy rank.
    list_client.application.extensions["scout_rehearsal"].get().by_id[12]["clean_rank"] = None
    for query, count in [
        ("rank_by=fantasy&page=2", "2–2 of 3 players · 1 ranked"),
        ("role=pitcher", "1–1 of 1 player · 0 ranked"),
        ("role=hitter", "1–1 of 1 player"),
        ("limit=all", "1–3 of 3 players · 1 ranked"),
        ("q=missing", "0 players"),
    ]:
        doc = BeautifulSoup(list_client.get("/?" + query).data, "html.parser")
        counts = doc.select(".pager > span")
        assert counts and all(node.get_text() == "2027–2032 outlook · " + count for node in counts)


def test_empty_list_clear_filters_retains_order_format_and_league(list_client):
    from urllib.parse import parse_qs, urlsplit

    query = ("q=nobody&search=missing&role=hitter&pool=pitcher&position=SS&callups=milb"
             "&state=ranked&limit=all&page=8&rank_by=fantasy&preset=obp&teams=12&pslots=5")
    doc = BeautifulSoup(list_client.get("/?" + query, headers={"HX-Request": "true",
                        "HX-Target": "rankings-container"}).data, "html.parser")
    clear = doc.select_one(".rank-empty a")
    assert clear.get_text(strip=True) == "Clear filters"
    assert parse_qs(urlsplit(clear["href"]).query) == {
        "rank_by": ["fantasy"], "format": ["obp"], "teams": ["12"], "pslots": ["5"],
    }
    reset = BeautifulSoup(list_client.get(clear["href"]).data, "html.parser")
    assert not reset.select(".rank-chips a")
    assert addresses(reset) == [11, 12, 13]
    assert reset.select_one('input[name=rank_by][value=fantasy][checked]')
    assert reset.select_one('select[name=format] option[selected]')["value"] == "obp"


def test_scout_rank_directory_only_changes_card_format(list_client):
    directories = []
    for fmt in ("5x5", "obp"):
        response = list_client.get("/?format=" + fmt, headers={"HX-Request": "true", "HX-Target": "rankings-container"})
        assert response.status_code == 200
        markup = response.get_data(as_text=True).split('<div class="rank-directory', 1)[1]
        directory = BeautifulSoup(markup, "html.parser")
        assert addresses(directory) == [11, 12, 13]
        for link in directory.select("a[data-player-card]"):
            href = link["href"]
            path, query = href.split("?")
            assert query == "format=" + fmt
            markup = markup.replace(f'href="{href}"', f'href="{path}"')
        directories.append(markup)
    assert directories[0] == directories[1]


@pytest.mark.parametrize("order,place,container", [
    ("default", "#1", ".rank-tile"), ("fantasy", "#2", ".vc-at-glance"),
])
def test_filtered_card_restores_order_and_context(list_client, order, place, container):
    from urllib.parse import parse_qs, urlsplit

    def load(url, **headers):
        response = list_client.get(url, headers=headers)
        assert response.status_code == 200
        return BeautifulSoup(response.data, "html.parser")

    start = f"/?org=BOS&rank_by={order}&format=5x5&search=First&limit=all&teams=14&return_to=bad"
    board = load(start)
    href = board.select_one("a[data-player-card]")["href"]
    inline = load(href, **{"HX-Request": "true"})
    standalone = load(inline.find("a", string="Open as a page")["href"])
    for card in (inline, standalone):
        assert len(card.select("[data-list-place]")) == 1
        assert card.select_one(container + " [data-list-place]").text.startswith(place + " ")
    back_link = standalone.select_one("a.board-return-link[href]")
    expected = "fantasy prospects" if order == "fantasy" else "VC Scout rankings"
    assert back_link.get_text(strip=True) == f"← Back to {expected}"
    assert inline.select_one(".board-return-link") is None
    back = back_link["href"]
    args = parse_qs(urlsplit(back).query)
    assert args.get("rank_by", ["default"]) == [order]
    assert args["org"] == ["BOS"] and args["search"] == ["First"] and args["limit"] == ["all"]
    assert args["teams"] == ["14"] and "return_to" not in args
    assert addresses(load(back)) == [11]
    assert standalone.select_one('form.inline input[name=org]')["value"] == "BOS"


def test_list_facts_and_actions(list_client):
    response = list_client.get("/")
    body = BeautifulSoup(response.data, "html.parser")
    form = body.select_one("#league-setup")
    assert "[" not in form["hx-trigger"]  # HTMX event filters need CSP-blocked eval.
    group = form.find("fieldset")
    assert group.legend.get_text(strip=True) == "Rank by"
    assert [(r["value"], r.parent.get_text(strip=True)) for r in group.select('input[type=radio][name=rank_by]')] == [
        ("default", "VC Scout"), ("fantasy", "Fantasy")]
    assert not form.select_one('input[type=hidden][name=rank_by]')
    assert form.select_one('select[name=format]') and not form.select_one('#toolbar-secondary select[name=format]')
    panel = form.select_one("#toolbar-secondary")
    assert [(control["name"], control.parent.contents[0].strip()) for control in panel.select("label > select")] == [
        ("position", "Position"), ("role", "Role"), ("state", "Status"), ("callups", "MLB debut"),
        ("org", "Organization"), ("level", "Level"), ("eta", "ETA"), ("availability", "Availability"),
        ("draft_year", "Draft year"), ("limit", "Per page")]
    assert [(field["name"], field.parent.contents[0].strip()) for field in panel.select('label > input[type="number"]')] == [
        ("age_min", "Min age"), ("age_max", "Max age"), ("rank_min", "Best Scout rank"), ("rank_max", "Worst Scout rank")]
    assert body.select_one('button[aria-controls="toolbar-secondary"][aria-expanded="false"]')
    assert body.select_one('#search-input')
    guide = body.select_one("details.scout-rank-guide")
    assert guide and not guide.has_attr("open") and guide.summary.get_text(strip=True) == "What these ranks mean"
    assert "your league" not in guide.get_text().lower()
    definitions = guide.get_text(" ", strip=True)
    assert "VC Scout rank · Prospects ranked by VC Scout grade, highest first." in definitions
    assert "Fantasy scoring and outside rankings play no part." in definitions
    assert "VC Scout grade · A score from 0 to 100 that reflects a prospect’s chances" in definitions
    assert "three MLB milestones" in definitions
    assert "a part-time season, a full-time season and an impact season" in definitions
    note = body.select_one("details.scout-list-note")
    assert note.summary.get_text(strip=True) == "Why these lists may look different"
    assert note.a["href"] == "/methodology#prospect-rank"
    assert [tag.get_text() for tag in note.select("strong")] == ["Non-Debuted", "All Prospects"]
    assert "rookie-eligible" not in note.get_text()
    assert not BeautifulSoup(list_client.get("/?rank_by=fantasy").data, "html.parser").select(".scout-list-note")
    choices = {option["value"]: option.get_text(strip=True) for option in body.select("select[name=position] option")}
    assert choices["P"] == "Pitcher" and not {"SP", "RP"} & choices.keys()
    assert "Preliminary" in body.get_text()
    tool_links = {a.get_text(strip=True) for a in body.select(".rank-tools a")}
    assert not {"VC Scout rank", "Fantasy prospect rank"} & tool_links
    shares = body.select(".rank-tools a[href^='/prospects/share-card?']")
    assert [a.get_text(strip=True) for a in shares] == [f"Share top {n} as image" for n in (10, 20, 50, 100)]
    first, second, third = body.select("li[data-mlbam-id]")
    assert [(r["data-role"], r.select_one(".player-text").get_text(strip=True))
            for r in (first, second, third)] == [
                ("hitter", "First Player"), ("pitcher", "Second Player"), ("", "Unsigned Role")]
    assert [r.select_one(".grade-number").get_text(strip=True) for r in (first, second, third)] == ["60.00", "60.00", "—"]
    assert first.select_one(".row-position").get_text(" ", strip=True).endswith("SS")
    assert first.select_one(".row-team").get_text(" ", strip=True).endswith("BOS")
    assert third.select_one(".row-position").get_text(" ", strip=True).endswith("—")
    assert third.select_one(".row-team").get_text(" ", strip=True).endswith("—")
    assert "Unranked" in third.select_one(".rank-text").get_text(strip=True)
    assert not third["data-scout-rank"]
    for row, watch in ((first, "11_hitter"), (second, "12_pitcher"), (third, "13_scout")):
        assert row.select_one(f'button[data-watch-key="{watch}"][aria-pressed="false"]')
        assert row.select_one(f'button[data-compare-id="{row["data-mlbam-id"]}"]')
        assert row.select_one('button.rank-detail-toggle[aria-expanded="false"]')
    for headers in ({}, {"HX-Request": "true"}):
        cards = []
        for row in (first, second, third):
            response = list_client.get(row.select_one("a[data-player-card]")["href"], headers=headers)
            assert response.status_code == 200
            cards.append(BeautifulSoup(response.data, "html.parser").select_one(".scout-detail"))
        first_card, second_card, unsigned_card = cards
        assert first_card.select_one(".young-for-chip").get_text(strip=True) == "Young for AA"
        first_facts = {dt.get_text(strip=True): dt.find_next_sibling("dd").get_text(strip=True)
                       for dt in first_card.select(".scout-player-facts dt")}
        assert first_facts == {"Age": "18", "Level": "AA", "Position": "SS", "Team": "BOS", "ETA": "2027"}
        assert first_card.select_one("[data-active-value]").get_text(strip=True) == "10.00"
        for label, rank in (("Fantasy prospect rank", "#2"), ("Overall dynasty rank", "#12")):
            assert first_card.find("dt", string=label).find_next_sibling("dd").contents[0].strip() == rank
        assert second_card.find("dt", string="Position") is None
        assert "Age 22 (listed)" in second_card.get_text(" ", strip=True)
        assert second_card.select_one(".callup-chip").get_text(strip=True) == "In MLB"
        assert "MiLB level AA" in second_card.get_text(" ", strip=True)
        assert "He has played in MLB, so he’s excluded from the Non-Debuted list." in second_card.get_text(" ", strip=True)
        assert "Current MLB organization unavailable. Level appears once he plays." in unsigned_card.get_text(" ", strip=True)
    fragment = BeautifulSoup(list_client.get("/?q=First", headers={"HX-Request": "true",
                              "HX-Target": "rankings-container"}).data, "html.parser")
    assert addresses(fragment) == [11]
    assert not fragment.find("html")
    csv_rows = list(csv.DictReader(io.StringIO(list_client.get("/export.csv").get_data(as_text=True))))
    first = csv_rows[0]
    for field, value in (("Age", "18"), ("Level", "AA"), ("Team", "BOS"), ("ETA", "2027"), ("Positions", "SS")):
        assert first[field] == value
    assert csv_rows[2]["Age"] == ""


@pytest.mark.parametrize("position, expected", [("OF", [11, 12]), ("CF", [11]), ("LF", [12]), ("DH", [])])
def test_scout_outfield_filter_matches_real_position_tokens(list_client, monkeypatch, position, expected):
    original = views.player_facts
    positions = {11: ("CF", "RF"), 12: ("OF", "LF"), 13: ()}

    def facts(data, row, role=None):
        return {**original(data, row, role), "positions": positions[row["mlbam_id"]]}

    monkeypatch.setattr(views, "player_facts", facts)
    query = "?position=" + position
    doc = BeautifulSoup(list_client.get("/" + query).data, "html.parser")
    assert addresses(doc) == expected
    for row in doc.select("li[data-mlbam-id]"):
        shown = row.select_one(".row-position").get_text(" ", strip=True)
        assert shown == "Position " + " / ".join(positions[int(row["data-mlbam-id"])])
    rows = csv.DictReader(io.StringIO(list_client.get("/export.csv" + query).get_data(as_text=True)))
    assert [int(row["mlbam_id"]) for row in rows] == expected


def test_unpriced_format_and_stale_page_use_available_scout_order(list_client, monkeypatch):
    monkeypatch.setattr(views, "PAGE_SIZE", 1)
    response = list_client.get("/?format=custom&rank_by=fantasy&page=99",
                               headers={"HX-Request": "true", "HX-Target": "rankings-container"})
    assert response.status_code == 200
    doc = BeautifulSoup(response.data, "html.parser")
    assert addresses(doc) == [13]
    assert doc.select_one('[data-scout-order="default"]')
    assert doc.select_one('.rank-head .grade-text').text == "Grade / 100"
    assert "rank_by=fantasy" not in response.headers["HX-Replace-Url"] and "page=3" in response.headers["HX-Replace-Url"]
    assert addresses(BeautifulSoup(list_client.get("/?page=-1").data, "html.parser")) == [11]
    assert addresses(BeautifulSoup(list_client.get("/?search=nobody&page=99").data, "html.parser")) == []


@pytest.mark.parametrize("fmt, rank_label, rank", [("5x5", "Fantasy prospect rank (5×5)", 1), ("custom", "VC Scout rank", 44)])
def test_clean_graphic_uses_available_order_name_and_global_rank(list_client, monkeypatch, fmt, rank_label, rank):
    import app as site
    from flask import request

    edition = list_client.application.extensions["scout_rehearsal"].get()
    monkeypatch.setattr(site, "SCOUT_MANIFEST", {"active": "clean", "release_date": "2026-12-08"})
    monkeypatch.setitem(site.app.extensions, "public_scout", edition)
    with site.app.test_request_context("/prospects/share-card?rank_by=fantasy&format=" + fmt):
        rows, name, valuation = site._prospect_share_rows(request.args, 10, None, None, None)
        assert name == rows[0].share_rank_name == rank_label
        assert rows[0].share_rank == rank
        assert site._prospect_share_heading(None, name, valuation) == f"Prospects · {rank_label}"
    with site.app.test_request_context("/prospects/share-card?position=SP"):
        assert site._prospect_share_position() == "P"


def test_native_compare_and_watchlist_include_role_pending_and_keep_grade_blank(list_client, monkeypatch):
    import app as site
    monkeypatch.setattr(site, "SCOUT_MANIFEST", {"active": "clean"})
    monkeypatch.setattr(site, "_my_players_fallbacks", lambda store: {})
    app = list_client.application
    app.add_url_rule("/compare", view_func=site.compare)
    app.add_url_rule("/my-players", view_func=site.my_players)
    compare = list_client.get("/compare?mode=prospects&p1=13&p2=11&search=First")
    assert compare.status_code == 200
    soup = BeautifulSoup(compare.data, "html.parser")
    assert [a.get_text(strip=True) for a in soup.select(".compare-player a")] == ["Unsigned Role", "First Player"]
    lines = {r.td.get_text(strip=True): [c.get_text(strip=True) for c in r.select("td")[1:]]
             for r in soup.select(".compare-table tbody tr") if r.td}
    assert lines["VC Scout rank"] == ["—", "#44"]
    assert lines["Fantasy prospect rank (5×5)"] == ["—", "#2"]
    saved = list_client.get("/my-players?mode=prospects&watch=13_scout&watch=11_hitter", headers={"HX-Request":"true"})
    assert saved.status_code == 200
    soup = BeautifulSoup(saved.data, "html.parser")
    rows = soup.select(".my-player-row")
    assert [r.strong.get_text(strip=True) for r in rows] == ["First Player", "Unsigned Role"]
    assert "#44" in rows[0].get_text()
    assert "#44" not in rows[1].get_text()
    assert rows[1].select_one('a[href*="/players/13"]')
    monkeypatch.setattr(site, "_build_dynasty_context", lambda *args, **kwargs: {"dd_rows": []})
    elsewhere = list_client.get("/my-players?mode=dd_dynasty&watch=13_scout", headers={"HX-Request":"true"})
    link = BeautifulSoup(elsewhere.data, "html.parser").select_one('.my-player-row a[href*="/players/13"]')
    assert link and link.get_text(strip=True) == "Unsigned Role"
    assert not site._parse_watch_keys(["13_unknown", "13_pitcher_extra", "0_scout"])


def test_disabled_formats_do_not_show_a_fantasy_price(list_client, monkeypatch):
    monkeypatch.setenv("VALUCAST_DYNASTY_PRESET_VALUE", "0")
    def board(query):
        return BeautifulSoup(list_client.get("/?" + query).data, "html.parser")
    assert [o["value"] for o in board("").select('select[name=format] option')] == ["5x5"]
    obp = board("format=obp")
    assert obp.select_one('select[name=format] option[value=obp][selected]')
    assert "Fantasy ranks are unavailable for this scoring format." in obp.get_text()
    for fmt, want in (("obp", ""), ("5x5", "2")):
        rows = list(csv.DictReader(io.StringIO(list_client.get("/export.csv?format="+fmt).get_data(as_text=True))))
        assert rows[0]["fantasy_prospect_rank"] == want
        assert rows[0]["scout_rank"] == "44"


def test_replacement_divider_uses_global_fantasy_rank_and_survives_filter(list_client):
    edition = list_client.application.extensions["scout_rehearsal"].get()
    for key,new_rank in [("a", 4), ("b", 7)]:
        edition.dynasty_by_id[key]["prices"]["5x5"]["repriced"]["prospect_rank"] = new_rank
    qs = "?rank_by=fantasy&teams=4&pslots=1&budget=260&roster=48"
    soup = BeautifulSoup(list_client.get("/" + qs).data, "html.parser")
    divider = soup.select_one("li.cutoff-row")
    assert divider and "4 prospect slots" in divider.get_text()
    assert divider.find_next_sibling("li")["data-mlbam-id"] == "12"
    for field, value in (("pslots", "1"), ("teams", "4"), ("roster", "48"), ("budget", "260")):
        assert soup.select_one(f"#league-setup input[name={field}]")["value"] == value
    assert not BeautifulSoup(list_client.get("/?teams=4&pslots=1").data, "html.parser").select_one("li.cutoff-row")
    assert not BeautifulSoup(list_client.get("/" + qs + "&search=Second").data, "html.parser").select_one("li.cutoff-row")


@pytest.mark.parametrize("rank,tier", [(1, 1), (10, 1), (11, 2), (25, 2), (26, 3),
                                      (50, 3), (51, 4), (100, 4), (101, 5), (200, 5), (201, None)])
def test_fantasy_tiers_keep_global_rank_after_filtering_or_paging(list_client, monkeypatch, rank, tier):
    edition = list_client.application.extensions["scout_rehearsal"].get()
    edition.dynasty_by_id["a"]["prices"]["5x5"]["repriced"]["prospect_rank"] = rank
    other_rank = edition.dynasty_by_id["b"]["prices"]["5x5"]["repriced"]["prospect_rank"]
    target_page = 1 if rank <= other_rank else 2
    monkeypatch.setattr(views, "PAGE_SIZE", 1)
    for query in ("search=First+Player", f"page={target_page}"):
        doc = BeautifulSoup(list_client.get("/?rank_by=fantasy&" + query).data, "html.parser")
        target = doc.select_one('li[data-mlbam-id="11"]')
        assert target is not None
        badge = target.select_one("[data-fantasy-tier]")
        assert (badge.get_text(strip=True) if badge else None) == (f"Tier {tier}" if tier else None)


def test_fantasy_tiers_only_on_standard_fantasy_order(list_client):
    edition = list_client.application.extensions["scout_rehearsal"].get()
    other_formats = ("obp", "points", "6x6", "7x7", "7x7_ops", "sv_hld")
    edition.prices["formats"] = ["5x5", *other_formats]
    for fmt in other_formats:
        for player in edition.dynasty_by_id.values():
            player["prices"][fmt] = player["prices"]["5x5"]
    queries = ["rank_by=default&format=5x5", *(f"rank_by=fantasy&format={fmt}" for fmt in other_formats)]
    for query in queries:
        response = list_client.get("/?search=First&" + query)
        target = BeautifulSoup(response.data, "html.parser").select_one('li[data-mlbam-id="11"]')
        assert target is not None
        assert not target.select_one("[data-fantasy-tier]")
