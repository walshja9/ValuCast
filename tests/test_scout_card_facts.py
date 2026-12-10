from types import SimpleNamespace
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
import pytest

from web.scout_rehearsal_views import create_app
from web.scout_release import scout_page


@pytest.fixture
def private_site():
    player = dict(mlbam_id=101, name="Invented player", listed_role="pitcher", forecast_role="pitcher",
                  clean_rank=17, grade=40, p_established=.7, p_regular=.3, p_star=.2,
                  counted_stints="2026 AA TEX 300 BF", other_stints_2024_2026="", games_since_draft=None,
                  draft_picks=None, forecast_source="clean", injury_note=None, listing_state="ranked")
    edition = SimpleNamespace(
        by_id={101: player}, details={}, dynasty_by_id={},
        board=dict(players=[player], counts={"ranked": 1}, grading_season=2026, forecast_window=[2027, 2032]),
        prices=dict(players={}, dynasty=[], formats=["5x5"], snapshot_generated_at="2026-12-06"),
    )
    app = create_app(SimpleNamespace(get=lambda: edition))

    @app.get("/player/<int:pid>")
    def inline(pid):
        return scout_page("card", pid=pid)

    native = SimpleNamespace(id="pitcher-id", role="pitcher", positions=("SP",), team="OAK", age=18, level="AA",
                             eta=2028, active_mlb_callup=True, stat_line={"ip": 21, "era": 1.58},
                             mlb_stat_line={"ip": 2, "k": 3}, stat_line_translated={"stats": [
                                 dict(label="Walk rate", mlb=8.9, milb=6.4, mlb_avg=8.3, fmt="pct")]})
    calls = []

    def sources():
        calls.append(1)
        return {("101", "pitcher"): native}, {"101_pitcher": {"mlb_team": "OAK"}}

    app.config.update(SCOUT_FACT_SOURCES=sources, SCOUT_DEBUTED_IDS=lambda: {"101": "2 IP"})
    return app, edition, native, calls


def test_snapshot_facts_match_the_role_and_each_source_is_read_once(private_site):
    from web.scout_facts import player_facts

    app, edition, native, calls = private_site
    app.config["SCOUT_CURRENT_ORGS"] = {"101": "CHW"}
    row = edition.by_id[101]
    with app.test_request_context("/"):
        facts = player_facts(edition, row)
        assert facts["call_up_label"] == "Called up · ATH"
        assert facts["has_debuted"] and facts["young_for_level"]
        assert facts["player_id"] == native.id and facts["positions"] == ("SP",)
        assert (facts["age"], facts["level"], facts["team"], facts["eta"]) == (18, "AA", "ATH", None)
        other = player_facts(edition, row, "hitter")
        assert other["player_id"] is None and other["positions"] == ()
        assert other["team"] == "CHW" and other["call_up_label"] == "MLB debut recorded"
        assert len(calls) == 1
    app.config["SCOUT_FACT_SOURCES"] = lambda: ({("101", "pitcher"): native}, {})
    with app.test_request_context("/"):
        assert player_facts(edition, row)["team"] == "ATH"
        assert player_facts(edition, row)["call_up_label"] == "In MLB · rookie-eligible"
    native.active_mlb_callup = False
    with app.test_request_context("/"):
        assert player_facts(edition, row)["call_up_label"] == "MLB taste · 2 IP"


def test_dynasty_opens_same_scout_card_inline_with_observed_stats(private_site):
    app, _, _, _ = private_site
    client = app.test_client()
    response = client.get("/player/101?mode=dd_dynasty", headers={"HX-Request": "true"})
    assert response.status_code == 200 and "HX-Redirect" not in response.headers
    inline = BeautifulSoup(response.data, "html.parser")
    assert inline.html is None and inline.find("article") is not None
    assert inline.select_one("[data-scout-rank]")["data-scout-rank"] == "17"
    for label in ("Young for AA", "Called up · ATH", "MLB Stats", "MiLB Stats", "MLB-Equivalent Rates", "8.9%"):
        assert label in inline.get_text(" ", strip=True)
    assert {link["href"].split("/")[-1] for link in inline.select('link[rel="stylesheet"]')} == {"scout.css", "player-card.css", "scout-card.css"}
    assert "1.58" in inline.select_one(".milb-stats").stripped_strings
    full = BeautifulSoup(client.get("/players/101").data, "html.parser")
    assert full.html and full.find("article").select_one("form select[name=format]")
    assert inline.form is None
    assert inline.select_one("a[href='/players/101?format=5x5']") is not None
    for selector in (".odds", ".scout-evidence", ".role-price"):
        assert inline.select_one(selector).get_text(strip=True) == full.select_one(selector).get_text(strip=True)


