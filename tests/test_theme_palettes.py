import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TOKEN_PAIRS = {
    "bg": ("f4f2eb", "1a2426"), "surface": ("fbfaf6", "222f32"),
    "raise": ("ffffff", "2b3b3f"), "line": ("e2dfd3", "34454a"),
    "line-strong": ("7f8a86", "7a8b8e"), "ink": ("1a2426", "e8ece6"),
    "muted": ("546064", "a2b0b0"), "accent-ink": ("ffffff", "0f1f18"),
    "brand": ("c8323a", "e94f54"), "hot": ("853800", "f28a4a"),
    "cold": ("0b5fa5", "79b2e7"), "mid": ("636e72", "a2adb0"),
    "accent-green": ("1e6b4a", "5fbf8f"), "accent-soft": ("e0eee5", "21382f"),
    "accent-green-hover": ("165538", "7bd0a4"),
    "callup-fill": ("1f3a64", "d4e3f8"), "callup-ink": ("ffffff", "0e1b30"),
    "young-fg": ("873482", "e8bbd3"), "young-edge": ("a8559f", "be86a4"),
    "young-soft": ("f8ebf6", "3a2437"),
    "rank-tile": ("1e6b4a", "5fbf8f"), "rank-tile-ink": ("fbfaf6", "0f1f18"),
    "bar-track": ("c2d1c7", "3a4d52"), "focus": ("1a2426", "f2f0e8"),
    "grade-ball-fill": ("ffffff", "ffffff"), "grade-ball-ring": ("1e6b4a", "0f1f18"),
    "pct-ink": ("ffffff", "0b0f14"),
}


def luminance(rgb):
    channels = (int(rgb[i:i + 2], 16) / 255 for i in (0, 2, 4))
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return sum(c * weight for c, weight in zip(linear, (0.2126, 0.7152, 0.0722)))


def contrast(ink, surface):
    low, high = sorted((luminance(ink), luminance(surface)))
    return (high + 0.05) / (low + 0.05)


def mix(a, b, amount):
    return "".join(f"{round(int(a[i:i+2], 16)*amount + int(b[i:i+2], 16)*(1-amount)):02x}"
                   for i in (0, 2, 4))


def test_night_game_tokens_and_contrast():
    css = (ROOT / "static/site-theme.css").read_text(encoding="utf-8")
    pairs = {k: (day, night) for k, day, night in re.findall(
        r"--([\w-]+): light-dark\(#([0-9a-f]{6}), #([0-9a-f]{6})\);", css)}
    for name, target in re.findall(r"--([\w-]+): var\(--([\w-]+)\);", css):
        if target in pairs:
            pairs[name] = pairs[target]
    assert {key: pairs[key] for key in TOKEN_PAIRS} == TOKEN_PAIRS
    for index in (0, 1):
        colors = {key: pair[index] for key, pair in pairs.items()}
        for surface in ("bg", "surface", "raise"):
            for ink in ("ink", "muted"):
                assert contrast(colors[ink], colors[surface]) >= 4.5
            assert contrast(colors["c-border-strong"], colors[surface]) >= 3
            for end in ("cold", "hot"):
                assert contrast(colors["ink"], mix(colors[end], colors[surface], .42)) >= 4.5
        assert contrast(colors["accent-ink"], colors["accent-green"]) >= 4.5
        assert contrast(colors["callup-ink"], colors["callup-fill"]) >= 4.5
        assert contrast(colors["young-fg"], colors["young-soft"]) >= 4.5
        for surface in ("bg", "surface", "raise", "accent-soft"):
            assert contrast(colors["callup-fill"], colors[surface]) >= 3
            assert contrast(colors["young-edge"], colors[surface]) >= 3
        assert contrast(colors["young-edge"], colors["young-soft"]) >= 3
        assert contrast(colors["rank-tile-ink"], colors["rank-tile"]) >= 4.5
        assert contrast(colors["rank-tile-sub"], colors["rank-tile"]) >= 4.5
        assert contrast(colors["accent-green"], colors["bar-track"]) >= 3
        assert contrast(colors["grade-ball-ring"], colors["grade-ball-fill"]) >= 3
        for surface in ("bg", "surface", "raise", "accent-soft"):
            assert contrast(colors["focus"], colors[surface]) >= 3
            assert contrast(colors["accent-green"], colors[surface]) >= 4.5
        for end in ("cold", "hot"):
            for step in range(51):
                assert contrast(colors["pct-ink"], mix(colors[end], colors["mid"], step/50)) >= 4.5
    for token in ("c-clay", "c-positive", "c-amber"):
        assert f"--{token}: var(--ink);" in css
    assert "--c-signal: var(--accent);" in css and "--accent: var(--accent-green);" in css
    assert "--c-blue: var(--accent-green);" in css


