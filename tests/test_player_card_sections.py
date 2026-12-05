from pathlib import Path
import re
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
        result=dict(total_value=12.25), redraft_score=76.25,
        redraft_value_scale=(-3, 17), active_categories=[],
        offseason_hold_note=lambda player: None, category_applies=lambda result, cats: False,
    )

    overview, separator, sections = page.partition('<summary>How we got this</summary>')
    assert separator and "Sample Hitter" in overview and "12.25" in overview
    assert '76.2/100' in overview and 'Raw season value · 12.25' in overview
    assert '-3.00' in sections and '17.00' in sections
    assert page.count("<details") == 2 and "<summary>How to read this card</summary>" in sections
    assert "Where the value comes from" not in overview
    assert ("Projection and last season" in page) == bool(stats)
    if stats:
        assert '<td data-stat="HR">0</td>' in page


@pytest.mark.parametrize("scoring, expected", [
    (None, [["PA", "HR", "R", "AVG", "SLG"], ["IP", "K", "QS", "ERA", "K/BB"]]),
    ({"cats": ["HR", "BB"], "pcats": ["W", "ERA"]}, [["PA", "HR", "BB"], ["IP", "W", "ERA"]]),
    ({"cats": ["SLG"], "pcats": []}, [["PA", "SLG"], ["IP"]]),
])
def test_two_way_projection_columns_follow_each_sides_format(scoring, expected):
    from league_values.engine import strikeout_walk_ratio

    env = Environment(loader=FileSystemLoader(Path(__file__).resolve().parents[1] / "templates"))
    numbers = env.get_template("partials/_card_numbers.html").make_module({
        "projection_format": scoring, "strikeout_walk_ratio": strikeout_walk_ratio,
    })
    sides = {
        "hitting": {"PA": 100, "HR": 10, "R": 5, "AVG": .25, "AB": 80, "BB": 5},
        "pitching": {"IP": 60, "K": 58, "BB": 10, "W": 3, "QS": 2, "HR": 5, "ER": 2, "ERA": 3.22},
    }
    actuals = {"hitting": {"SLG": .5}, "pitching": {}}
    html = numbers.projections(sides["hitting"], {}, {}, sides, actuals, {}, 2027, 2026, False)
    assert [re.findall(r'<th scope="col">([^<]+)</th>', table)[1:]
            for table in html.split("<table")[1:]] == expected
    if "K/BB" in expected[1]:
        assert '<td data-stat="K_BB">5.80</td>' in html
    previous_pitching_only = numbers.projections(
        sides["hitting"], sides["pitching"], {}, {"hitting": sides["hitting"]},
        {"pitching": sides["pitching"]}, {}, 2027, 2026, False,
    )
    assert '<h5>Pitching</h5>' in previous_pitching_only
    assert '<th scope="row">2027 projected</th>' not in previous_pitching_only.split('<h5>Pitching</h5>')[1]


def test_prospect_bubbles_keep_cohort_grade_estimate_and_sample_on_card():
    env = Environment(loader=FileSystemLoader(Path(__file__).resolve().parents[1] / "templates"))
    prospect = dict(id="p", name="Player", positions=["SS"], age=18, level="AA", is_prospect=True,
                    metadata={}, dynasty_value=40, scouting_rank=31, prospect_rank=10,
                    fantasy_prospect_rank=10, dynasty_rank=140, prospect_score=62.8)
    html = env.get_template("partials/player_detail_dynasty.html").render(
        row=prospect, prospect_score_mode=True, inline_card=True,
        profile_bars=[dict(label="Walk rate", percentile=75, value=12, key="bb_pct", caption="150 PA")],
        skill_grades=[dict(label="Contact", grade=65, bar_pct=75, metrics="K%")],
        plate_discipline=[dict(level="AA", pitches=300, metrics=[
            dict(label="Chase%", pct=25, display="33%", estimated=True, sample="170 pitches"),
            dict(label="Swing%", pct=95, display="50%", positional=True),
            dict(label="Zone%", pct=None, display="42%"),
        ])],
    )
    hero = html.split('class="card-identity">')[1].split('class="card-kpis">')[0]
    assert hero.index("Age 18") < hero.index("Prospect · AA") < hero.index('class="card-context"')
    assert "VC Scout</a></dt><dd>#31" in html
    assert "Dynasty Prospect (5×5)</a></dt><dd>#10" in html
    assert "Overall Dynasty</a></dt><dd>#140" in html
    assert 'VC Scout grade</span><span class="stat-value">62.8/100</span>' in html
    assert "prospect-profile-card" not in html and "profile-bar-track" not in html
    assert 'Walk rate: 75th percentile in the ValuCast prospect pool' in html
    assert re.search(r'Contact: current grade 65 on the 20-80 scale".*?--pct: 75;[^>]*>65</span>', html, re.S)
    assert 'color-mix(in srgb, var(--hot) 50%, var(--mid))' in html
    assert 'color-mix(in srgb, var(--cold) 50%, var(--mid))' in html
    assert 'color-mix(in srgb, var(--hot) 0%, var(--mid))' in html
    assert all(text in html for text in ["170 pitches", "300 pitches", "est.</a>", "150 PA", "context · not ranked"])
    assert html.count('class="pct-num"') == 4
    prospect["stat_line"] = {"bb_pct": 12, "avg": .297}
    simple = env.get_template("partials/player_detail_dynasty.html").render(
        row=prospect, stat_percentiles={"bb_pct": 75}, inline_card=True,
    )
    assert "BB%: 75th percentile in the ValuCast prospect pool" in simple
    assert re.search(r'<span class="stat-value">\s*0\.297\s*</span>', simple)
    assert simple.count('class="pct-num"') == 1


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