@pytest.mark.parametrize("inline", [False, True])
def test_why_this_price_explains_the_selected_format_and_winning_source(private_site, inline):
    app, edition, _, _ = private_site
    price = dict(source="Clean Scout rank", source_rank=17, value=29.85, prospect_rank=13, dynasty_rank=105)
    record = dict(id="pitcher-id", role="pitcher", mlbam_id=101, prices={
        "5x5": {"repriced": price}, "obp": {"repriced": {**price, "value": 30.41}},
        "points": {"repriced": {**price, "source": "MLB projection floor", "value": 34.50}},
    })
    edition.prices.update(players={"101": record["id"]}, dynasty=[record], formats=list(record["prices"]))
    edition.dynasty_by_id[record["id"]] = record
    client = app.test_client()
    for fmt, expected in (("5x5", "29.85/100 in 5×5"), ("obp", "30.41/100 in OBP"),
                          ("points", "MLB projection, worth more than his prospect-rank price")):
        url = "/player/101" if inline else "/players/101"
        response = client.get(url, query_string={"format": fmt}, headers={"HX-Request": "true"} if inline else {})
        assert response.status_code == 200
        doc = BeautifulSoup(response.data, "html.parser")
        why = doc.find("dt", string="Why this price").find_next_sibling("dd").get_text(" ", strip=True)
        if fmt == "points":
            assert why == expected
        else:
            assert f"VC Scout rank #17 translates to {expected}" in why
            assert "earned in fantasy" in why


@pytest.mark.parametrize("inline", [False, True])
def test_scout_grade_and_outcomes_have_distinct_scales(private_site, inline):
    app, edition, _, _ = private_site
    row = edition.by_id[101]
    row.update(grade=87.01, p_established=.9945, p_regular=.9368, p_star=.6789)
    client = app.test_client()

    def card():
        response = (client.get("/player/101?mode=dd_dynasty", headers={"HX-Request": "true"})
                    if inline else client.get("/players/101"))
        assert response.status_code == 200
        return BeautifulSoup(response.data, "html.parser").select_one("article.scout-detail")

    ranked = card()
    grade = ranked.select_one('[role="meter"][aria-label="VC Scout grade"]')
    assert grade is not None
    assert [grade[attr] for attr in ("aria-valuemin", "aria-valuemax", "aria-valuenow")] == ["0", "100", "87.01"]
    assert ranked.select_one(".rank-tile h2 + strong").get_text(strip=True) == "#17"
    assert ranked.select_one(".forecast h2 .scout-grade-number").get_text(strip=True) == "87.01/100"
    assert len(ranked.select(".scout-grade-ball")) == 1
    ball = grade.select_one('.scout-grade-ball[data-brand-mark][aria-hidden="true"][focusable="false"]')
    assert ball and ball.get("viewbox") == "0 0 22 22"
    disc = ball.circle
    assert [disc[k] for k in ("cx", "cy", "r", "stroke-width", "fill", "stroke")] == [
        "11", "11", "10.25", "1.5", "#FFFFFF", "#1E6B4A",
    ]
    seam = ball.g
    assert [seam[k] for k in ("fill", "stroke", "stroke-width", "stroke-linecap")] == [
        "none", "#C8323A", "1.6", "round",
    ]
    assert [path["d"] for path in seam.find_all("path")] == [
        "M7.3 4.9Q10.3 11 7.3 17.1", "M14.7 4.9Q11.7 11 14.7 17.1",
    ]
    assert ranked.select_one("header .report-headlines .rank-tile")
    assert ranked.select_one(".report-columns > .report-scouting .report-forecast .odds")
    assert ranked.select_one(".report-columns > .report-fantasy .role-price")
    for outcome in ranked.select(".odds li"):
        marker = outcome.select_one(".outcome-line svg.outcome-ball")
        assert marker and marker.get("aria-hidden") == "true" and marker.get("focusable") == "false"
        assert marker.path["d"] == "M7.3 4.9Q10.3 11 7.3 17.1 M14.7 4.9Q11.7 11 14.7 17.1"
        meter = outcome.meter
        assert [meter["min"], meter["max"], meter["aria-label"]] == ["0", "100", outcome.span.text]
        assert meter["aria-valuetext"] == outcome.b.text
    assert [m["value"] for m in ranked.select(".odds meter")] == ["68", "26", "6", "0"]
    assert ranked.select_one(".odds li:last-child b").text == "0%"
    row.update(grade=None, clean_rank=None, p_established=None, p_regular=None, p_star=None,
               listing_state="missed_season")
    blank = card()
    assert blank.select_one('[data-scout-rank=""] [aria-label="Unranked"]')
    assert not blank.select('[role="meter"], .scout-grade-ball, .odds')


