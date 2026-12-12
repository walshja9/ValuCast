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


def test_scout_studies_are_visible_from_both_indexes_only_with_the_milestone_grade(page):
    from bs4 import BeautifulSoup

    anchor = "scout-top-100-studies"
    assert anchor not in page
    article = BeautifulSoup(render_article(scout_pricing_date="December 9, 2026"), "html.parser")
    assert len(article.select(f"#{anchor}")) == 1
    studies = article.select_one(f".methodology-sections > #{anchor}")
    assert studies.find_previous_sibling("section")["data-topic"] == "redraft-score-scale"
    assert studies.find_parent("details") is None
    for selector in (".methodology-index-wide", ".methodology-index-compact"):
        assert article.select_one(f'{selector} a[href="#{anchor}"]').get_text(strip=True) == "Scout studies"
    assert article.select_one(f'#prospect-rank a[href="#{anchor}"]').get_text(strip=True) == studies.h2.get_text(strip=True)
    assert "nine prospect classes" in studies.select_one(":scope > p").get_text(" ", strip=True)
    rows = studies.select(":scope > table > tbody > tr")
    assert [row.find("td").get_text(strip=True) for row in rows] == ["+1.0%", "−0.6%", "−3.4%", "+1.95%"]
    assert "together" in rows[2].get_text(" ", strip=True)


@pytest.mark.parametrize("date", [None, "December 9, 2026"])
def test_topic_navigation_covers_every_section_and_links_directly_to_card_terms(date):
    from bs4 import BeautifulSoup

    article = BeautifulSoup(render_article(scout_pricing_date=date), "html.parser")
    topics = [a["href"][1:] for a in article.select(".methodology-index-wide a")]
    assert topics == [a["href"][1:] for a in article.select(".methodology-index-compact a")]
    sections = article.select(".methodology-sections > section")
    assert len(topics) == len(set(topics))
    assert list(dict.fromkeys(s.get("data-topic", s.get("id")) for s in sections)) == topics
    assert all(not s.has_attr("hidden") for s in sections)
    for link in article.select('a[href^="#"]'):
        assert len(article.select(link["href"])) == 1
    for term in ("skill", "vc-scout-rank", "public-consensus", "category-fit"):
        assert article.select_one(f"#card-definitions details dl #{term}")
    assert article.select_one("#dynasty-value-scale #auction-value")
    assert article.select_one("#prospect-rank details summary")


def test_scout_studies_distinguish_career_points_from_weighted_wins_and_round_after_the_decision():
    from bs4 import BeautifulSoup

    article = BeautifulSoup(render_article(scout_pricing_date="December 9, 2026"), "html.parser")
    studies = article.select_one("#scout-top-100-studies")
    words = " ".join(studies.get_text(" ", strip=True).split())
    assert words.index("at least 2%") < words.index("missed all three")
    assert "1.9524%" in words and "−0.404 to +0.812 wins per weighted place" in words
    assert "six of the nine classes" in words
    assert "2006–09" in words and "2010–14" in words
    assert "27,303 forecasts" in words and "11,451 players" in words
    points = studies.select("details table tbody tr")
    assert [row.find_all("td")[-1].get_text(strip=True) for row in points] == [
        "−13.2 to +25.7", "−15.7 to +13.0", "−12.3 to +19.1", "−7.2 to +7.1",
        "−6.9 to +18.7", "−66.0 to +1.3", "−58.3 to +8.0",
    ]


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
    table = clean.select_one("#prospect-rank table")
    assert "in a single MLB season" in table.caption.get_text()
    assert [[cell.get_text(strip=True) for cell in row.select("th, td")] for row in table.select("tr")] == [
        ["Milestone", "Hitter", "Pitcher"],
        ["Part-time season", "300+ plate appearances", "50+ innings"],
        ["Full-time season", "450+ plate appearances", "120+ innings"],
        ["Impact season", "450+ plate appearances and an OPS at least 10% above that season’s MLB average",
         "120+ innings and an ERA at least 10% below that season’s MLB average"],
    ]
    assert "Impact seasons count toward full-time odds." in forecast
    assert "Starting and relief innings both count toward the workload thresholds." in " ".join(forecast.split())
    assert "Why these lists may look different" in forecast
    assert "Reaches the majors" not in forecast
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
    paragraphs = [" ".join(p.get_text(" ", strip=True).split()) for p in clean.select(
        "#prospect-rank > p, #prospect-rank > details > p"
    )]
    counts = next(p for p in paragraphs if "From top to bottom" in p)
    worked = next(p for p in paragraphs if "his expected number of milestones" in p)
    assert (
        "From top to bottom, an impact season counts as 3 milestones, a full-time season without impact counts as 2, "
        "reaching only the first milestone counts as 1, and falling short of it counts as 0."
    ) in counts
    assert (
        "Zero includes players who never make MLB and those who play there but never reach 300 plate appearances "
        "as a hitter or 50 innings as a pitcher in any one of the six seasons."
    ) in counts
    assert "exactly 46%, 37%, 10% and 7%" in worked
    assert "his expected number of milestones is" in worked
    assert "(0.46 × 3) + (0.37 × 2) + (0.10 × 1) + (0.07 × 0) = 2.22 milestones" in worked
    assert (
        "2.22 out of 3 gives a grade of 74/100, the same as averaging the three milestone chances. "
        "The grade uses the unrounded chances. The card shows whole percentages that add up to 100. "
        "Calculating from those rounded percentages can give a slightly different grade."
    ) in worked
    assert "74/100" not in page
    explanation = next(p for p in paragraphs if "Before testing the model" in p)
    assert "Before testing the model, we chose the workload cutoffs" in explanation
    assert "the 10% impact margin, the six-season window and equal weight for each milestone" in explanation
    assert "Comparing OPS and ERA with the league average each season" in explanation
    assert (
        "Six seasons (2027–2032 on the current cards) leaves room for a slow developer: a 19-year-old in "
        "Single-A who becomes an everyday player at 24 still counts, where a four-season window would miss "
        "that season. The cost is that fewer past classes have a finished window."
    ) in paragraphs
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


