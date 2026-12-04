"""Render the real card with a fixed chart history for each supported case."""
from pathlib import Path

from jinja2 import Environment, FileSystemLoader
import pytest

from web.value_spark import build_spark


@pytest.mark.parametrize(
    "prospect, rank_points, point_count, comparable, show_value, show_rank",
    [
        (False, "", 7, False, True, False),
        (False, "", 6, False, False, False),
        (False, "", 1, False, False, False),
        (True, "", 7, True, True, False),
        (True, "0,1 2,0", 7, True, True, True),
        (True, "0,1 2,0", 7, False, False, True),
    ],
)
def test_card_keeps_rank_and_comparable_value_trends_distinct(prospect, rank_points, point_count, comparable, show_value, show_rank):
    template_dir = Path(__file__).resolve().parents[1] / "templates"
    template = Environment(loader=FileSystemLoader(template_dir)).get_template(
        "partials/player_detail_dynasty.html"
    )
    row = dict(id="sample", name="Sample", is_prospect=prospect, metadata={}, dynasty_value=40.0)
    row.update(proj_pa=None, proj_ip=None, market_value=None, trend_delta=None)
    history = [(f"2026-12-{day:02}", 40.0 + day) for day in range(1, point_count + 1)]
    html = template.render(
        row=row,
        prospect_curve_history=comparable,
        spark=build_spark(history),
        vc_rank_trend={"points": rank_points},
        offseason_hold_note=lambda row: None,
    )

    assert ('<svg class="form-curve"' in html) == show_value
    assert ('<svg class="vc-rank-trend-spark"' in html) == show_rank
    assert ("7 days of history" in html) == (point_count < 7)
    assert ("Comparable daily dynasty values are unavailable" in html) == (prospect and not comparable)