def test_scout_grade_ball_uses_the_full_scale_and_respects_motion(private_site):
    import sys

    api = pytest.importorskip("playwright.sync_api")
    site, edition, _, _ = private_site
    client = site.test_client()
    full = BeautifulSoup(client.get("/players/101").data, "html.parser")
    styles = [client.get(link["href"]).get_data(as_text=True) for link in full.select('link[rel="stylesheet"]')]

    with api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(channel="msedge" if sys.platform == "win32" else None)
        except api.Error as exc:
            pytest.skip(f"Chromium unavailable: {exc}")
        edition.by_id[101].update(p_established=1, p_regular=1, p_star=1)
        for inline, grade in ((False, 0), (True, 87.01), (False, 100)):
            edition.by_id[101]["grade"] = grade
            if inline:
                response = client.get("/player/101?mode=dd_dynasty", headers={"HX-Request": "true"})
                body = f'<!doctype html><html>{full.head}<body><table class="rankings-table"><tr class="detail-row"><td>{response.text}</td></tr></table></body></html>'
            else:
                body = client.get("/players/101").text
            page = browser.new_page(viewport={"width": 320, "height": 740}, reduced_motion="reduce")
            page.set_content(body)
            for css in styles:
                page.add_style_tag(content=css)
            track = page.locator(".scout-grade-track").bounding_box()
            ball = page.locator(".scout-grade-ball").bounding_box()
            assert track["height"] == 10 and ball["width"] == ball["height"] == 22
            assert ball["x"] + 11 == pytest.approx(track["x"] + track["width"] * grade / 100, abs=.1)
            assert 0 <= ball["x"] and ball["x"] + 22 <= 320
            outcomes = page.locator(".odds .outcome-line").all()
            assert [o.locator("meter").get_attribute("value") for o in outcomes] == ["100", "0", "0", "0"]
            for outcome in outcomes:
                rail = outcome.locator("meter").bounding_box()
                marker = outcome.locator(".outcome-ball").bounding_box()
                value = int(outcome.locator("meter").get_attribute("value"))
                assert marker["width"] == marker["height"] == 22
                assert marker["x"] + 11 == pytest.approx(rail["x"] + rail["width"] * value / 100, abs=.1)
                assert 0 <= marker["x"] and marker["x"] + 22 <= 320
            for device, chosen in (("light", None), ("dark", None), ("light", "night"), ("dark", "day")):
                page.emulate_media(color_scheme=device)
                page.evaluate("""theme => window.dispatchEvent(new StorageEvent('storage',
                              {key: 'vc-dynasty-theme', newValue: theme}))""", chosen)
                night = chosen == "night" or (chosen is None and device == "dark")
                colors = page.locator(".scout-grade-ball circle").evaluate(
                    "el => [getComputedStyle(el).fill, getComputedStyle(el).stroke]"
                )
                assert colors == ["rgb(255, 255, 255)", "rgb(15, 31, 24)" if night else "rgb(30, 107, 74)"], (
                    inline, device, chosen, page.evaluate("getComputedStyle(document.documentElement).colorScheme")
                )
            rank_label = page.locator(".rank-tile h2").bounding_box()
            assert rank_label["y"] + rank_label["height"] <= page.locator(".rank-tile strong").bounding_box()["y"]
            assert page.locator(".forecast h2").bounding_box()["y"] < page.locator(".scout-grade-number").bounding_box()["y"]
            animated = page.locator(".scout-detail, .scout-grade-fill, .scout-grade-ball, .odds meter")
            assert animated.evaluate_all("es => es.every(e => getComputedStyle(e).animationName === 'none')")
            if inline:
                page.emulate_media(reduced_motion="no-preference")
                timings = animated.evaluate_all("""es => es.map(e => {
                    const s = getComputedStyle(e);
                    return [s.animationDuration, s.animationDelay, s.animationIterationCount];
                })""")
                assert timings[:3] == [["0.2s", "0s", "1"], ["0.3s", "0s", "1"], ["0.3s", "0s", "1"]]
                assert timings[3:] == [["0.25s", delay, "1"] for delay in ("0.1s", "0.15s", "0.2s", "0.25s")]
                page.wait_for_function("!document.querySelector('.scout-detail').getAnimations({subtree:true}).length")
            page.close()
        browser.close()