def test_methodology_distinguishes_forecasts_prices_and_workload_adjustments():
    from bs4 import BeautifulSoup
    from league_values.post_processors import VolumeMultiplier
    clean = BeautifulSoup(render_article(scout_pricing_date="December 9, 2026"), "html.parser")
    def words(selector):
        return " ".join(clean.select_one(selector).get_text(" ", strip=True).split())

    dynasty = words("#dynasty-value-scale")
    assert "projected production behind MLB Dynasty Value uses Steamer" in dynasty
    assert "2027 VC forecast" in dynasty
    assert "one-season bid" in words("#now-dollars + dd")
    assert "Steamer" in words("#now-dollars + dd")
    assert "14 hitter and 9 pitcher slots" in words("#now-dollars + dd")
    assert "raw season value sets the ranking" in words("#redraft-score + dd")
    redraft = words("#redraft-score-scale")
    volume = VolumeMultiplier()
    assert f"{volume.hitter_pa} plate appearances" in redraft
    assert f"{volume.sp_ip} innings for a starter" in redraft
    assert f"{volume.rp_ip} innings for a reliever" in redraft
    assert f"keeps about {volume._compute(0.5, 1):.0%}" in redraft
    assert "does not affect MLB Dynasty Value" in redraft
    assert "first player left out" in redraft
    assert "lowest value in the pool" in redraft
    assert "Searching for a name keeps" in words("#valucast-rank + dd")
    scout = words("#prospect-rank")
    assert "Full-time odds are 83%" in scout
    assert "Part-time or better is 93%" in scout
    assert "average of 46, 83 and 93" in scout
    assert "“Reached the majors” means part-time only" in scout
    assert "at least 300 pitches at the same level" in words("#plate-discipline")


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
    assert "The current forecast covers 2028–2033." in definition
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
    assert "even if he has already played at Single-A or above" in words("#vc-scout-grade + dd")
    assert "During their draft year, signed first-round picks (including Prospect Promotion Incentive picks) with a known age and school type can receive a grade before reaching Single-A." in words("#draft-estimate + dd")
    assert "Their pro stats first count toward a grade the following season if they qualify." in words("#draft-estimate + dd")
    ranked = next(" ".join(p.get_text(" ", strip=True).split()) for p in clean.select("#prospect-rank p") if "Who is ranked." in p.get_text())
    assert "A qualifying first-round pick, including a Prospect Promotion Incentive pick, gets his draft-year grade from his draft pick, age and school type even after he reaches Single-A." in ranked
    assert "During that draft year, a signed first-rounder who has yet to reach Single-A also receives that grade if his age and school type are known." in ranked
