"""Reader-facing definitions and examples on the Methodology page."""
import re
from pathlib import Path

import pytest
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader

from mlb.value_table import cached_value_table, score


TEMPLATES = Path(__file__).resolve().parents[1] / "templates"


def render_article(target=2027, published=2026, scout_pricing_date=None, scout_forecast_window=(2027, 2032)):
    # Render just the article, without opening any board, market data or outcome files.
    env = Environment(loader=ChoiceLoader([
        DictLoader({"base.html": "{% block content %}{% endblock %}"}),
        FileSystemLoader(TEMPLATES),
    ]))
    return env.get_template("methodology.html").render(
        preseason=True, hp_paused=target != published, target_season=target, scout_pricing_date=scout_pricing_date,
        dynasty_vc_season=2027 if target == 2027 else None,
        scout_forecast_window=scout_forecast_window,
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


def test_scout_card_guide_and_footer_describe_the_active_edition(page):
    from bs4 import BeautifulSoup

    active = BeautifulSoup(render_article(scout_pricing_date="December 9, 2026"), "html.parser")
    definitions = active.select_one("#card-definitions").get_text(" ", strip=True)
    assert "20–80 grades" not in definitions and "skill bars compare" not in definitions
    assert "20–80 grades" in page

    footer = Environment(loader=FileSystemLoader(TEMPLATES)).get_template("partials/_footer_provenance.html")
    scout = footer.render(scout_shell=True, scout_pricing_date="December 9, 2026",
                          board={"grading_season": 2026}, mode="prospects")
    assert "VC Scout" in scout and "MLB Stats API" in scout and "Steamer" not in scout
    assert "Steamer rest-of-season" in footer.render(mode="redraft")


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
    bias = shape_disclosure.find("strong", string="Survivorship bias.").find_parent("p")
    assert " ".join(bias.stripped_strings).split() == (
        "Survivorship bias. Every share-card match already earned a qualifying MLB season. "
        "A prospect who never got that opportunity cannot appear in these comparisons, so those counts cannot tell "
        "you his odds of reaching MLB. The VC Scout card's “Statistically, he profiles like” list is separate: "
        "it uses different outcomes and cutoffs and does include players who never stuck. The share-card comparisons "
        "omit defense and speed, require a high-confidence translation with enough playing time, and carry no weight "
        "in the player's VC Scout grade or rank."
    ).split()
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


def test_active_methodology_distinguishes_performance_rates_and_price_units(page):
    from bs4 import BeautifulSoup
    clean = BeautifulSoup(render_article(scout_pricing_date="December 9, 2026"), "html.parser")
    words = " ".join(clean.select_one("#prospect-rank").get_text(" ", strip=True).split())
    assert "the average for the leagues and levels he played in" in words
    assert "For a two-way player, the historical test counted the higher milestone reached in either role." in words
    prices = " ".join(clean.select_one("#dynasty-value-scale").get_text(" ", strip=True).split())
    assert "players at that rank on published prospect lists" in prices
    assert "48.5% of the hitter’s dollar estimate before conversion to the 0–100 scale" in prices
    assert "Fantasy prospect rank" in prices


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
    assert "his expected number of milestones is" in paragraphs[2]
    assert "(0.46 × 3) + (0.37 × 2) + (0.10 × 1) + (0.07 × 0) = 2.22 milestones" in paragraphs[2]
    assert (
        "2.22 out of 3 gives a grade of 74/100, the same as averaging the three milestone chances. "
        "The grade uses the unrounded chances. The card shows whole percentages that add up to 100. "
        "Calculating from those rounded percentages can give a slightly different grade."
    ) in paragraphs[2]
    assert "74/100" not in page
    assert paragraphs[3] == (
        "Why these numbers. The milestone cutoffs, the 10% impact margin, the six-season window and the "
        "equal weight on the three milestones are plain definitions we chose, not numbers fitted to the data, "
        "and we wrote them down before this model was tested. Reaching the majors is 300 plate appearances "
        "or 50 innings in a season: a real MLB job rather than a short call-up, about half a full year for "
        "a hitter or a solid season of bullpen work. A full-time season is 450 plate appearances or 120 "
        "innings: an everyday player's or rotation starter's year, even after several weeks lost to injury "
        "or rest. An impact season is a full-time season at least 10% better than the MLB average of that "
        "same season, so it adjusts for high-scoring and low-scoring years; a fixed line such as an .800 "
        "OPS would not."
    )
    assert paragraphs[4] == (
        "Six seasons (2027–2032 on the current cards) leaves room for a slow developer: a 19-year-old in "
        "Single-A who becomes an everyday player at 24 still counts, where a four-season window would miss "
        "that season. The cost is that fewer past classes have a finished window."
    )
    assert (
        "How it was checked. The method was set in writing before testing. It was fitted only on seasons "
        "whose outcomes were already known at each date. For the 2012–2019 classes, the comparison forecast "
        "used age, levels played, playing time and draft history. For pitchers it also used appearances and "
        "the share of games started. The main test followed players through 2025. The 2019 "
        "class was the newest with a finished six-season window. There was no minor-league season in 2020, "
        "and the six seasons after 2021 were not over when the test was run in December 2026. Adding "
        "performance rates improved the six-season forecast for reaching the first milestone for both hitters "
        "and pitchers. A separate check on 2022 pitchers, held back from "
        "the main test and judged on the four seasons played since (2023–2026), also passed. One rule came "
        "after the main test: in their draft year, first-round picks are graded from draft pick, age and "
        "school type. A separate test on 2012–2019 first-round picks who were in the model’s class found "
        "that forecast more accurate than the model in their draft year. Extending it to signed picks who "
        "have not yet played at Single-A, and to Prospect Promotion Incentive picks, is our judgment, not a "
        "tested result."
    ) in paragraphs


def test_scout_comparisons_explain_the_season_pool_and_outcomes_only_when_served(page):
    from bs4 import BeautifulSoup
    clean = BeautifulSoup(render_article(scout_pricing_date="December 9, 2026"), "html.parser")
    expected = (
        "Statistically, he profiles like. A Scout card can name up to three past prospects whose stat line in one season was "
        "closest to his: same role (hitter or pitcher), same main level (where he played most that season) and within "
        "a year of his age. If his main level is the majors, Triple-A and major-league seasons both count. "
        "His side uses his most recent season with at least 150 plate appearances or batters faced at Single-A or above. "
        "The comparisons come from the 2012–2019 "
        "seasons and are rebuilt once per grading season, not nightly. Next to each name is that player's best MLB "
        "season in the six seasons after the one compared, using the same four outcomes and thresholds as the card; "
        "for the shortened 60-game 2020 season the plate-appearance and innings cutoffs are scaled down in proportion. "
        "That is what happened to that player, not a forecast for this prospect, and the comparisons play no part in the grade or the four percentages. "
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
    assert "MLB Dynasty Value uses Steamer projections." in page
    assert "Steamer is the only projection source on the public Redraft board for 2027." in page
    assert "ValuCast froze its 2027 H+P preseason forecast on December 3, 2026." in page
    assert "Its accuracy against 2027 results has yet to be evaluated." in page
    assert "Steamer board</td>" not in page


@pytest.mark.parametrize(("target", "published"), [(2028, 2026), (2027, 2027)])
def test_source_descriptions_follow_each_boards_season(target, published):
    page = render_article(target, published)
    assert ("Compare with Steamer" in page) == (target == 2027)
    assert f"The latest H+P run available to the Redraft engine covers {published}." in page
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


def test_forecast_years_use_the_board_and_changelog_uses_the_actual_launch_date(page):
    from bs4 import BeautifulSoup
    clean = BeautifulSoup(render_article(scout_pricing_date="January 5, 2027", scout_forecast_window=(2028, 2033)), "html.parser")
    definition = " ".join(clean.select_one("#valucast-rank + dd").get_text(" ", strip=True).split())
    assert "within the next six calendar seasons (2028–2033 on the current cards)" in definition
    assert "Six seasons (2028–2033 on the current cards)" in clean.select_one("#prospect-rank").get_text(" ", strip=True)
    log = clean.select("#methodology-changelog li")
    assert " ".join(log[0].get_text(" ", strip=True).split()) == (
        "January 5, 2027 — VC Scout grade and rank. Prospect cards show a VC Scout grade and four outcome "
        "percentages when a forecast is available, and up to three historical comparisons when there is a match. "
        "The Prospects board opens in VC Scout rank order."
    )
    assert "Prospect board ranked by dynasty value" in log[1].get_text()
    assert "VC Scout grade and rank." not in page


def test_draft_year_grading_does_not_end_with_a_single_a_appearance():
    from bs4 import BeautifulSoup
    clean = BeautifulSoup(render_article(scout_pricing_date="December 9, 2026"), "html.parser")
    def words(selector):
        return " ".join(clean.select_one(selector).get_text(" ", strip=True).split())
    assert "even if he has already played at Single-A or above" in words("#valucast-rank + dd")
    assert "During their draft year, signed first-round picks (including Prospect Promotion Incentive picks) with a known age and school type can receive a grade before reaching Single-A." in words("#draft-estimate + dd")
    assert "Their pro stats first count toward a grade the following season if they qualify." in words("#draft-estimate + dd")
    ranked = next(" ".join(p.get_text(" ", strip=True).split()) for p in clean.select("#prospect-rank p") if "Who is ranked." in p.get_text())
    assert "A qualifying first-round pick, including a Prospect Promotion Incentive pick, gets his draft-year grade from his draft pick, age and school type even after he reaches Single-A." in ranked
    assert "During that draft year, a signed first-rounder who has yet to reach Single-A also receives that grade if his age and school type are known." in ranked
