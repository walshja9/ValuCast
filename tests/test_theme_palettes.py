import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TOKEN_PAIRS = {
    "bg": ("f4f5f8", "0a1220"), "surface": ("ffffff", "101b2e"),
    "raise": ("e6e9f0", "18263d"), "line": ("d5dae4", "22324c"),
    "line-strong": ("8f99aa", "42557a"), "ink": ("0e1a30", "eef1f7"),
    "muted": ("566378", "8c9ab3"), "accent-ink": ("ffffff", "0a1220"),
    "brand": ("c0222f", "ff6b6b"), "hot": ("c8323a", "f0565c"),
    "cold": ("2f6fc0", "5b9cf0"), "mid": ("6d7781", "8b95a3"),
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
    assert {key: pairs[key] for key in TOKEN_PAIRS} == TOKEN_PAIRS
    for index in (0, 1):
        colors = {key: pair[index] for key, pair in pairs.items()}
        for surface in ("bg", "surface", "raise"):
            for ink in ("ink", "muted"):
                assert contrast(colors[ink], colors[surface]) >= 4.5
            assert contrast(colors["c-border-strong"], colors[surface]) >= 3
            for end in ("cold", "hot"):
                assert contrast(colors["ink"], mix(colors[end], colors[surface], .42)) >= 4.5
        assert contrast(colors["accent-ink"], colors["ink"]) >= 4.5
        for end in ("cold", "hot"):
            for step in range(51):
                assert contrast(colors["pct-ink"], mix(colors[end], colors["mid"], step/50)) >= 4.5
    for token in ("c-blue", "c-clay", "c-positive", "c-amber"):
        assert f"--{token}: var(--ink);" in css
    assert "--c-signal: var(--accent);" in css and "--accent: var(--ink);" in css


def test_base_menu_appearance_controls():
    from flask import Flask, render_template

    app = Flask(__name__, template_folder=str(ROOT / "templates"))

    @app.get("/")
    def base():
        return render_template("base.html")

    response = app.test_client().get("/")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'data-vc-theme="night"' in html
    menu = re.search(r'<div class="site-nav-research-menu">(.*?)</details>', html, re.S)[1]
    assert html.count('id="vc-theme-toggle"') == menu.count('id="vc-theme-toggle"') == 1
    assert 'type="radio"' not in menu

def test_team_marks_and_headshots_share_the_switch():
    from flask import render_template_string
    from app import app
    from web.mlb_images import TEAM_COLORS, TEAM_NAMES, headshot_id, team_info

    assert len(TEAM_COLORS) == 30 and TEAM_COLORS.keys() == TEAM_NAMES.keys()
    for team, color in TEAM_COLORS.items():
        assert team_info(team)["id"]
        assert min(contrast(color[1:], bg) for bg in ("0a1220", "ffffff")) >= 3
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
            head, logo = probe.rows
            assert head["alt"] == "Junior Caminero" and "/691406/" in head["src"]
            assert logo["alt"] == "" and logo["src"].endswith("/139.svg")
            assert all(img["loading"] == "lazy" and img["width"] and img["height"] for img in probe.rows)
        else:
            assert not probe.rows and "https:" not in html