def test_scout_board_expands_the_same_responsive_report_as_the_player_link(private_site):
    import sys

    api = pytest.importorskip("playwright.sync_api")
    app, _, _, _ = private_site
    client = app.test_client()
    with api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(channel="msedge" if sys.platform == "win32" else None)
        except api.Error as exc:
            pytest.skip(f"Chromium unavailable: {exc}")
        page = browser.new_page(reduced_motion="reduce")

        def serve(route):
            url = urlsplit(route.request.url)
            if url.hostname != "localhost":
                return route.abort()
            headers = {k: v for k, v in route.request.headers.items() if k.startswith("hx-")}
            response = client.get(url.path + ("?" + url.query if url.query else ""), headers=headers)
            route.fulfill(status=response.status_code, content_type=response.content_type, body=response.data)

        page.route("**/*", serve)
        for width in (390, 1280):
            page.set_viewport_size({"width": width, "height": 850})
            page.goto("http://localhost/?q=Invented&format=5x5")
            row = page.locator('[data-mlbam-id="101"]')
            toggle = row.locator(".rank-detail-toggle")
            for inline in (True, False):
                if inline:
                    toggle.click()
                    card = page.locator(".rank-inline-card article.scout-report")
                else:
                    row.locator(".player-text").click()
                    card = page.locator("#scout-main > article.scout-report")
                card.locator(".report-columns").wait_for()
                forecast = card.locator(".report-forecast").bounding_box()
                price = card.locator(".report-fantasy section").first.bounding_box()
                evidence = card.locator(".scout-evidence").bounding_box()
                if width == 390:
                    assert forecast["y"] + forecast["height"] <= price["y"] + 1
                    assert price["y"] + price["height"] <= evidence["y"] + 1
                else:
                    assert forecast["x"] + forecast["width"] <= price["x"] + 1
                    assert forecast["y"] == pytest.approx(price["y"], abs=1)
                assert card.bounding_box()["x"] >= -1
                assert card.bounding_box()["x"] + card.bounding_box()["width"] <= width + 1
                assert card.locator(".odds .outcome-ball").count() == 4
                if inline:
                    assert "?q=Invented&format=5x5" in page.url
                    assert card.get_by_text("Open full card").get_attribute("href").endswith("format=5x5")
                    toggle.click()
                    assert not card.count()
                else:
                    assert "/players/101?format=5x5" in page.url
        browser.close()


