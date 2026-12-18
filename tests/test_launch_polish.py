import re
import sys
import unittest
from pathlib import Path
from bs4 import BeautifulSoup
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import app as app_module
from app import app


class TestLaunchPolish(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        app.config["TESTING"] = True

    def html(self, path):
        return self.client.get(path).data.decode("utf-8")

    def test_positioning_message_metadata_nav_board_and_footer_are_aligned(self):
        html = self.html("/prospects")

        self.assertIn(
            "<title>VC Scout · ValuCast</title>" if app_module.SCOUT_MANIFEST else "<title>Prospect Rankings | ValuCast</title>",
            html,
        )
        description = "Explore VC Scout prospect grades, full-time and impact season odds, minor league records and player comparisons."
        self.assertIn('<link rel="canonical" href="https://valucast.app/prospects">', html)
        self.assertIn(f'<meta name="description" content="{description}">', html)
        self.assertIn(f'<meta property="og:description" content="{description}">', html)
        self.assertIn(f'<meta name="twitter:description" content="{description}">', html)

        if app_module.SCOUT_MANIFEST:
            page = BeautifulSoup(html, "html.parser")
            self.assertEqual([h.get_text(strip=True) for h in page.find_all("h1")], ["VC Scout Prospect Rankings"])
            self.assertTrue(page.select_one('.scout-rank-guide'))
            self.assertEqual(
                [r.parent.get_text(strip=True) for r in page.select('#league-setup input[type=radio][name=rank_by]')],
                ["VC Scout", "Fantasy"],
            )
        else:
            heading = re.search(r'<header id="prospect-list-heading"[^>]*>(.*?)</header>', html, re.S).group(1)
            self.assertEqual(html.count("<h1>Prospects</h1>"), 1)
            self.assertIn('<div class="prospect-lists" role="group" aria-label="Prospect list">', heading)
            self.assertIn('>Scout list</button>', heading)
            self.assertIn('>Fantasy list (5×5)</button>', heading)
            self.assertIn('<dt>VC Scout Rank</dt>', heading)
            self.assertIn('<dt>Dynasty Prospect Rank (5×5)</dt>', heading)
            toolbar = re.search(r'<div id="rank-toolbar" class="game-toolbar">(.*?)</div>', html, re.S).group(1)
            self.assertIn('id="secondary-board-date"', toolbar)
        self.assertNotIn('aria-label="Prospect tools"', html)

        nav = re.search(r'<nav class="site-nav".*?</nav>', html, re.S).group(0)
        for marker in (
            'href="/dynasty" class="site-nav-link">Dynasty</a>',
            'href="/prospects" class="site-nav-link" aria-current="page">Prospects</a>',
            'href="/redraft" class="site-nav-link">Redraft</a>',
            'href="/methodology">Methodology</a>',
        ):
            self.assertIn(marker, nav)
        menu = re.search(r'<details class="site-nav-research[^"]*">.*?</details>', nav, re.S).group(0)
        self.assertRegex(menu, r'<summary>\s*<span class="vc-menu-label">Menu</span>\s*<span class="vc-wide-label">More</span>\s*</summary>')
        self.assertIn('href="/methodology"', menu)
        self.assertIn('id="vc-theme-toggle"', menu)
        for old_label in (">Board</a>", ">The Archives</a>", ">Gaps</a>", ">Backfields</a>"):
            self.assertNotIn(old_label, nav)

        self.assertNotIn(
            "Independent prospect evaluation, league-aware value, current evidence, "
            "and actionable signals.",
            html,
        )
        if app_module.SCOUT_MANIFEST:
            guide = page.select_one(".scout-rank-guide").get_text(" ", strip=True)
            self.assertIn("VC Scout rank", guide)
            self.assertIn("Fantasy prospect rank", guide)
        else:
            self.assertIn(
                "VC Scout rank orders prospects by our assessment of their MLB potential. "
                "Dynasty Prospect Rank (5×5) orders the same players by long-term fantasy value.",
                html,
            )
        if app_module.SCOUT_MANIFEST:
            self.assertIn("VC Scout · Through the", page.select_one(".footer-data").get_text(" ", strip=True))
        else:
            self.assertIn("Board source: ValuCast public snapshot", html)
        self.assertIn('href="/methodology">How ValuCast works</a>', html)
        self.assertNotIn('href="/receipts"', html)

        css = self.html("/static/board.css")
        heading_rules = re.findall(r"\.game-toolbar h1\s*\{([^}]*)\}", css)
        self.assertTrue(heading_rules)
        self.assertTrue(all("min-height:" not in rules for rules in heading_rules))

    def test_share_graphic_positioning_preserves_named_products(self):
        import inspect
        import app as app_module

        default = inspect.signature(app_module._graphic_header).parameters["tagline"].default
        self.assertIsNone(default)

        for renderer in (app_module._buys_share_card_png, app_module._buys_hold_share_card_png):
            self.assertIn('tagline="Ahead of the Curve"', inspect.getsource(renderer))

    def test_share_graphic_body_font_keeps_visible_word_gaps(self):
        import app as app_module

        font = app_module._graphic_font(22)
        gap = font.getlength("A A") - font.getlength("AA")

        self.assertEqual(font.getname()[0], "Public Sans Graphics")
        self.assertGreaterEqual(gap, .20 * font.size)
        self.assertAlmostEqual(gap, font.getlength(" "), delta=.5)

    def test_welcome_strip_only_renders_on_redraft(self):
        html = self.html("/redraft")
        self.assertIn('id="welcome-strip"', html)
        self.assertIn("Values for your league — not someone else's.", html)
        self.assertIn(
            "Set your categories, weights, and roster rules — every number re-scores. "
            "Our validation is public, including what didn't work.",
            html,
        )
        self.assertIn("Customize your league", html)
        self.assertIn("How ValuCast works →", html)

        for path in ("/", "/dynasty", "/prospects", "/methodology"):
            self.assertNotIn('id="welcome-strip"', self.html(path))

    def test_welcome_dismissal_uses_throw_safe_storage(self):
        html = self.html("/redraft")
        self.assertIn("vc_welcome_dismissed", html)
        self.assertIn("try { storage = window.localStorage; } catch (e) {}", html)
        self.assertIn("storage.setItem('vc_welcome_dismissed', '1')", html)
        self.assertIn("welcome-strip-hidden", html)
        self.assertIn('aria-label="Dismiss"', html)
        self.assertIn("if (panel && panel.classList.contains('collapsed')) toggleSetup();", html)
        self.assertIn("panel.scrollIntoView", html)

    def test_redraft_mobile_disclosure_contains_secondary_controls(self):
        # The in-house source choice is paused between seasons; make it current explicitly.
        with patch.object(app_module, "_inhouse_source_current", return_value=True):
            html = self.html("/redraft")
        self.assertIn(
            '<button type="button" id="board-filter" class="toolbar-filters-btn" aria-expanded="false" '
            'aria-controls="toolbar-secondary" onclick="toggleToolbarFilters(this)">'
            "Filter</button>",
            html,
        )
        self.assertIn("function toggleToolbarFilters(btn)", html)
        self.assertIn("btn.setAttribute('aria-expanded', panel.classList.contains('open'))", html)

        form = html[html.index('<form id="league-setup"'):html.index("</form>")]
        secondary = re.search(r'<div id="toolbar-secondary" class="toolbar-secondary">(.*?)</details>\s*</div>', form, re.S).group(1)
        for marker in ('name="source"', 'name="display"', "Export CSV", "Share graphic"):
            self.assertIn(marker, secondary)
        primary = form[:form.index('<div id="toolbar-secondary"')]
        for marker in ('name="pool"', 'name="position"', 'class="board-league"', 'aria-controls="setup-panel"'):
            self.assertIn(marker, primary)
        self.assertIn('id="setup-panel" class="setup-panel collapsed', form)

    def test_mobile_disclosure_renders_on_all_board_horizons(self):
        for path in ("/", "/?mode=dd_dynasty", "/?mode=prospects", "/prospects"):
            with self.subTest(path=path):
                page = BeautifulSoup(self.html(path), "html.parser")
                button = page.select_one('button#board-filter[aria-controls="toolbar-secondary"]')
                self.assertIsNotNone(button)
                self.assertEqual(button.get("aria-expanded"), "false")
                self.assertIn(button.get_text(strip=True), ("Filter", "Filters"))
                self.assertIsNotNone(page.select_one("#toolbar-secondary"))

    def test_secondary_board_filter_disclosure_at_phone_and_desktop_widths(self):
        css = self.html("/static/board.css")
        self.assertRegex(css, r"#league-setup #toolbar-secondary:not\(\.open\) \{ display: none;")
        self.assertRegex(css, r"#league-setup #toolbar-secondary\.open \{ display: flex;")
        self.assertRegex(css, r"\.game-toolbar \.toolbar-filters-btn \{\s*display: inline-flex;")
        self.assertIn("@media (max-width: 640px)", css)

    def test_dynasty_rankings_replace_url_keeps_league_settings(self):
        response = self.client.get(
            "/rankings?mode=dd_dynasty&pool=mlb&teams=14&budget=320"
        )
        url = response.headers.get("HX-Replace-Url", "")
        self.assertIn("universe=mlb", url)
        self.assertNotIn("pool=mlb", url)
        self.assertIn("teams=14", url)
        self.assertIn("budget=320", url)

    def test_prospect_rankings_replace_url_keeps_cutoff_setting(self):
        response = self.client.get("/rankings?mode=prospects&pslots=8",
                                   headers={"HX-Request": "true", "HX-Target": "rankings-container"})
        self.assertIn("pslots=8", response.headers.get("HX-Replace-Url", ""))

    def test_hostile_pool_param_falls_back_cleanly(self):
        for path in ("/?pool=garbage", "/?pool=garbage&mode=roto"):
            self.assertEqual(self.client.get(path).status_code, 200)

    def test_customize_and_methodology_link_are_promoted(self):
        # 7/14 declutter: the toolbar "How it works" link is gone on ALL
        # horizons — Methodology stays reachable via site-nav + welcome strip.
        for path in ("/", "/?mode=dd_dynasty"):
            html = self.html(path)
            self.assertIn('class="customize-toggle primary-action"', html)
            self.assertNotIn('class="toolbar-how-link"', html)
            self.assertIn('href="/methodology">Methodology</a>', html)

        prospects = self.html("/?mode=prospects")
        self.assertNotIn('class="customize-toggle primary-action"', prospects)
        self.assertNotIn('class="toolbar-how-link"', prospects)

    def test_empty_category_cells_keep_their_label_and_border(self):
        html = self.html("/dynasty?pool=pitcher")
        self.assertIn('data-sort-field="stat-ERA"', html)
        self.assertIn('data-sort-field="stat-WHIP"', html)
        self.assertNotIn('data-sort-field="stat-HR"', html)
        css = self.html("/static/board.css")
        self.assertRegex(css, r'tr\.player-row > td\s*\{[^}]*border-bottom: 1px solid var\(--line\)')
        self.assertNotRegex(css, r"\.col-cat\.na\s*\{[^}]*\bopacity\s*:")

    def test_mobile_cards_surface_compact_stat_strip(self):
        # The hitter strip follows the league: AVG in 5x5, OPS when the league scores it.
        for query, categories in (('pool=hitter', ('HR','SB','AVG')), ('pool=hitter&preset=7x7_ops', ('HR','SB','OPS')),
                                  ('pool=pitcher', ('K','ERA','WHIP'))):
            html = self.html('/dynasty?' + query)
            rows = re.findall(r'<tr class="player-row.*?</tr>', html, re.S)
            row = next(row for row in rows if 'class="two-way-label"' not in row)
            strip = re.search(r'<span class="phone-stats">(.*?)</span>', row, re.S).group(1)
            self.assertEqual(re.findall(r'</b> ([A-Z]+)', strip), list(categories))
            self.assertEqual(strip.count('<b>'), 3)
        css = self.html("/static/board.css")
        self.assertIn('.phone-meta,.phone-stats) { display: none; }', css)
        self.assertIn('.phone-meta,.phone-stats) { display: block; }', css)

    def test_small_phone_breakpoint_tightens_dense_surfaces(self):
        css = self.html("/static/style.css")
        self.assertIn("@media (max-width: 400px)", css)
        self.assertIn(".buys-row {", css)
        self.assertIn("grid-template-columns: 1.25rem 30px minmax(0, 1fr) 44px;", css)
        self.assertIn(".scouting-proof-strip", css)
        self.assertIn("grid-template-columns: repeat(2, minmax(0, 1fr));", css)
        self.assertIn(".value-map-shell", css)
        self.assertIn("height: 58vh;", css)


if __name__ == "__main__":
    unittest.main()
