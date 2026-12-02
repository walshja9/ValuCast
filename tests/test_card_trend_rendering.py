"""Render the real card with a fixed chart history for each supported case."""
from pathlib import Path

from jinja2 import Environment, FileSystemLoader
import pytest

from web.value_spark import build_spark


@pytest.mark.parametrize(
    "prospect, rank_points, point_count, show_value, show_rank",
    [
        (False, "", 2, True, False),
        (False, "", 1, False, False),
        (True, "", 2, True, False),
        (True, "0,1 2,0", 2, False, True),
    ],
)
def test_card_shows_one_appropriate_trend(prospect, rank_points, point_count, show_value, show_rank):
    template_dir = Path(__file__).resolve().parents[1] / "templates"
    template = Environment(loader=FileSystemLoader(template_dir)).get_template(
        "partials/player_detail_dynasty.html"
    )
    row = dict(id="sample", name="Sample", is_prospect=prospect, metadata={}, dynasty_value=40.0)
    row.update(proj_pa=None, proj_ip=None, market_value=None, trend_delta=None)
    history = (("2026-12-01", 40.0), ("2026-12-02", 41.0))[:point_count]
    html = template.render(
        row=row,
        spark=build_spark(history),
        vc_rank_trend={"points": rank_points},
        offseason_hold_note=lambda row: None,
    )

    assert ('<svg class="form-curve"' in html) == show_value
    assert ('<svg class="vc-rank-trend-spark"' in html) == show_rank
