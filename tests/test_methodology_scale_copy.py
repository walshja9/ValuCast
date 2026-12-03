"""Reader-facing definitions and examples on the Methodology page."""
import re
from pathlib import Path

import pytest
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader

from mlb.value_table import cached_value_table, score


TEMPLATES = Path(__file__).resolve().parents[1] / "templates"


@pytest.fixture(scope="module")
def page():
    # Render just the article, without opening any board, market data or outcome files.
    env = Environment(loader=ChoiceLoader([
        DictLoader({"base.html": "{% block content %}{% endblock %}"}),
        FileSystemLoader(TEMPLATES),
    ]))
    return env.get_template("methodology.html").render(
        preseason=True, hp_paused=True, target_season=2027,
        hp_season_context={"target_season": 2027, "in_house_season": 2026},
        worked={"ex": [(3, 90), (4, 100), (5, 110)], "weights": [3, 2, 1]},
    )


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
        "skill", "percentile", "estimate", "opportunity", "eta", "dynasty-value",
        "valucast-rank", "public-consensus", "confidence", "value-trend", "league-context",
        "category-fit", "auction-value", "dynasty-value-scale", "plate-discipline", "aaa-statcast",
    ):
        assert anchors.count(term) == 1, term
    for target in re.findall(r'href="#([^"]+)"', page):
        assert anchors.count(target) == 1, target


def test_default_projection_source_and_pause_are_explicit(page):
    assert "The default MLB board uses these projections as inputs." in page
    assert "the main board currently shows Steamer only" in page
    assert "Steamer board</td>" not in page