def test_share_percentile_baseballs_use_the_day_scale():
    from PIL import Image
    from app import _GRAPHIC_PALETTE, _share_bubble_row
    from web.statcast_store import percentile_color

    background = _GRAPHIC_PALETTE["card"]
    ink = _GRAPHIC_PALETTE["text"]
    track = _GRAPHIC_PALETTE["track"]
    day_scale = tuple(_GRAPHIC_PALETTE[key] for key in ("cold", "mid", "hot"))
    with Image.open(ROOT / "static/brand/grade-ball-32.png") as ball:
        for pct, positional in ((0, False), (34, False), (50, False), (100, False), (100, True)):
            image = Image.new("RGB", (1080, 80), background)
            raw_value = "93.5 mph (estimated)" if positional else "93.5 mph"
            _share_bubble_row(image, 40, "Velocity", pct, raw_value, positional=positional)
            start, end = 335, 745
            center = start + round((end - start) * pct / 100)
            tone = day_scale[1] if positional else bytes.fromhex(percentile_color(pct, day_scale)[1:])
            # Compare all opaque pixels to the original unnumbered two-seam artwork.
            crop = image.crop((center - 16, 24, center + 16, 56))
            for y in range(ball.height):
                for x in range(ball.width):
                    r, g, b, alpha = ball.getpixel((x, y))
                    if alpha == 255:
                        assert crop.getpixel((x, y)) == (r, g, b)
            if pct > 0:
                assert image.getpixel((start + 2, 40)) == tuple(tone)
            if pct < 100:
                assert image.getpixel((end - 2, 40)) == track
            gutter = image.crop((end + 17, 4, 781, 76))
            assert gutter.getcolors() == [(gutter.width * gutter.height, background)]
            number = image.crop((781, 12, 851, 68))
            assert ink in {color for _, color in number.getcolors(number.width * number.height)}
            separation = image.crop((850, 12, 855, 68))
            assert separation.getcolors() == [(separation.width * separation.height, background)]
            raw = image.crop((855, 12, 1030, 68))
            assert _GRAPHIC_PALETTE["muted"] in {color for _, color in raw.getcolors(raw.width * raw.height)}
            if pct in (0, 50, 100) and not positional:
                token = {0: "cold", 50: "mid", 100: "hot"}[pct]
                assert percentile_color(pct) == "#" + TOKEN_PAIRS[token][1]

    unranked = Image.new("RGB", (1080, 80), background)
    _share_bubble_row(unranked, 40, "Velocity", None, "93 mph")
    rail = unranked.crop((310, 12, 851, 69))
    colors = {color for _, color in rail.getcolors(rail.width * rail.height)}
    assert (255, 255, 255) not in colors and track not in colors and ink not in colors
    assert _GRAPHIC_PALETTE["muted"] in colors  # unranked label, with the raw value still separate


def test_dynasty_png_renders_the_percentile_row_on_the_player_card(monkeypatch):
    from io import BytesIO
    from types import SimpleNamespace
    from PIL import Image
    import app

    player = SimpleNamespace(name="Example Player", team="SEA", positions=("P",), age=22, is_prospect=False)
    monkeypatch.setattr(app, "_card_value_fields", lambda *args: {
        "read_text": "", "subtitle": "Dynasty value", "value": 42, "rank": 17,
    })
    context = {"statcast_groups": [{"metrics": [
        {"label": "FB Velo", "pct": 34, "display": "93.5 mph"},
    ]}]}
    with Image.open(BytesIO(app._dynasty_player_card_png(player, context))) as image:
        # Independent number and measurement on the first actual Statcast row.
        assert app._GRAPHIC_PALETTE["text"] in {v for _, v in image.crop((781, 452, 851, 508)).getcolors(3920)}
        assert app._GRAPHIC_PALETTE["muted"] in {v for _, v in image.crop((855, 452, 1030, 508)).getcolors(9800)}