@pytest.mark.parametrize("inline", [False, True])
def test_two_way_card_can_show_other_roles_evidence_without_changing_the_scout_grade(private_site, inline):
    app, edition, native, _ = private_site
    app.add_url_rule("/share/<player_id>", endpoint="prospect_player_card_preview", view_func=lambda player_id: "")

    first = dict(id="pitcher-id", role="pitcher", prices={}, mlbam_id=101)
    second = dict(id="hitter-id", role="hitter", prices={}, mlbam_id=101)
    edition.prices.update(players={"101": first["id"]}, dynasty=[first, second])
    edition.dynasty_by_id.update({p["id"]: p for p in (first, second)})
    hitter = SimpleNamespace(**{**vars(native), "id": "hitter-id", "role": "hitter", "stat_line": {"pa": 31, "ops": .941}})
    app.config["SCOUT_FACT_SOURCES"] = lambda: ({("101", "pitcher"): native, ("101", "hitter"): hitter}, {})
    client = app.test_client()
    headers = {"HX-Request": "true"} if inline else {}
    page = BeautifulSoup(client.get("/players/101", headers=headers).data, "html.parser")
    link = page.select_one("[data-price-role=hitter] a[href*='view_role=hitter']")
    assert link
    other = BeautifulSoup(client.get(link["href"], headers=headers).data, "html.parser")
    if inline:
        assert other.select_one(".report-fantasy a[href*=view_role]") and other.html is None
    assert page.select_one(".card-watch")["data-watch-person-key"] == "101_scout"
    assert other.select_one(".card-watch")["data-watch-key"] == "101_hitter"
    assert "data-watch-person-key" not in other.select_one(".card-watch").attrs
    assert "compare=hitter-id" in other.select_one(".scout-actions a:last-child")["href"]
    assert other.select_one(".scout-evidence")["data-evidence-role"] == "hitter"
    assert "0.941" in other.select_one(".milb-stats").stripped_strings
    assert "1.58" not in other.select_one(".milb-stats").stripped_strings
    assert "Rotation starter" in other.select_one(".odds").get_text()
    assert other.select_one("[data-scout-rank]")["data-scout-rank"] == "17"


