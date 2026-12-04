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
    assert page.count("<details") == 1 and "<summary>How to read this card</summary>" in sections
    assert "Where the value comes from" not in overview
    assert ("Projection and last season" in overview) == bool(stats)
    if stats:
        assert '<td data-stat="HR">0</td>' in overview


@pytest.mark.parametrize("index, expected", [
    (0, [1, 2]), (3, [1, 2, 4, 5]), (5, [3, 4]),
])
def test_card_neighbors_follow_board_order_and_keep_canonical_labels(index, expected):
    from app import _card_board_metadata

    rows = [
        SimpleNamespace(player=SimpleNamespace(id=f"p{i}", name=f"Player {i}"), total_value=70 - i)
        for i in range(6)
    ]
    board = dict(results=rows, overall_ranks={f"p{i}": 10 + i for i in range(6)},
                 listed_position_ranks={f"p{index}": 2}, dollar_values={f"p{index}": 12},
                 tiers={f"p{index}": 4})
    card = _card_board_metadata(board, f"p{index}")
    assert [(p["id"], p["rank"], p["value"]) for p in card["card_neighbors"]] == [
        (f"p{i}", 10 + i, 70 - i) for i in expected
    ]
    assert [card["card_position_rank"], card["card_dollars"], card["card_tier"]] == [2, 12, 4]


def test_prospect_neighbors_keep_links_and_distinguish_missing_from_zero():
    from app import _card_board_metadata, app

    rows = [SimpleNamespace(id=name, name=name, fantasy_prospect_rank=i, prospect_fantasy_value=value)
            for i, (name, value) in enumerate([("missing", None), ("current", 2), ("zero", 0)], 1)]
    rows.insert(1, SimpleNamespace(id="legacy", name="legacy", fantasy_prospect_rank=None, prospect_fantasy_value=None))
    board = dict(mode="prospects", dd_rows=rows, dynasty_dollars={}, tiers={},
                 prospect_valuation={"rows": {row.id: {"rank": row.fantasy_prospect_rank,
                                                      "value": row.prospect_fantasy_value} for row in rows}})
    near = _card_board_metadata(board, "current")["card_neighbors"]
    macro = app.jinja_env.get_template("partials/_card_board_context.html").module.neighbors
    html = str(macro(near, "mode=prospects"))
    assert 'href="/player/missing?mode=prospects"' in html and "<span>missing</span><strong>—</strong>" in html
    assert 'href="/player/zero?mode=prospects"' in html and "<span>zero</span><strong>0.0</strong>" in html
    assert 'href="/player/legacy?' not in html
