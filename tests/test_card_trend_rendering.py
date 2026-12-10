"""Render the real card with a fixed chart history for each supported case."""
from pathlib import Path
import re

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
        vc_rank_trend={"segments": [{"points": rank_points}] if rank_points else []},
        offseason_hold_note=lambda row: None,
    )

    assert ('<svg class="form-curve"' in html) == show_value
    assert ('<svg class="vc-rank-trend-spark"' in html) == show_rank
    assert ("7 days of history" in html) == (point_count < 7)
    assert ("Comparable daily dynasty values are unavailable" in html) == (prospect and not comparable)


def test_rank_chart_renders_separate_lines_dated_break_and_accessible_observations():
    view = Environment(loader=FileSystemLoader(Path(__file__).resolve().parents[1]/"templates")).get_template("partials/player_detail_dynasty.html")
    row = dict(id="sample", name="A", is_prospect=True, metadata={}, dynasty_value=40, proj_pa=None, proj_ip=None, market_value=None, trend_delta=None)
    data = dict(segments=[dict(points="0,6 100,8",dot_x=100,dot_y=8),dict(points="240,20",dot_x=240,dot_y=20)],
                breaks=[dict(x=240,date="Dec 6, 2026",description="Updated scouting eligibility")],
                observations=[dict(date="2026-12-01",rank=1),dict(date="2026-12-05",rank=3),dict(date="2026-12-06",rank=8)],
                aria_label="Scouting method changed on Dec 6, 2026.", caption="Latest method · #8 on Dec 6, 2026",view_w=240,view_h=60)
    html = view.render(row=row, vc_rank_trend=data, offseason_hold_note=lambda row: None)
    assert re.findall(r'class="vc-rank-trend-line" points="([^"]+)"', html) == ["0,6 100,8", "240,20"]
    assert re.findall(r'class="vc-rank-trend-break" x1="([^"]+)"', html) == ["240"]
    assert f'aria-label="{data["aria_label"]}"' in html
    assert "Scouting method changes" in html and "Updated scouting eligibility" in html
    assert "<td>2026-12-01</td><td>#1</td>" in html