def test_board_fonts_are_packaged_and_selected_by_the_shared_stylesheet():
    css = (ROOT / "static/style.css").read_text(encoding="utf8")
    for token, family, filename in (("body", "Public Sans", "PublicSans.woff2"),
                                    ("display", "Bricolage Grotesque", "BricolageGrotesque.woff2")):
        assert f'--font-{token}: "{family}",' in css
        assert f'url("fonts/{filename}")' in css
        assert (ROOT / "static/fonts" / filename).read_bytes()[:4] == b"wOF2"


def test_base_menu_appearance_controls():
    from flask import Flask, render_template

    app = Flask(__name__, template_folder=str(ROOT / "templates"))

    @app.get("/")
    def base():
        return render_template("base.html")

    response = app.test_client().get("/")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    from bs4 import BeautifulSoup
    head = BeautifulSoup(html, "html.parser").head
    first_script = head.find("script")
    assert "prefers-color-scheme" in first_script.get_text()
    assert "vc-dynasty-theme" in first_script.get_text()
    assert first_script.find_previous("link", rel="stylesheet") is None
    meta = head.select_one('meta[name="theme-color"]')
    assert meta["data-day"] == "#" + TOKEN_PAIRS["bg"][0]
    assert meta["data-night"] == "#" + TOKEN_PAIRS["bg"][1]
    assert meta in list(first_script.previous_siblings)
    menu = re.search(r'<div class="site-nav-research-menu">(.*?)</details>', html, re.S)[1]
    assert html.count('id="vc-theme-toggle"') == menu.count('id="vc-theme-toggle"') == 1
    assert 'type="radio"' not in menu


def test_scout_controls_use_the_site_theme():
    css = (ROOT / "web/scout_rehearsal_assets/scout.css").read_text(encoding="utf8")
    assert not re.search(r"color-scheme\s*:|#[a-f0-9]{3,8}\b|:\s*(white|black)\b", css, re.I)
    assert "var(--rank-tile)" in css and "var(--bar-track)" in css


def test_board_chip_outlines_and_callup_label_in_both_themes():
    import sys
    import pytest

    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(channel="msedge" if sys.platform == "win32" else None)
        except playwright.Error as error:
            pytest.skip(f"Chromium unavailable: {error}")
        page = browser.new_page()
        radios = '<label class="pool-btn"><input type="radio" %s><span>All</span></label>'
        chips = (radios % "") + (radios % "checked")
        page.set_content(f'<!doctype html><div class="game-toolbar"><fieldset class="board-pools">{chips}</fieldset>'
                         f'<fieldset class="board-positions">{chips}</fieldset></div>'
                         '<div class="scout-surface"><table class="scout-list-table data"><tr><td class="player">'
                         '<small class="callup-chip">Called up</small>'
                         '<small class="sample-risk-badge rank-context young-for-chip">Young for AA</small>'
                         '</td><td>AAA</td></tr></table></div>'
                         '<article class="scout-detail"><header class="page-title">'
                         '<span class="sample-risk-badge young-for-chip">Young for AA</span>'
                         '<span class="callup-chip">Called up</span></header>'
                         '<div class="rank-tile"><strong>#12</strong></div>'
                         '<div class="scout-grade-track"><div class="scout-grade-fill">'
                         '<svg class="scout-grade-ball"><circle fill="#fff" stroke="#1E6B4A"/></svg>'
                         '</div></div></article>')
        for path in (ROOT / "static/style.css", ROOT / "static/site-theme.css", ROOT / "static/board.css",
                     ROOT / "web/scout_rehearsal_assets/scout.css", ROOT / "web/scout_rehearsal_assets/scout-card.css"):
            page.add_style_tag(path=str(path))
        page.add_style_tag(content="* { transition: none !important; }")

        def color(node, prop):
            rgb = node.evaluate("(node, prop) => getComputedStyle(node)[prop]", prop)
            return "".join(f"{int(channel):02x}" for channel in re.fullmatch(r"rgb\((\d+), (\d+), (\d+)\)", rgb).groups())

        for index, theme in enumerate(("day", "night")):
            page.evaluate("theme => document.documentElement.dataset.vcTheme = theme", theme)
            surface = color(page.locator("body"), "backgroundColor")
            for chip in page.locator(".pool-btn span").all():
                assert contrast(color(chip, "borderTopColor"), surface) >= 3
            position = page.locator(".board-positions input:checked + span")
            assert contrast(color(position, "borderTopColor"), color(position, "backgroundColor")) >= 3
            pool = page.locator(".board-pools input:checked + span")
            assert contrast(color(pool, "backgroundColor"), surface) >= 3
            for chip in page.locator(".callup-chip").all():
                assert color(chip, "color") == TOKEN_PAIRS["callup-ink"][index]
                assert color(chip, "backgroundColor") == TOKEN_PAIRS["callup-fill"][index]
            for chip in page.locator(".young-for-chip").all():
                assert color(chip, "color") == TOKEN_PAIRS["young-fg"][index]
                assert color(chip, "borderTopColor") == TOKEN_PAIRS["young-edge"][index]
                assert color(chip, "backgroundColor") == TOKEN_PAIRS["young-soft"][index]
                assert chip.evaluate("e => getComputedStyle(e).borderTopWidth") == "1px"
            tile = page.locator(".rank-tile strong")
            assert color(tile, "backgroundColor") == TOKEN_PAIRS["rank-tile"][index]
            assert color(tile, "color") == TOKEN_PAIRS["rank-tile-ink"][index]
            assert color(page.locator(".scout-grade-fill"), "backgroundColor") == TOKEN_PAIRS["accent-green"][index]
            assert color(page.locator(".scout-grade-track"), "backgroundColor") == TOKEN_PAIRS["bar-track"][index]
            ball = page.locator(".scout-grade-ball circle")
            assert color(ball, "fill") == TOKEN_PAIRS["grade-ball-fill"][index]
            assert color(ball, "stroke") == TOKEN_PAIRS["grade-ball-ring"][index]
        # At phone widths each row becomes a grid. Hover should fill its gaps too.
        page.set_viewport_size({"width": 390, "height": 844})
        row = page.locator(".scout-list-table tbody tr")
        assert row.evaluate("e => getComputedStyle(e).display") == "grid"
        assert page.evaluate("matchMedia('(hover: hover)').matches")
        row.hover()
        assert color(row, "backgroundColor") == TOKEN_PAIRS["raise"][1]
        for cell in row.locator("td").all():
            assert cell.evaluate("e => getComputedStyle(e).backgroundColor") == "rgba(0, 0, 0, 0)"
        browser.close()

