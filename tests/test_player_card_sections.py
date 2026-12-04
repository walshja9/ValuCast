from pathlib import Path
from types import SimpleNamespace

import pytest
from jinja2 import Environment, FileSystemLoader


@pytest.mark.parametrize("stats", [{}, {"HR": 0}])
def test_points_card_keeps_value_visible_and_only_offers_available_stats(stats):
    templates = Path(__file__).resolve().parents[1] / "templates"
    template = Environment(loader=FileSystemLoader(templates), autoescape=True).get_template(
        "partials/player_detail.html"
    )
    page = template.render(
        mode="points", request=SimpleNamespace(args={}, query_string=b""),
        player=dict(id="example", name="Sample Hitter", positions=["OF"], metadata={}, stats=stats),
        result=dict(total_value=12.25), active_categories=[],
        offseason_hold_note=lambda player: None, category_applies=lambda result, cats: False,
    )

    overview, separator, sections = page.partition('<details class="card-section">')
    assert separator and "Sample Hitter" in overview and "12.25" in overview
    assert "<summary>Category breakdown</summary>" not in sections
    assert ("<summary>Projections</summary>" in sections) == bool(stats)
    if stats:
        assert '<span class="stat-label">HR</span>' in sections
        assert ">0<" in "".join(sections.split())
