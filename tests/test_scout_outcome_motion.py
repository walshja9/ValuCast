"""Scout outlook and shared theme motion respect the selected movement preference."""
from pathlib import Path
import sys

import pytest


@pytest.fixture
def motion_browser():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(channel="msedge" if sys.platform == "win32" else None)
        except playwright.Error as error:
            pytest.skip(f"Chromium unavailable: {error}")
        yield browser
        browser.close()


def test_outlook_ball_tracks_the_painted_end_and_reduced_motion_is_static(motion_browser):
    css = Path(__file__).resolve().parents[1] / "web/scout_rehearsal_assets/scout-card.css"
    page = motion_browser.new_page(reduced_motion="no-preference")
    rows = "".join(f'<li><div class="outcome-line" style="--probability:{p}%">'
                   f'<meter min="0" max="100" value="{p}"></meter><svg class="outcome-ball"></svg></div></li>'
                   for p in (68, 26, 6, 0))
    page.set_content(f'<article class="scout-detail scout-report"><ul class="odds">{rows}</ul></article>')
    page.add_style_tag(path=css)
    sample = """t => {
      const card=document.querySelector('article');
      for(const a of card.getAnimations({subtree:true})){a.pause();a.currentTime=t;}
      return [...card.querySelectorAll('meter')].map(m=>{
        const r=m.getBoundingClientRect(), b=m.nextElementSibling.getBoundingClientRect();
        return [r.left+r.width*m.value/m.max, b.left+b.width/2];
      });
    }"""
    for t in (0, 125, 200, 325, 500):
        for painted, ball in page.evaluate(sample, t):
            assert ball == pytest.approx(painted, abs=1), t
    page.emulate_media(reduced_motion="reduce")
    assert page.evaluate("document.getAnimations().length")==0
    for painted, ball in page.evaluate(sample, 0):
        assert ball == pytest.approx(painted, abs=1)
    page.close()


@pytest.mark.parametrize("preference,expected", [("no-preference",1),("reduce",0)])
def test_day_night_switch_covers_one_transition_and_keeps_keyboard_focus(motion_browser, preference, expected):
    root = Path(__file__).resolve().parents[1]
    head = (root / "templates/partials/_theme_head.html").read_text(encoding="utf-8")
    css = (root / "static/site-theme.css").read_text(encoding="utf-8")
    doc = (f'<!doctype html><style>{css}</style>{head}<div class="vc-appearance" hidden>'
           '<button id="vc-theme-toggle">Day mode</button></div>')
    page = motion_browser.new_page(reduced_motion=preference,color_scheme="light")
    page.add_init_script("""window.fadeCalls=0;
        if(document.startViewTransition) {
            const original=document.startViewTransition.bind(document);
            document.startViewTransition=fn=>{window.fadeCalls++;return original(fn);};
        }""")
    page.route("http://localhost/motion",lambda route: route.fulfill(body=doc,content_type="text/html"))
    page.goto("http://localhost/motion")
    assert page.evaluate("document.documentElement.dataset.vcTheme")== "day"
    page.locator("button").focus()
    page.keyboard.press("Enter")
    page.wait_for_function("document.documentElement.dataset.vcTheme==='night' && !('vcThemeFade' in document.documentElement.dataset)")
    supports=page.evaluate("Boolean(document.startViewTransition)")
    assert page.evaluate("fadeCalls")== (expected if supports else 0)
    assert page.locator("button").get_attribute("aria-pressed")=="false"
    assert page.evaluate("document.activeElement.id")=="vc-theme-toggle"
    page.close()