def test_team_marks_and_headshots_share_the_switch():
    from flask import render_template_string
    from app import app
    from web.mlb_images import TEAM_COLORS, TEAM_NAMES, headshot_id, team_info

    assert len(TEAM_COLORS) == 30 and TEAM_COLORS.keys() == TEAM_NAMES.keys()
    css = (ROOT / "static/site-theme.css").read_text(encoding="utf8")
    night_lift = int(re.search(r"--club-lift: (\d+)%;", css)[1]) / 100
    for team, color in TEAM_COLORS.items():
        assert team_info(team)["id"]
        for surface in ("bg", "surface", "raise"):
            day, night = TOKEN_PAIRS[surface]
            assert contrast(color[1:], day) >= 3
            assert contrast(mix("ffffff", color[1:], night_lift), night) >= 3
    assert team_info("TB") == team_info("TBR")
    assert team_info("FA")["id"] is None
    assert headshot_id("vc_mlb_691406_hitter") == "691406"
    assert headshot_id("vc_mlb_../abc_hitter") is None

    from unittest.mock import patch
    from html.parser import HTMLParser

    class Images(HTMLParser):
        def __init__(self):
            super().__init__()
            self.rows = []

        def handle_starttag(self, tag, attrs):
            if tag == "img":
                self.rows.append(dict(attrs))

    source = """{% from 'partials/_mlb_images.html' import headshot, team_logo with context %}
                {{ headshot('vc_mlb_691406_hitter', 'Junior Caminero') }}{{ team_logo('TB') }}"""
    for enabled in (False, True):
        with app.test_request_context(), patch.dict(app.config, MLB_IMAGES=enabled, MLB_HEADSHOTS=enabled):
            html = render_template_string(source, config={"scoring": "points"})
        probe = Images()
        probe.feed(html)
        assert ">JC<" in html
        assert team_info("TB")["color"] in html
        if enabled:
            head, day, night = probe.rows
            assert head["alt"] == "Junior Caminero" and "/691406/" in head["src"]
            assert day["class"] == "logo-day" and day["src"].endswith("/team-cap-on-light/139.svg")
            assert night["class"] == "logo-night" and night["src"].endswith("/team-cap-on-dark/139.svg")
            assert day["alt"] == night["alt"] == ""
            assert all(img["loading"] == "lazy" and img["width"] and img["height"] for img in probe.rows)
        else:
            assert not probe.rows and "https:" not in html
