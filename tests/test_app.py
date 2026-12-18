import csv
import io
import re
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest
from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import app as app_module
from app import app, _valuation_players, store


def projection_heading():
    """The card's projection heading names the projected season when the store knows it."""
    season = store.target_season
    return f'<th scope="row">{season} projected</th>' if season else '<th scope="row">Projected</th>'


@contextmanager
def published_phase(phase, target):
    """Serve pages as if the projection feed had been published with this phase and target season."""
    with patch.object(store, "_projection_phase", phase), \
         patch.object(store, "_target_season", target):
        yield


def valued_age_years():
    """(label, phase, target season, year the valued-age sentence must name).

    The MLB dynasty value uses age on June 30 of ONE season: the target season before a
    season starts, otherwise the context season. In season the expected year is computed
    the way the page computes it, never typed in; the preseason target is the literal the
    preseason tests patch in."""
    context = app_module.context_season()
    return (
        ("in season", "in_season_outlook", context, context),
        ("before a season", "preseason_full_season", 2027, 2027),
    )


class TestIndexRoute(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        app.config["TESTING"] = True

    def test_dynasty_is_home_and_existing_board_links_still_work(self):
        for path, title in [
            ("/", "Dynasty"), ("/dynasty", "Dynasty"), ("/?mode=dd_dynasty", "Dynasty"),
            ("/?mode=prospects", "Prospect"), ("/?cats=R,HR&pcats=K", "Redraft"),
        ]:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                expected = "VC Scout · ValuCast" if title == "Prospect" and app_module.SCOUT_MANIFEST else f"{title} Rankings | ValuCast"
                self.assertEqual(BeautifulSoup(response.data, "html.parser").title.get_text(strip=True), expected)

    def test_site_header_has_the_phone_baseball_and_desktop_v_and_links_home(self):
        for path in ("/", "/redraft", "/prospects", "/methodology", "/missing-page", "/player/vc_mlb_665742_hitter?mode=dd_dynasty"):
            with self.subTest(path=path):
                page = BeautifulSoup(self.client.get(path).data, "html.parser")
                brand = page.select_one("header a.site-brand")
                self.assertEqual(brand["href"], "/")
                self.assertEqual(brand["aria-label"], "ValuCast home")
                self.assertEqual(brand.get_text(strip=True), "ValuCast")
                phone = brand.select_one("img.brand-mark-phone[data-brand-mark]")
                self.assertIsNotNone(phone)
                self.assertEqual(phone["src"], "/static/favicon.svg")
                self.assertEqual((phone["width"], phone["height"], phone["alt"]), ("24", "24", ""))
                mark = brand.select_one("svg[data-brand-mark]")
                self.assertIsNotNone(mark)
                self.assertEqual((mark["width"], mark["height"]), ("24", "24"))
                self.assertEqual(mark["aria-hidden"], "true")
                self.assertEqual(len(mark.select("path")), 1)

    def test_redraft_contains_mode_selector(self):
        response = self.client.get("/redraft")
        self.assertIn(b'<select name="mode" aria-label="Scoring format">', response.data)
        self.assertIn(b'<option value="categories" selected>H2H Categories</option>', response.data)

    def test_redraft_contains_category_checkboxes(self):
        response = self.client.get("/redraft")
        self.assertIn(b'name="cats"', response.data)
        self.assertIn(b'name="pcats"', response.data)

    def test_index_contains_rankings_table(self):
        response = self.client.get("/")
        self.assertIn(b"rankings-table", response.data)

    def test_index_default_shows_players(self):
        response = self.client.get("/")
        self.assertIn(b"col-value", response.data)

    def test_index_contains_config_summary(self):
        """Default page load should show the config summary line."""
        response = self.client.get("/")
        self.assertIn(b"config-summary", response.data)

    def test_redraft_setup_panel_collapsed_by_default(self):
        """Setup panel should have the collapsed class by default."""
        response = self.client.get("/redraft")
        self.assertIn(b"setup-panel collapsed", response.data)

    def test_index_contains_customize_button(self):
        """Page should have a Customize toggle button."""
        response = self.client.get("/")
        self.assertIn(b"customize-toggle", response.data)

    def test_index_registers_htmx_error_handler_and_detail_retry(self):
        response = self.client.get("/")
        html = response.data.decode("utf-8")
        self.assertIn("htmx:responseError", html)
        self.assertIn(".then(function () {\n            detailRow.dataset.loaded = 'true';", html)


class TestRankingsRoute(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        app.config["TESTING"] = True

    def test_rankings_returns_200(self):
        response = self.client.get("/rankings?mode=categories&cats=R,HR&pcats=K,ERA")
        self.assertEqual(response.status_code, 200)

    def test_rankings_contains_table(self):
        response = self.client.get("/rankings?mode=categories&cats=R,HR&pcats=K,ERA")
        self.assertIn(b"rankings-table", response.data)

    def test_rankings_sets_replace_url(self):
        response = self.client.get("/rankings?mode=categories&cats=R,HR&pcats=K,ERA")
        self.assertIn("HX-Replace-Url", response.headers)

    def test_rankings_browser_visit_redirects_to_board(self):
        response = self.client.get(
            "/rankings?mode=prospects&search=Jenkins",
            headers={"Accept": "text/html"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual("/prospects?search=Jenkins", response.headers["Location"])

    def test_rankings_oob_setup_panel(self):
        response = self.client.get("/rankings?mode=categories&cats=R,HR&pcats=K,ERA")
        self.assertIn(b'hx-swap-oob="innerHTML:#setup-panel"', response.data)

    def test_rankings_roto_mode(self):
        response = self.client.get("/rankings?mode=roto&cats=R,HR&pcats=K,ERA")
        self.assertEqual(response.status_code, 200)

    def test_rankings_points_mode(self):
        response = self.client.get("/rankings?mode=points&rules=HR:4,K:1")
        self.assertEqual(response.status_code, 200)

    def test_rankings_pool_filter(self):
        response = self.client.get("/rankings?pool=hitter")
        self.assertEqual(response.status_code, 200)

    def test_rankings_position_filter(self):
        response = self.client.get("/rankings?position=SP")
        self.assertEqual(response.status_code, 200)

    def test_rankings_search(self):
        response = self.client.get("/rankings?search=judge")
        self.assertEqual(response.status_code, 200)

    def test_rankings_different_cats(self):
        r1 = self.client.get("/rankings?cats=R,HR,RBI,SB,AVG&pcats=W,SV,K,ERA,WHIP")
        r2 = self.client.get("/rankings?cats=R,HR,RBI,SB,OBP&pcats=W,QS,SV,K,ERA,WHIP")
        self.assertNotEqual(r1.data, r2.data)

    def test_shared_url_renders(self):
        response = self.client.get("/?mode=roto&cats=R,HR,SB&pcats=K,ERA")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'value="roto"', response.data)


class TestPlayerDetail(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        app.config["TESTING"] = True

    def test_missing_player_returns_404(self):
        response = self.client.get("/player/NONEXISTENT?mode=categories&cats=R&pcats=K")
        self.assertEqual(response.status_code, 404)
        self.assertNotIn(b"<div class='error'>Player not found</div>", response.data)
        self.assertIn(b"ValuCast", response.data)

    def test_dynasty_card_keeps_board_context_and_expands_inline(self):
        import re
        from html import unescape
        from urllib.parse import parse_qs, urlsplit

        row = app_module.dd_store.filter(pool="mlb")[0]
        settings = {"preset": "points", "teams": "15", "budget": "260", "search": row.name}
        url = f"/player/{row.id}"
        query = {"mode": "dd_dynasty", **settings}
        full = self.client.get(url, query_string=query, headers={"Accept": "text/html"})
        self.assertEqual(full.status_code, 200)
        body = full.get_data(as_text=True)
        self.assertIn('<article class="player-page"', body)
        link = re.search(r'class="board-return-link" href="([^"]+)"', body)
        self.assertIsNotNone(link)
        back = urlsplit(unescape(link.group(1)))
        self.assertEqual(back.path, "/dynasty")
        self.assertEqual(parse_qs(back.query), {key: [value] for key, value in settings.items()})

        partial = self.client.get(url, query_string=query, headers={"HX-Request": "true"})
        self.assertEqual(partial.status_code, 200)
        self.assertNotIn(b"<html", partial.data)
        self.assertNotIn(b'board-return-link', partial.data)
        from markupsafe import escape

        fragment = partial.get_data(as_text=True).strip()
        inline_title = f"<h3>{escape(row.name)}</h3>"
        page_title = f"<h1>{escape(row.name)}</h1>"
        self.assertEqual(fragment.count(inline_title), 1)
        self.assertEqual(body.count(page_title), 1)
        inline_action = re.search(r'<button type="button" class="card-compare"[^>]*>Compare</button>', fragment)
        page_action = re.search(r'<a class="card-compare" href="([^"]+)">Compare</a>', body)
        self.assertIsNotNone(inline_action)
        self.assertIsNotNone(page_action)
        self.assertIn(f'data-compare-id="{row.id}"', inline_action[0])
        self.assertEqual(unescape(page_action[1]), unescape(link[1]) + "#compare=" + row.id)
        shared = fragment.replace(inline_title, page_title, 1).replace(inline_action[0], page_action[0], 1)
        self.assertNotIn('class="detail-section short-value-history"', fragment)
        unavailable_trend = r'<section class="detail-section short-value-history">\s*<h4>Value trend</h4>.*?</section>'
        self.assertRegex(body, re.compile(unavailable_trend, re.S))
        shared_page = re.sub(unavailable_trend, "", body, count=1, flags=re.S)
        self.assertIn(" ".join(shared.split()), " ".join(shared_page.split()))

    def test_projected_rotation_starter_phrase_uses_a_rotation(self):
        phrase = app_module._projected_role_phrase({"projected_role": "rotation_starter"})
        self.assertTrue(phrase.startswith("a rotation"))


class TestPlayerCardDecisionHierarchy(unittest.TestCase):
    GUIDE_START = (
        "<p><strong>Skill</strong> describes how well a player hits or pitches. "
        "<strong>Opportunity</strong> covers playing time, role and availability. "
    )
    VALUE_GUIDE = "<strong>ValuCast Value</strong> estimates his long-term fantasy value in your format. "
    GUIDES = {
        "dynasty": VALUE_GUIDE + (
            "<strong>Confidence</strong> reflects his projected workload and whether "
            "a rest-of-season projection is available."
        ),
        "prospect": VALUE_GUIDE + (
            "His VC Scout rank is based on his grade and stays the same across fantasy formats."
        ),
        "redraft": (
            'His <a href="/methodology#redraft-score">Redraft score</a> compares his projected '
            'value for this season with the rest of your board. '
            'His <a href="/methodology#redraft-auction">auction bid</a> also depends '
            'on the league budget and roster slots.'
        ),
    }

    def setUp(self):
        self.client = app.test_client()
        app.config["TESTING"] = True

    def assert_reading_guide(self, body, kind):
        section = ('<section class="detail-section card-reading-guide" '
                   'aria-label="How to read this card">')
        self.assertEqual(body.count(section), 1)
        guide = body.partition(section)[2].partition("</section>")[0]
        paragraph, end, _ = guide.partition("</p>")
        self.assertEqual(end, "</p>")
        self.assertEqual(" ".join(paragraph.split()), self.GUIDE_START + self.GUIDES[kind])
        if kind == "dynasty":
            self.assertIn('href="/methodology#confidence"', guide)
        elif kind == "prospect":
            self.assertIn('href="/methodology#vc-scout-rank"', guide)
        self.assertNotIn("Bust risk", body)

    def render_mlb_without_role_or_availability(self):
        from flask import render_template
        from web.dynasty_models import DynastyRankingRow

        row = DynastyRankingRow(
            id="missing-role-mlb",
            name="Missing Role MLB",
            player_type="mlb",
            positions=("OF",),
            team="TST",
            age=27,
            dynasty_rank=1,
            dynasty_value=50.0,
            status="active",
            mlbam_id="999999",
            level="MLB",
        )
        with app.test_request_context("/player/missing-role-mlb"):
            return render_template(
                "partials/player_detail_dynasty.html",
                row=row,
                mlb_stats={"PA": 500},
            )

    def render_snapshot_card(self, player_type="mlb", **context):
        from flask import render_template
        from web.public_snapshot_models import PublicSnapshotRow

        row = PublicSnapshotRow(
            id="valued-age-card", name="Valued Age Card", player_type=player_type,
            positions=("OF",), team="TST", age=25, rank=1, value=50.0,
            value_scale="0_100", value_source="test", confidence=None,
            updated_at="2026-11-17", mlbam_id="999999", context=context,
        )
        with app.test_request_context("/player/valued-age-card"):
            return render_template(
                "partials/player_detail_dynasty.html", row=row, mlb_stats={"PA": 500},
            )

    def test_mlb_card_states_the_age_the_value_used(self):
        # V9: The June 30 chain age overrides the legacy April 1 model age.
        carried = {"model_age": 26, "components": {
            "age_source": "valucast_identity_birth_date", "chain": {"seasonal_age": 27},
        }}
        for label, phase, target, year in valued_age_years():
            with self.subTest(phase=label), published_phase(phase, target):
                self.assertIn(
                    f"Valued at age 27 (age on June 30, {year}).",
                    self.render_snapshot_card(**carried),
                )
        # Omitted, never guessed, when the row does not carry the valued age.
        for context in (
            {},
            {"model_age": 26},
            {"model_age": 26, "components": {"age_source": "projection_metadata"}},
        ):
            with self.subTest(context=context):
                self.assertNotIn("Valued at age", self.render_snapshot_card(**context))
        # Prospects are not valued by this age.
        self.assertNotIn("Valued at age", self.render_snapshot_card("prospect", **carried))

    def test_reading_guides_are_semantic(self):
        redraft = self.client.get(
            "/player/19755?mode=categories",
            headers={"HX-Request": "true"},
        )
        self.assertEqual(redraft.status_code, 200)
        self.assert_reading_guide(redraft.data.decode(), "redraft")
        self.assert_reading_guide(self.render_mlb_without_role_or_availability(), "dynasty")

    def test_prospect_card_explains_the_decision_hierarchy(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        row = next(
            (r for r in dd_store.get_all() if r.is_prospect and r.has_peak_projection),
            None,
        )
        if row is None:
            self.skipTest("No prospect rows available")
        response = self.client.get(
            f"/player/{row.id}?mode=prospects",
            headers={"HX-Request": "true"},
        )
        self.assertEqual(response.status_code, 200)
        body = response.data.decode()
        self.assertTrue(row.has_peak_projection)
        if app_module.SCOUT_MANIFEST is not None:
            expected = app.extensions["public_scout"].by_id[int(row.mlbam_id)]
            card = BeautifulSoup(body, "html.parser")
            self.assertEqual(card.select_one("[data-scout-rank]")["data-scout-rank"], str(expected["clean_rank"]))
            self.assertEqual(len(card.select(".odds li")), 4)
            self.assertIn("Grading record", body)
            self.assertNotIn("Peak Outlook", body)
            return
        self.assertIn('<h4><a href="/methodology#skill" aria-label="How ValuCast measures skill">Skill</a></h4>', body)
        self.assertNotIn('class="detail-section prospect-profile-card"', body)
        evidence = app_module._artifact_context_for_row(row)
        has_opportunity = bool(evidence.get("role_profile") or evidence.get("call_up")
                               or (evidence.get("recent_form") or {}).get("momentum_label"))
        self.assertEqual(body.count('<h4><a href="/methodology#opportunity"'), int(has_opportunity))
        self.assertIn("<h4>Confidence</h4>", body)
        self.assertIn(
            "scouting reference only, never used in ValuCast rank or value",
            body,
        )
        self.assertNotIn("Four-year MLB outlook.", body)
        self.assertNotIn("attribution-mix", body)
        self.assertNotIn("Peak Outlook", body)
        self.assertNotIn("<b>Ceiling scenario</b>", body)
        self.assertNotIn("<b>Floor scenario</b>", body)
        self.assertNotIn("<b>Evidence strength</b>", body)
        self.assertNotIn("<b>Peak</b>", body)
        self.assertNotIn("<b>Upside</b>", body)
        self.assertNotIn("<b>Risk</b>", body)
        self.assertNotIn("peak-trajectory-note", body)
        for item in row.peak_role_probability_items:
            self.assertNotIn(f"<span>{item['label']}</span>", body)
        self.assert_reading_guide(body, "prospect")

    def test_public_scouting_adapter_hides_uncalibrated_peak_summary(self):
        public = app_module._scouting_display_report({
            "report": "Observed performance read.",
            "peak_summary": "Projection: starter with low risk.",
        })

        self.assertEqual(public["display_report"], "Observed performance read.")
        self.assertNotIn("peak_summary", public)

    def assert_projection_panel(self, body):
        season = app_module._dynasty_vc_season()
        if not season:
            self.assertIn("<h4>Projection and last season</h4>", body)
            self.assertIn(projection_heading(), body)
            return
        self.assertIn(f"<h4>{season} projections and last season</h4>", body)
        panel = BeautifulSoup(body, "html.parser").select_one(".forecast-pair")
        self.assertEqual(panel["data-projection-source"], "steamer")
        for feed, label in (("steamer", "Steamer"), ("valucast", "ValuCast H+P")):
            heading = panel.select_one(f'tr[data-feed="{feed}"] th[scope="row"]')
            self.assertIsNotNone(heading)
            self.assertEqual(heading.get_text(strip=True), f"{season} {label}")

    def test_mlb_dynasty_card_explains_the_decision_hierarchy(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        row = next((r for r in dd_store.get_all() if not r.is_prospect), None)
        if row is None:
            self.skipTest("No MLB dynasty rows available")
        response = self.client.get(
            f"/player/{row.id}?mode=dd_dynasty",
            headers={"HX-Request": "true"},
        )
        self.assertEqual(response.status_code, 200)
        body = response.data.decode()
        self.assertIn(
            '<span class="headline-value"><span>ValuCast Value ',
            body,
        )
        self.assertNotIn('<span class="headline-context">Dynasty</span>', body)
        self.assert_projection_panel(body)
        self.assertIn(
            "<strong>Opportunity:</strong> PA/IP show projected playing time. "
            "If role or availability is absent, ValuCast has not rated it.",
            body,
        )
        self.assertNotIn("<h4>2026 Season Outlook</h4>", body)
        self.assertIn("Projected production (Steamer)", body)
        self.assertIn("via Baseball Savant", body)
        self.assert_reading_guide(body, "dynasty")

    def test_mlb_dynasty_card_rates_pa_as_opportunity_without_role_or_availability(self):
        body = self.render_mlb_without_role_or_availability()

        self.assertIn("<h4>Projection and last season</h4>", body)
        self.assertIn(projection_heading(), body)
        self.assertIn(
            "<strong>Opportunity:</strong> PA/IP show projected playing time. "
            "If role or availability is absent, ValuCast has not rated it.",
            body,
        )
        self.assertIn('<th scope="col">PA</th>', body)
        self.assertRegex(body, r'<td data-stat="PA">500</td>')
        self.assertNotIn('<span class="stat-label">Projected Role</span>', body)
        self.assertNotIn('<span class="stat-label">Roster Context</span>', body)

    def test_redraft_card_explains_the_decision_hierarchy(self):
        # The card's rest-of-season section needs in-season rows (metadata stats_ros).
        meta = app_module.store.get_by_id("19755").metadata
        with patch.dict(meta, {"stats_ros": {"PA": 100, "HR": 5, "R": 20}}):
            response = self.client.get(
                "/player/19755?mode=categories",
                headers={"HX-Request": "true"},
            )
        self.assertEqual(response.status_code, 200)
        body = response.data.decode()
        self.assertIn('Redraft score', body)
        self.assertIn('raw season value of ', body.partition('<summary>How we got this</summary>')[2])
        self.assertIn("<h4>What this means in your league</h4>", body)
        self.assert_projection_panel(body)
        self.assertIn(
            "<strong>Opportunity:</strong> PA/IP show projected playing time. "
            "If role or availability is absent, ValuCast has not rated it.",
            body,
        )
        self.assertIn("Rest-of-Season Projection (Steamer)", body)
        self.assertIn("via Baseball Savant", body)
        self.assert_reading_guide(body, "redraft")

    def test_redraft_card_before_the_season_has_no_rest_of_season_section(self):
        # Preseason rows carry last season's actuals and no stats_ros; the actuals are
        # synthetic so this does not depend on what the committed row holds.
        meta = app_module.store.get_by_id("19755").metadata
        preseason = {**meta, "stats_actual": {"PA": 100, "HR": 5, "R": 20}}
        preseason.pop("stats_ros", None)
        with patch.dict(meta, preseason, clear=True):
            response = self.client.get(
                "/player/19755?mode=categories",
                headers={"HX-Request": "true"},
            )
        self.assertEqual(response.status_code, 200)
        body = response.data.decode()
        self.assertNotIn("Rest-of-Season Projection (Steamer)", body)
        self.assertIn(f'<th scope="row">{app_module.context_season()} actual</th>', body)
        self.assertIn('Redraft score', body)
        self.assertIn('raw season value of ', body.partition('<summary>How we got this</summary>')[2])
        self.assert_projection_panel(body)
        self.assert_reading_guide(body, "redraft")


class TestCompareRoute(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        app.config["TESTING"] = True

    def test_compare_returns_200(self):
        response = self.client.get("/compare?p1=1&p2=2&mode=categories&cats=R,HR&pcats=K,ERA")
        self.assertEqual(response.status_code, 200)

    def test_compare_dynasty_snapshot_returns_200(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        rows = dd_store.get_all()
        if len(rows) < 2:
            self.skipTest("Not enough DD rows available")

        response = self.client.get(
            "/compare",
            query_string={"mode": "dd_dynasty", "p1": rows[0].id, "p2": rows[1].id},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(rows[0].name.encode(), response.data)
        self.assertIn(rows[1].name.encode(), response.data)
        self.assertIn(b"Dynasty Value", response.data)

    def test_compare_prospects_snapshot_returns_200(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        rows = [row for row in dd_store.get_all() if row.is_prospect]
        if len(rows) < 2:
            self.skipTest("Not enough prospect rows available")

        response = self.client.get(
            "/compare",
            query_string={"mode": "prospects", "p1": rows[0].id, "p2": rows[1].id},
        )
        self.assertEqual(response.status_code, 200)


class TestPointsMode(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        app.config["TESTING"] = True

    def test_points_mode_full_page(self):
        response = self.client.get("/?mode=points")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"points-table", response.data)

    def test_points_mode_rankings(self):
        response = self.client.get("/rankings?mode=points&pt_HR=4&pt_K=1&pt_ER=-2")
        self.assertEqual(response.status_code, 200)

    def test_points_mode_with_rules_string(self):
        response = self.client.get("/rankings?mode=points&rules=HR:4,K:1,ER:-2")
        self.assertEqual(response.status_code, 200)


class TestUrlSharing(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        app.config["TESTING"] = True

    def test_shared_url_5x5(self):
        response = self.client.get("/?cats=R,HR,RBI,SB,AVG&pcats=W,SV,K,ERA,WHIP")
        self.assertEqual(response.status_code, 200)

    def test_shared_url_points(self):
        response = self.client.get("/?mode=points&rules=HR:4,K:1,ER:-2")
        self.assertEqual(response.status_code, 200)

    def test_shared_url_with_filters(self):
        response = self.client.get("/?cats=R,HR&pcats=K,ERA&pool=hitter&search=soto")
        self.assertEqual(response.status_code, 200)

    def test_rankings_replace_url_header(self):
        response = self.client.get("/rankings?mode=roto&cats=R,HR,SB&pcats=K,ERA")
        url = response.headers.get("HX-Replace-Url", "")
        self.assertIn("mode=roto", url)

    def test_dynasty_replace_url_encodes_search(self):
        response = self.client.get("/rankings?mode=dd_dynasty&search=juan soto")
        url = response.headers.get("HX-Replace-Url", "")
        self.assertNotIn(" ", url)
        self.assertIn("search=juan+soto", url)


class TestExportRoute(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        app.config["TESTING"] = True

    def test_export_returns_csv(self):
        response = self.client.get("/export?mode=categories&cats=R,HR&pcats=K,ERA")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/csv", response.content_type)

    def test_unavailable_dynasty_exports_never_fall_back_to_redraft(self):
        with patch.object(app_module, "dd_store") as unavailable, patch.object(
            app_module, "_build_context", side_effect=AssertionError("Wrong board requested")
        ):
            unavailable.is_available = False
            for mode in ("prospects", "dd_dynasty"):
                with self.subTest(mode=mode):
                    response = self.client.get("/export?mode=" + mode)
                    self.assertEqual(response.status_code, 503)
                    self.assertNotIn("Content-Disposition", response.headers)
                    self.assertIn(b"Rankings export is unavailable", response.data)

    def test_export_has_attachment_header(self):
        response = self.client.get("/export?mode=categories&cats=R,HR&pcats=K,ERA")
        self.assertIn("attachment", response.headers.get("Content-Disposition", ""))
        self.assertIn("valucast-rankings.csv", response.headers.get("Content-Disposition", ""))

    def test_export_has_header_row(self):
        response = self.client.get("/export?mode=categories&cats=R,HR&pcats=K,ERA")
        text = response.data.decode("utf-8")
        reader = csv.reader(io.StringIO(text))
        header = next(reader)
        self.assertIn("Rank", header)
        self.assertIn("Player", header)
        self.assertIn("Value", header)

    def test_export_has_data_rows(self):
        response = self.client.get("/export?mode=categories&cats=R,HR&pcats=K,ERA")
        text = response.data.decode("utf-8")
        reader = csv.reader(io.StringIO(text))
        rows = list(reader)
        self.assertGreater(len(rows), 1)

    def test_export_respects_pool_filter(self):
        response = self.client.get("/export?pool=hitter&cats=R,HR&pcats=K,ERA")
        text = response.data.decode("utf-8")
        reader = csv.reader(io.StringIO(text))
        header = next(reader)
        pos_col = header.index("Positions")
        for row in reader:
            self.assertNotIn("SP", row[pos_col].split(", "))


class TestDynastyMode(unittest.TestCase):
    """Tests for Dynasty and Prospects modes using the DD feed."""
    def setUp(self):
        self.client = app.test_client()
        app.config["TESTING"] = True

    def test_dynasty_returns_200(self):
        response = self.client.get("/?mode=dd_dynasty")
        self.assertEqual(response.status_code, 200)

    def test_dynasty_shows_dynasty_value_header(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        response = self.client.get("/?mode=dd_dynasty")
        self.assertIn(b"Dynasty Value", response.data)

    def test_dynasty_shows_projected_stat_columns(self):
        # 7/2: the Redraft stat columns were "completely missing in the dynasty
        # section" -- the board carries them now, populated from the matched
        # projections the Category Fit panel already uses. Columns follow the
        # league's scoring: the 5x5 default shows five and five, the 7x7 league
        # shows all fourteen.
        from app import DYNASTY_VALUE_PRESETS, _CAT_DISPLAY_LABELS, dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        response = self.client.get("/?mode=dd_dynasty")
        html = response.data.decode("utf-8")
        standard = DYNASTY_VALUE_PRESETS["5x5"]
        for cat in list(standard["cats"]) + list(standard["pcats"]):
            label = _CAT_DISPLAY_LABELS.get(cat, cat)
            self.assertIn(f'<small>{label}</small>', html)
        self.assertNotIn('<small>OPS</small>', html)
        wide_preset = DYNASTY_VALUE_PRESETS["7x7"]
        wide = self.client.get("/?mode=dd_dynasty&preset=7x7").data.decode("utf-8")
        for cat in list(wide_preset["cats"]) + list(wide_preset["pcats"]):
            label = _CAT_DISPLAY_LABELS.get(cat, cat)
            self.assertIn(f'<small>{label}</small>', wide)
        # At least one row renders real numbers, not just em-dash placeholders.
        self.assertRegex(html, r'data-stat="HR" data-sort-value="[0-9]+')

    def test_dynasty_stat_columns_follow_category_selection(self):
        # 7/2: swapping presets left the stat columns frozen -- they were pinned
        # to a hardcoded tuple instead of the selected cats/pcats.
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        response = self.client.get(
            "/?mode=dd_dynasty&cats=R,HR,RBI,SB,AVG&pcats=W,SV,K,ERA,WHIP")
        html = response.data.decode("utf-8")
        self.assertIn('data-stat="W"', html)
        self.assertNotIn('data-stat="OPS"', html)
        self.assertNotIn('data-stat="K_BB"', html)

    def test_dynasty_scoring_summary_matches_visible_ranking(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        for preset, label in (("", "Standard 5×5"), ("points", "Points"), ("7x7_ops", "7×7 OPS")):
            for endpoint in ("/dynasty", "/rankings?mode=dd_dynasty"):
                sep = "&" if "?" in endpoint else "?"
                response = self.client.get(endpoint + sep + "preset=" + preset)
                self.assertEqual(response.status_code, 200)
                html = response.get_data(as_text=True)
                summary = re.search(r'<span class="config-summary"[^>]*>([^<]*)</span>', html)
                self.assertIsNotNone(summary)
                self.assertIn(label, summary.group(1))
                self.assertNotIn("re-ranked for", html)
                self.assertNotIn("Updated", summary.group(1))

    def test_dynasty_cutoff_divider_at_most_one_under_reordered_views(self):
        # 7/3 review: preset re-sorts make dynasty_rank non-monotonic down the
        # page, and the replacement-level divider fired on dozens of arbitrary
        # rows (41 dividers under preset=points at teams=8/roster=20).
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        for url in (
            "/rankings?mode=dd_dynasty&teams=8&roster=20",
            "/rankings?mode=dd_dynasty&teams=8&roster=20&preset=points",
            "/rankings?mode=dd_dynasty&teams=8&roster=20&preset=5x5",
        ):
            html = self.client.get(url).data.decode("utf-8")
            self.assertLessEqual(html.count('class="cutoff-row"'), 1, url)

    def test_prospect_league_rank_shows_role_prefixed_ordinals(self):
        # 7/3 review: adapter ranks are within-role (hitters 1..H, pitchers
        # 1..P) — a bare interleaved column read 1,1,2,2 like a broken rank.
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        html = self.client.get("/?mode=prospects&preset=ops_7x7&rank_by=league").data.decode("utf-8")
        if "col-league-rank" not in html:
            self.skipTest("league re-rank not active for current data")
        self.assertIn("H#1", html)
        self.assertIn("P#1", html)

    def test_dynasty_rankings_returns_200(self):
        response = self.client.get("/rankings?mode=dd_dynasty")
        self.assertEqual(response.status_code, 200)

    def test_dynasty_export_csv(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        response = self.client.get("/export?mode=dd_dynasty")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/csv", response.content_type)
        self.assertIn(b"Overall Dynasty Rank", response.data)

    def test_dynasty_age_header_states_which_age_is_shown_and_valued(self):
        # V9: MLB dynasty values use the June 30 seasonal age.
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        for label, phase, target, year in valued_age_years():
            header = (
                '<button type="button" class="sort-btn" '
                'onclick="sortTable(this)" '
                f'title="Age on the board date. MLB values use age on June 30, {year}.">Age</button>'
            )
            with published_phase(phase, target):
                for mode in ("dd_dynasty", "prospects"):
                    with self.subTest(phase=label, mode=mode):
                        html = self.client.get(f"/rankings?mode={mode}").data.decode("utf-8")
                        if mode == "prospects" and app_module.SCOUT_MANIFEST:
                            page = BeautifulSoup(html, "html.parser")
                            links = page.select(".rank-names a[data-player-card]")[:10]
                            self.assertTrue(links)
                            for link in links:
                                card = BeautifulSoup(self.client.get(link["href"]).data, "html.parser")
                                age = card.select_one(".scout-player-facts").find("dt", string="Age")
                                self.assertRegex(age.find_next_sibling("dd").get_text(strip=True), r"^\d+")
                            continue
                        header_row = re.search(r"<thead>\s*<tr>(.*?)</tr>", html, re.S)
                        player_row = re.search(r'<tr class="player-row\b[^"]*"[^>]*>(.*?)</tr>', html, re.S)
                        self.assertIsNotNone(header_row)
                        self.assertIsNotNone(player_row)
                        header_classes = re.findall(r'<th class="(col-[\w-]+)', header_row[1])
                        cell_classes = re.findall(r'<td class="(col-[\w-]+)', player_row[1])
                        self.assertEqual(header_classes.index("col-age"), cell_classes.index("col-age"))
                        self.assertIn('data-sort-field="age"', header_row[1])
                        self.assertIn(header, header_row[1])

    def test_dynasty_compare_age_label_states_the_basis(self):
        # V9: MLB dynasty values use the June 30 seasonal age.
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        ids = [row.id for row in dd_store.filter(pool="mlb")[:2]]
        for label, phase, target, year in valued_age_years():
            with self.subTest(phase=label), published_phase(phase, target):
                response = self.client.get(f"/compare?mode=dd_dynasty&p1={ids[0]}&p2={ids[1]}")
                self.assertEqual(response.status_code, 200)
                self.assertIn(
                    f'<td title="Age on the board date. MLB values use age on June 30, {year}.">Age</td>',
                    response.data.decode("utf-8"),
                )

    def test_dynasty_ignores_cats_params(self):
        """Custom category params should be ignored in dynasty mode."""
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        r1 = self.client.get("/?mode=dd_dynasty")
        r2 = self.client.get("/?mode=dd_dynasty&cats=R,HR&pcats=K")
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)

    def test_dynasty_compare_bar_hidden_by_default(self):
        """Compare bar element is present in DOM but starts hidden (display:none); JS hides it further in dynasty mode per spec."""
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        response = self.client.get("/?mode=dd_dynasty")
        self.assertIn(b"compare-bar", response.data)
        self.assertIn(b'style="display:none;"', response.data)

    def test_dynasty_pool_filter_mlb(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        response = self.client.get("/rankings?mode=dd_dynasty&pool=mlb")
        self.assertEqual(response.status_code, 200)

    def test_dynasty_pool_filter_prospect(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        response = self.client.get("/rankings?mode=dd_dynasty&pool=prospect")
        self.assertEqual(response.status_code, 200)

    def test_dynasty_search(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        response = self.client.get("/rankings?mode=dd_dynasty&search=skenes")
        self.assertEqual(response.status_code, 200)

    def test_prospects_returns_200(self):
        response = self.client.get("/?mode=prospects")
        self.assertEqual(response.status_code, 200)

    def test_prospects_shows_prospect_rank_header(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        response = self.client.get("/?mode=prospects")
        html = response.get_data(as_text=True)
        if app_module.SCOUT_MANIFEST is not None:
            card = BeautifulSoup(html, "html.parser")
            self.assertTrue(card.select_one('#league-setup input[type="radio"][name="rank_by"][value="fantasy"]:not([disabled])'))
            ranks = [int(row["data-scout-rank"]) for row in card.select(".rank-names > li[data-mlbam-id]")]
            self.assertTrue(ranks)
            self.assertEqual(ranks, list(range(1, len(ranks) + 1)))
            return
        self.assertLess(html.index('aria-label="Order by VC Scout rank"'),
                        html.index('aria-label="Order by Dynasty Prospect Rank (5×5)"'))

    def test_prospects_count_copy(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        response = self.client.get("/?mode=prospects")
        self.assertIn(b"prospects", response.data)

    def test_prospects_rankings_returns_200(self):
        response = self.client.get("/rankings?mode=prospects")
        self.assertEqual(response.status_code, 200)

    def test_prospects_export_csv(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        response = self.client.get("/export?mode=prospects")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/csv", response.content_type)

    def assert_share_preview_links(self, doc, png_url):
        download = doc.select_one(".meta + .actions a.download[download]")
        self.assertIsNotNone(download)
        self.assertEqual(download.get_text(strip=True), "Download PNG")
        self.assertEqual(download["href"], png_url)
        image = doc.select_one(".card-wrap img")
        self.assertIsNotNone(image)
        self.assertEqual(image["src"], png_url)
        self.assertEqual(image.parent.name, "a")
        self.assertEqual(image.parent["href"], png_url)
        self.assertFalse(image.parent.has_attr("download"))
        self.assertIs(download.find_next("img"), image)
        return image

    def test_prospects_position_graphic_preview(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        response = self.client.get("/prospects/share-card?position=SS&limit=10")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/html", response.content_type)
        doc = BeautifulSoup(response.data, "html.parser")
        image = self.assert_share_preview_links(doc, "/prospects/share-card.png?limit=10&position=SS")
        self.assertEqual(doc.select_one("a.back")["href"], "/prospects?position=SS")
        caption = doc.select_one(".meta .caption").get_text()
        if app_module.SCOUT_MANIFEST:
            title = "Top 10 SS prospects"
            self.assertEqual([h.get_text() for h in doc.select("h1")], [title])
            self.assertEqual(doc.title.get_text(), title)
            self.assertEqual(doc.select_one('meta[property="og:title"]')["content"], title)
            self.assertIn("VC Scout grade out of 100", caption)
            self.assertNotIn(title, caption)
            self.assertTrue(image["alt"].startswith(f"{title} ranked by VC Scout grade, "))
        else:
            self.assertIn("Top 10 SS Prospects", caption)
            self.assertEqual(image["alt"], caption)
        index = self.client.get("/?mode=prospects").data
        self.assertIn(b"/prospects/share-card?limit=10", index)

    def test_prospects_position_graphic_svg(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        response = self.client.get("/prospects/share-card.svg?position=SS&limit=10")
        self.assertEqual(response.status_code, 200)
        self.assertIn("image/svg+xml", response.content_type)
        if app_module.SCOUT_MANIFEST:
            from xml.etree import ElementTree
            exported = self.client.get("/export?mode=prospects&position=SS", follow_redirects=True)
            shortstops = list(csv.DictReader(io.StringIO(exported.get_data(as_text=True))))[:10]
            self.assertEqual(len(shortstops), 10)
            graphic = ElementTree.fromstring(response.data)
            self.assertIn("SS", "".join(graphic.itertext()))
            self.assertIn("VC Scout grade out of 100", "".join(graphic.itertext()))
            rows = graphic.findall(".//{*}g[@class='scout-row']")
            self.assertEqual(len(rows), len(shortstops))
            # A position image counts within the position, as the filtered board does.
            for place, (row, expected) in enumerate(zip(rows, shortstops), 1):
                self.assertEqual(row.find("{*}text[@class='rank']").text, f"#{place}")
                self.assertIn(expected["name"], [item.text for item in row.findall("{*}text")])
                self.assertEqual(row.find("{*}text[@class='grade']").text, f"{float(expected['grade']):.2f}")
        else:
            self.assertIn(b"Filtered from the current prospect board", response.data)
            self.assertIn(b"SS RANK", response.data)
        self.assertNotIn(b"dynasty value", response.data.lower())
        self.assertNotIn(b">DV<", response.data)
        self.assertNotIn(b"PROSPECT RANK", response.data)

    def test_dynasty_share_card_graphic(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        preview = self.client.get("/dynasty/share-card?limit=50")
        self.assertEqual(preview.status_code, 200)
        self.assertIn("text/html", preview.content_type)
        self.assertIn(b"<title>ValuCast Dynasty Top 50 | ValuCast</title>", preview.data)
        self.assertIn(b"Top 50 Dynasty", preview.data)
        self.assert_share_preview_links(BeautifulSoup(preview.data, "html.parser"), "/dynasty/share-card.png?limit=50")
        for limit in (20, 50, 100):
            png = self.client.get(f"/dynasty/share-card.png?limit={limit}")
            self.assertEqual(png.status_code, 200)
            self.assertIn("image/png", png.content_type)
        index = self.client.get("/?mode=dd_dynasty").data
        self.assertIn(b"/dynasty/share-card?limit=50", index)

    def test_redraft_share_card_graphic(self):
        preview = self.client.get("/redraft/share-card?limit=50")
        self.assertEqual(preview.status_code, 200)
        self.assertIn("text/html", preview.content_type)
        self.assertIn(b"<title>ValuCast Redraft Top 50 | ValuCast</title>", preview.data)
        self.assertIn(b"Top 50 Redraft", preview.data)
        doc = BeautifulSoup(preview.data, "html.parser")
        self.assert_share_preview_links(doc, "/redraft/share-card.png?limit=50")
        self.assertEqual(doc.select_one("a.back")["href"], "/redraft")
        for limit in (20, 50, 100):
            png = self.client.get(f"/redraft/share-card.png?limit={limit}")
            self.assertEqual(png.status_code, 200)
            self.assertIn("image/png", png.content_type)
        index = self.client.get("/redraft").data
        self.assertIn(b"/redraft/share-card?limit=50", index)

    def test_redraft_share_card_png_uses_redraft_as_of_for_subtitle(self):
        calls = []

        def fake_graphic(rows, **kwargs):
            calls.append(kwargs)
            return b"png"

        with patch.object(
            app_module,
            "_build_context",
            return_value={
                "mode": "categories",
                "results": [],
                "as_of": "2026-06-21T00:00:00+00:00",
            },
        ), patch.object(app_module, "_prospect_graphic_png", side_effect=fake_graphic):
            response = self.client.get("/redraft/share-card.png?limit=20")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(calls[0]["as_of"], "2026-06-21T00:00:00+00:00")

    def test_redraft_share_card_hero_uses_redraft_value_caption(self):
        # AUDIT: The shared redraft hero must label its value for the selected board.
        from types import SimpleNamespace

        from PIL import ImageDraw

        row = SimpleNamespace(
            name="Caption Hero", team="TST", positions=["OF"],
            age=25, level="MLB", value=80.0,
        )
        rendered = []
        original_text = ImageDraw.ImageDraw.text

        def capture_text(draw, xy, value, *args, **kwargs):
            rendered.append((xy, str(value)))
            return original_text(draw, xy, value, *args, **kwargs)

        with patch.object(ImageDraw.ImageDraw, "text", new=capture_text):
            png = app_module._prospect_graphic_png(
                [row], limit=20, noun="Redraft", hero_kicker="TOP REDRAFT VALUE",
                as_of="2026-11-30",
            )

        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        self.assertIn(((70, 503), "REDRAFT VALUE"), rendered)
        self.assertNotIn(((70, 503), "DYNASTY VALUE"), rendered)

    def test_prospects_position_graphic_png(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        response = self.client.get("/prospects/share-card.png?position=SS&limit=10")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data[:8], b"\x89PNG\r\n\x1a\n")
        self.assertIn("image/png", response.content_type)
        self.assertIn(
            'filename="valucast-top-10-ss-prospects-scout.png"',
            response.headers.get("Content-Disposition", ""),
        )


    def test_prospects_graphic_limit_20_filename(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        response = self.client.get("/prospects/share-card.png?position=SP&limit=20")
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            'filename="valucast-top-20-sp-prospects-scout.png"',
            response.headers.get("Content-Disposition", ""),
        )

    def test_prospects_graphic_extended_limits_png_and_preview(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")

        top20 = self.client.get("/prospects/share-card.png?limit=20")
        self.assertEqual(top20.status_code, 200)

        for limit in (50, 100):
            png = self.client.get(f"/prospects/share-card.png?limit={limit}")
            self.assertEqual(png.status_code, 200)
            self.assertEqual(png.data[:8], b"\x89PNG\r\n\x1a\n")
            self.assertIn("image/png", png.content_type)
            self.assertGreater(len(png.data), len(top20.data))
            self.assertIn(
                f'filename="valucast-top-{limit}-prospects-scout.png"',
                png.headers.get("Content-Disposition", ""),
            )

            preview = self.client.get(f"/prospects/share-card?limit={limit}")
            self.assertEqual(preview.status_code, 200)
            self.assertIn("text/html", preview.content_type)
            doc = BeautifulSoup(preview.data, "html.parser")
            self.assert_share_preview_links(doc, f"/prospects/share-card.png?limit={limit}")
            if app_module.SCOUT_MANIFEST:
                self.assertEqual(doc.select_one("h1").get_text(), f"Top {limit} prospects")
                self.assertIn("VC Scout grade out of 100", doc.select_one(".caption").get_text())
            else:
                self.assertIn(f"Top {limit} Prospects", doc.select_one(".caption").get_text())

    def test_graphic_support_tag_y_moves_down_for_wrapped_names(self):
        one_line_y = app_module._graphic_support_tag_y(200, 1, one_line_offset=76, wrapped_offset=92)
        wrapped_y = app_module._graphic_support_tag_y(200, 2, one_line_offset=76, wrapped_offset=92)
        self.assertEqual(one_line_y, 276)
        self.assertEqual(wrapped_y, 292)

    def test_prospect_player_card_preview_and_png(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        row = next((r for r in dd_store.get_all() if r.is_prospect), None)
        if row is None:
            self.skipTest("No prospect rows available")

        preview = self.client.get(f"/prospects/player-card/{row.id}")
        self.assertEqual(preview.status_code, 200)
        self.assertIn("text/html", preview.content_type)
        edition = app.extensions.get("public_scout") if app_module.SCOUT_MANIFEST else None
        clean = edition.by_id.get(int(row.mlbam_id)) if edition and row.mlbam_id else None
        if clean is not None:
            doc = BeautifulSoup(preview.data, "html.parser")
            description = doc.select_one('meta[property="og:description"]')["content"]
            if clean["clean_rank"] is not None:
                self.assertIn(f"VC Scout rank #{clean['clean_rank']:,}", description)
                self.assertIn(f"VC Scout grade {clean['grade']:.2f}/100", description)
            else:
                self.assertIn("Unranked", description)
            self.assertNotIn(b"current skills and MiLB production", preview.data)
        else:
            doc = BeautifulSoup(preview.data, "html.parser")
            self.assertEqual(doc.title.get_text(), f"{row.name} | ValuCast")
            self.assertIn(b"current skills and MiLB production", preview.data)
        self.assertIn(b'property="og:image"', preview.data)
        self.assertIn(f"/prospects/player-card/{row.id}.png".encode(), preview.data)

        png = self.client.get(f"/prospects/player-card/{row.id}.png")
        self.assertEqual(png.status_code, 200)
        self.assertEqual(png.data[:8], b"\x89PNG\r\n\x1a\n")
        self.assertIn("image/png", png.content_type)
        self.assertIn("valucast-", png.headers.get("Content-Disposition", ""))

    def test_prospect_player_share_card_hides_uncalibrated_peak_outlook(self):
        from PIL import ImageDraw

        from app import dd_store

        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        row = next((r for r in dd_store.get_all() if r.name == "Kade Anderson"), None)
        if row is None:
            self.skipTest("Kade Anderson not available")

        rendered = []
        original_text = ImageDraw.ImageDraw.text

        def capture_text(draw, xy, value, *args, **kwargs):
            rendered.append(str(value))
            return original_text(draw, xy, value, *args, **kwargs)

        with patch.object(ImageDraw.ImageDraw, "text", new=capture_text):
            png = app_module._prospect_player_card_png(row)

        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        rendered_text = " ".join(rendered)
        self.assertTrue(row.has_peak_projection)
        for label in ("PEAK OUTLOOK", "CEILING SCENARIO", "FLOOR SCENARIO"):
            self.assertNotIn(label, rendered_text)
        self.assertNotIn("BUST RISK", rendered_text)

    def test_share_graphics_do_not_embed_qr_codes(self):
        repo_root = Path(__file__).parent.parent
        app_source = (repo_root / "app.py").read_text(encoding="utf-8")
        project = (repo_root / "pyproject.toml").read_text(encoding="utf-8")
        requirements = (repo_root / "requirements.txt").read_text(encoding="utf-8")

        for marker in ("_graphic_qr", "_graphic_place_qr", "qr_url", "_qrcode"):
            self.assertNotIn(marker, app_source)
        self.assertNotIn("qrcode", project.lower())
        self.assertNotIn("qrcode", requirements.lower())

    def test_graphic_availability_badge_flags_only_real_risks(self):
        from app import _graphic_availability_badge
        from types import SimpleNamespace

        def row(status):
            return SimpleNamespace(availability_context={"status": status})

        self.assertEqual(_graphic_availability_badge(row("injured")), "INJURED")
        self.assertEqual(_graphic_availability_badge(row("rehab")), "REHAB")
        self.assertEqual(
            _graphic_availability_badge(row("stale_or_inactive")), "INACTIVE"
        )
        self.assertIsNone(_graphic_availability_badge(row("available")))
        self.assertIsNone(_graphic_availability_badge(row("thin_current_sample")))
        self.assertIsNone(
            _graphic_availability_badge(SimpleNamespace(availability_context={}))
        )

    def test_graphic_availability_badge_normalises_both_status_fields(self):
        from types import SimpleNamespace

        for profile, expected in (
            ({"status": "Injured "}, "INJURED"),
            ({"status": "injured-list"}, "INJURED"),
            ({"status": "IL-60"}, "INJURED"),
            ({"status": "Rehab Assignment"}, "REHAB"),
            ({"status": "available", "availability_status": "injured_list"}, "INJURED"),
            ({"availability_status": "rehab_assignment"}, "REHAB"),
            ({"status": " Stale-or-inactive "}, "INACTIVE"),
            ({"status": "available", "availability_status": "active_mlb_roster"}, None),
        ):
            with self.subTest(profile=profile):
                self.assertEqual(
                    app_module._graphic_availability_badge(
                        SimpleNamespace(availability_context=profile)
                    ),
                    expected,
                )

    def test_graphic_read_calls_rehab_a_rehab(self):
        from app import _graphic_read_intro
        from types import SimpleNamespace

        row = SimpleNamespace(
            age=25,
            availability_context={"status": "rehab"},
            is_prospect=True,
            level="AAA",
            metadata={},
        )

        read = _graphic_read_intro(
            row,
            "Joyce",
            "a 3.00 ERA",
            " over 12 IP",
            {"stat_line_source_kind": "current_season"},
        )

        self.assertIn("currently rehabbing", read)

    def test_prospect_detail_lists_rehab_as_availability_state(self):
        source = Path("templates/partials/player_detail_dynasty.html").read_text(
            encoding="utf-8"
        )

        self.assertIn("('injured', 'rehab', 'stale_or_inactive')", source)

    def test_player_card_png_renders_for_flagged_availability_row(self):
        from app import dd_store, _graphic_availability_badge
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        flagged = next(
            (
                r
                for r in dd_store.get_all()
                if r.is_prospect and _graphic_availability_badge(r)
            ),
            None,
        )
        if flagged is None:
            self.skipTest("No flagged-availability prospects in snapshot")
        png = self.client.get(f"/prospects/player-card/{flagged.id}.png")
        self.assertEqual(png.status_code, 200)
        self.assertEqual(png.data[:8], b"\x89PNG\r\n\x1a\n")

    def test_prospect_player_card_read_uses_stats_not_stock_blurb(self):
        from types import SimpleNamespace

        from app import _prospect_player_card_read

        row = SimpleNamespace(
            name="Franklin Arias",
            age=20,
            level="AA",
            stat_line={
                "avg": 0.318,
                "obp": 0.397,
                "slg": 0.579,
                "ops": 0.976,
                "iso": 0.261,
                "k_pct": 12.9,
                "bb_pct": 9.8,
                "pa": 224,
            },
        )
        read = _prospect_player_card_read(
            row,
            {
                "ops": 96,
                "iso": 94,
                "k_pct": 96,
                "avg": 95,
                "obp": 84,
                "slg": 96,
                "bb_pct": 32,
            },
            {"stat_line_sample": 224, "stat_line_sample_unit": "PA"},
        )

        self.assertIn(".318/.397/.579", read)
        self.assertIn("224 PA", read)
        self.assertIn(".976 OPS", read)
        self.assertIn(".261 ISO", read)
        self.assertIn("12.9% K rate", read)
        self.assertIn("9.8% walk rate", read)
        self.assertIn("32nd", read)
        self.assertNotIn("open question", read.lower())

    def test_prospect_player_card_read_prefers_valid_scouting_report(self):
        from types import SimpleNamespace

        from app import _prospect_player_card_read

        row = SimpleNamespace(
            name="Franklin Arias",
            age=20,
            level="AA",
            stat_line={
                "avg": 0.307,
                "obp": 0.393,
                "slg": 0.559,
                "ops": 0.952,
                "iso": 0.252,
                "k_pct": 13.2,
                "bb_pct": 10.7,
                "pa": 234,
            },
        )
        read = _prospect_player_card_read(
            row,
            {
                "ops": 96,
                "iso": 94,
                "k_pct": 97,
                "avg": 94,
                "obp": 85,
                "slg": 96,
                "bb_pct": 41,
            },
            {"stat_line_sample": 234, "stat_line_sample_unit": "PA"},
            scouting_report={
                "report": "Deterministic report.",
                "report_llm": {
                    "valid": True,
                    "text": "Arias owns the zone and gets to power without selling out.",
                },
            },
        )

        self.assertEqual(
            read,
            "Arias owns the zone and gets to power without selling out.",
        )

    def test_player_card_share_read_clamps_long_reports_cleanly(self):
        from PIL import Image, ImageDraw

        from app import _graphic_font, _graphic_wrap_read_text

        draw = ImageDraw.Draw(Image.new("RGB", (1080, 1350)))
        font = _graphic_font(22)
        long_report = (
            "Franklin Arias is a 20-year-old shortstop showing elite bat speed "
            "and power projection; his .252 ISO at AA ranks in the 94th percentile "
            "of the ValuCast hitter pool, and he's maintaining a .307 average with "
            "a .393 OBP across 234 plate appearances this season. The primary risk "
            "is swing-and-miss: his 13.2 K% in the current sample can still stretch "
            "against better pitching, so the profile needs continued contact proof."
        )

        lines = _graphic_wrap_read_text(draw, long_report, font, 890, max_lines=4)

        self.assertLessEqual(len(lines), 4)
        rendered = " ".join(lines)
        self.assertNotRegex(rendered, r"\b(in|the|and|of|a|an|to|with|his|her)$")
        self.assertTrue(rendered.endswith((".", "!", "?", "...")))

    def test_player_card_sample_context_shows_current_and_combined_samples(self):
        from types import SimpleNamespace

        from app import _graphic_sample_context_label

        row = SimpleNamespace(
            level="AA",
            sample_context_label="Combined 2026 line - AA+A+ - 177 PA",
        )

        label = _graphic_sample_context_label(
            row,
            {
                "stat_line_level": "AA",
                "stat_line_sample": 72,
                "stat_line_sample_unit": "PA",
            },
        )

        self.assertEqual(
            label,
            "Combined 2026 line - AA+A+ - 177 PA",
        )

    def test_prospect_detail_links_player_share_graphic(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        row = next((r for r in dd_store.get_all() if r.is_prospect), None)
        if row is None:
            self.skipTest("No prospect rows available")

        response = self.client.get(
            f"/player/{row.id}?mode=prospects",
            headers={"HX-Request": "true"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Share graphic", response.data)
        self.assertIn(f"/prospects/player-card/{row.id}".encode(), response.data)

    def test_prospects_compare_bar_hidden_by_default(self):
        """Compare bar element is present in DOM but starts hidden (display:none)."""
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        response = self.client.get("/?mode=prospects")
        self.assertIn(b"compare-bar", response.data)
        self.assertIn(b'style="display:none;"', response.data)

    def test_dynasty_fallback_when_unavailable(self):
        """Direct dynasty URL should work even if feed unavailable — falls back to redraft."""
        response = self.client.get("/?mode=dd_dynasty")
        self.assertEqual(response.status_code, 200)

    def test_redraft_unaffected(self):
        """Redraft modes should be completely unaffected by dynasty features."""
        response = self.client.get("/?mode=categories")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"rankings-table", response.data)
        self.assertIn(b"col-cat", response.data)

        detail = self.client.get(
            "/player/19755?mode=categories",
            headers={"HX-Request": "true"},
        )
        self.assertEqual(detail.status_code, 200)
        read_heading = b"<h4>What this means in your league</h4>"
        breakdown_heading = b"<h4>Where the value comes from</h4>"
        self.assertIn(read_heading, detail.data)
        self.assertIn(breakdown_heading, detail.data)
        self.assertLess(detail.data.index(read_heading), detail.data.index(breakdown_heading))


class TestNoRosBadgeCSS(unittest.TestCase):
    def test_no_ros_badge_style_exists(self):
        """Static CSS should define .no-ros-badge styles."""
        css_path = Path(__file__).parent.parent / "static" / "style.css"
        content = css_path.read_text(encoding="utf-8")
        self.assertIn(".no-ros-badge", content)


class TestConfidenceIntegration(unittest.TestCase):
    """Feed confidence integration with dynasty/prospect routes."""
    def setUp(self):
        self.client = app.test_client()
        app.config["TESTING"] = True

    def test_dynasty_table_gates_v11_columns_on_v10_feed(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        response = self.client.get("/?mode=dd_dynasty")
        if dd_store.schema_version == "1.1":
            self.assertIn(b'class="col-confidence"', response.data)
            self.assertIn(b'id="preset-value-panel"', response.data)
        else:
            # v1.0 feed carries no confidence/z-scores: the columns and the
            # Category Fit panel must not render as dead UI. (The inline JS
            # still mentions the class names, so assert on markup forms.)
            self.assertNotIn(b'class="col-confidence"', response.data)
            self.assertNotIn(b'class="col-fit"', response.data)
            self.assertNotIn(b'id="category-fit-panel"', response.data)

    def test_prospects_table_gates_v11_columns_on_v10_feed(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        response = self.client.get("/?mode=prospects")
        if app_module.SCOUT_MANIFEST is not None:
            self.assertIn(b"Scout rank", response.data)
            self.assertIn(b"Grade", response.data)
            self.assertNotIn(b'class="col-confidence"', response.data)
            return
        if dd_store.schema_version == "1.1":
            self.assertIn(b'class="col-confidence"', response.data)
        else:
            self.assertNotIn(b'class="col-confidence"', response.data)

    def test_dynasty_player_detail_hides_missing_confidence(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        rows = dd_store.filter()
        if not rows:
            self.skipTest("No dynasty rows")
        response = self.client.get(f"/player/{rows[0].id}?mode=dd_dynasty", headers={"HX-Request": "true"})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b"risk-block", response.data)

    def test_prospect_player_detail_hides_missing_confidence(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        rows = dd_store.filter(pool="prospect")
        if not rows:
            self.skipTest("No prospect rows")
        response = self.client.get(f"/player/{rows[0].id}?mode=prospects", headers={"HX-Request": "true"})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b"risk-block", response.data)

    def test_dynasty_export_includes_confidence_columns(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        response = self.client.get("/export?mode=dd_dynasty")
        text = response.data.decode("utf-8")
        reader = csv.reader(io.StringIO(text))
        header = next(reader)
        self.assertIn("Confidence Level", header)
        self.assertNotIn("Value Low", header)
        self.assertNotIn("Value High", header)
        self.assertNotIn("Risk Drivers", header)

    def test_prospects_export_includes_confidence_columns(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        response = self.client.get("/export?mode=prospects")
        text = response.data.decode("utf-8")
        reader = csv.reader(io.StringIO(text))
        header = next(reader)
        if app_module.SCOUT_MANIFEST is not None:
            self.assertTrue({"grade", "p_established", "p_regular", "p_star", "ETA"}.issubset(header))
            self.assertNotIn("Confidence Level", header)
            self.assertTrue(any(row[header.index("ETA")] for row in reader))
            return
        self.assertIn("Confidence Level", header)
        self.assertNotIn("Value Low", header)
        self.assertNotIn("Value High", header)
        self.assertNotIn("Risk Drivers", header)
        eta = header.index("ETA")
        self.assertTrue(any(row[eta] for row in reader))

    def test_redraft_says_when_it_shows_final_stats_not_a_forecast(self):
        from unittest.mock import patch
        from app import store

        with patch.object(store, "_ros_status", "retained"), \
             patch.object(store, "_projection_phase", "in_season_outlook"):
            redraft = self.client.get("/rankings?mode=categories&horizon=redraft").data.decode("utf-8")
            dynasty = self.client.get("/rankings?mode=dd_dynasty").data.decode("utf-8")
        self.assertIn("2026 season final.", redraft)
        self.assertIn("not a 2027 forecast", redraft)
        self.assertIn("final 2026 stats", redraft)
        self.assertNotIn("rest-of-season projections", redraft)
        self.assertNotIn("season final.", dynasty)

        with patch.object(store, "_ros_status", "fetched"), \
             patch.object(store, "_projection_phase", "in_season_outlook"):
            redraft = self.client.get("/rankings?mode=categories&horizon=redraft").data.decode("utf-8")
        self.assertNotIn("season final.", redraft)
        self.assertIn("rest-of-season projections", redraft)


class TestComputeTiers(unittest.TestCase):
    def test_single_player_tier_merges_down(self):
        """Keep every tier at three or more players."""
        from app import _compute_tiers
        from league_values.models import PlayerProjection, ValuationResult

        players = []
        values = [20.0, 10.0, 9.5, 9.0, 8.5, 8.0, 7.5, 7.0, 6.5, 6.0]
        for i, v in enumerate(values):
            proj = {"id": str(i), "name": f"P{i}", "pool": "hitter", "stats": {"HR": 10}}
            r = ValuationResult(
                player=PlayerProjection.from_dict(proj),
                total_value=v, raw_values={}, z_scores={}, category_values={},
            )
            players.append(r)

        tiers = _compute_tiers(players)
        tier_counts = {}
        for pid, t in tiers.items():
            tier_counts[t] = tier_counts.get(t, 0) + 1
        for tier_num, count in tier_counts.items():
            self.assertGreaterEqual(count, 3, f"Tier {tier_num} has only {count} players")

    def test_min_size_never_cascades_across_big_gaps(self):
        from types import SimpleNamespace

        values = [90, 89, 88, 70, 69, 68, 40, 39, 38]
        results = [
            SimpleNamespace(player=SimpleNamespace(id=str(i)), total_value=value)
            for i, value in enumerate(values)
        ]
        tiers = app_module._compute_tiers(results)
        self.assertEqual([tiers[str(i)] for i in range(9)], [1, 1, 1, 2, 2, 2, 3, 3, 3])

    def test_all_same_value_single_tier(self):
        """If all players have the same value, one tier."""
        from app import _compute_tiers
        from league_values.models import PlayerProjection, ValuationResult

        players = []
        for i in range(10):
            proj = {"id": str(i), "name": f"P{i}", "pool": "hitter", "stats": {"HR": 10}}
            r = ValuationResult(
                player=PlayerProjection.from_dict(proj),
                total_value=5.0, raw_values={}, z_scores={}, category_values={},
            )
            players.append(r)

        tiers = _compute_tiers(players)
        unique_tiers = set(tiers.values())
        self.assertEqual(len(unique_tiers), 1)

    def test_fewer_than_three_players_ok(self):
        """With < 3 players, tiers are assigned without enforcement."""
        from app import _compute_tiers
        from league_values.models import PlayerProjection, ValuationResult

        players = []
        for i, v in enumerate([10.0, 5.0]):
            proj = {"id": str(i), "name": f"P{i}", "pool": "hitter", "stats": {"HR": 10}}
            r = ValuationResult(
                player=PlayerProjection.from_dict(proj),
                total_value=v, raw_values={}, z_scores={}, category_values={},
            )
            players.append(r)

        tiers = _compute_tiers(players)
        self.assertEqual(len(tiers), 2)


class TestRedraftPitcherAnchor(unittest.TestCase):
    def _result(self, player_id, name, pool, total_value, positions=(), metadata=None,
                stats=None, category_values=None):
        from league_values.models import PlayerProjection, ValuationResult

        return ValuationResult(
            player=PlayerProjection.from_dict({
                "id": player_id,
                "name": name,
                "pool": pool,
                "positions": positions,
                "stats": stats or {},
                "metadata": metadata or {},
            }),
            total_value=total_value,
            raw_values={"K": 1.0},
            z_scores={"K": 2.0},
            category_values=category_values if category_values is not None else {"K": 3.0},
        )

    def test_apply_redraft_pitcher_anchor_only_demotes_positive_pitchers(self):
        positive_pitcher = self._result("p1", "Positive Pitcher", "pitcher", 10.0)
        negative_pitcher = self._result("p2", "Negative Pitcher", "pitcher", -6.0)
        hitter = self._result("h1", "Hitter", "hitter", 10.0)

        anchored = app_module._apply_redraft_pitcher_anchor(
            [positive_pitcher, negative_pitcher, hitter]
        )

        self.assertAlmostEqual(anchored[0].total_value, 9.2)
        self.assertIs(anchored[0].category_values, positive_pitcher.category_values)
        self.assertIs(anchored[0].z_scores, positive_pitcher.z_scores)
        self.assertIs(anchored[1], negative_pitcher)
        self.assertIs(anchored[2], hitter)

    def test_redraft_board_anchor_can_move_comparable_hitter_above_pitcher(self):
        from league_values.models import PlayerProjection
        from werkzeug.datastructures import ImmutableMultiDict

        players = [
            PlayerProjection.from_dict({
                "id": "elite-hitter",
                "name": "Elite Hitter",
                "pool": "hitter",
                "positions": ("OF",),
                "stats": {"PA": 550, "HR": 45},
            }),
            PlayerProjection.from_dict({
                "id": "floor-hitter",
                "name": "Floor Hitter",
                "pool": "hitter",
                "positions": ("OF",),
                "stats": {"PA": 550, "HR": 0},
            }),
            PlayerProjection.from_dict({
                "id": "elite-pitcher",
                "name": "Elite Pitcher",
                "pool": "pitcher",
                "positions": ("SP",),
                "stats": {"IP": 180, "K": 205},
            }),
            PlayerProjection.from_dict({
                "id": "floor-pitcher",
                "name": "Floor Pitcher",
                "pool": "pitcher",
                "positions": ("SP",),
                "stats": {"IP": 180, "K": 0},
            }),
        ]

        class FakeStore:
            player_count = len(players)
            as_of = "test"

            def get_all(self):
                return players

        args = ImmutableMultiDict([
            ("cats", "HR"),
            ("pcats", "K"),
            ("w_K", "1.05"),
        ])
        with patch.object(app_module, "_active_store", return_value=FakeStore()):
            ctx = app_module._build_context(args)

        raw_results = app_module._merge_two_way_players(
            app_module.engine.value_players(players, ctx["config"])
        )
        raw_pitcher = next(r for r in raw_results if r.player.id == "elite-pitcher")
        raw_hitter = next(r for r in raw_results if r.player.id == "elite-hitter")
        anchored_pitcher = next(
            r for r in ctx["results"] if r.player.id == "elite-pitcher"
        )
        anchored_hitter = next(
            r for r in ctx["results"] if r.player.id == "elite-hitter"
        )

        self.assertGreater(raw_pitcher.total_value, raw_hitter.total_value)
        self.assertLess(anchored_pitcher.total_value, raw_pitcher.total_value)
        self.assertGreaterEqual(anchored_hitter.total_value, anchored_pitcher.total_value)
        self.assertLessEqual(
            ctx["overall_ranks"]["elite-hitter"],
            ctx["overall_ranks"]["elite-pitcher"],
        )

    def test_redraft_value_players_merges_two_way_before_anchor(self):
        hitter = self._result(
            "shohei_H", "Shohei", "hitter", 7.19, metadata={"base_id": "shohei"}
        )
        pitcher = self._result(
            "shohei_P", "Shohei", "pitcher", -2.0,
            positions=("SP",), metadata={"base_id": "shohei"},
            stats={"IP": 180 * 0.578 ** (1 / 0.75)}, category_values={"K": 4.5},
        )

        with patch.object(app_module.engine, "value_players", return_value=[pitcher, hitter]):
            results = app_module._redraft_value_players([], object())

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].player.pool, app_module.PlayerPool.HITTER)
        self.assertAlmostEqual(results[0].total_value, 7.19 + 0.578 * 4.5 * 0.92)

    def test_two_way_nonpositive_extra_does_not_lower_base(self):
        hitter = self._result("h", "Two Way", "hitter", 7.19, metadata={"base_id": "two"})
        for raw in (-4.5, 0.0):
            with self.subTest(raw=raw):
                pitcher = self._result(
                    "p", "Two Way", "starter", 5.0, metadata={"base_id": "two"},
                    stats={"IP": 180}, category_values={"K": raw},
                )
                merged = app_module._merge_two_way_players([hitter, pitcher])
                self.assertEqual(merged[0].total_value, hitter.total_value)

    def test_two_way_pitcher_base_is_not_reanchored(self):
        base = self._result("p1", "Two Way", "starter", 7.19, metadata={"base_id": "two"})
        other = self._result(
            "p2", "Two Way", "reliever", -2.0, metadata={"base_id": "two"},
            stats={"IP": 65}, category_values={"K": 4.5},
        )
        with patch.object(app_module.engine, "value_players", return_value=[base, other]):
            results = app_module._redraft_value_players([], object())
        self.assertAlmostEqual(results[0].total_value, 7.19 + 4.5 * 0.92)

    def test_two_way_extra_hitter_is_not_pitcher_anchored(self):
        base = self._result("h1", "Two Way", "hitter", 7.19, metadata={"base_id": "two"})
        other = self._result(
            "h2", "Two Way", "hitter", -2.0, metadata={"base_id": "two"},
            stats={"PA": 550}, category_values={"HR": 4.5},
        )
        merged = app_module._merge_two_way_players([base, other])
        self.assertAlmostEqual(merged[0].total_value, 7.19 + 4.5)

    def test_two_way_single_row_is_unchanged(self):
        pitcher = self._result("p", "Pitcher", "pitcher", 7.19)
        self.assertIs(app_module._merge_two_way_players([pitcher])[0], pitcher)


class TestPlayingTimeFilter(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        app.config["TESTING"] = True

    def test_filter_shrinks_engine_input(self):
        # The whole point: filler is dropped before valuation.
        full = len(store.get_all())
        filtered = len(_valuation_players())
        self.assertLess(filtered, full)
        self.assertLess(filtered, 2000)   # ~1008 real players vs ~9953 total
        self.assertGreater(filtered, 500)

    def test_subthreshold_player_excluded_from_input(self):
        ids = {p.id for p in _valuation_players()}
        self.assertNotIn("sa3069149", ids)  # Brady Ebel, 1 PA

    def test_always_keep_readds_subthreshold_player(self):
        ids = {p.id for p in _valuation_players({"sa3069149"})}
        self.assertIn("sa3069149", ids)

    def test_qualifying_player_in_input(self):
        ids = {p.id for p in _valuation_players()}
        self.assertIn("19755", ids)  # Ohtani hitter qualifies

    def test_subthreshold_player_present_when_searched(self):
        # End-to-end: search bypass surfaces an otherwise-filtered player.
        response = self.client.get("/?search=Brady+Ebel")
        self.assertIn(b"Brady Ebel", response.data)

    def test_inactive_projection_only_player_not_readded_by_search(self):
        # Search can bypass PA/IP floors, but not official inactive/rehab context.
        # Pick a currently-inactive projection-only player DYNAMICALLY so this
        # never drifts when someone comes off the IL (Jason Foley did on 7/13).
        from app import (
            store, _mlb_availability_by_id, _mlbam_id,
            _has_current_actual_stats, _is_unavailable_status,
        )
        byid = _mlb_availability_by_id()
        inactive = next(
            (p for p in store.get_all()
             if getattr(p, "name", None)
             and not _has_current_actual_stats(p)
             # AUDIT: use both normalised fields and preserve the hold exemption.
             and (byid.get(_mlbam_id(p)) or {}).get("offseason_hold") is not True
             and any(
                 _is_unavailable_status((byid.get(_mlbam_id(p)) or {}).get(key))
                 for key in ("status", "availability_status")
             )),
            None,
        )
        if inactive is None:
            self.skipTest("no inactive projection-only player in current data")
        response = self.client.get("/?search=" + inactive.name.replace(" ", "+"))
        self.assertNotIn(
            f"Add {inactive.name} to compare".encode(), response.data)

    def test_unavailable_status_matcher_is_normalised(self):
        for status in (
            "injured", "Injured ", "injured_list", "injured-list", "IL-60",
            "il60", "il", "il_60", "10_day_il", "Rehab Assignment",
            "rehab_assignment",
        ):
            with self.subTest(status=status):
                self.assertTrue(app_module._is_unavailable_status(status))
        for status in (
            "active", "active_mlb_roster", "minors", "thin_sample",
            "stale_or_inactive", "available", "", None,
        ):
            with self.subTest(status=status):
                self.assertFalse(app_module._is_unavailable_status(status))

    def test_is_live_redraft_projection_uses_both_status_fields(self):
        from types import SimpleNamespace

        for profile in (
            {"status": "active", "availability_status": "injured_list"},
            {"status": " Injured ", "availability_status": "active_mlb_roster"},
            {"availability_status": "Rehab Assignment"},
        ):
            with self.subTest(profile=profile), patch.object(
                app_module, "_mlb_availability_by_id", return_value={"123": profile}
            ):
                player = SimpleNamespace(metadata={"mlbam_id": 123})
                self.assertFalse(app_module._is_live_redraft_projection(player))
                player.metadata["stats_actual"] = {"PA": 1}
                self.assertTrue(app_module._is_live_redraft_projection(player))
                player.metadata.pop("stats_actual")
                profile["offseason_hold"] = True
                self.assertTrue(app_module._is_live_redraft_projection(player))

    def test_is_live_redraft_projection_keeps_stale_and_missing_context(self):
        from types import SimpleNamespace

        for profile in ({}, {"status": "available"}, {"status": " Stale-or-inactive "}):
            with self.subTest(profile=profile), patch.object(
                app_module, "_mlb_availability_by_id", return_value={"123": profile}
            ):
                self.assertTrue(app_module._is_live_redraft_projection(
                    SimpleNamespace(metadata={"mlbam_id": 123})
                ))
                self.assertTrue(app_module._is_live_redraft_projection(
                    SimpleNamespace(metadata={})
                ))

    def test_availability_artifact_has_no_unclassified_injury_values(self):
        import json

        path = app_module.MLB_AVAILABILITY_PATH
        if not path.exists():
            self.skipTest("availability artifact is absent")
        profiles = json.loads(path.read_text(encoding="utf-8"))["profiles"]
        observed = {
            key: {profile[key] for profile in profiles if key in profile}
            for key in ("status", "availability_status")
        }
        # AUDIT: pin the raw producer vocabulary tallied in the 2026-11-29 dispatch.
        self.assertEqual(observed, {
            "status": {"available", "injured", "rehab"},
            "availability_status": set(),
        })
        for statuses in observed.values():
            for status in statuses:
                with self.subTest(status=status):
                    self.assertEqual(
                        app_module._is_unavailable_status(status),
                        status in {"injured", "rehab"},
                    )

    def test_qualifying_player_still_shown(self):
        # End-to-end sanity: a real everyday player still appears by default.
        response = self.client.get("/redraft")
        self.assertIn(b"Ohtani", response.data)

    def test_two_way_detail_value_matches_ranking(self):
        # Ohtani (19755) is two-way; detail/compare must merge like the ranking.
        from app import _redraft_value_players, _valuation_players
        from web.config_builder import build_config
        cfg = build_config(
            mode="categories", cats=None, pcats=None, rules_str="",
            pt_params=None, split_rp=False, weights=None,
        )
        ranking = _redraft_value_players(_valuation_players(), cfg)
        rank_val = next(r.total_value for r in ranking if r.player.id == "19755")
        detail = _redraft_value_players(_valuation_players({"19755"}), cfg)
        detail_val = next(r.total_value for r in detail if r.player.id == "19755")
        self.assertAlmostEqual(rank_val, detail_val, places=6)


class TestPublicSurface(unittest.TestCase):
    """Launch-facing surface: crawler files, icons, social tags, error pages."""

    def setUp(self):
        self.client = app.test_client()
        app.config["TESTING"] = True

    def test_robots_txt(self):
        r = self.client.get("/robots.txt")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"User-agent", r.data)

    def test_favicon(self):
        r = self.client.get("/favicon.ico")
        self.assertEqual(r.status_code, 200)

    def test_social_preview_tags_on_homepage(self):
        r = self.client.get("/")
        self.assertIn(b'property="og:image"', r.data)
        self.assertIn(b'name="twitter:card"', r.data)
        self.assertIn(b'name="description"', r.data)
        self.assertIn(b'rel="icon"', r.data)

    def test_404_is_branded(self):
        r = self.client.get("/definitely-not-a-page")
        self.assertEqual(r.status_code, 404)
        self.assertIn(b"Back to the rankings", r.data)
        self.assertIn(b"ValuCast", r.data)

    def test_htmx_served_locally(self):
        r = self.client.get("/")
        self.assertIn(b"/static/htmx.min.js", r.data)
        self.assertNotIn(b"unpkg.com", r.data)
        asset = self.client.get("/static/htmx.min.js")
        self.assertEqual(asset.status_code, 200)


class TestInputHardening(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        app.config["TESTING"] = True

    def test_unknown_mode_falls_back_to_categories(self):
        r = self.client.get("/?mode=garbage-mode")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"rankings-table", r.data)

    def test_non_finite_weight_is_ignored(self):
        r = self.client.get("/?mode=categories&w_HR=inf")
        self.assertEqual(r.status_code, 200)
        r = self.client.get("/?mode=categories&w_HR=nan")
        self.assertEqual(r.status_code, 200)

    def test_negative_weight_is_clamped_not_500(self):
        from werkzeug.datastructures import MultiDict

        for path in ("/", "/rankings", "/export"):
            for weight in ("-1", "-1e308"):
                with self.subTest(path=path, weight=weight):
                    response = self.client.get(
                        path, query_string={"mode": "categories", "w_HR": weight}
                    )
                    self.assertEqual(response.status_code, 200)
        context = app_module._build_context(MultiDict({"w_HR": "-1"}))
        self.assertEqual(context["weights"], {"HR": 0.0})

    def test_huge_weight_is_clamped_and_board_stays_finite(self):
        import math
        from werkzeug.datastructures import MultiDict

        context = app_module._build_context(MultiDict({"w_HR": "1e308", "w_R": "1e308"}))
        self.assertEqual(context["weights"], {"HR": 5.0, "R": 5.0})
        self.assertTrue(context["canonical_results"])
        self.assertTrue(all(math.isfinite(r.total_value) for r in context["canonical_results"]))

    def test_unknown_weight_suffix_does_not_mint_bundle_cache_keys(self):
        from collections import OrderedDict
        from werkzeug.datastructures import MultiDict

        with patch.object(app_module, "_REDRAFT_BUNDLE_CACHE", OrderedDict()):
            for args in ({}, {"w_ZZZ": "2"}, {"w_YYY": "3"}, {"w_HR": "1"}):
                context = app_module._build_context(MultiDict(args))
                self.assertEqual(context["weights"], {})
                self.assertEqual(len(app_module._REDRAFT_BUNDLE_CACHE), 1)

    def test_extreme_point_values_are_clamped(self):
        import math
        from werkzeug.datastructures import MultiDict

        context = app_module._build_context(MultiDict({
            "mode": "points", "pt_HR": "1e308", "pt_CS": "-1e308",
        }))
        self.assertEqual(context["pt_params"], {"HR": 100.0, "CS": -100.0})
        self.assertTrue(context["canonical_results"])
        self.assertTrue(all(math.isfinite(r.total_value) for r in context["canonical_results"]))

    def test_csv_formula_cells_are_escaped(self):
        from app import _csv_safe
        self.assertEqual(_csv_safe("=2+2"), "'=2+2")
        self.assertEqual(_csv_safe("@cmd"), "'@cmd")
        self.assertEqual(_csv_safe("Aaron Judge"), "Aaron Judge")
        self.assertEqual(_csv_safe(42), 42)

    def test_security_headers_present(self):
        r = self.client.get("/")
        self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(r.headers.get("X-Frame-Options"), "DENY")
        csp = r.headers.get("Content-Security-Policy", "")
        self.assertIn("default-src 'self'", csp)
        img_policy = next(rule for rule in csp.split("; ") if rule.startswith("img-src"))
        self.assertIn("https://img.mlbstatic.com", img_policy.split())
        self.assertIn("https://www.mlbstatic.com", img_policy.split())
        self.assertNotIn("https:", img_policy.split())
        # Fonts are self-hosted (plan 008): no Google origins anywhere in the CSP.
        self.assertNotIn("fonts.googleapis.com", csp)
        self.assertNotIn("fonts.gstatic.com", csp)
        # Directives still present, now scoped to 'self'.
        self.assertIn("style-src 'self' 'unsafe-inline'", csp)
        self.assertIn("font-src 'self' data:", csp)

    def test_self_hosted_font_is_served(self):
        r = self.client.get("/static/fonts/Archivo[wdth,wght].woff2")
        self.assertEqual(r.status_code, 200)
        self.assertIn("font", r.headers.get("Content-Type", ""))

    def test_html_is_gzipped_when_requested(self):
        r = self.client.get("/", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(r.headers.get("Content-Encoding"), "gzip")
        self.assertIn("Accept-Encoding", r.headers.get("Vary", ""))

    def test_gzip_quality_values_and_identity_vary(self):
        import gzip
        from flask import make_response

        body = b"compression negotiation " * 100
        for accepted, compressed in (("gzip", True), ("gzip;q=0", False),
                                     ("", False), ("br", False), ("*;q=0.8", True)):
            with self.subTest(accepted=accepted), app.test_request_context(
                "/", headers={"Accept-Encoding": accepted}
            ):
                response = app_module._maybe_gzip(make_response(body))
                self.assertEqual(response.headers.get("Content-Encoding"),
                                 "gzip" if compressed else None)
                self.assertIn("Accept-Encoding", response.headers.get("Vary", ""))
                decoded = gzip.decompress(response.data) if compressed else response.data
                self.assertEqual(decoded, body)

    def test_png_responses_are_publicly_cacheable(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        r = self.client.get("/prospects/share-card.png?limit=20")
        self.assertEqual(r.status_code, 200)
        # 10 min (7/2): 6h edge caching served stale share cards after layout
        # fixes and held yesterday's board past the daily refresh.
        self.assertEqual(r.headers.get("Cache-Control"), "public, max-age=600")


def test_prospects_board_flags_rookie_eligible_players_with_prior_mlb_taste():
    """7/1 invariant: a rookie-eligible player with MLB time is never rendered
    unmarked -- the chip family ("MLB taste" / "Called up" / "In MLB") upgrades
    with his status, but SOME call-up chip must show. Originally pinned to
    Carson Whisenhunt, which broke every data push's CI when he graduated on
    8/8 (player_type flipped to mlb). Select the qualifying player from the
    SAME served context the template reads, so the test follows the data
    instead of a name that ages out (the #52 deterministic-fixture pattern)."""
    from werkzeug.datastructures import ImmutableMultiDict

    if app_module.SCOUT_MANIFEST:
        client = app.test_client()
        page = BeautifulSoup(client.get("/prospects").data, "html.parser")
        debuted = app_module._debuted_prospect_ids()
        qualifying = [r for r in page.select(".rank-names [data-mlbam-id]") if r["data-mlbam-id"] in debuted]
        assert qualifying
        for row in qualifying:
            card = BeautifulSoup(client.get(row.select_one("a[data-player-card]")["href"]).data, "html.parser")
            assert card.select_one("article.scout-detail .callup-chip"), row["data-mlbam-id"]
        return

    args = ImmutableMultiDict([("mode", "prospects")])
    ctx = app_module._build_dynasty_context(args)
    app_module._apply_prospect_board_context(ctx, args)
    marked_ids = set(ctx.get("call_up_by_id") or {}) | set(
        ctx.get("mlb_debut_by_id") or {}
    )
    qualifying = [
        row
        for row in ctx.get("dd_rows") or []
        if row.id in marked_ids or getattr(row, "active_mlb_callup", False)
    ]
    if not qualifying:
        pytest.skip(
            "no rookie-eligible player with MLB time on today's visible board"
        )
    target = qualifying[0]

    client = app.test_client()
    html = client.get("/?mode=prospects").data.decode("utf-8")
    # Anchor on the row id, not the display name -- featured strips (e.g. the
    # today-cell) can mention the same player before his table row renders.
    idx = html.find(str(target.id))
    assert idx != -1, f"{target.name} ({target.id}) should render on the prospects board"
    row_html = html[idx:idx + 3500]
    assert (
        "MLB taste" in row_html or "Called up" in row_html or "In MLB" in row_html
    ), f"{target.name} must carry a call-up family chip"
    assert "callup-chip" in row_html


class _GateOverrideStore:
    """Wraps the real served store, delegating everything (rows, generated_at,
    filter, ...) but overriding only the two surface-gate dicts the banner reads."""

    def __init__(self, real, surface_readiness, surface_blockers):
        self._real = real
        self._surface_readiness = surface_readiness
        self._surface_blockers = surface_blockers

    @property
    def surface_readiness(self):
        return self._surface_readiness

    @property
    def surface_blockers(self):
        return self._surface_blockers

    def __getattr__(self, name):
        return getattr(self._real, name)


def _prospect_ctx_with_gate(monkeypatch, surface_readiness, surface_blockers):
    """Drive _apply_prospect_board_context with a served store whose surface
    readiness/blockers are swapped, keeping the real row path intact."""
    from werkzeug.datastructures import ImmutableMultiDict

    fake = _GateOverrideStore(app_module.dd_store, surface_readiness, surface_blockers)
    monkeypatch.setattr(app_module, "dd_store", fake)
    args = ImmutableMultiDict([("mode", "prospects")])
    ctx = app_module._build_dynasty_context(args)
    app_module._apply_prospect_board_context(ctx, args)
    return ctx


def test_prospect_gate_banner_fires_when_surface_not_ready(monkeypatch):
    """7/9 claims-register gap (a): the per-surface readiness verdict must bind on
    the served board -- when surface_readiness.prospects is False, the board says
    'Preliminary -- publication gate not met: <blocker>' instead of shipping as if
    it passed."""
    blocker = "Top prospect board is too pitcher-heavy for public promotion."
    ctx = _prospect_ctx_with_gate(
        monkeypatch,
        {"dynasty": True, "prospects": False},
        {"prospects": [blocker]},
    )
    notice = ctx.get("prospect_gate_notice")
    assert notice, "banner must fire when the prospects surface gate is False"
    assert "Preliminary" in notice
    assert "pitcher-heavy" in notice


def test_prospect_gate_banner_silent_when_ready_or_unknown(monkeypatch):
    """The banner uses `is False`, not falsy: a passing gate (True) or a MISSING
    prospects key (older schema / unavailable store) must NOT raise a spurious
    'gate not met' notice."""
    ctx_ready = _prospect_ctx_with_gate(
        monkeypatch, {"dynasty": True, "prospects": True}, {}
    )
    assert not ctx_ready.get("prospect_gate_notice")

    ctx_absent = _prospect_ctx_with_gate(monkeypatch, {"dynasty": True}, {})
    assert not ctx_absent.get("prospect_gate_notice")


@pytest.fixture
def preliminary_surface(monkeypatch):
    from types import SimpleNamespace
    from web.public_snapshot_models import PublicSnapshotRow

    rows = [
        PublicSnapshotRow(
            id="publication-mlb", name="Publication MLB", player_type="mlb",
            positions=("OF",), team="TST", age=28, rank=1, value=81.5,
            value_scale="0-100", value_source="valucast", confidence={},
            updated_at="2026-11-03", status="active", mlbam_id="990001", role="hitter",
        ),
        PublicSnapshotRow(
            id="publication-prospect", name="Publication Prospect",
            player_type="prospect", positions=("SS",), team="TST", age=20,
            rank=2, value=63.5, value_scale="0-100", value_source="valucast",
            confidence={}, updated_at="2026-11-03", status="active",
            mlbam_id="990002", role="hitter",
            prospect_rank=1, level="AA", eta=2027,
        ),
    ]

    class PublicationStore(SimpleNamespace):
        filter = app_module.PublicSnapshotStore.filter

    fake = PublicationStore(
        _rows=rows,
        is_available=True, generated_at="2026-11-03", schema_version="1.0",
        surface_readiness={}, surface_blockers={},
        get_all=lambda: rows,
        get_by_id=lambda player_id: next((r for r in rows if r.id == player_id), None),
    )
    monkeypatch.setattr(app_module, "dd_store", fake)
    monkeypatch.setattr(app_module, "_dynasty_metadata", lambda *a, **kw: ({}, {}))
    monkeypatch.setattr(app_module, "_dynasty_z_map", lambda: {})
    monkeypatch.setattr(app_module, "_dynasty_stats_map", lambda: {})
    monkeypatch.setattr(app_module, "_load_artifact", lambda *a, **kw: None)
    buy_row = {"mlbam_id": 990002, "role": "hitter", "rank": 1,
               "player_id": rows[1].id, "name": rows[1].name,
               "team": "TST", "positions": ["SS"], "score": 60}
    buys = SimpleNamespace(
        is_available=True, generated_at=fake.generated_at,
        get_all=lambda: [buy_row], validation={},
    )
    monkeypatch.setattr(app_module, "_select_buy_source", lambda *a, **kw: (buys, "valucast_buys"))
    monkeypatch.setattr(app_module, "AHEAD_OF_THE_CURVE_HOLD", False)
    monkeypatch.setattr(app_module, "_VALUE_MAP_CACHE", (None, None))
    monkeypatch.setitem(app.config, "TESTING", True)
    return fake, rows


@pytest.mark.parametrize("query,role,universe,expected", [
    ("universe=prospect&pool=hitter", "hitter", "prospect", ["publication-prospect"]),
    ("pool=prospect", "", "prospect", ["publication-prospect", "publication-pitcher"]),
    ("pool=hitter", "hitter", "", ["publication-mlb", "publication-prospect"]),
    ("universe=mlb&pool=pitcher", "pitcher", "mlb", []),
])
def test_dynasty_filter_controls_rows_and_links(preliminary_surface, monkeypatch, query, role, universe, expected):
    from dataclasses import replace
    from urllib.parse import parse_qs, urlsplit

    _, rows = preliminary_surface
    rows.append(replace(rows[1], id="publication-pitcher", name="Publication Pitcher", rank=3,
                        mlbam_id="990003", role="pitcher", positions=("SP",)))
    client = app.test_client()
    response = client.get("/dynasty?" + query)
    assert response.status_code == 200
    page = BeautifulSoup(response.data, "html.parser")
    for key, selected in (("pool", role), ("universe", universe)):
        assert [el["value"] for el in page.select(f'#league-setup input[name="{key}"][checked]')] == [selected]
    assert [row["data-player-id"] for row in page.select("tr.player-row")] == expected
    assert f"{len(expected)} player{'s' if len(expected) != 1 else ''}" in page.select_one(".results-meta").stripped_strings

    def assert_filters(url):
        params = parse_qs(urlsplit(url).query, keep_blank_values=True)
        assert params["pool"] == [role] and params["universe"] == [universe]

    fragment = client.get("/rankings?mode=dd_dynasty&" + query, headers={"HX-Request": "true"})
    assert fragment.status_code == 200
    assert_filters(fragment.headers["HX-Replace-Url"])
    assert [row["data-player-id"] for row in BeautifulSoup(fragment.data, "html.parser").select("tr.player-row")] == expected
    for link in page.select(".player-name-link"):
        assert_filters(link["href"])

    export = page.select_one("#export-btn")["href"]
    assert_filters(export)
    csv_response = client.get(export)
    assert csv_response.status_code == 200
    names = [row["Player"] for row in csv.DictReader(io.StringIO(csv_response.get_data(as_text=True)))]
    assert names == [row.name for row in rows if row.id in expected]

    links = page.select('a[href^="/dynasty/share-card?"]')
    assert len(links) == 3
    for link in links:
        assert_filters(link["href"])
    preview = client.get(links[0]["href"])
    assert preview.status_code == 200
    image = BeautifulSoup(preview.data, "html.parser").select_one('img[src*="/dynasty/share-card.png"]')["src"]
    assert_filters(image)

    def render_png(filtered, **options):
        assert [row.id for row in filtered] == expected
        return b"filtered graphic"

    monkeypatch.setattr(app_module, "_prospect_graphic_png", render_png)
    assert client.get(image).data == b"filtered graphic"


def test_dynasty_cap_counts_only_matching_prospect_hitters(preliminary_surface):
    from dataclasses import replace

    _, rows = preliminary_surface
    hitter = rows[1]
    rows.extend(replace(hitter, id=f"cap-{rank}", rank=rank) for rank in range(3, 203))
    rows.append(replace(hitter, id="excluded-arm", rank=203, positions=("SP",), role="pitcher"))
    response = app.test_client().get("/rankings?mode=dd_dynasty&universe=prospect&pool=hitter")
    assert response.status_code == 200
    page = BeautifulSoup(response.data, "html.parser")
    assert "Top 200 of 201 players" in page.select_one(".results-meta").stripped_strings
    displayed = page.select("tr.player-row")
    assert len(displayed) == 200
    assert [row.select_one(".col-rank").get_text(strip=True) for row in displayed] == [
        str(rank) for rank in range(2, 202)
    ]


def test_dynasty_png_cache_varies_by_universe(preliminary_surface):
    def key(query):
        with app.test_request_context("/dynasty/share-card.png?" + query):
            return app_module._png_cache_key()

    assert key("pool=hitter&universe=mlb") != key("pool=hitter&universe=prospect")
    assert key("pool=prospect") == key("pool=&universe=prospect")


def _set_publication_gate(fake, gate):
    if gate == "missing_attribute":
        del fake.surface_readiness
    else:
        fake.surface_readiness = {} if gate == "missing_key" else {"prospects": gate}


@pytest.mark.parametrize("gate", [False, True, "missing_key", "missing_attribute"])
@pytest.mark.parametrize("url", ["/?mode=dd_dynasty", "/", "/prospects", "/prospects/share-card"])
def test_preliminary_public_surfaces(preliminary_surface, gate, url):
    from html import unescape

    fake, rows = preliminary_surface
    _set_publication_gate(fake, gate)
    response = app.test_client().get(url)
    assert response.status_code == 200
    html = unescape(response.get_data(as_text=True))
    notice = "Prospect values are preliminary. They haven't passed ValuCast's publication check."
    assert (notice in html) is (gate is False)
    assert ('class="preliminary-tag"' in html) is (gate is False)
    if gate is False:
        assert 'role="status"' in html
    if url == "/":
        assert rows[1].name in html
        assert "top-ranked: " + rows[1].name not in html
    elif url == "/prospects":
        if app_module.SCOUT_MANIFEST is None:
            assert rows[1].name in html
        else:
            first = next(p for p in app.extensions["public_scout"].by_id.values() if p["clean_rank"] == 1)
            assert f'data-mlbam-id="{first["mlbam_id"]}"' in html


def test_preliminary_dynasty_rows_preserve_order_and_values(preliminary_surface):
    import re

    fake, rows = preliminary_surface
    rendered = []
    for gate in (True, False):
        fake.surface_readiness = {"prospects": gate}
        response = app.test_client().get("/?mode=dd_dynasty")
        assert response.status_code == 200
        table_rows = re.findall(r'<tr class="player-row\b.*?</tr>', response.get_data(as_text=True), re.S)
        assert len(table_rows) == len(rows)
        rendered.append([
            (re.search(r'data-player-id="([^"]+)"', row).group(1),
             re.search(r'<td class="col-rank">(.*?)</td>', row, re.S).group(1).strip(),
             re.search(r'<td class="col-value val-pos">(.*?)</td>', row, re.S).group(1))
            for row in table_rows
        ])
        assert 'class="preliminary-tag"' not in table_rows[0]
        assert ('class="preliminary-tag"' in table_rows[1]) is (gate is False)
    assert rendered[0] == rendered[1] == [
        (rows[0].id, "1", "81.5"), (rows[1].id, "2", "63.5"),
    ]


def test_preliminary_png_cache_tracks_readiness_without_a_new_snapshot(preliminary_surface):
    fake, _ = preliminary_surface
    keys = []
    for gate in (False, True, "missing_attribute"):
        _set_publication_gate(fake, gate)
        with app.test_request_context("/prospects/share-card.png"):
            keys.append(app_module._png_cache_key())
    assert len(set(keys)) == 3
    assert fake.generated_at == "2026-11-03"


@pytest.mark.parametrize("url, has_prospect", [
    ("/prospects/share-card.svg", True), ("/prospects/graphic", True),
    ("/dynasty/share-card.svg", True), ("/dynasty/share-card.svg?pool=mlb", False),
    ("/dynasty/share-card", True), ("/dynasty/share-card?pool=mlb", False),
])
def test_preliminary_share_cards_follow_visible_rows(preliminary_surface, url, has_prospect):
    fake, _ = preliminary_surface
    for gate in (False, True):
        fake.surface_readiness = {"prospects": gate}
        response = app.test_client().get(url)
        assert response.status_code == 200
        assert ("Preliminary" in response.get_data(as_text=True)) is (gate is False and has_prospect)


@pytest.mark.parametrize("url, has_prospect", [
    ("/prospects/player-card/publication-prospect", True),
    ("/dynasty/player-card/publication-prospect", True),
    ("/dynasty/player-card/publication-mlb", False),
])
def test_preliminary_player_card_previews_follow_player_type(preliminary_surface, monkeypatch, url, has_prospect):
    fake, _ = preliminary_surface
    monkeypatch.setattr(app_module, "_build_dynasty_player_detail_context",
                        lambda player_id, args: {"row": fake.get_by_id(player_id)})
    for gate in (False, True):
        fake.surface_readiness = {"prospects": gate}
        response = app.test_client().get(url)
        assert response.status_code == 200
        assert ('class="preliminary-tag"' in response.get_data(as_text=True)) is (gate is False and has_prospect)


@pytest.mark.parametrize("gate, expected", [
    (False, "preliminary"), (True, "qualified"), (0, "unknown"),
    (None, "unknown"), ("missing_key", "unknown"), ("missing_attribute", "unknown"),
])
def test_prospect_publication_status_is_exact(preliminary_surface, gate, expected):
    fake, _ = preliminary_surface
    _set_publication_gate(fake, gate)
    assert app_module._prospect_publication_status() == expected


class TestBulletproofing(unittest.TestCase):
    """7/2 hardening batch: input abuse, cache-key abuse, staleness honesty."""

    def setUp(self):
        self.client = app.test_client()
        app.config["TESTING"] = True

    def test_points_params_garbage_does_not_500(self):
        r = self.client.get("/?mode=points&pt_HR=abc")
        self.assertEqual(r.status_code, 200)

    def test_points_params_nonfinite_are_dropped(self):
        # inf/nan parse as floats; the isfinite guard must drop them before
        # they poison the valuation. (Board renders 200 with defaults.)
        r = self.client.get("/?mode=points&pt_HR=inf&pt_R=nan")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn(b"$nan", r.data.lower())
        self.assertNotIn(b"$inf", r.data.lower())

    def test_share_prospects_bad_n_does_not_500(self):
        r = self.client.get("/share/prospects/SS.png?n=abc")
        self.assertIn(r.status_code, (200, 404))  # bad param never a 500

    def test_png_cache_key_ignores_junk_params(self):
        from app import _png_cache_key
        with app.test_request_context("/movers/share-card.png?limit=20&z=1&junk=x"):
            noisy = _png_cache_key()
        with app.test_request_context("/movers/share-card.png?limit=20"):
            clean = _png_cache_key()
        self.assertEqual(noisy, clean)

    def test_png_cache_key_ignores_junk_prefix_params(self):
        # w_junk/pt_junk suffixes must NOT fold into the key -- keying on the
        # bare w_/pt_ prefix let `?w_junk1=1&w_junk2=1...` mint unlimited keys
        # (guaranteed miss + full render per request, evicting all 32 real
        # entries). Unknown suffixes now collapse to the canonical key.
        from app import _png_cache_key
        with app.test_request_context(
            "/dynasty/share-card.png?limit=20&w_zzz=1&w_zzz2=3&pt_bogus=9"
        ):
            noisy = _png_cache_key()
        with app.test_request_context("/dynasty/share-card.png?limit=20"):
            clean = _png_cache_key()
        self.assertEqual(noisy, clean)

    def test_png_cache_key_honors_legit_weight_suffixes(self):
        # A real category weight IS render-affecting: it must stay in the key so
        # two legitimately different cards don't collapse to one cached image.
        from app import _png_cache_key
        with app.test_request_context("/dynasty/share-card.png?limit=20&w_HR=2"):
            w2 = _png_cache_key()
        with app.test_request_context("/dynasty/share-card.png?limit=20&w_HR=3"):
            w3 = _png_cache_key()
        with app.test_request_context("/dynasty/share-card.png?limit=20"):
            base = _png_cache_key()
        self.assertNotEqual(w2, w3)   # different weight -> different key
        self.assertNotEqual(w2, base)  # weighted -> distinct from unweighted

    def test_png_cache_key_honors_legit_point_suffixes(self):
        # A real point-rule stat (incl. points-UI stats like pt_QS/pt_HLD that
        # aren't in the default preset) is render-affecting and must key.
        from app import _png_cache_key
        with app.test_request_context(
            "/dynasty/share-card.png?mode=points&pt_HR=4"
        ):
            p4 = _png_cache_key()
        with app.test_request_context(
            "/dynasty/share-card.png?mode=points&pt_HR=5"
        ):
            p5 = _png_cache_key()
        with app.test_request_context(
            "/dynasty/share-card.png?mode=points&pt_QS=2"
        ):
            pqs = _png_cache_key()
        self.assertNotEqual(p4, p5)
        self.assertNotEqual(p4, pqs)

    def test_unknown_pt_stat_is_render_inert_and_collapses_key(self):
        # pt_AB names a REAL key in player.stats -- the engine's
        # `stats.get(rule.stat)` would score it -- but AB is outside
        # _POINT_STAT_IDS, so the cache collapses `?pt_AB=1` to the canonical
        # key. If the parse KEPT it, the differently-rendered card would be
        # cached under the canonical key and served to every legit request
        # (cache poisoning). The parse must drop it so the collapse is sound.
        from werkzeug.datastructures import MultiDict
        from app import _build_context, _png_cache_key

        poisoned = _build_context(MultiDict({"mode": "points", "pt_AB": "1"}))
        clean = _build_context(MultiDict({"mode": "points"}))
        self.assertEqual(poisoned["pt_params"], clean["pt_params"])  # AB dropped
        self.assertEqual(  # identical board, not just identical params
            [(r.player.name, r.total_value) for r in poisoned["results"][:25]],
            [(r.player.name, r.total_value) for r in clean["results"][:25]],
        )
        kept = _build_context(MultiDict({"mode": "points", "pt_HR": "4"}))
        self.assertEqual(kept["pt_params"], {"HR": 4.0})  # legit stat still parses

        with app.test_request_context(
            "/dynasty/share-card.png?mode=points&pt_AB=1"
        ):
            noisy = _png_cache_key()
        with app.test_request_context("/dynasty/share-card.png?mode=points"):
            canonical = _png_cache_key()
        self.assertEqual(noisy, canonical)

    def test_maybe_cache_png_store_survives_emptied_cache(self):
        # Regression for the thread race: the store path used to do
        # `_PNG_CACHE[key]=...` then `move_to_end(key)`; a concurrent pop between
        # them raised KeyError inside after_request -> a 500 on an already-valid
        # PNG. The locked pop+insert must never touch an absent key.
        import app as app_module

        try:
            was_testing = app.config.get("TESTING")
            app.config["TESTING"] = False
            app_module._PNG_CACHE.clear()
            with app.test_request_context("/dynasty/share-card.png?limit=20"):
                resp = app_module.make_response(b"\x89PNG\r\n\x1a\npayload")
                resp.headers["Content-Type"] = "image/png"
                # Simulate a concurrent pop having already emptied the dict:
                app_module._PNG_CACHE.clear()
                out = app_module._maybe_cache_png(resp)  # must not raise
            self.assertEqual(out.status_code, 200)
            self.assertEqual(len(app_module._PNG_CACHE), 1)
        finally:
            app_module._PNG_CACHE.clear()
            app.config["TESTING"] = was_testing

    def test_ready_but_ancient_snapshot_wears_the_stale_label(self):
        # "Ready" is baked in at build time and says nothing about age: a
        # broken refresh must not serve week-old values labeled current.
        from app import _select_dynasty_store

        class _Candidate:
            is_available = True
            dynasty_ready = True
            generated_at = "2020-01-01T00:00:00+00:00"

        _, source = _select_dynasty_store(_Candidate(), use_public_snapshot=True)
        self.assertEqual(source, "valucast_public_snapshot_stale")

    def test_ready_fresh_snapshot_serves_normally(self):
        from datetime import date
        from app import _select_dynasty_store

        class _Candidate:
            is_available = True
            dynasty_ready = True
            generated_at = date.today().isoformat()

        _, source = _select_dynasty_store(_Candidate(), use_public_snapshot=True)
        self.assertEqual(source, "valucast_public_snapshot")




class TestIneligiblePlayers(unittest.TestCase):
    """Manual ineligible list (data/manual/ineligible_players.json): restricted-list
    players carry no roster/IL status in the availability feeds, so nothing
    upstream excludes them and their stale projections keep generating value.
    7/12: Emmanuel Clase (MLB restricted list) surfaced on board search — the
    always_keep search path retains sub-threshold players past the playing-time
    filter, so the ineligible gate must sit after it."""

    def setUp(self):
        self.client = app.test_client()
        app.config["TESTING"] = True

    def test_manual_list_loads(self):
        from app import _ineligible_mlbam_ids
        self.assertIn("661403", _ineligible_mlbam_ids())

    def test_ineligible_player_never_reaches_a_board_surface(self):
        body = self.client.get("/rankings?mode=categories&search=Clase").data.decode()
        self.assertNotIn("Emmanuel", body)
        self.assertIn("Jonatan", body)   # same-surname ACTIVE player must survive



class TestTradeAnalyzer(unittest.TestCase):
    """Free /trade page (plan 022): two-sided verdict from served values plus the
    three non-negotiable honesty features and the PNG cache poisoning guard."""

    def setUp(self):
        self.client = app.test_client()
        app.config["TESTING"] = True

    @staticmethod
    def _row(value, is_prospect=False):
        from types import SimpleNamespace
        return SimpleNamespace(dynasty_value=value, is_prospect=is_prospect)

    @staticmethod
    @contextmanager
    def _mlb_trade_board(players, *, dollars):
        """Serve a fixed 4-team, 10-slot board with or without the snapshot's dollar inputs."""
        from web.public_snapshot_models import PublicSnapshotRow

        # (id, 5x5 display score, 7x7 OPS display score). The last player at the
        # roster cutoff scores 10 / 16.06. The curves use 2.5 / 4 score points per dollar.
        cutoff_rows = [(f"reserve-{i}", 10, 16.06) for i in range(40 - len(players))]
        rows = {}
        for i, (pid, score, ops_score) in enumerate([*players, *cutoff_rows], start=1):
            values = {"5x5": score / 2.5, "7x7_ops": ops_score / 4}
            rows[pid] = PublicSnapshotRow.from_snapshot({
                "id": pid, "name": pid, "mlbam_id": i, "rank": i, "age": 24,
                "player_type": "mlb", "role": "hitter", "positions": ["OF"],
                "value": score, "value_by_preset": {"5x5": score, "7x7_ops": ops_score},
                "value_scale": "0-100", "value_source": "mlb_dynasty", "updated_at": "2026-12-03",
                "context": {"ten_year_value_by_preset": values, "order_by_preset": values} if dollars else {},
            })
        curves = {"display_knots": {"5x5": [(0, 0), (40, 100)], "7x7_ops": [(0, 0), (25, 100)]}}
        with (
            patch.object(app_module.dd_store, "get_all", return_value=list(rows.values())),
            patch.object(app_module.dd_store, "get_by_id", side_effect=rows.get),
            patch.object(app_module.dd_store, "_is_available", True),
            patch.object(app_module, "cached_value_table", return_value=curves),
            patch.object(app_module, "_trade_momentum_label", return_value=None),
            patch.object(app_module, "_VALUE_MAP_CACHE", (None, None)),
        ):
            yield rows

    # --- Step 1: the pure verdict function -------------------------------
    def test_verdict_inside_noise_calls_it_even(self):
        from app import _trade_verdict
        v = _trade_verdict([self._row(80)], [self._row(82)])  # margin 2 <= 9
        self.assertTrue(v["inside_noise"])
        self.assertIn("call it even", v["headline"])
        self.assertIsNone(v["favored_side"])

    def test_verdict_clear_margin_names_a_winner(self):
        from app import _trade_verdict
        v = _trade_verdict([self._row(80)], [self._row(95)])  # margin 15 > 9
        self.assertFalse(v["inside_noise"])
        self.assertEqual(v["favored_side"], "get")
        self.assertNotIn("call it even", v["headline"])

    def test_verdict_zero_value_filler_cannot_flip_ahead_to_even(self):
        verdict = app_module._trade_verdict(
            [self._row(80)], [self._row(95), self._row(0)]
        )
        self.assertEqual(verdict["favored_side"], "get")
        self.assertEqual(verdict["noise"], 9.0)

    def test_verdict_adding_value_never_worsens(self):
        order = {"give": 0, None: 1, "get": 2}
        for margin in range(-30, 31):
            give, get = [self._row(80)], [self._row(80 + margin)]
            baseline = order[app_module._trade_verdict(give, get)["favored_side"]]
            for value in (0, 1, 5, 9, 20):
                with self.subTest(margin=margin, value=value):
                    more_get = app_module._trade_verdict(give, get + [self._row(value)])
                    more_give = app_module._trade_verdict(give + [self._row(value)], get)
                    self.assertGreaterEqual(order[more_get["favored_side"]], baseline)
                    self.assertLessEqual(order[more_give["favored_side"]], baseline)

    def test_verdict_non_finite_value_is_withheld(self):
        for value in (float("nan"), float("inf"), -float("inf")):
            with self.subTest(value=value):
                self.assertIsNone(app_module._trade_verdict([self._row(80)], [self._row(value)]))
                self.assertIsNone(app_module._trade_verdict([self._row(value)], [self._row(80)]))
                self.assertIsNone(app_module._trade_verdict(
                    [self._row(80)], [self._row(95)], value_of=lambda row: value
                ))

    def test_verdict_noise_has_a_floor_and_caps_each_piece_at_its_value(self):
        verdict = app_module._trade_verdict([self._row(1)], [self._row(2)])
        self.assertEqual(verdict["noise"], 9.0)
        verdict = app_module._trade_verdict(
            [self._row(80)], [self._row(95), self._row(3), self._row(0)]
        )
        self.assertEqual(verdict["noise"], 12.0)
        self.assertEqual(verdict["favored_side"], "get")

    def test_verdict_non_finite_totals_or_margin_are_withheld(self):
        self.assertIsNone(app_module._trade_verdict(
            [self._row(1e308), self._row(1e308)], [self._row(80)]
        ))
        self.assertIsNone(app_module._trade_verdict(
            [self._row(-1e308)], [self._row(1e308)]
        ))

    def test_trade_share_card_returns_none_when_unvaluable(self):
        from types import SimpleNamespace

        rows = {
            "give": SimpleNamespace(id="give", dynasty_value=80, is_prospect=False),
            "get": SimpleNamespace(id="get", dynasty_value=95, is_prospect=False),
        }
        with patch.object(app_module, "dd_store", SimpleNamespace(get_by_id=rows.get)), \
             patch.object(app_module, "_trade_verdict", return_value=None):
            self.assertIsNone(app_module._trade_share_card_png(["give"], ["get"]))


    def test_trade_league_context_preserves_non_finite_values(self):
        from types import SimpleNamespace

        for value in (float("nan"), float("inf"), -float("inf")):
            rows = [self._row(80), self._row(value)]
            with self.subTest(value=value), patch.object(
                app_module, "dd_store", SimpleNamespace(get_all=lambda: rows)
            ):
                _, value_of = app_module._trade_league_context({"league": "1"}, rows)
                self.assertIsNone(app_module._trade_verdict(rows[:1], rows[1:], value_of=value_of))

    def test_trade_piece_hides_non_finite_value(self):
        from types import SimpleNamespace

        row = SimpleNamespace(
            id="unusable", name="Unusable", team="FA", positions=("OF",), role="hitter",
            is_prospect=False, dynasty_rank=1, prospect_rank=None, confidence=None,
        )
        with patch.object(app_module, "_trade_momentum_label", return_value=None):
            for value in (float("nan"), float("inf"), -float("inf")):
                with self.subTest(value=value):
                    self.assertEqual(app_module._trade_piece(row, value)["value"], "-")

    def test_verdict_band_boundary_is_inclusive(self):
        # margin == noise is INSIDE; margin == noise + 0.1 is OUTSIDE.
        from app import _trade_verdict, _TRADE_NOISE_PER_PLAYER
        band = _TRADE_NOISE_PER_PLAYER  # n == 1 here
        at = _trade_verdict([self._row(50)], [self._row(50 + band)])
        just_over = _trade_verdict([self._row(50)], [self._row(50 + band + 0.1)])
        self.assertTrue(at["inside_noise"])
        self.assertFalse(just_over["inside_noise"])

    def test_verdict_band_scales_with_side_size(self):
        # A 2-for-2 gets a wider band (noise = 9 * 2) than a 1-for-1.
        from app import _trade_verdict
        v = _trade_verdict(
            [self._row(50), self._row(50)],
            [self._row(58), self._row(58)],   # margin 16 <= 18
        )
        self.assertTrue(v["inside_noise"])

    def test_verdict_count_mismatch_flag(self):
        from app import _trade_verdict
        v = _trade_verdict([self._row(40), self._row(40)], [self._row(85)])
        self.assertTrue(v["count_mismatch"])
        even = _trade_verdict([self._row(40)], [self._row(41)])
        self.assertFalse(even["count_mismatch"])

    def test_verdict_cross_universe_flag(self):
        from app import _trade_verdict
        mixed = _trade_verdict(
            [self._row(80, is_prospect=False)],
            [self._row(70, is_prospect=True)],
        )
        self.assertTrue(mixed["crosses_universes"])
        same = _trade_verdict([self._row(80)], [self._row(70)])
        self.assertFalse(same["crosses_universes"])

    def test_verdict_can_sum_supplied_values_without_changing_default(self):
        from app import _trade_verdict
        give = self._row(80)
        get = self._row(95)
        self.assertEqual(_trade_verdict([give], [get])["margin"], 15.0)
        custom = {id(give): 10.0, id(get): 30.0}
        self.assertEqual(
            _trade_verdict(
                [give], [get], value_of=lambda row: custom[id(row)]
            )["margin"],
            20.0,
        )

    def test_trade_league_depth_changes_adjusted_totals(self):
        from werkzeug.datastructures import MultiDict
        from app import _build_trade_page_context, dd_store

        mlb = sorted(
            (
                row for row in dd_store.get_all()
                if not row.is_prospect and row.dynasty_value
            ),
            key=lambda row: row.dynasty_value,
            reverse=True,
        )
        common = [("league", "1"), ("give", mlb[0].id), ("get", mlb[1].id)]
        shallow = _build_trade_page_context(
            MultiDict(common + [("teams", "4"), ("roster", "10")])
        )
        deep = _build_trade_page_context(
            MultiDict(common + [("teams", "20"), ("roster", "50")])
        )

        self.assertTrue(shallow["league_context"]["enabled"])
        self.assertNotEqual(
            shallow["league_context"]["replacement_value"],
            deep["league_context"]["replacement_value"],
        )
        self.assertNotEqual(
            shallow["verdict"]["give_total"], deep["verdict"]["give_total"]
        )
        self.assertNotEqual(
            shallow["verdict"]["get_total"], deep["verdict"]["get_total"]
        )

    def test_trade_mlb_preset_uses_preset_values(self):
        players = [("give", 74, 80.04), ("get", 90, 48.04)]
        args = {"league": "1", "teams": "4", "roster": "10", "preset": "7x7_ops",
                "give": "give", "get": "get"}
        for dollars in (False, True):
            with self.subTest(dollars=dollars), self._mlb_trade_board(players, dollars=dollars):
                ctx = app_module._build_trade_page_context(args)
                verdict = ctx["verdict"]
                self.assertTrue(ctx["league_context"]["preset_applied"])
                self.assertEqual(verdict["in_dollars"], dollars)
                pieces = (ctx["give_pieces"][0]["value"], ctx["get_pieces"][0]["value"])
                if dollars:
                    self.assertEqual(ctx["league_context"]["replacement_value"], 4)
                    self.assertEqual(pieces, (80, 48))  # The selected-format card scores.
                    self.assertEqual(verdict["player_dollars"], {"give": "$16.0", "get": "$8.0"})
                    self.assertEqual((verdict["give_total"], verdict["get_total"]), (16, 8))
                else:
                    # The displayed cutoff rounds to 16.1. Subtracting it early would
                    # display 63.9 instead of round(80.04 - 16.06, 1) == 64.0.
                    self.assertEqual(ctx["league_context"]["replacement_value"], 16.1)
                    self.assertEqual(pieces, (64, 32))
                    self.assertEqual((verdict["give_total"], verdict["get_total"]), pieces)

    def test_trade_mixed_preset_uses_preset_values_for_every_piece(self):
        from dataclasses import replace
        from werkzeug.datastructures import MultiDict
        from app import _build_trade_page_context, dd_store

        rows = dd_store.get_all()
        # AUDIT: mixed trades used base values; a curve prospect now has every preset.
        mlb = replace(
            next(row for row in rows if not row.is_prospect),
            value_by_preset={"7x7_ops": 100.0},
        )
        prospect = replace(
            next(row for row in rows if row.is_prospect),
            value_by_preset={"7x7_ops": 35.0},
        )
        by_id = {row.id: row for row in rows}
        by_id.update({mlb.id: mlb, prospect.id: prospect})
        common = [
            ("league", "1"),
            ("teams", "12"),
            ("roster", "26"),
            ("give", mlb.id),
            ("get", prospect.id),
        ]
        with patch.object(dd_store, "get_all", return_value=list(by_id.values())), \
             patch.object(dd_store, "get_by_id", side_effect=by_id.get):
            requested = _build_trade_page_context(
                MultiDict(common + [("preset", "7x7_ops")])
            )

        self.assertTrue(requested["league_context"]["preset_applied"])
        self.assertFalse(requested["league_context"]["preset_fell_back"])
        self.assertTrue(requested["verdict"]["crosses_universes"])
        replacement = requested["league_context"]["replacement_value"]
        for pieces, row in ((requested["give_pieces"], mlb),
                            (requested["get_pieces"], prospect)):
            self.assertAlmostEqual(
                pieces[0]["value"], max(0.0, row.value_for("7x7_ops") - replacement),
                delta=0.101,
            )

    def test_trade_preset_falls_back_when_either_player_type_lacks_it(self):
        from types import SimpleNamespace

        for is_prospect in (False, True):
            tuned = SimpleNamespace(
                dynasty_value=80.0, is_prospect=not is_prospect,
                value_by_preset={"7x7_ops": 100.0},
            )
            missing = SimpleNamespace(
                dynasty_value=20.0, is_prospect=is_prospect, value_by_preset={},
            )
            rows = [tuned, missing]
            with self.subTest(is_prospect=is_prospect), patch.object(
                app_module.dd_store, "get_all", return_value=rows,
            ):
                context, value_of = app_module._trade_league_context(
                    {"league": "1", "preset": "7x7_ops"}, rows,
                )
            self.assertFalse(context["preset_applied"])
            self.assertTrue(context["preset_fell_back"])
            self.assertEqual(value_of(tuned), 60.0)
            self.assertIn("Scoring preset not applied:", context["disclosures"][0])

    def test_trade_window_and_prospect_slots_do_not_change_values(self):
        from werkzeug.datastructures import MultiDict
        from app import _build_trade_page_context, dd_store

        give, get = dd_store.get_all()[:2]
        common = [
            ("league", "1"),
            ("teams", "12"),
            ("roster", "26"),
            ("give", give.id),
            ("get", get.id),
        ]
        balanced = _build_trade_page_context(
            MultiDict(common + [("pslots", "5"), ("window", "balanced")])
        )
        changed = _build_trade_page_context(
            MultiDict(common + [("pslots", "20"), ("window", "rebuild")])
        )

        self.assertEqual(balanced["give_pieces"], changed["give_pieces"])
        self.assertEqual(balanced["get_pieces"], changed["get_pieces"])
        self.assertEqual(balanced["verdict"], changed["verdict"])

    def test_trade_query_preserves_budget_for_deep_rosters(self):
        with patch.object(app_module.dd_store, "get_all", return_value=[]):
            page = app_module._build_trade_page_context(
                {"league": "1", "budget": "260", "roster": "240"}
            )
            params = page["trade_query_params"]
            self.assertEqual(params.get("budget"), "260")
            reopened = app_module._build_trade_page_context(params)
            self.assertEqual(reopened["league_context"]["roster"], 240)

    def test_trade_invalid_league_settings_fail_closed(self):
        from werkzeug.datastructures import MultiDict
        from app import _build_trade_page_context, dd_store

        give, get = dd_store.get_all()[:2]
        ctx = _build_trade_page_context(MultiDict([
            ("league", "1"),
            ("teams", "abc"),
            ("roster", "999"),
            ("pslots", "-3"),
            ("preset", "invented"),
            ("window", "tomorrow"),
            ("give", give.id),
            ("get", get.id),
        ]))
        league = ctx["league_context"]

        self.assertEqual(league["teams"], 12)
        self.assertEqual(league["roster"], 200)
        self.assertEqual(league["pslots"], 0)
        self.assertIsNone(league["preset"])
        self.assertFalse(league["preset_applied"])
        self.assertEqual(league["window"], "balanced")

    def test_trade_search_display_matches_pieces_without_rounding_raw_totals(self):
        players = [("give", 35.65, 60), ("other", 35.65, 60), ("get", 46.65, 80)]
        for dollars in (False, True):
            with self.subTest(dollars=dollars), self._mlb_trade_board(players, dollars=dollars) as rows:
                player = next(p for p in app_module._value_map_players(rows.values()) if p["id"] == "give")
                self.assertEqual((player["value"], player["display_value"]), (35.65, 35.6))
                for league in ("0", "1"):
                    with self.subTest(league=league):
                        ctx = app_module._build_trade_page_context({
                            "give": "give,other", "get": "get", "league": league,
                            "teams": "4", "roster": "10",
                        })
                        verdict = ctx["verdict"]
                        self.assertEqual(verdict["in_dollars"], dollars)
                        if dollars:
                            self.assertEqual(ctx["give_pieces"][0]["value"], 35.6)
                            self.assertEqual(verdict["player_dollars"]["give"], "$14.3" if league == "0" else "$10.3")
                            # $14.26 + $14.26 = $28.52. Two displayed $14.3 rows would give $28.6.
                            self.assertEqual(verdict["give_total"], 28.5 if league == "0" else 20.5)
                        else:
                            self.assertEqual(ctx["give_pieces"][0]["value"], 35.6 if league == "0" else 25.6)
                            self.assertEqual(verdict["give_total"], 71.3 if league == "0" else 51.3)
                        self.assertEqual(rows["give"].dynasty_value, 35.65)


    def test_trade_side_cap_at_six(self):
        from werkzeug.datastructures import MultiDict
        from app import _build_trade_page_context, dd_store
        ids = ",".join(r.id for r in dd_store.get_all()[:8])
        ctx = _build_trade_page_context(MultiDict([("give", ids), ("get", "")]))
        self.assertEqual(len(ctx["give_pieces"]), 6)

    def test_trade_same_player_both_sides_cancels_to_empty(self):
        # 7/12 audit F8 (degenerate case): give A / get A is no trade at all
        # once the duplicate cancels -- empty state, not a padded noise band.
        from werkzeug.datastructures import MultiDict
        from app import _build_trade_page_context, dd_store
        a, b = dd_store.get_all()[:2]
        ctx = _build_trade_page_context(
            MultiDict([("give", a.id), ("get", f"{a.id},{b.id}")]))
        self.assertEqual(ctx["give_ids"], [])
        self.assertEqual(ctx["get_ids"], [b.id])
        self.assertIsNone(ctx["verdict"])          # one side left -> no verdict

    def test_trade_cross_side_cancel_scores_the_real_remainder(self):
        # 7/12 audit F8: give A,C / get A,B is really C-for-B. The duplicate
        # must not survive to widen the band (2v2 = +/-18) around a 1v1 trade.
        players = [("a", 90, 72), ("b", 40, 48), ("c", 60, 80)]
        for dollars in (False, True):
            with self.subTest(dollars=dollars), self._mlb_trade_board(players, dollars=dollars):
                ctx = app_module._build_trade_page_context({"give": "a,c", "get": "a,b"})
                clean = app_module._build_trade_page_context({"give": "c", "get": "b"})
                self.assertEqual((ctx["give_ids"], ctx["get_ids"]), (["c"], ["b"]))
                self.assertEqual(ctx["verdict"], clean["verdict"])
                self.assertEqual(ctx["verdict"]["in_dollars"], dollars)
                # A 5x5 band of 9 display points converts to $3.60 at 2.5 points per dollar.
                self.assertEqual(ctx["verdict"]["noise"], 3.6 if dollars else 9.0)
                self.assertEqual(ctx["verdict"]["favored_side"], "give")

    # --- Step 6: the share card + the poisoning guard ------------------
    def test_trade_share_png_renders(self):
        from app import dd_store, _trade_share_card_png
        ids = [r.id for r in dd_store.get_all()[:3]]
        png = _trade_share_card_png(ids[:1], ids[1:3])
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertGreater(len(png), 0)

    def test_trade_scope_note_is_rendered_into_png(self):
        import app as app_module
        from unittest.mock import patch

        give, get = app_module.dd_store.get_all()[:2]
        with patch.object(
            app_module,
            "_graphic_wrap_text",
            wraps=app_module._graphic_wrap_text,
        ) as wrap:
            png = app_module._trade_share_card_png([give.id], [get.id])

        wrapped_text = [
            call.args[1] for call in wrap.call_args_list if len(call.args) > 1
        ]
        self.assertIn(app_module._TRADE_SCOPE_NOTE, wrapped_text)
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))

    def test_trade_v2_png_receives_summary_and_disclosures(self):
        from dataclasses import replace
        import app as app_module
        from unittest.mock import patch
        from werkzeug.datastructures import MultiDict

        rows = app_module.dd_store.get_all()
        # AUDIT: mixed-trade PNGs disclose the applied preset when both pieces have it.
        mlb = replace(next(row for row in rows if not row.is_prospect),
                      value_by_preset={"7x7_ops": 100.0})
        prospect = replace(next(row for row in rows if row.is_prospect),
                           value_by_preset={"7x7_ops": 35.0})
        by_id = {row.id: row for row in rows}
        by_id.update({mlb.id: mlb, prospect.id: prospect})
        args = MultiDict([
            ("league", "1"),
            ("teams", "12"),
            ("roster", "26"),
            ("pslots", "5"),
            ("preset", "7x7_ops"),
            ("window", "contend"),
        ])
        with patch.object(app_module.dd_store, "get_all", return_value=list(by_id.values())), \
             patch.object(app_module.dd_store, "get_by_id", side_effect=by_id.get), \
             patch.object(app_module, "_graphic_wrap_text", wraps=app_module._graphic_wrap_text) as wrap:
            png = app_module._trade_share_card_png(
                [mlb.id],
                [prospect.id],
                league_args=args,
            )

        wrapped = [call.args[1] for call in wrap.call_args_list]
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertTrue(any("12 teams" in text for text in wrapped))
        self.assertTrue(
            any("Scoring preset applied to every player." in text for text in wrapped)
        )
        self.assertFalse(any("Scoring preset not applied:" in text for text in wrapped))
        self.assertTrue(
            any("Prospect slots are roster-depth context" in text for text in wrapped)
        )
        self.assertTrue(
            any("Competitive window is context only" in text for text in wrapped)
        )

    def test_trade_v2_png_cache_key_distinguishes_league_mode(self):
        from app import _png_cache_key

        common = (
            "teams=12&roster=26&pslots=5&preset=5x5"
            "&window=balanced&give=a&get=b"
        )
        with app.test_request_context(f"/trade/share-card.png?{common}"):
            legacy = _png_cache_key()
        with app.test_request_context(
            f"/trade/share-card.png?league=1&{common}"
        ):
            tuned = _png_cache_key()

        self.assertNotEqual(legacy, tuned)

    def test_trade_png_cache_ignores_inert_league_values(self):
        from app import _png_cache_key

        path = "/trade/share-card.png?give=a&get=b"
        with app.test_request_context(path):
            legacy = _png_cache_key()
        with app.test_request_context(f"{path}&league=not-enabled"):
            inert = _png_cache_key()

        self.assertEqual(legacy, inert)

    def test_trade_png_cache_uses_first_league_value_for_duplicate_params(self):
        from app import _png_cache_key

        path = "/trade/share-card.png?give=a&get=b"
        with app.test_request_context(path):
            legacy = _png_cache_key()
        with app.test_request_context(f"{path}&league=1"):
            tuned = _png_cache_key()
        with app.test_request_context(f"{path}&league=0&league=1"):
            duplicate = _png_cache_key()

        self.assertEqual(legacy, duplicate)
        self.assertNotEqual(tuned, duplicate)

    def test_trade_png_cache_key_distinguishes_trades(self):
        # THE poisoning guard: different trades MUST produce different cache keys.
        # If someone drops give/get from _PNG_CACHE_PARAMS, both collapse to one key
        # and the first-rendered card is served to everyone (cross-user poisoning).
        from app import _png_cache_key
        with app.test_request_context("/trade/share-card.png?give=a&get=b"):
            k1 = _png_cache_key()
        with app.test_request_context("/trade/share-card.png?give=c&get=d"):
            k2 = _png_cache_key()
        self.assertNotEqual(k1, k2)

    def test_trade_png_cache_key_stable_for_same_trade(self):
        from app import _png_cache_key
        with app.test_request_context("/trade/share-card.png?give=a&get=b"):
            k1 = _png_cache_key()
        with app.test_request_context("/trade/share-card.png?give=a&get=b"):
            k2 = _png_cache_key()
        self.assertEqual(k1, k2)

    def test_give_get_in_png_cache_vocabulary(self):
        from app import _PNG_CACHE_PARAMS
        self.assertIn("give", _PNG_CACHE_PARAMS)
        self.assertIn("get", _PNG_CACHE_PARAMS)
        self.assertIn("league", _PNG_CACHE_PARAMS)

    def test_movers_png_cache_key_distinguishes_window(self):
        # 7/12 audit: window changes the movers card's rows/subtitle/footer, so it
        # MUST be in the key or a 21d request gets served the cached 7d image
        # (cross-user poisoning). Different windows -> different keys.
        from app import _png_cache_key, _PNG_CACHE_PARAMS
        self.assertIn("window", _PNG_CACHE_PARAMS)
        with app.test_request_context("/movers/share-card.png?window=7"):
            k7 = _png_cache_key()
        with app.test_request_context("/movers/share-card.png?window=21"):
            k21 = _png_cache_key()
        self.assertNotEqual(k7, k21)

@pytest.mark.parametrize("url", ["/", "/dynasty", "/prospects", "/redraft"])
def test_boards_never_promote_raw_buys_or_new_consensus_calls(monkeypatch, url):
    real_load = app_module._load_artifact

    def unapproved(path):
        if Path(path).name == "valucast_prospect_buys.json":
            return {"board": [{"name": "Unapproved recommendation", "score": 91}]}
        return real_load(path)

    monkeypatch.setattr(app_module, "_load_artifact", unapproved)
    monkeypatch.setattr(app_module, "AHEAD_OF_THE_CURVE_HOLD", False)
    response = app.test_client().get(url)
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    for claim in ("Unapproved recommendation", "Newest call:", "Receipts logged today",
                  "calls tracked publicly", "Top buy", "Check our record"):
        assert claim not in body


class TestFamiliarNameOnRamp(unittest.TestCase):
    """"Where we differ from the field" home on-ramp (3 recognizable names)."""

    def setUp(self):
        self.client = app.test_client()
        app.config["TESTING"] = True

    def test_onramp_selects_three_by_field_prominence(self):
        scorecard = {"calls": [
            {"name": "Prominent", "valucast_now": 20, "consensus_now": 45, "days_tracked": 30},
            {"name": "Less Prominent", "valucast_now": 30, "consensus_now": 60, "days_tracked": 20},
            {"name": "Deep Cut", "valucast_now": 40, "consensus_now": 80, "days_tracked": 15},
            {"name": "Fourth", "valucast_now": 50, "consensus_now": 90, "days_tracked": 15},
            {"name": "Too Fresh", "valucast_now": 10, "consensus_now": 40, "days_tracked": 3},   # < 7 days
            {"name": "Too Close", "valucast_now": 44, "consensus_now": 50, "days_tracked": 30},  # < 20 divergence
            {"name": "No Field", "valucast_now": 5, "consensus_now": None, "days_tracked": 30},  # no consensus
        ]}
        with patch.object(app_module, "_load_scorecard_payload", return_value=scorecard):
            picks = app_module._front_door_onramp()
        self.assertEqual([p["name"] for p in picks], ["Prominent", "Less Prominent", "Deep Cut"])
        # Aggregate median only — never a per-source/third-party board rank field.
        for p in picks:
            self.assertEqual(set(p.keys()), {"name", "valucast_now", "consensus_now"})


    def test_onramp_hides_when_scorecard_missing(self):
        with patch.object(app_module, "_load_scorecard_payload", return_value=None):
            self.assertEqual(app_module._front_door_onramp(), [])
            html = self.client.get("/").data.decode("utf-8")
        self.assertEqual(html.count("onramp-strip"), 0)


class TestProspectsRoute(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        app.config["TESTING"] = True

    def test_prospects_is_a_full_board(self):
        response = self.client.get("/prospects")
        self.assertEqual(response.status_code, 200)
        title = "VC Scout · ValuCast" if app_module.SCOUT_MANIFEST else "Prospect Rankings | ValuCast"
        self.assertEqual(BeautifulSoup(response.data, "html.parser").title.get_text(strip=True), title)
        self.assertIn(b'name="mode" value="prospects"', response.data)


class TestTrustGrammarAndCards(unittest.TestCase):
    """Batch 2 trust grammar + Batch 3 cards gallery (7/3 landscape review)."""

    def setUp(self):
        self.client = app.test_client()
        app.config["TESTING"] = True

    def test_provenance_line_on_every_board(self):
        for path in ("/", "/dynasty", "/prospects", "/redraft"):
            html = self.client.get(path).data.decode("utf-8")
            self.assertIn('href="/methodology"', html, path)
            self.assertNotIn("publicly scored</a>", html, path)

    def test_new_chip_on_opt_in_valucast_source(self):
        # The in-house source is paused between seasons; make it current explicitly.
        with patch.object(app_module, "_inhouse_source_current", return_value=True):
            html = self.client.get("/?source=valucast").data.decode("utf-8")
        self.assertIn("new-chip", html)

class TestLlmsTxt(unittest.TestCase):
    """LLM-citation discoverability file (dynatyze review, 7/3)."""

    def setUp(self):
        self.client = app.test_client()
        app.config["TESTING"] = True

    def test_llms_txt_serves_plain_text_with_citation_rules(self):
        # V9: MLB dynasty values use the June 30 seasonal age.
        r = self.client.get("/llms.txt")
        self.assertEqual(r.status_code, 200)
        self.assertIn("text/plain", r.headers["Content-Type"])
        body = r.data.decode("utf-8")
        self.assertIn("# ValuCast", body)
        for page in ("/dynasty", "/prospects", "/redraft", "/methodology"):
            self.assertIn(f"(https://valucast.app{page})", body)
        self.assertIn("scoring format and board date", body)
        self.assertNotIn("valucast.app/ledger", body)



class TestConsensusLabelsAndYoungBadge(unittest.TestCase):
    """Batch 4 display-only pair (7/3): source labels + young-for-level badge."""

    def setUp(self):
        self.client = app.test_client()
        app.config["TESTING"] = True

    def test_young_for_level_cut_is_exceptional_not_common(self):
        from web.prospect_percentiles import exceptionally_young_for_level
        self.assertTrue(exceptionally_young_for_level(19, "AA"))
        self.assertFalse(exceptionally_young_for_level(20, "AA"))   # plain young != badge
        self.assertFalse(exceptionally_young_for_level(None, "AA"))
        self.assertFalse(exceptionally_young_for_level(19, None))
        self.assertFalse(exceptionally_young_for_level(21, "MLB"))  # majors never badge
        self.assertFalse(exceptionally_young_for_level(19, "Rk"))   # unknown level -> no badge

    def test_young_badge_renders_on_prospect_board(self):
        html = self.client.get("/?mode=prospects").data.decode("utf-8")
        if app_module.SCOUT_MANIFEST:
            from web.scout_facts import player_facts

            edition = app.extensions["public_scout"]
            page = BeautifulSoup(html, "html.parser")
            with app.test_request_context("/prospects"):
                for row in page.select(".rank-names [data-mlbam-id]"):
                    record = edition.by_id[int(row["data-mlbam-id"])]
                    facts = player_facts(edition, record)
                    if facts["young_for_level"]:
                        card = BeautifulSoup(self.client.get(row.select_one("a[data-player-card]")["href"]).data, "html.parser")
                        self.assertEqual(card.select_one(".young-for-chip").get_text(strip=True), f"Young for {facts['level']}")
                        return
            self.fail("Expected a young-for-level prospect among the listed players")
        self.assertIn("Young for", html)


class TestServingCaches(unittest.TestCase):
    """Generation-keyed caches across the serving layer (plan 005): the caches
    change WHEN work happens, never WHAT is served."""

    def setUp(self):
        self.client = app.test_client()
        app.config["TESTING"] = True

    def test_home_page_byte_identical_across_repeat_requests(self):
        first = self.client.get("/")
        second = self.client.get("/")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.status_code, second.status_code)
        self.assertEqual(first.data, second.data)

    def test_redraft_bundle_cache_hits_then_misses_on_new_generation(self):
        # Repeated identical (source, generation, config) keys return the SAME
        # cached bundle object; a new generation stamp must MISS and recompute.
        config = app_module.build_config(mode="categories")
        default_key = (
            "categories",
            tuple(app_module.DEFAULT_CATS), tuple(app_module.DEFAULT_PCATS),
            "", (), False, (),
        )
        b1 = app_module._redraft_board_bundle(
            store, config, "steamer", store.as_of, *default_key)
        b2 = app_module._redraft_board_bundle(
            store, config, "steamer", store.as_of, *default_key)
        self.assertIs(b1, b2)  # cache HIT: same object, no recompute
        b3 = app_module._redraft_board_bundle(
            store, config, "steamer", "9999-99-99", *default_key)
        self.assertIsNot(b1, b3)  # new generation -> MISS

    def test_value_map_cache_misses_on_new_generation(self):
        if not app_module.dd_store.is_available:
            self.skipTest("dd snapshot not available")
        players_a = app_module._value_map_payload()
        players_again = app_module._value_map_payload()
        self.assertIs(players_a, players_again)  # HIT: identical list object
        # generated_at is a read-only property over _generated_at — patch the
        # backing field to simulate a daily refresh restamping the feed.
        original = app_module.dd_store._generated_at
        try:
            app_module.dd_store._generated_at = "0000-00-00"
            players_b = app_module._value_map_payload()
            self.assertIsNot(players_a, players_b)  # MISS: recomputed
        finally:
            app_module.dd_store._generated_at = original
            app_module._value_map_payload()  # restore cache to the real generation


class TestPlateDisciplineReaderStructural(unittest.TestCase):
    """Structural locks that need NO data and must never skip."""

    def test_reader_is_network_free(self):
        """The serving reader imports no network library (fetch lives only in
        scripts/build_pitch_discipline.py)."""
        import inspect
        import web.pitch_discipline_store as reader
        src = inspect.getsource(reader)
        for banned in ("import urllib", "import requests", "import http", "urlopen"):
            self.assertNotIn(banned, src)


class TestPlateDisciplineCardRows(unittest.TestCase):
    """Pure row-builder for the share-PNG strip: labels, est flags, pct-None."""

    def _group(self, level="AA"):
        return {
            "level": level, "pitches": 811, "estimated": True,
            "metrics": [
                # Swing% mirrors the store's contextual shape: a cohort POSITION
                # (positional=True), not a quality grade.
                {"key": "swing_pct", "label": "Swing%", "display": "37.4%", "pct": 55, "positional": True, "estimated": False},
                {"key": "whiff_pct", "label": "Whiff%", "display": "24.8%", "pct": 60, "estimated": False},
                {"key": "swstr_pct", "label": "SwStr%", "display": "9.2%", "pct": 83, "estimated": False},
                {"key": "chase_pct", "label": "Chase%", "display": "15.8%", "pct": 99, "estimated": True},
                {"key": "z_swing_pct", "label": "Z-Swing%", "display": "64.3%", "pct": None, "estimated": True},
                {"key": "z_contact_pct", "label": "Z-Contact%", "display": "80.6%", "pct": 34, "estimated": True},
                {"key": "zone_pct", "label": "Zone%", "display": "44.5%", "pct": None, "estimated": True},
            ],
        }

    def test_headline_metrics_in_order_with_est_flags(self):
        rows = app_module._prospect_discipline_card_rows([self._group()])
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["level"], "AA")
        self.assertEqual(row["pitches"], 811)
        # The five headline metrics, in order; z_swing/zone stay page-only.
        self.assertEqual([m["label"] for m in row["metrics"]],
                         ["Swing%", "Whiff%", "SwStr%", "Chase%", "Z-Contact%"])
        self.assertEqual([m["est"] for m in row["metrics"]],
                         [False, False, False, True, True])
        self.assertTrue(row["any_est"])

    def test_pct_none_passes_through_for_contextual_metric(self):
        group = self._group()
        group["metrics"][0] = {  # a Swing% bucket the reader gave no pct at all
            "key": "swing_pct", "label": "Swing%", "display": "37.4%",
            "pct": None, "estimated": False,
        }
        rows = app_module._prospect_discipline_card_rows([group])
        by_key = {m["key"]: m for m in rows[0]["metrics"]}
        self.assertIsNone(by_key["swing_pct"]["pct"])   # renderer draws no chip
        self.assertEqual(by_key["swstr_pct"]["pct"], 83)

    def test_chase_opportunities_carry_through_to_png_rows(self):
        group = self._group()
        chase = next(m for m in group["metrics"] if m["key"] == "chase_pct")
        chase["sample"] = "3/19 out-of-zone pitches"
        metrics = app_module._prospect_discipline_card_rows([group])[0]["metrics"]
        self.assertEqual(next(m["sample"] for m in metrics if m["key"] == "chase_pct"), chase["sample"])

    def test_positional_flag_carries_through_to_png_rows(self):
        # Audit F2: the store marks contextual metrics positional (a cohort
        # position, not a grade) and the web card renders them neutral. The PNG
        # rows must carry that flag so the renderer can refuse to grade them too.
        rows = app_module._prospect_discipline_card_rows([self._group()])
        by_key = {m["key"]: m for m in rows[0]["metrics"]}
        self.assertTrue(by_key["swing_pct"]["positional"])
        self.assertFalse(by_key["whiff_pct"]["positional"])
        self.assertFalse(by_key["chase_pct"]["positional"])

    def test_positional_chip_renders_neutral_not_graded(self):
        # The chip-color rule the PNG renderer uses: positional percentiles get
        # the neutral color regardless of magnitude; graded ones tier by pct.
        elite, mid, low, neutral = "E", "M", "L", "N"
        self.assertEqual(
            app_module._discipline_chip_color(99, True, elite, mid, low, neutral),
            neutral,
        )
        self.assertEqual(
            app_module._discipline_chip_color(99, False, elite, mid, low, neutral),
            elite,
        )
        self.assertEqual(
            app_module._discipline_chip_color(50, False, elite, mid, low, neutral),
            mid,
        )
        self.assertEqual(
            app_module._discipline_chip_color(10, False, elite, mid, low, neutral),
            low,
        )

    def test_max_two_levels(self):
        rows = app_module._prospect_discipline_card_rows(
            [self._group("AAA"), self._group("AA"), self._group("A+")]
        )
        self.assertEqual([r["level"] for r in rows], ["AAA", "AA"])

    def test_empty_and_missing_metrics(self):
        self.assertEqual(app_module._prospect_discipline_card_rows([]), [])
        self.assertEqual(app_module._prospect_discipline_card_rows(None), [])
        # A group missing one headline metric omits just that metric.
        group = self._group()
        group["metrics"] = [m for m in group["metrics"] if m["key"] != "chase_pct"]
        rows = app_module._prospect_discipline_card_rows([group])
        self.assertEqual([m["key"] for m in rows[0]["metrics"]],
                         ["swing_pct", "whiff_pct", "swstr_pct", "z_contact_pct"])


class TestPlateDisciplineCard(unittest.TestCase):
    """The plate-discipline card section renders (or doesn't) off the reader.

    Uses a fixture-backed PitchDisciplineStore so the test is independent of whether
    the committed artifact has been built — the reviewer builds the full artifact
    after review, and the card must still render correctly against a known fixture.
    The prospect is selected dynamically (any prospect row with an mlbam id) so the
    tests keep running when individual players rotate out of the nightly universe.
    """

    def setUp(self):
        self.client = app.test_client()
        app.config["TESTING"] = True
        if not app_module.dd_store.is_available:
            self.skipTest("dd snapshot not available")
        row = next(
            (r for r in app_module.dd_store.get_all()
             if getattr(r, "is_prospect", False) and getattr(r, "mlbam_id", None)),
            None,
        )
        if row is None:
            self.skipTest("No prospect rows with an mlbam id available")
        self.prospect_id = row.id
        self.mlbam = str(row.mlbam_id)

    def _fixture_store(self, tmp, *, qualifies=True, zone_estimated=True):
        import json
        from web.pitch_discipline_store import PitchDisciplineStore
        payload = {
            "artifact": "valucast_pitch_discipline",
            "as_of": "2026-07-10",
            "metric_labels": {
                "swing_pct": "Swing%", "whiff_pct": "Whiff%", "swstr_pct": "SwStr%",
                "chase_pct": "Chase%", "z_swing_pct": "Z-Swing%",
                "z_contact_pct": "Z-Contact%", "zone_pct": "Zone%",
            },
            "cohorts": {"min_pitches": 300, "zone_metrics_shipped": True},
            "players": {self.mlbam: {"AA": {
                "pitches": 811, "qualifies": qualifies, "zone_estimated": zone_estimated,
                "rates": {"swing_pct": 37.4, "whiff_pct": 24.8, "swstr_pct": 9.2,
                          "chase_pct": 15.8, "z_swing_pct": 64.3, "z_contact_pct": 80.6,
                          "zone_pct": 44.5},
                "percentiles": {"whiff_pct": 75, "swstr_pct": 75, "chase_pct": 60,
                                "z_contact_pct": 25},
            }}},
        }
        path = tmp / "disc.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return PitchDisciplineStore(path=path)

    def _render(self, store):
        with patch.object(app_module, "pitch_discipline_store", store):
            return self.client.get(
                f"/player/{self.prospect_id}?mode=prospects",
                headers={"HX-Request": "true"},
            )

    def test_card_renders_section_with_data(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            store = self._fixture_store(Path(td))
            r = self._render(store)
            self.assertEqual(r.status_code, 200)
            html = r.data.decode("utf-8", "replace")
            self.assertIn("Plate Discipline", html)
            self.assertIn("/methodology#plate-discipline", html)
            self.assertIn("Computed from MLB play-by-play feeds", html)
            self.assertIn("37.4%", html)   # exact Swing% value

    def test_estimated_rows_tagged(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            store = self._fixture_store(Path(td), zone_estimated=True)
            html = self._render(store).data.decode("utf-8", "replace")
            self.assertIn("est.", html)
            self.assertIn("pd-est-tag", html)

    def test_no_section_without_data(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            # A qualifying=False bucket -> no group -> no card shell.
            store = self._fixture_store(Path(td), qualifies=False)
            html = self._render(store).data.decode("utf-8", "replace")
            self.assertNotIn("plate-discipline-card", html)

    def _share_png(self, store, style="detailed"):
        with patch.object(app_module, "pitch_discipline_store", store):
            return self.client.get(f"/prospects/player-card/{self.prospect_id}.png?style={style}")

    def test_share_png_renders_without_discipline_data(self):
        # Empty store path: the share PNG renders exactly as before the strip
        # existed (200, valid PNG, no exception).
        from web.pitch_discipline_store import PitchDisciplineStore
        empty = PitchDisciplineStore(path=Path("definitely-missing") / "no.json")
        response = self._share_png(empty)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data[:8], b"\x89PNG\r\n\x1a\n")

    def test_share_png_keeps_each_opportunity_caption_inside_its_bubble_row(self):
        from PIL import Image, ImageDraw
        from types import SimpleNamespace

        groups = [TestPlateDisciplineCardRows()._group(level) for level in ("A+", "A")]
        counts = (("135/658", "293/358"), ("1521/5000", "1778/2020"))
        units = ("out-of-zone pitches", "in-zone swings")
        for group, pair in zip(groups, counts):
            by_key = {m["key"]: m for m in group["metrics"]}
            for key, count, unit in zip(("chase_pct", "z_contact_pct"), pair, units):
                by_key[key]["sample"] = f"{count} {unit}"

        ink = []
        draw_text = ImageDraw.ImageDraw.text

        def trace_text(draw, xy, text, *args, **kwargs):
            box = draw.textbbox(xy, text, font=kwargs.get("font"), anchor=kwargs.get("anchor"))
            ink.append((text, xy, box))
            return draw_text(draw, xy, text, *args, **kwargs)

        with patch.object(ImageDraw.ImageDraw, "text", trace_text):
            response = self._share_png(SimpleNamespace(groups_for=lambda player: groups))
        self.assertEqual(response.status_code, 200)
        width, height = Image.open(io.BytesIO(response.data)).size
        self.assertEqual(width, 1080)
        disclosure_y = next(y for text, (_, y), _ in ink if text.startswith("zone metrics estimated"))
        self.assertLess(disclosure_y, height)
        for label, unit, pair in zip(("Chase%", "Z-Contact%"), units, zip(*counts)):
            headers = [box for text, _, box in ink if text == label]
            self.assertEqual(len(headers), 2)
            for header, count in zip(headers, pair):
                box, = [box for text, _, box in ink if text == f"{count} {unit}"]
                self.assertGreater(box[1], header[3])
                self.assertGreaterEqual(box[0], header[0] - 1)
                self.assertLess(box[2], 312)  # left edge of the percentile rail
                self.assertLess(box[3], min(header[1] + 64, disclosure_y))

    def test_share_png_with_discipline_data_is_taller(self):
        # Same prospect with vs without discipline data: the with-data render
        # carries the strip, so the canvas is taller (never crowds sections).
        import struct
        import tempfile
        from web.pitch_discipline_store import PitchDisciplineStore
        empty = PitchDisciplineStore(path=Path("definitely-missing") / "no.json")
        base = self._share_png(empty)
        self.assertEqual(base.status_code, 200)
        with tempfile.TemporaryDirectory() as td:
            with_data = self._share_png(self._fixture_store(Path(td)))
        self.assertEqual(with_data.status_code, 200)
        self.assertEqual(with_data.data[:8], b"\x89PNG\r\n\x1a\n")
        base_height = struct.unpack(">I", base.data[20:24])[0]
        data_height = struct.unpack(">I", with_data.data[20:24])[0]
        self.assertGreater(data_height, base_height)


class TestAttributionPanel(unittest.TestCase):
    """Lane B stage 2: the 'How ValuCast graded him' attribution panel on the
    prospect card, and the no-per-feature-weight-percent rule."""

    def setUp(self):
        self.client = app.test_client()
        app.config["TESTING"] = True

    def _first_prospect_with_signal(self):
        # outcome_mix is intentionally empty since the 2026-07-29 probability
        # disposition stripped dynasty_signal from the serving plane; any
        # prospect row exercises the attribution panel.
        from app import dd_store
        if not dd_store.is_available:
            return None
        for row in dd_store.get_all():
            if row.is_prospect:
                return row
        return None

    def test_panel_renders_high_on_prospect_card(self):
        row = self._first_prospect_with_signal()
        if row is None:
            self.skipTest("No prospect with a dynasty_signal available")
        resp = self.client.get(
            "/player/" + row.id + "?mode=prospects", headers={"HX-Request": "true"}
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.data.decode()
        grading_section = "VC Scout grade" if app_module.SCOUT_MANIFEST else "How ValuCast graded him"
        self.assertIn(grading_section, body)
        self.assertNotIn("attribution-mix", body)
        self.assertNotIn("Four-year MLB outlook", body)
        self.assertNotIn("not a career verdict", body)
        self.assertNotIn("Bust risk", body)
        # Placed HIGH: before the deep stat sections (e.g. MiLB Stats details).
        if "MiLB Stats" in body:
            self.assertLess(body.index(grading_section), body.index("MiLB Stats"))

    def test_panel_has_no_per_feature_weight_percent(self):
        import re
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        checked = 0
        for row in dd_store.get_all():
            if not row.is_prospect:
                continue
            body = self.client.get(
                "/player/" + row.id + "?mode=prospects", headers={"HX-Request": "true"}
            ).data.decode()
            self.assertIsNone(
                re.search(r"weight[^<]{0,20}\d+\s*%", body, re.I),
                "per-feature weight percent leaked on " + row.id,
            )
            checked += 1
            if checked >= 25:
                break
        self.assertGreater(checked, 0)

    def test_panel_absent_on_mlb_card(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        mlb = next((r for r in dd_store.get_all() if not r.is_prospect), None)
        if mlb is None:
            self.skipTest("No MLB row available")
        body = self.client.get(
            "/player/" + mlb.id + "?mode=dd_dynasty", headers={"HX-Request": "true"}
        ).data.decode()
        self.assertNotIn("How ValuCast graded him", body)

    def test_model_context_relabelled_to_confidence_adjustment(self):
        from app import dd_store
        if not dd_store.is_available:
            self.skipTest("DD feed not available")
        target = next(
            (r for r in dd_store.get_all() if r.is_prospect and r.bucket_calibration_label),
            None,
        )
        if target is None:
            self.skipTest("No prospect with a bucket-calibration label available")
        body = self.client.get(
            "/player/" + target.id + "?mode=prospects", headers={"HX-Request": "true"}
        ).data.decode()
        if app_module.SCOUT_MANIFEST is None:
            self.assertIn("Confidence adjustment", body)
        else:
            record = app.extensions["public_scout"].by_id[int(target.mlbam_id)]
            card = BeautifulSoup(body, "html.parser")
            grade = card.select_one(".scout-grade-number")
            self.assertIsNotNone(grade)
            self.assertEqual(grade.get_text(strip=True), f'{record["grade"]:.2f}/100')
            self.assertNotIn("Confidence adjustment", body)
        self.assertNotIn(">Model Context<", body)


class TestOutcomeMixHelper(unittest.TestCase):
    def test_outcome_mix_partitions_to_100(self):
        from web.prospect_context import outcome_mix
        segs = outcome_mix({
            "role_or_better_probability": 0.36,
            "bust_risk": 0.64,
            "star_ceiling_probability": 0.08,
        })
        self.assertEqual(sum(s["pct"] for s in segs), 100)
        labels = [s["label"] for s in segs]
        self.assertEqual(
            labels,
            ["Impact season", "Established MLB role", "Not established by Year 4"],
        )
        self.assertNotIn("Star ceiling", labels)
        self.assertNotIn("Everyday role", labels)
        self.assertNotIn("Bust risk", labels)

    def test_outcome_mix_empty_on_missing_signal(self):
        from web.prospect_context import outcome_mix
        self.assertEqual(outcome_mix(None), ())
        self.assertEqual(outcome_mix({}), ())

    def test_attribution_components_real_effects_and_context_flag(self):
        from web.prospect_context import attribution_components
        items = attribution_components({
            "availability_risk_discount": 0.10,
            "availability": {"note": "risk priced in", "risk_discount": 0.10},
            "bucket_calibration": {"adjustment": -0.82, "reason": "thin sample"},
            "sample_reliability": 44.9,
        })
        by_label = {i["label"]: i for i in items}
        self.assertEqual(by_label["Availability discount"]["effect"], "-10.0%")
        self.assertFalse(by_label["Availability discount"]["context_only"])
        self.assertEqual(by_label["Bucket calibration"]["effect"], "-0.82 pts")
        self.assertTrue(by_label["Sample sufficiency"]["context_only"])


class TestModelRegistryValidator(unittest.TestCase):
    def test_real_registry_validates_clean(self):
        from scripts.validate_model_registry import validate
        self.assertEqual(validate(), [])

    def test_universal_model_verdict_resolution_structure(self):
        """8/13 owner resolution rule: removing PROVISIONAL means RESOLVED,
        never reworded. Terminal state after the registered maturation re-run
        (registration-2026-08-14, rule 3, executed 2026-08-14): hitters
        VALIDATED with support re-confirmed on the five-cohort pool; the
        pitcher beyond-neighbors claim REJECTED — a published failure, not a
        hidden one — with the prior-beating result stated alongside. The
        executed resolution condition is gone; any future pitcher claim
        needs a materially changed model and a new registration."""
        import json
        reg = json.loads(
            (Path(__file__).parent.parent / "data" / "models" /
             "valucast_model_registry.json").read_text(encoding="utf-8")
        )
        by_id = {e["id"]: e for e in reg["entries"]}
        self.assertNotIn("universal_prospect_model", by_id)   # split, not edited
        hitters = by_id["universal_prospect_model_hitters"]
        pitchers = by_id["universal_prospect_model_pitchers"]
        self.assertEqual(hitters["verdict"], "VALIDATED")
        self.assertEqual(
            hitters["evidence"], "data/validation/valucast_stage1_outcome_proof.json"
        )
        # Citation refreshed to the regenerated artifact's figures.
        self.assertIn("n=1,765 hitters, 5 closed cohorts", hitters["verdict_reason"])
        self.assertIn("3,652 matured 2016–2021 outcomes", hitters["verdict_reason"])
        self.assertEqual(pitchers["verdict"], "REJECTED")
        reason = pitchers["verdict_reason"]
        self.assertIn("registration-2026-08-14-stage1-maturation-rerun", reason)
        self.assertIn("neighbors", reason)
        # The honest split: the neighbors claim fell, the prior claim stands.
        self.assertIn("beat the level/age prior", reason)
        self.assertIn("new registration", reason)
        # Executed and terminal — no lingering condition to hedge behind.
        self.assertNotIn("resolution_condition", pitchers)

    def test_missing_evidence_fails(self):
        import json
        import tempfile
        from scripts.validate_model_registry import validate
        tmp = Path(tempfile.mkdtemp()) / "reg.json"
        tmp.write_text(json.dumps({"entries": [{
            "id": "x", "verdict": "PROVISIONAL", "evidence": "data/nope.json",
            "source_module": "prospects/rank_v1.py",
        }]}), encoding="utf-8")
        errs = validate(tmp)
        self.assertTrue(any("missing evidence" in e for e in errs))

    def test_bad_verdict_label_fails(self):
        import json
        import tempfile
        from scripts.validate_model_registry import validate
        tmp = Path(tempfile.mkdtemp()) / "reg.json"
        tmp.write_text(json.dumps({"entries": [{
            "id": "x", "verdict": "MAYBE",
            "evidence": "data/models/valucast_prospect_comps.json",
            "source_module": "prospects/comps.py",
        }]}), encoding="utf-8")
        errs = validate(tmp)
        self.assertTrue(any("bad verdict" in e for e in errs))

    def test_validated_over_not_proven_artifact_fails(self):
        import json
        import tempfile
        from scripts.validate_model_registry import validate
        tmp = Path(tempfile.mkdtemp()) / "reg.json"
        tmp.write_text(json.dumps({"entries": [{
            "id": "x", "verdict": "VALIDATED",
            "evidence": "data/models/valucast_universal_prospect_index_backtest.json",
            "source_module": "prospects/universal.py",
        }]}), encoding="utf-8")
        errs = validate(tmp)
        self.assertTrue(any("not-yet-proven" in e for e in errs))

    def test_feeds_value_cannot_contradict_display_only_evidence(self):
        import json
        import tempfile
        from scripts.validate_model_registry import validate
        tmp = Path(tempfile.mkdtemp()) / "reg.json"
        tmp.write_text(json.dumps({"entries": [{
            "id": "peak", "verdict": "PROVISIONAL", "feeds_value": True,
            "evidence": "data/models/valucast_prospect_peak_projection_calibration.json",
            "source_module": "prospects/peak_projection.py",
        }]}), encoding="utf-8")
        errs = validate(tmp)
        self.assertTrue(any("feeds_value contradicts display-only evidence" in e for e in errs))


@pytest.mark.parametrize("scenario", ("matching", "different_rates", "other_sample", "other_year", "missing_pa", "different_levels", "missing_hr"))
def test_prospect_png_hitter_total_uses_own_complete_season_lines(monkeypatch, scenario):
    from PIL import ImageDraw
    from prospects.milb_translation import combined_season_stat_line
    from web.public_snapshot_models import PublicSnapshotRow

    levels = [
        dict(level="AA", plate_appearances=100, at_bats=50, hits=15, walks=40,
             avg=.300, obp=.550, slg=.420, ops=.970, doubles=3, triples=0, home_runs=1),
        dict(level="A+", plate_appearances=100, at_bats=90, hits=18, walks=8,
             avg=.200, obp=.260, slg=.300, ops=.560, doubles=3, triples=0, home_runs=2),
    ]
    for item in levels:
        item.update(mlbam_id=12345, role="hitter", stolen_bases=2)
    history = [{**item, "season": 2026} for item in levels]
    if scenario == "other_sample":
        history = history[:1]
    line = combined_season_stat_line(history, "hitter", 2026)
    if scenario == "different_rates":
        # Both feeds cover the same season, levels and PA. The card owns the total.
        line["ops"] = .869
        levels[0]["ops"] = .900
        levels[1]["ops"] = .834  # Their PA-weighted OPS is .867.
    if scenario == "missing_pa":
        levels[1].pop("plate_appearances")
    if scenario == "missing_hr":
        levels[1].pop("home_runs")
    if scenario == "different_levels":
        levels[1]["level"] = "AAA"
    if scenario == "other_year":
        levels[1]["season"] = 2025
    index = app_module._index_milb_season_stats({
        "season": 2026, "source": "mlb_statsapi_season_stats", "hitters": levels})
    monkeypatch.setattr(app_module, "MILB_SEASON_STATS_BY_MLBAM", index)
    row = PublicSnapshotRow.from_snapshot(dict(
        id="fixture", mlbam_id=12345, name="Invented Hitter", player_type="prospect",
        role="hitter", positions=["SS"], rank=1, value=50, value_scale="0-100",
        value_source="prospect_model", updated_at="2026-09-01", confidence="medium",
        context={"combined_season_stat_line": line}, combined_season_stat_line=line,
    ))
    assert app_module.prospect_percentiles.card_line(row).line == line
    monkeypatch.setattr(app_module, "prospect_pool", {key: [line[key]] for key in ("avg", "slg", "ops")})
    monkeypatch.setattr(type(row), "peak_shape_items", property(lambda _: (
        {"label": "Invented peak", "grade": 40, "metrics": "Historical benchmark"},)))
    drawn = []
    orig = ImageDraw.ImageDraw.text
    def record(draw, xy, text, *args, **kwargs):
        drawn.append((xy[1], str(text)))
        return orig(draw, xy, text, *args, **kwargs)
    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record)
    png = app_module._prospect_player_card_png(row)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    y = next(y for y, text in drawn if text == "Total")
    cells = [text for height, text in drawn if height == y]

    if scenario in {"matching", "different_rates", "missing_hr"}:
        assert cells[2:6] == [f"{line[key]:.3f}" for key in ("avg", "obp", "slg", "ops")]
    else:
        assert cells[2:6] == ["---"] * 4
    assert cells[6:8] == ["---" if scenario == "missing_hr" else "3", "4"]
    if scenario == "different_rates":
        monkeypatch.setattr(app_module.dd_store, "get_by_id", lambda _: row)
        response = app_module.app.test_client().get(
            "/player/fixture?mode=prospects", headers={"HX-Request": "true"})
        assert response.status_code == 200
        assert b".869" in response.data
        assert "0.867" not in cells
    labels = [text for _, text in drawn]
    assert "Current skills vs. qualified prospects (all levels)" in labels
    assert "Production" in labels
    assert "Invented peak" not in labels
    assert not any("projected peak" in text.lower() for text in labels)


def test_prospect_png_pitcher_rates_follow_card_line(monkeypatch):
    from PIL import ImageDraw
    from web.public_snapshot_models import PublicSnapshotRow

    line = dict(role="pitcher", season=2026, levels=["AA", "A+"], ip=60,
                sample=60, sample_unit="IP", era=3.42, whip=1.17, k_bb_pct=18)
    row = PublicSnapshotRow.from_snapshot(dict(
        id="pitcher-fixture", name="Invented Pitcher", mlbam_id=54321, player_type="prospect",
        role="pitcher", positions=["SP"], rank=1, value=50, value_scale="0-100",
        value_source="prospect_model", updated_at="2026-09-01", confidence="medium",
        context={"combined_season_stat_line": line}, combined_season_stat_line=line))
    levels = [dict(mlbam_id=54321, role="pitcher", season=2026, level=level,
                   innings_pitched=30, strikeouts=35, walks=10)
              for level in ("AA", "A+")]
    monkeypatch.setattr(app_module, "MILB_SEASON_STATS_BY_MLBAM", {"54321": levels})
    table = []
    original = ImageDraw.ImageDraw.text

    def record(draw, xy, value, *args, **kwargs):
        table.append((xy[1], str(value)))
        return original(draw, xy, value, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record)
    assert app_module._prospect_player_card_png(row).startswith(b"\x89PNG")
    total_y = next(y for y, value in table if value == "Total")
    cells = [value for y, value in table if y == total_y]
    assert cells[2:6] == ["3.42", "1.17", "70", "20"]
