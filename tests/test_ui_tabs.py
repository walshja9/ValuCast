import re
import sys
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
from app import app, _horizon_of


class TestHorizonHelper(unittest.TestCase):
    def test_redraft_modes_map_to_redraft(self):
        for m in ("categories", "roto", "points"):
            self.assertEqual(_horizon_of(m), "redraft")

    def test_dynasty_and_prospects(self):
        self.assertEqual(_horizon_of("dd_dynasty"), "dynasty")
        self.assertEqual(_horizon_of("prospects"), "prospects")


class TestTabMarkup(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_horizon_tabs_are_links(self):
        for path, active in (("/", "/dynasty"), ("/prospects", "/prospects"), ("/redraft", "/redraft")):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                html = response.get_data(as_text=True)
                nav = re.search(r'<nav class="site-nav"[^>]*>(.*?)</nav>', html, re.S).group(1)
                for href in ("/dynasty", "/prospects", "/redraft"):
                    self.assertIn(f'href="{href}"', nav)
                self.assertRegex(nav, rf'href="{active}"[^>]*aria-current="page"')
                self.assertNotIn('href="/trade', nav)
                self.assertNotIn('href="/methodology/historical-calls', nav)
                self.assertEqual(nav.count('aria-current="page"'), 1)
                self.assertNotIn('<nav class="horizon-tabs"', html)

    def test_redraft_scoring_picker_preserves_every_mode_on_refresh(self):
        for mode in ("categories", "roto", "points"):
            with self.subTest(mode=mode):
                html = self.client.get("/redraft", query_string={"mode": mode}).get_data(as_text=True)
                form = re.search(r'<form id="league-setup"(.*?)</form>', html, re.S).group(1)
                self.assertIn('hx-get="/rankings"', form)
                picker = re.search(r'<select name="mode"[^>]*>(.*?)</select>', form, re.S).group(1)
                self.assertEqual(re.findall(r'<option value="([^"]+)"', picker), ["categories", "roto", "points"])
                self.assertEqual(re.findall(r'<option value="([^"]+)" selected>', picker), [mode])
                response = self.client.get("/rankings", query_string={"mode": mode, "position": "SP"})
                self.assertEqual(response.status_code, 200)
                url = urlsplit(response.headers["HX-Replace-Url"])
                self.assertEqual(url.path, "/redraft")
                query = parse_qs(url.query)
                self.assertEqual(query.get("mode", ["categories"]), [mode])
                self.assertEqual(query["position"], ["SP"])

    def test_no_redraft_scoring_picker_on_dynasty(self):
        html = self.client.get("/?mode=dd_dynasty").get_data(as_text=True)
        self.assertNotIn('<select name="mode"', html)
        self.assertIn('type="hidden" name="mode" value="dd_dynasty"', html)

    def test_redraft_tab_targets_categories(self):
        html = self.client.get("/?mode=dd_dynasty").data.decode("utf-8")
        self.assertRegex(html, r'href="/redraft"[^>]*>\s*Redraft')
        redraft = self.client.get("/redraft").get_data(as_text=True)
        picker = re.search(r'<select name="mode"[^>]*>(.*?)</select>', redraft, re.S).group(1)
        self.assertEqual(re.findall(r'<option value="([^"]+)" selected>', picker), ["categories"])


class TestModeCarriedByForm(unittest.TestCase):
    """Non-redraft horizons have no Redraft scoring picker, so the form must carry mode in a
    hidden input — otherwise htmx detail/rankings/export requests drop it and the
    server silently serves the redraft board (live bug found 2026-06-10)."""

    def setUp(self):
        self.client = app.test_client()

    def test_dynasty_form_carries_mode(self):
        html = self.client.get("/?mode=dd_dynasty").data.decode("utf-8")
        self.assertIn('type="hidden" name="mode" value="dd_dynasty"', html)

    def test_prospects_form_carries_mode(self):
        html = self.client.get("/?mode=prospects").data.decode("utf-8")
        self.assertIn('type="hidden" name="mode" value="prospects"', html)

    def test_redraft_form_has_no_hidden_mode(self):
        html = self.client.get("/redraft").data.decode("utf-8")
        self.assertNotIn('type="hidden" name="mode"', html)

    def test_rankings_with_mode_returns_dynasty_table(self):
        html = self.client.get("/rankings?mode=dd_dynasty&position=&search=").data.decode("utf-8")
        self.assertIn("dynasty-rankings", html)  # the dynasty table, not redraft
        self.assertIn("col-dollar", html)


if __name__ == "__main__":
    unittest.main()
