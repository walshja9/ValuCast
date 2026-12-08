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
    shape_disclosure = clean.find("strong", string="Survivorship bias.").find_parent("details")
    assert "prospect share cards" in shape_disclosure.summary.get_text(strip=True)
    assert shape_disclosure.find_parent(id="prospect-rank") is None
    assert "The share card also shows separate matches" in shape_disclosure.get_text(" ", strip=True)
    exact = "Among prospects our model could grade, we compared it with FanGraphs' 2013–2020 preseason prospect lists. When the two disagreed about which of two hitters, or two pitchers, would produce more 5×5 value over the next six seasons, our model picked the better one about as often as FanGraphs did."
    assert clean.get_text(" ", strip=True).count(exact) == 1
    forecast = " ".join(clean.select_one("#prospect-rank").stripped_strings)
    assert "an impact season" in forecast and "four outcomes that add up to 100%" in forecast
    grade_paragraph = " ".join(clean.select_one("#prospect-rank p").get_text(" ", strip=True).split())
    assert grade_paragraph.endswith(
        "Starting and relief innings both count toward the workload thresholds. "
        'The innings bars are set by starters, so a pitcher who becomes a closer or setup man usually tops out at '
        '"Reaches the majors" here, however good he is.'
    )
    assert not re.search(r"\bstar\b", clean.get_text(" ", strip=True), re.I)
    assert "prespecified tolerance" not in clean.get_text()
    assert "switch-day" not in clean.get_text() and "draft-estimate" in page
    assert "first 75 picks" not in clean.select_one("#draft-estimate + dd").get_text().lower()
    assert "fantasy-pricing-rank" not in page and exact not in page


def test_grade_uses_all_four_outcomes_and_the_unrounded_chances(page):
    from bs4 import BeautifulSoup
    clean = BeautifulSoup(render_article(scout_pricing_date="December 9, 2026"), "html.parser")
    paragraphs = [" ".join(p.get_text(" ", strip=True).split()) for p in clean.select("#prospect-rank > p")]
    assert (
        "From top to bottom, an impact season counts as 3 milestones, a full-time season without impact counts as 2, "
        "reaching only the first milestone counts as 1, and falling short of it counts as 0."
    ) in paragraphs[1]
    assert (
        "Zero includes players who never make MLB and those who play there but never reach 300 plate appearances "
        "as a hitter or 50 innings as a pitcher in any one of the six seasons."
    ) in paragraphs[1]
    assert "exactly 46%, 37%, 10% and 7%" in paragraphs[2]
    assert "(0.46 × 3) + (0.37 × 2) + (0.10 × 1) + (0.07 × 0) = 2.22 milestones" in paragraphs[2]
    assert "2.22 out of 3 gives a grade of 74/100." in paragraphs[2]
    assert "unrounded chances before rounding the percentages shown on the card" in paragraphs[2]
    assert "74/100" not in page


def test_scout_comparisons_explain_the_season_pool_and_outcomes_only_when_served(page):
    from bs4 import BeautifulSoup
    clean = BeautifulSoup(render_article(scout_pricing_date="December 9, 2026"), "html.parser")
    expected = (
        "Statistically, he profiles like. A Scout card can name three past prospects whose stat line in one season was "
        "closest to his: same role, same level and within a year of his age. For a player already in the majors, "
        "Triple-A and major-league seasons both count as his level. His side uses his most recent season with at "
        "least 150 plate appearances or batters faced at Single-A or above. The comparisons come from the 2012-2019 "
        "seasons and are rebuilt once per grading season, not nightly. Next to each name is that player's best MLB "
        "season in the six seasons after the one compared, using the same four outcomes and thresholds as the card; "
        "for the shortened 2020 season the workload thresholds are scaled to its 60 games. That is what happened to "
        "him, not a forecast for this prospect, and the comparisons play no part in the grade or the four percentages. "
        "A card with no qualifying season, or no close match, shows no names."
    )
    paragraphs = [" ".join(p.get_text(" ", strip=True).split()) for p in clean.select("#prospect-rank p")]
    assert paragraphs.count(expected) == 1
    assert "Statistically, he profiles like." not in page
    assert "How historical MLB comparisons work" in page and "Survivorship bias." in page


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
