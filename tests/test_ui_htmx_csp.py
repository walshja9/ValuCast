"""Browser regression for CSP-safe board triggers."""
import threading
import unittest

try:
    from playwright.sync_api import sync_playwright
    _HAVE_PLAYWRIGHT = True
except Exception:  # noqa: BLE001 - optional browser dependency
    _HAVE_PLAYWRIGHT = False


@unittest.skipUnless(_HAVE_PLAYWRIGHT, "playwright not installed")
class TestHtmxCsp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app import app
        from werkzeug.serving import make_server

        cls.server = make_server("127.0.0.1", 0, app, threaded=True)
        cls.port = cls.server.server_port
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    @staticmethod
    def serve_test_images(page):
        # Exercise the real CSP and image elements without depending on MLB's network.
        page.route("https://*.mlbstatic.com/**", lambda route: route.fulfill(
            content_type="image/svg+xml", body='<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20"/>'))

    def test_league_url_change_is_csp_clean_and_does_not_refresh_rankings(self):
        with sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch()
            except Exception as exc:  # noqa: BLE001 - optional browser binary
                self.skipTest(f"playwright browser unavailable: {exc}")
            try:
                page = browser.new_page()
                self.serve_test_images(page)
                console_errors = []
                rankings_requests = []
                page.on(
                    "console",
                    lambda message: console_errors.append(message.text)
                    if message.type == "error" else None,
                )
                page.on(
                    "request",
                    lambda request: rankings_requests.append(request.url)
                    if "/rankings" in request.url else None,
                )

                page.goto(
                    f"http://127.0.0.1:{self.port}/?mode=dd_dynasty",
                    wait_until="networkidle",
                )
                page.get_by_role("button", name="Filter", exact=True).click()
                page.get_by_role("button", name="Customize", exact=True).click()
                league_url = page.locator("#league-url-input")
                league_url.fill("https://www.fantrax.com/fantasy/league/test/home")
                league_url.blur()
                page.wait_for_timeout(500)

                self.assertEqual(console_errors, [])
                self.assertEqual(rankings_requests, [])
            finally:
                browser.close()

    def test_comparison_keyboard_lifecycle(self):
        with sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch()
            except Exception as exc:  # Same optional browser dependency as the CSP check.
                self.skipTest(f"playwright browser unavailable: {exc}")
            try:
                for path in ("/dynasty", "/prospects", "/redraft"):
                    with self.subTest(path=path):
                        page = browser.new_page(viewport={"width": 390, "height": 844})
                        self.serve_test_images(page)
                        page.goto(f"http://127.0.0.1:{self.port}{path}", wait_until="networkidle")
                        if path == "/dynasty":
                            self.check_card_keys(page)
                        self.check_comparison_keys(page)
                        page.close()
            finally:
                browser.close()

    def check_card_keys(self, page):
        from playwright.sync_api import expect

        row = page.locator("tr.player-row:has(.watch-toggle)").first
        link = row.locator(".player-name-link").get_attribute("href")
        toggle = row.locator(".detail-toggle")
        toggle.press("Space")
        card = page.locator("tr.detail-row .night-game-card").first
        watch = card.locator(".card-watch")
        watch.press("Space")
        expect(watch).to_have_attribute("aria-pressed", "true")
        expect(row.locator(".watch-toggle")).to_have_attribute("aria-pressed", "true")
        card.locator(".card-compare").press("Space")
        expect(page.locator("#search-input")).to_be_focused()
        expect(row.locator(".compare-cb")).to_have_attribute("aria-pressed", "true")
        toggle.press("Enter")
        expect(card).to_be_hidden()
        toggle.press("Enter")
        expect(card.locator(".card-compare")).to_have_attribute("aria-pressed", "true")
        watch.press("Space")
        expect(row.locator(".watch-toggle")).to_have_attribute("aria-pressed", "false")

        page.goto(f"http://127.0.0.1:{self.port}{link}")
        page.locator(".card-compare").press("Enter")
        expect(page.locator("#search-input")).to_be_focused()
        expect(row.locator(".compare-cb")).to_have_attribute("aria-pressed", "true")
        page.locator("#compare-bar .btn-clear").press("Space")
        expect(row.locator(".compare-cb")).to_have_attribute("aria-pressed", "false")
        expect(page.locator(".site-nav-research > summary")).to_be_focused()

    def check_comparison_keys(self, page):
        from playwright.sync_api import expect

        discovery = page.locator(".site-nav-research > summary")
        discovery.press("Enter")
        page.get_by_role("button", name="Compare players").press("Enter")
        options = page.locator("tr.player-row .compare-cb")
        options.nth(0).press("Space")
        options.nth(1).press("Space")
        submit = page.locator("#compare-btn")
        pending = []
        page.route("**/compare?*", lambda route: pending.append(route))
        with page.expect_request(lambda req: "/compare?" in req.url):
            submit.press("Enter")
        dialog = page.get_by_role("dialog", name="Player Comparison")
        close = dialog.get_by_role("button", name="Close player comparison")
        expect(close).to_be_focused()
        expect(dialog.get_by_text("Loading comparison…")).to_be_visible()
        mark = dialog.locator("#compare-content .compare-loading svg")
        expect(mark).to_be_visible()
        expect(mark).to_have_attribute("aria-hidden", "true")
        page.emulate_media(reduced_motion="no-preference")
        self.assertTrue(mark.evaluate("svg => svg.getAnimations({subtree:true}).length > 0"))
        page.emulate_media(reduced_motion="reduce")
        self.assertEqual(mark.evaluate("svg => svg.getAnimations({subtree:true}).length"), 0)
        expect(mark).to_have_css("opacity", "1")
        expect(mark.locator("g > path").first).to_have_css("stroke-dashoffset", "0px")
        # An unfinished request must not reopen a cancelled comparison.
        with page.expect_event("requestfailed", predicate=lambda req: "/compare?" in req.url):
            close.press("Escape")
        expect(dialog).not_to_be_visible()
        expect(submit).to_be_focused()

        # Release Playwright's deliberately held network route after the
        # browser has already reported that the app cancelled the request.
        pending.pop().abort()
        page.unroute("**/compare?*")
        discovery.press("Enter")
        page.get_by_role("button", name="Compare players").press("Enter")
        expect(dialog.locator(".compare-result")).to_be_visible()
        expect(mark).to_have_count(0)
        expect(close).to_be_focused()
        page.keyboard.press("Tab")
        self.assertFalse(page.locator("#compare-bar").evaluate("bar => bar.contains(document.activeElement)"))
        close.press("Enter")
        expect(dialog).not_to_be_visible()
        expect(discovery).to_be_focused()

        # A failed request remains dismissible if its opener is removed.
        page.route("**/compare?*", lambda route: route.fulfill(status=500, body=""))
        submit.press("Enter")
        expect(dialog.get_by_text("Could not load the comparison.", exact=False)).to_be_visible()
        expect(mark).to_have_count(0)
        submit.evaluate("button => button.remove()")
        close.press("Escape")
        expect(discovery).to_be_focused()


if __name__ == "__main__":
    unittest.main()
