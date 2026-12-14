"""Reader-facing definitions and examples on the Methodology page."""
import re
from pathlib import Path

import pytest
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader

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
    forecast = " ".join(clean.select_one("#prospect-rank").get_text(" ", strip=True).split())
    assert "an impact season" in forecast and "Each possible career falls into just one of the four rows." in forecast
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


def test_active_methodology_distinguishes_performance_rates_and_price_units():
    from bs4 import BeautifulSoup
    clean = BeautifulSoup(render_article(scout_pricing_date="December 9, 2026"), "html.parser")
    words = " ".join(clean.select_one("#prospect-rank").get_text(" ", strip=True).split())
    assert "the average for the leagues and levels he played in" in words
    assert "Outside rankings, scouting grades, market prices and injury discounts" in words
    prices = " ".join(clean.select_one("#dynasty-value-scale").get_text(" ", strip=True).split())
    assert "what similarly ranked prospects in earlier years went on to earn" in prices
    assert "Pitchers and hitters at the same rank can have different prices." in prices
    assert "If his MLB projection supports a higher value for that role, we use it." in prices
    assert "fantasy prospect rank" in prices
    assert "Today’s outside rankings don’t set his price." in prices


def test_grade_and_four_exclusive_outcomes_are_distinct_from_milestone_odds(page):
    from bs4 import BeautifulSoup
    clean = BeautifulSoup(render_article(scout_pricing_date="December 9, 2026"), "html.parser")
    paragraphs = [" ".join(p.get_text(" ", strip=True).split()) for p in clean.select(
        "#prospect-rank > p, #prospect-rank > details > p"
    )]
    assert any("Each possible career falls into just one of the four rows." in p for p in paragraphs)
    example = next(p for p in paragraphs if "49% chance" in p)
    assert "21% chance" in example and "70% full-time odds" in example
    assert "round the milestone odds before splitting them into the four rows" in example
    assert "70% full-time odds" not in page
    assert any("The grade combines all three milestones." in p for p in paragraphs)
    explanation = next(p for p in paragraphs if "before testing the model" in p)
    assert "Comparing OPS and ERA with the league average each season" in explanation
    assert any("Six seasons give a 19-year-old in Single-A time to become a regular at 24" in p for p in paragraphs)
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
    words = " ".join(clean.select_one("#prospect-rank").get_text(" ", strip=True).split())
    assert words.count("Statistically, he profiles like.") == 1
    assert "up to three past prospects who had similar numbers at a similar age and level" in words
    assert "best MLB season that player produced in the following six years" in words
    assert "includes players who never reached the part-time mark" in words
    assert "no effect on the prospect’s grade or odds" in words
    assert "Players graded on their draft record alone don’t receive comparisons." in words
    assert "Statistically, he profiles like." not in page
    assert "How historical MLB comparisons work" in page and "Survivorship bias." in page


@pytest.mark.parametrize("date", [None, "December 9, 2026"])
def test_public_explanations_keep_calibration_and_worked_equations_private(date):
    from bs4 import BeautifulSoup

    page = render_article(scout_pricing_date=date)
    clean = BeautifulSoup(page, "html.parser")
    dynasty = " ".join(clean.select_one("#dynasty-value-scale").get_text(" ", strip=True).split())
    assert "Production next season carries more weight" in dynasty
    assert "Two players with scores of 40 don’t necessarily equal one player with a score of 80" in dynasty
    flat = " ".join(page.split())
    for phrase in (
        "of the previous season’s weight", "of that shortfall", "of the hitter’s dollar estimate",
        "half the value of a hitter", "weight falling to half", "equal weight for each milestone",
        "expected number of milestones", "raised to the power", "multiply positive pitching value",
        "fifth percentile of raw values", "Season weights.", "Model equations", "projected_rate",
        "role_factor", "n_reg", "adjusted_rate",
    ):
        assert phrase not in flat, phrase
    assert not clean.select("#mlb-projections code")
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
    assert "Projected totals already reflect playing time" in redraft
    assert "second adjustment for partial workloads" in redraft
    assert "separately for hitters, starters and relievers" in redraft
    assert "adjusts the value of pitching relative to hitting" in redraft
    assert "does not affect MLB Dynasty Value" in redraft
    assert "fill hitter and pitcher spots separately" in redraft
    assert "outside the projected auction pool" in redraft
    assert "Searching for a name keeps" in words("#valucast-rank + dd")
    scout = words("#prospect-rank")
    assert "Either outcome clears the full-time mark" in scout
    assert "A grade of 70 doesn’t mean a 70% chance of a full-time season." in scout
    assert "“Reached the majors” means part-time only" in scout
    assert "at least 300 pitches at the same level" in words("#plate-discipline")


def test_default_projection_source_and_pause_are_explicit(page):
    assert "MLB Dynasty Value uses Steamer projections." in page
    assert "Steamer sets Redraft ranks and prices for 2027." in page
    assert "The December 3, 2026 H+P forecast remains our original preseason reference." in page
    assert "2027 forecasts once the season is over." in page
    assert "Steamer board</td>" not in page


@pytest.mark.parametrize(("target", "published"), [(2028, 2026), (2027, 2027)])
def test_source_descriptions_follow_each_boards_season(target, published):
    page = render_article(target, published)
    assert ("Choose <strong>Both</strong> on a player card" in page) == (target == 2027)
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
    assert "six seasons" in clean.select_one("#prospect-rank").get_text(" ", strip=True).lower()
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
