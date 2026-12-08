"""Reader-facing definitions and examples on the Methodology page."""
import re
from pathlib import Path

import pytest
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader

from mlb.value_table import cached_value_table, score


TEMPLATES = Path(__file__).resolve().parents[1] / "templates"


def render_article(target=2027, published=2026, scout_pricing_date=None):
    # Render just the article, without opening any board, market data or outcome files.
    env = Environment(loader=ChoiceLoader([
        DictLoader({"base.html": "{% block content %}{% endblock %}"}),
        FileSystemLoader(TEMPLATES),
    ]))
    return env.get_template("methodology.html").render(
        preseason=True, hp_paused=target != published, target_season=target, scout_pricing_date=scout_pricing_date,
        hp_season_context={"target_season": target, "in_house_season": published},
        worked={"ex": [(3, 90), (4, 100), (5, 110)], "weights": [3, 2, 1]},
        methodology_changelog=[
            {"date": "2026-11-30", "title": "Prospect board ranked by dynasty value", "detail": "Visible change."},
            {"date": "2026-07-02", "title": "Ahead-of-the-Curve scorecard v2", "detail": "Retired feature."},
        ],
    )


@pytest.fixture(scope="module")
def page():
    return render_article()


def test_public_scout_methodology_uses_its_recorded_launch_date_and_keeps_the_full_article(page):
    from bs4 import BeautifulSoup
    clean = BeautifulSoup(render_article(scout_pricing_date="January 5, 2027"), "html.parser")
    assert clean.select_one("#fantasy-pricing-rank").get_text(strip=True) == "Fantasy pricing rank"
    definition = clean.select_one("#fantasy-pricing-rank + dd").get_text(" ", strip=True)
    assert "previous prospect list" in definition and "today's prices" in definition
    assert "January 5, 2027 value until that role gets a VC Scout grade" in clean.get_text(" ", strip=True)
    assert clean.select_one("#draft-estimate").get_text(strip=True) == "Drafted, not yet graded"
    assert all(clean.select_one("#" + key) for key in ("model-validation","auction-value","plate-discipline","methodology-changelog"))
    survivorship = clean.find("strong", string="Survivorship bias.").parent.get_text(" ", strip=True)
    assert "chance he never reaches MLB" in survivorship
    exact = "Among prospects our model could grade, we compared it with FanGraphs' 2013–2020 preseason prospect lists. When the two disagreed about which of two hitters, or two pitchers, would produce more 5×5 value over the next six seasons, our model picked the better one about as often as FanGraphs did."
    assert clean.get_text(" ", strip=True).count(exact) == 1
    forecast = " ".join(clean.select_one("#prospect-rank").stripped_strings)
    assert "an impact season" in forecast and "four outcomes that add up to 100%" in forecast
    assert "Starting and relief innings both count" in forecast
    assert not re.search(r"\bstar\b", clean.get_text(" ", strip=True), re.I)
    assert "prespecified tolerance" not in clean.get_text()
    assert "switch-day" not in clean.get_text() and "draft-estimate" in page
    assert "first 75 picks" not in clean.select_one("#draft-estimate + dd").get_text().lower()
    assert "fantasy-pricing-rank" not in page and exact not in page


def test_scale_examples_match_the_published_5x5_curve(page):
    table = cached_value_table()
    for amount in (0, 30, 80):
        assert f"${amount} gives {score(table, '5x5', amount):.1f}" in page
    small = score(table, "5x5", 25)
    large = score(table, "5x5", 50)
    assert f"score {small:.1f} each ({2 * small:.1f} together)" in page
    assert f"one $50 input scores {large:.1f}" in page
    assert "anchors to the top of the board" not in page


def test_card_and_board_help_destinations_resolve_once(page):
    anchors = re.findall(r'\bid="([^"]+)"', page)
    for term in (
        "skill", "percentile", "estimate", "draft-estimate", "opportunity", "eta", "dynasty-value",
        "valucast-rank", "public-consensus", "confidence", "value-trend", "league-context",
        "category-fit", "auction-value", "dynasty-value-scale", "plate-discipline", "aaa-statcast",
    ):
        assert anchors.count(term) == 1, term
    for target in re.findall(r'href="#([^"]+)"', page):
        assert anchors.count(target) == 1, target


def test_default_projection_source_and_pause_are_explicit(page):
    assert "The default MLB board uses these projections as inputs." in page
    assert "Steamer is the only projection source on the public Redraft board for 2027." in page
    assert "ValuCast froze its private 2027 H+P preseason forecast on December 3, 2026." in page
    assert "Its accuracy against 2027 results has yet to be evaluated." in page
    assert "Steamer board</td>" not in page


@pytest.mark.parametrize(("target", "published"), [(2028, 2026), (2027, 2027)])
def test_private_2027_note_does_not_leak_into_other_states(target, published):
    page = render_article(target, published)
    assert "private 2027 H+P preseason forecast" not in page
    assert f"The latest published H+P forecast covers {published}." in page
    if target == published:
        assert "ValuCast H+P is available as an opt-in projection source" in page
    else:
        assert f"Steamer is the only projection source on the public Redraft board for {target}." in page


def test_discipline_rates_name_their_denominators(page):
    rows = re.findall(r'<th scope="row">([^<]+)</th><td>([^<]+)</td><td>([^<]+)</td>', page)
    assert dict((rate, denominator) for rate, _, denominator in rows) == {
        "Swing%": "All pitches", "Whiff%": "All swings", "SwStr%": "All pitches",
        "Chase%": "Pitches outside the zone", "Z-Swing%": "Pitches in the zone",
        "Z-Contact%": "Swings in the zone", "Zone%": "Pitches with a usable location",
    }


def test_changelog_shows_current_board_changes_without_retired_features(page):
    assert "Visible change." in page
    assert "Retired feature." not in page