def test_share_uses_scout_edition_even_when_a_native_row_exists(private_site, monkeypatch):
    import io
    from PIL import Image, ImageDraw
    import app as site

    _, edition, native, _ = private_site
    row = edition.by_id[101]
    row.update(forecast_source="pick, age and school type", draft_picks="2026 #28 PPI",
               games_since_draft="no pro games recorded since the 2026 draft")
    first = dict(id="vc_prospect_101_pitcher", role="pitcher", mlbam_id=101,
                 prices={"5x5": {"repriced": {"value": 9.66, "source": "Clean Scout rank", "source_rank": 17}}})
    second = dict(id="vc_prospect_101_hitter", role="hitter", mlbam_id=101,
                  prices={"5x5": {"repriced": {"value": 4.71, "source": "Legacy Scout pricing rank", "source_rank": 100}}})
    edition.prices.update(players={"101": first["id"]}, dynasty=[first, second])
    edition.dynasty_by_id.update({p["id"]: p for p in (first, second)})
    monkeypatch.setattr(site, "SCOUT_MANIFEST", {"release_date": "2026-12-09"})
    monkeypatch.setitem(site.app.extensions, "public_scout", edition)
    monkeypatch.setitem(site.app.config, "TESTING", True)
    monkeypatch.setitem(site.app.config, "SCOUT_FACT_SOURCES", lambda: ({("101", "pitcher"): native}, {}))
    monkeypatch.setattr(site.dd_store, "get_by_id", lambda identity: native)
    monkeypatch.setattr(site, "_prospect_publication_status", lambda: "preliminary")
    monkeypatch.setattr(site.pitch_discipline_store, "groups_for", lambda pid: ())
    client = site.app.test_client()
    drawn = []
    original = ImageDraw.ImageDraw.text

    def capture(draw, xy, text, *args, **kwargs):
        drawn.append(str(text))
        return original(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", capture)
    for role, expected_price in (("pitcher", "9.66"), ("hitter", "4.71")):
        url = f"/prospects/player-card/vc_prospect_101_{role}"
        preview = BeautifulSoup(client.get(url).data, "html.parser")
        assert preview.find(string="Preliminary")
        assert "pitcher" in preview.select_one("meta[property='og:description']")["content"].lower()
        drawn.clear()
        response = client.get(url + ".png")
        assert response.status_code == 200 and Image.open(io.BytesIO(response.data)).format == "PNG"
        words = " ".join(drawn)
        for required in ("#17", "VC SCOUT GRADE / 100", "40.00", "draft pick, age and school type", expected_price, "Preliminary"):
            assert required in words
        assert "VC Scout grade range" not in words and "Current skills and MiLB production" not in words
        if role == "pitcher":
            assert "pick #28 (Prospect Promotion Incentive)" in words
            assert "No pro games recorded since the 2026 draft." in words
        else:
            assert "pitcher" in words.lower() and "hitter" in words.lower()
            assert "previous prospect list" in words


def test_statcast_and_plate_discipline_only_cover_the_viewed_role(monkeypatch):
    import app as site

    groups = [{"label": "Batting", "metrics": [{"label": "Sprint speed"}]},
              {"label": "Pitching", "metrics": [{"label": "Fastball velocity"}]}]
    monkeypatch.setattr(site.statcast, "display_groups", lambda pid: groups)
    monkeypatch.setattr(site.pitch_discipline_store, "groups_for", lambda pid: ["hitter sample"])
    for role, expected, discipline in (("pitcher", "Pitching", []), ("hitter", "Batting", ["hitter sample"])):
        evidence = site._scout_card_measurements(101, role)
        assert [group["label"] for group in evidence["statcast_groups"]] == [expected]
        assert evidence["plate_discipline"] == discipline
    assert site._scout_card_measurements(101, None)["statcast_groups"] == []


def test_role_scoped_aaa_statcast_reaches_the_card(private_site, monkeypatch):
    import app as site

    app, _, _, _ = private_site
    shape = {"pitch_types": [], "outcomes": [{"label": "Whiff%", "value": "27.1%"}], "as_of": "2026-07-05"}
    contact = {"rows": [{"label": "Avg EV", "value": "93.2 mph"}], "as_of": "2026-07-05"}
    monkeypatch.setattr(site.aaa_statcast_store, "pitch_shape_for", lambda pid: shape if pid == 101 else {})
    monkeypatch.setattr(site.aaa_statcast_store, "contact_quality_for", lambda pid: contact if pid == 101 else {})
    app.config["SCOUT_CARD_MEASUREMENTS"] = site._scout_card_measurements
    card = BeautifulSoup(app.test_client().get("/players/101").data, "html.parser")
    text = card.select_one(".aaa-statcast-card").get_text(" ", strip=True)
    assert "Pitch Shape" in text and "27.1%" in text and "Jul 5, 2026" in text
    assert "Avg EV" not in text
    hitter = site._scout_card_measurements(101, "hitter")
    assert hitter["aaa_contact_quality"] == contact and not hitter["aaa_pitch_shape"]
    for pid, role in ((101, None), (202, "pitcher"), (202, "hitter")):
        measurement = site._scout_card_measurements(pid, role)
        assert not measurement["aaa_pitch_shape"] and not measurement["aaa_contact_quality"]


def test_stale_stats_show_dated_sample_and_formatted_rates(private_site):
    app, _, native, _ = private_site
    native.context = {"stat_line_sample_season": 2025, "stat_line_level": "AA"}
    native.stat_line = {"ip": 35.7, "era": 3.5, "k_bb_pct": 15.1}
    native.stat_line_translated = {"season": 2025, "level_label": "AAA & AA", "sample": 36, "sample_unit": "IP",
                                   "stats": [{"label": "K/9", "fmt": "rate", "milb": 9, "mlb": 8.0, "mlb_avg": 8.65}]}
    doc = BeautifulSoup(app.test_client().get("/players/101").data, "html.parser")
    milb = doc.select_one(".milb-stats")
    assert "2025" in milb.h4.get_text() and "AA" in milb.h4.get_text()
    assert "35⅔" in milb.stripped_strings and "K-BB%" in milb.stripped_strings
    tr = doc.select_one(".translated-section")
    assert "2025" in tr.h4.get_text() and "AAA & AA" in tr.h4.get_text()
    assert "8.00" in tr.stripped_strings and "9.00" in tr.get_text() and "8.65" in tr.get_text()


def test_roster_reinstatement_disputed_age_and_positions(private_site):
    from web.scout_facts import player_facts

    app, edition, native, _ = private_site
    row = edition.by_id[101]
    edition.details[101] = {"age_reason": "disputed"}
    row.update(listing_state="missed_season", injury_status="injured", injury_note="Reinstated 2026-11-02 in MLB's offseason roster activation.")
    native.age = 26
    native.team = "ARI"
    app.config["SCOUT_FACT_SOURCES"] = lambda: ({("101","pitcher"): native}, {"101_pitcher":{"mlb_team":"AZ"}})
    with app.test_request_context():
        facts = player_facts(edition,row)
        assert facts["age_listed"] and facts["eta"] is None
        assert facts["call_up_label"] == "MLB roster · ARI" and "reinstatement" in facts["call_up_note"].lower()
        assert not facts["pending_team_level"]
    native.role = "hitter"
    native.positions = ("DH",)
    native.active_mlb_callup = False
    for evidence,expected in ((None,()), ("DH",("DH",)), ("C",("C",)), ("P",())):
        pulse = {"101_hitter":{"mlb_team":"ARI","position":evidence}} if evidence else {}
        app.config["SCOUT_FACT_SOURCES"] = lambda: ({("101","hitter"):native},pulse)
        with app.test_request_context():
            assert player_facts(edition,row,"hitter")["positions"] == expected
    native.positions = ("LF","DH")
    with app.test_request_context():
        assert player_facts(edition,row,"hitter")["positions"] == ("LF","DH")
    row.update(games_since_draft="no pro games recorded since the 2026 draft")
    app.config["SCOUT_FACT_SOURCES"] = lambda: ({},{})
    with app.test_request_context():
        assert player_facts(edition,row)["pending_team_level"]
    row.update(games_since_draft="rookie ball only since the 2025 draft")
    with app.test_request_context():
        assert not player_facts(edition,row)["pending_team_level"]


def test_scout_action_sizes_and_young_badge_on_phone(private_site):
    import sys

    api = pytest.importorskip("playwright.sync_api")
    site, _, _, _ = private_site
    site.add_url_rule("/share/<player_id>", endpoint="prospect_player_card_preview", view_func=lambda player_id: "")
    client = site.test_client()
    with api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(channel="msedge" if sys.platform == "win32" else None)
        except api.Error as exc:
            pytest.skip(f"Chromium unavailable: {exc}")
        # Measure the final hit area without the card entrance transform.
        page = browser.new_page(viewport={"width": 360, "height": 800}, reduced_motion="reduce")

        def serve(route):
            url = urlsplit(route.request.url)
            if url.hostname != "localhost":
                return route.abort()
            response = client.get(url.path + ("?" + url.query if url.query else ""),
                                  headers={k: v for k, v in route.request.headers.items() if k.startswith("hx-")})
            route.fulfill(status=response.status_code, content_type=response.content_type, body=response.data)

        page.route("**/*", serve)
        page.goto("http://localhost/")
        row = page.locator('[data-mlbam-id="101"]')
        assert row.locator(".young-for-chip").count() == 0
        tools = page.locator(".rank-tools")
        tools.locator(":scope > summary").click()
        tools.get_by_role("button", name="Compare players").click()
        for button in (row.locator(".row-watch"), row.locator(".compare-cb")):
            assert button.is_visible()
            assert button.evaluate("el => el.offsetWidth >= 44 && el.offsetHeight >= 44")

        card_url = row.locator("a[data-player-card]").get_attribute("href")
        page.goto("http://localhost" + card_url)
        for inline in (False, True):
            if inline:
                fragment = client.get("/player/101?mode=dd_dynasty", headers={"HX-Request": "true"}).text
                page.evaluate("""html => {
                    document.querySelector('main').innerHTML =
                        '<table class="rankings-table"><tr class="detail-row"><td>' + html + '</td></tr></table>';
                }""", fragment)
            card = page.locator("article.scout-detail")
            watch = card.locator(".scout-actions .watch-toggle")
            watch.evaluate("b => { b.textContent = '★ Watching'; b.setAttribute('aria-pressed', 'true') }")
            box = watch.evaluate("""b => {
                const rect = b.getBoundingClientRect();
                return [rect.width, rect.height, getComputedStyle(b).borderTopStyle, b.scrollWidth, b.clientWidth];
            }""")
            assert box[0] >= 44 and box[1] >= 44 and box[2] == "solid" and box[3] <= box[4], (inline, box)
            chip = card.locator(".young-for-chip")
            assert chip.inner_text() == "Young for AA"
            assert chip.evaluate("""chip => {
                const range = document.createRange(); range.selectNodeContents(chip);
                const style = getComputedStyle(chip);
                const padding = parseFloat(style.paddingLeft) + parseFloat(style.paddingRight);
                return Math.abs(chip.clientWidth - padding - range.getBoundingClientRect().width) <= 1
                    && parseFloat(style.borderRadius) >= chip.offsetHeight / 2;
            }""")
        browser.close()


@pytest.mark.parametrize("url", ["/players/101", "/player/101?mode=dd_dynasty", "/"])
def test_team_note_when_level_is_known_but_team_is_missing(private_site, url):
    app, _, native, _ = private_site
    app.config["SCOUT_FACT_SOURCES"] = lambda: ({("101", "pitcher"): native}, {})
    headers = {"HX-Request": "true"} if url.startswith("/player/") else {}
    with app.test_client() as client:
        native.team = None
        missing = client.get(url, headers=headers)
        assert missing.status_code == 200
        if url == "/":
            row = BeautifulSoup(missing.data, "html.parser").select_one('[data-mlbam-id="101"]')
            assert row.select_one(".row-team.is-missing .sr").get_text(strip=True) == "Team"
            assert "—" in row.select_one(".row-team").stripped_strings
            missing = client.get(row.select_one("a[data-player-card]")["href"])
        assert "Current MLB organization unavailable." in missing.get_data(as_text=True)
        native.team = "SEA"
        assigned = client.get(url, headers=headers)
        assert assigned.status_code == 200
        if url == "/":
            row = BeautifulSoup(assigned.data, "html.parser").select_one('[data-mlbam-id="101"]')
            assert "SEA" in row.select_one(".row-team").stripped_strings
            assigned = client.get(row.select_one("a[data-player-card]")["href"])
        assert "Current MLB organization unavailable." not in assigned.get_data(as_text=True)

def test_aaa_metrics_keep_the_value_and_unit_together_on_a_phone(private_site):
    from pathlib import Path
    import sys

    playwright = pytest.importorskip("playwright.sync_api")
    app, _, _, _ = private_site
    pitches = {"pitch_types": [{"label": "Four-seam fastball", "usage": "33%", "rows": [
        {"label": "Velocity", "value": "94.1 mph"}, {"label": "Spin", "value": "2,670 rpm"},
        {"label": "Extension", "value": "6.2 ft"}]}]}
    app.config["SCOUT_CARD_MEASUREMENTS"] = lambda pid, role: {"aaa_pitch_shape": pitches}
    card = BeautifulSoup(app.test_client().get("/players/101").data, "html.parser").select_one(".scout-detail")
    css = (Path(__file__).resolve().parents[1] / "web/scout_rehearsal_assets/scout-card.css").read_text()
    with playwright.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(channel="msedge" if sys.platform == "win32" else None)
        except playwright.Error as error:
            pytest.skip(f"Chromium unavailable: {error}")
        try:
            page = browser.new_page(viewport={"width": 360, "height": 800}, java_script_enabled=True)
            # Limit the usable width as an expanded card inside the Dynasty table does.
            page.set_content(f"<style>{css} .scout-evidence {{width:225px}}</style>{card}")
            cells = page.locator(".aaa-statcast-pitch-metrics .aaa-statcast-metric")
            assert cells.count() == 3
            boxes = [cell.bounding_box() for cell in cells.all()]
            assert boxes[-1]["y"] > boxes[0]["y"]
            for cell in cells.all():
                value = cell.locator(".aaa-statcast-value")
                assert value.count() == 1
                assert value.evaluate("""el => {
                    const range = document.createRange();
                    range.selectNodeContents(el);
                    return range.getClientRects().length === 1;
                }""")
            assert cells.locator(".aaa-statcast-value").all_text_contents() == ["94.1 mph", "2,670 rpm", "6.2 ft"]
        finally:
            browser.close()
