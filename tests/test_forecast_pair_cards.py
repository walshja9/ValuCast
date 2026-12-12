"""Exercise the player card projection controls with invented lines only."""
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest
from jinja2 import Environment, FileSystemLoader


@pytest.fixture(scope="module")
def numbers():
    templates = Path(__file__).resolve().parents[1] / "templates"
    env = Environment(loader=FileSystemLoader(templates), autoescape=True)
    return env.get_template("partials/_card_numbers.html")


def render_pair(numbers, *, hp, steamer, role, args=None, actual=None, **options):
    card = numbers.make_module({
        "request": SimpleNamespace(args=args or {}),
        "projection_format": {"pcats": ["K", "SV", "ERA", "K_BB"], "cats": ["HR", "AVG"]},
        "strikeout_walk_ratio": lambda stats: stats["K"] / stats["BB"] if stats.get("BB") else None,
        "hp_tag": lambda pid, side: "Model baseline" if side == "hitting" else "",
        "forecast_note": lambda pid, side: f"Example {pid} <{side}>",
    })
    html = card.dynasty_forecasts(
        2027, role, hp, steamer, actual or {}, 2026, mlbam_id="demo", **options,
    )
    return ET.fromstring(html.strip())


@pytest.mark.parametrize(("args", "expected"), [
    ({}, "steamer"),
    ({"forecast": "steamer"}, "steamer"),
    ({"forecast": "hp"}, "valucast"),
    ({"source": "valucast"}, "steamer"),
    ({"forecast": "unknown"}, "steamer"),
])
def test_only_forecast_selects_the_initial_card_view(numbers, args, expected):
    card = render_pair(
        numbers, args=args, role="hitter", hp={"hitting": {"PA": 333}},
        steamer={"hitting": {"PA": 222}},
    )
    pair = card.find(".//*[@data-projection-source]")
    assert pair.get("data-projection-source") == expected
    buttons = pair.findall(".//button")
    assert [b.get("data-pick-feed") for b in buttons] == ["steamer", "valucast", "both"]
    for button in buttons:
        assert button.get("type") == "button"
        assert button.get("aria-pressed") == ("true" if button.get("data-pick-feed") == expected else "false")


def test_redraft_phone_and_desktop_keep_both_forecasts_and_actuals_distinct(numbers):
    card = render_pair(
        numbers, role="pitcher", redraft=True, args={"forecast": "hp"},
        hp={"pitching": {"IP": 121.4, "K": 111, "SV": 0, "ERA": 3.5}},
        steamer={"pitching": {"IP": 144.2, "K": 149, "SV": 2, "ERA": 4}},
        actual={"pitching": {"IP": 35.7, "K": 32, "SV": 1, "ERA": 3.75}},
    )
    rows = card.findall(".//tbody/tr")
    assert [row.get("data-feed") for row in rows] == ["steamer", "valucast", None]
    assert rows[2].findtext("th") == "2026 actual"
    cols = card.findall(".//div[@class='pair-grid-row']")
    assert [c.get("data-feed") for c in cols[0].findall("span")[1:]] == ["steamer", "valucast", None]
    for i, expected in enumerate([
        ["144.2", "149", "2", "4.00"],
        ["121.4", "111", "0", "3.50"],
        ["35.7", "32", "1", "3.75"],
    ]):
        assert [c.text for c in rows[i].findall("td")] == expected
        assert [row.findall("span")[i + 1].text for row in cols[1:]] == expected
    assert any(
        "Steamer" in p.text for p in card.findall(".//p") if p.get("data-feed") is None
    )


def test_scout_two_way_keeps_missing_sides_and_baseline_explicit(numbers):
    card = render_pair(
        numbers, role="two_way", scout=True,
        hp={"hitting": {"PA": 213.6, "HR": 7}},
        steamer={"pitching": {"IP": 42.1, "K": 45}},
    )
    assert [h.text for h in card.findall(".//h5")] == ["Hitting", "Pitching"]
    assert "baseline" in card.findtext(".//tr[@data-feed='valucast']/th")
    assert len(card.findall(".//tbody/tr")) == 2
    messages = [(p.get("data-feed"), p.text) for p in card.findall(".//p")]
    assert ("valucast", "Example demo <hitting>") in messages
    assert any(feed == "steamer" and "hitting" in text for feed, text in messages)
    assert any(feed == "valucast" and "pitching" in text for feed, text in messages)


def test_display_uses_hp_rate_before_rounding_counts_on_both_layouts(numbers):
    card = render_pair(numbers, hp={"pitching": {"K": 100, "BB": 30, "K_BB": 3.32, "IP": 120}},
                       steamer={"pitching": {"K": 101, "BB": 35, "IP": 113}}, role="pitcher")
    assert list(card.itertext()).count("3.32") == 2
    assert "3.33" not in list(card.itertext())
