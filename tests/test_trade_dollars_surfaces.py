from collections import OrderedDict
from html import unescape
import re
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import render_template

import app
from mlb.value_table import score


KNOTS = [(-1.3, 0), (0, 4.7), (3, 13.7), (6, 18.5), (10, 24.1), (15, 30.6),
         (20, 42.3), (30, 52.5), (50, 65.9), (80, 96.4)]
TABLE = {"display_knots": {"5x5": KNOTS}}


@pytest.fixture
def players(monkeypatch):
    def row(name, dollars, *, role="hitter", order=None):
        order = dollars if order is None else order
        card_score = score(TABLE, "5x5", order)
        return SimpleNamespace(
            id=name, name=name, team="", role=role, positions=(), confidence="medium",
            is_prospect=False, dynasty_rank=1, dynasty_value=card_score,
            value_by_preset={"5x5": card_score}, value_for=lambda preset: card_score,
            context={"ten_year_value_by_preset": {"5x5": dollars}, "order_by_preset": {"5x5": order}},
        )

    rows = {r.id: r for r in (row("a", 25), row("b", 25), row("stud", 50), row("better", 55),
                             row("throw", 0, order=-0.2), row("cutoff", 4), row("two_way", 80, role="two_way"))}
    monkeypatch.setattr(app, "dd_store", SimpleNamespace(
        get_by_id=rows.get, get_all=lambda: list(rows.values()), is_available=True,
        generated_at="2027-04-09T00:00:00+00:00",
    ))
    monkeypatch.setattr(app, "cached_value_table", lambda: TABLE)
    monkeypatch.setattr(app, "_trade_momentum_label", lambda row: None)
    return rows


@pytest.mark.parametrize("available,vintage,has_date", [
    (True, "2027-04-09T00:00:00+00:00", True),
    (True, None, False),
    (False, None, False),
    (False, "2027-04-09T00:00:00+00:00", False),
])
def test_trade_update_uses_only_the_available_dynasty_snapshot(players, monkeypatch, available, vintage, has_date):
    monkeypatch.setattr(app.dd_store, "is_available", available)
    monkeypatch.setattr(app.dd_store, "generated_at", vintage)
    monkeypatch.setattr(type(app.store), "as_of", property(lambda store: "2027-04-22"))
    response = app.app.test_client().get("/trade")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert ("Board unavailable" in body) is (not available)
    assert ('<time datetime="2027-04-09">' in body) is has_date
    assert ('class="trade-asof"' in body) is has_date
    assert "2027-04-22" not in body and "APRIL 22, 2027" not in body


def test_dollar_margin_and_card_scores_match_on_page_and_png(players, monkeypatch):
    args = {"give": "a,b", "get": "better,throw"}
    page = app._build_trade_page_context(args)
    assert page["verdict"]["margin_label"] == "+$5.0"
    assert page["verdict"]["inside_noise"]
    assert page["give_pieces"][0]["value"] == 47.4
    with app.app.test_request_context("/trade"):
        html = render_template("partials/_trade_result.html", **page)
    assert "+$5.0" in html and "Score 47.4" in html
    assert "Even range" in html

    header = {}
    monkeypatch.setattr(app, "_graphic_header", lambda *args, **kwargs: header.update(kwargs))
    png = app._trade_share_card_png(["a", "b"], ["better", "throw"], league_args=args)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert "Margin +$5.0" in header["subtitle"]
    assert header["extra_line"] == "Discounted ten-year dollars"


def test_negative_cutoff_discloses_zero_dollar_surplus(players, monkeypatch):
    cutoff = players["cutoff"].context
    cutoff["ten_year_value_by_preset"]["5x5"] = -4
    cutoff["order_by_preset"]["5x5"] = -5
    settings = SimpleNamespace(teams=1, roster=6, roster_cutoff=6, pslots=0)
    monkeypatch.setattr(app, "parse_league_settings", lambda args: settings)
    page = app._build_trade_page_context({"league": "1", "give": "throw", "get": "cutoff"})
    assert page["league_context"]["replacement_value"] == -4
    assert (page["verdict"]["give_total"], page["verdict"]["get_total"]) == (4, 0)
    assert any("a $0 player is $4.0 above replacement" in note for note in page["league_context"]["disclosures"])


def test_league_mode_uses_one_replacement_charge(players, monkeypatch):
    settings = SimpleNamespace(teams=1, roster=5, roster_cutoff=5, pslots=0)
    monkeypatch.setattr(app, "parse_league_settings", lambda args: settings)
    page = app._build_trade_page_context({"league": "1", "give": "stud", "get": "a,b"})
    assert page["league_context"]["replacement_value"] == 4
    assert page["verdict"]["give_total"] == 46
    assert page["verdict"]["get_total"] == 42
    assert page["verdict"]["margin_label"] == "-$4.0"
    assert page["give_pieces"][0]["value"] == 65.9


def test_two_way_uses_legacy_scores_for_the_whole_trade(players):
    page = app._build_trade_page_context({"give": "a,b", "get": "two_way"})
    assert not page["verdict"]["in_dollars"]
    assert page["verdict"]["give_total"] == 94.8
    assert "merged two-way" in page["verdict"]["basis_note"]


def test_verdict_uses_economic_dollars_even_when_display_order_differs(players):
    players["better"].context["ten_year_value_by_preset"]["5x5"] = 80.0
    forward = app._build_trade_page_context({"give": "a,b", "get": "better"})["verdict"]
    reverse = app._build_trade_page_context({"give": "better", "get": "a,b"})["verdict"]
    assert (forward["give_total"], forward["get_total"], forward["margin"]) == (50, 80, 30)
    assert (reverse["give_total"], reverse["get_total"], reverse["margin"]) == (80, 50, -30)
    assert forward["noise"] == reverse["noise"]
    assert (forward["favored_side"], reverse["favored_side"]) == ("get", "give")


def test_old_snapshot_with_only_the_order_key_falls_back_for_both_sides(players):
    players["better"].context.pop("ten_year_value_by_preset")
    page = app._build_trade_page_context({"give": "a,b", "get": "better"})
    assert not page["verdict"]["in_dollars"]
    assert page["verdict"]["give_total"] == 94.8
    assert "lacks the dollar inputs" in page["verdict"]["basis_note"]


def test_trade_page_and_share_preview_publish_the_same_dollar_verdict(players):
    client = app.app.test_client()
    for path in ("/trade", "/trade/share-card"):
        response = client.get(path + "?give=a,b&get=better,throw")
        assert response.status_code == 200
        assert "+$5.0" in response.get_data(as_text=True)


@pytest.mark.parametrize("league,preset,mlb_query", [
    ("1", "points", "?mode=dd_dynasty&preset=points"),
    ("1", "7x7_ops", "?mode=dd_dynasty&preset=7x7_ops"),
    ("1", "unknown", "?mode=dd_dynasty"),
    ("0", "points", "?mode=dd_dynasty"),
])
def test_trade_player_links_keep_canonical_mlb_scoring_and_prospect_mode(players, league, preset, mlb_query):
    prospect = players["b"]
    prospect.is_prospect, prospect.prospect_rank, prospect.level = True, 2, "AA"
    response = app.app.test_client().get("/trade", query_string={
        "give": "a", "get": "b", "league": league, "preset": preset,
    })
    assert response.status_code == 200
    html = unescape(response.get_data(as_text=True))
    assert f'<a href="/player/a{mlb_query}">a</a>' in html
    assert '<a href="/player/b?mode=prospects">b</a>' in html


def test_missing_selected_preset_dollars_do_not_use_default_dollars(players):
    page = app._build_trade_page_context({"league": "1", "preset": "points", "give": "a", "get": "stud"})
    assert not page["verdict"]["in_dollars"]
    assert "lacks the dollar inputs" in page["verdict"]["basis_note"]


def test_png_cache_keeps_dollar_and_score_verdicts_separate(players, monkeypatch):
    monkeypatch.setitem(app.app.config, "TESTING", False)
    monkeypatch.setattr(app, "_PNG_CACHE", OrderedDict())
    render = Mock(wraps=app._trade_share_card_png)
    monkeypatch.setattr(app, "_trade_share_card_png", render)
    client = app.app.test_client()
    dollars_url = "/trade/share-card.png?give=a,b&get=better,throw"
    scores_url = "/trade/share-card.png?give=a,b&get=two_way"
    dollars = client.get(dollars_url)
    scores = client.get(scores_url)
    assert dollars.status_code == scores.status_code == 200
    assert dollars.data != scores.data
    assert client.get(dollars_url).data == dollars.data
    assert client.get(scores_url).data == scores.data
    assert render.call_count == 2


@pytest.mark.parametrize("trade,overrides,cutoff,amounts,totals,rounding", [
    ("a,b/better,throw", {}, None, ["$25.0", "$25.0", "$55.0", "$0.0"], ["$50.0", "$55.0"], []),
    ("throw/a", {"throw": -4}, None, ["-$4.0", "$25.0"], ["-$4.0", "$25.0"], []),
    ("stud/a,b,throw", {}, 5, ["$46.0", "$21.0", "$21.0", "$0.0"], ["$46.0", "$42.0"], []),
    ("throw/cutoff", {"cutoff": -4}, 6, ["$4.0", "$0.0"], ["$4.0", "$0.0"], []),
    ("a,b/better,throw", {"a": 10.04, "b": 10.04, "better": 10.06, "throw": 10.06}, None,
     ["$10.0", "$10.0", "$10.1", "$10.1"], ["$20.1", "$20.1"], ["+$0.1", "-$0.1"]),
    ("a/two_way", {}, None, [None, None], ["47.4", "96.4"], []),
], ids=["raw", "negative", "league", "negative-cutoff", "rounding-both-directions", "fallback"])
def test_player_contributions_on_trade_page_and_png(players, monkeypatch, trade, overrides, cutoff,
                                                     amounts, totals, rounding):
    from PIL import ImageDraw

    give, get = trade.split("/")
    args = {"give": give, "get": get}
    for name, value in overrides.items():
        players[name].context["ten_year_value_by_preset"]["5x5"] = value
    if cutoff is not None:
        args["league"] = "1"
        settings = SimpleNamespace(teams=1, roster=cutoff, roster_cutoff=cutoff, pslots=0)
        monkeypatch.setattr(app, "parse_league_settings", lambda args: settings)

    # Inspect the text actually drawn into each PNG row as well as the HTML a manager sees.
    ink = []
    draw_text = ImageDraw.ImageDraw.text

    def record_text(draw, xy, text, *args, **kwargs):
        ink.append((xy[1], text))
        return draw_text(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record_text)
    monkeypatch.setattr(app, "_PNG_CACHE", OrderedDict())
    client = app.app.test_client()
    page = client.get("/trade", query_string=args)
    png = client.get("/trade/share-card.png", query_string=args)
    assert page.status_code == png.status_code == 200 and png.data.startswith(b"\x89PNG\r\n\x1a\n")

    html = page.get_data(as_text=True)
    sections = re.findall(r'<section[^>]*aria-label="Players you (?:give|get)"[^>]*>(.*?)</section>', html, re.S)
    assert len(sections) == 2
    ink_words = [word for _, word in ink]
    for side, section, total in zip(("YOU GIVE", "YOU GET"), sections, totals, strict=True):
        heading = re.search(r"<h2[^>]*>(.*?)</h2>", section, re.S)
        assert heading is not None
        assert unescape(re.sub(r"<[^>]+>", "", heading[1])).strip() == f"{side} · {total}"
        assert ink_words[ink_words.index(side) + 1] == total
    rows = re.findall(r"<article[^>]*>(.*?)</article>", "".join(sections), re.S)
    names = give.split(",") + get.split(",")
    for name, amount, row in zip(names, amounts, rows, strict=True):
        assert f">{name}</a>" in row
        name_y = next(y for y, word in ink if word == name)
        png_row = " ".join(word for y, word in ink if name_y - 6 <= y <= name_y + 39)
        html_row = unescape(re.sub(r"<[^>]+>", " ", row))
        for visible in (html_row, png_row):
            assert re.findall(r"-?\$\d+\.\d+", visible) == ([amount] if amount is not None else [])
            score_label = f"{players[name].dynasty_value:.1f}"
            assert (f"Score {score_label}" if amount is not None else score_label) in visible
    for visible in (unescape(re.sub(r"<[^>]+>", " ", " ".join(sections))), " ".join(ink_words)):
        assert re.findall(r"Rounding\s+([+-]\$\d+\.\d+)", visible) == rounding


@pytest.fixture
def economic_table(monkeypatch):
    import mlb.dynasty as dynasty
    from mlb.value_table import EXPECTED_LEAGUE

    table = {
        "league": EXPECTED_LEAGUE, "discount": 0.72, "order_weight": 0.1, "ages": [25],
        "knots": [-10, 0], "values": {
            role: {"25": [[20] + [0] * 9, [20] + [0] * 9]} for role in ("H", "SP")
        },
        "display_knots": {preset: KNOTS for preset in dynasty.DYNASTY_VALUE_PRESETS},
    }
    monkeypatch.setattr(dynasty, "cached_value_table", lambda: table)
    monkeypatch.setattr(dynasty, "age_for", lambda birth_date, season: 25)
    season_prices = dynasty._dollar_step

    def below_replacement(hitters, pitchers, **kwargs):
        return {**season_prices(hitters, pitchers, **kwargs),
                "hitter_dollars": [-10] * len(hitters), "pitcher_dollars": [-10] * len(pitchers)}

    monkeypatch.setattr(dynasty, "_dollar_step", below_replacement)
    return table


def test_layer_and_snapshot_preserve_economic_dollars_through_graduation(monkeypatch, economic_table):
    import mlb.dynasty as dynasty
    import scripts.build_public_dynasty_snapshot as snapshot
    from league_values.models import PlayerProjection

    player = PlayerProjection.from_dict({
        "id": "fixture", "name": "Fixture Batter", "positions": ["OF"], "pool": "hitter",
        "stats": {"PA": 500, "AB": 450, "H": 120, "R": 65, "RBI": 60, "HR": 15, "SB": 5},
        "metadata": {"mlbam_id": "1", "age": 25},
    })
    monkeypatch.setattr(dynasty, "ESTABLISHED_PLAYERS", False)
    layer = dynasty.build_mlb_dynasty_layer(
        [player], "2027-04-09", identities={"1": {"birth_date": "2002-01-01"}},
    )
    rows = snapshot._mlb_rows(layer, "2027-04-09")
    row = rows[0]
    assert set(row["context"]["ten_year_value_by_preset"].values()) == {20}
    assert set(row["context"]["order_by_preset"].values()) == {19}

    grad = {"mlbam_id": 1, "rank": 1, "value": 60, "role": "hitter",
            "context": {"graduation_context": {"ratio": 0.5}}}
    floor = snapshot._prospect_curve_t(1, "hitter") * snapshot.GRAD_FLOOR_DISCOUNT
    assert floor > 20
    snapshot._apply_graduation_transition_floor(rows, [grad], table=economic_table)
    pair = app._trade_dollar_input(SimpleNamespace(**row, is_prospect=False), "5x5")
    assert pair == pytest.approx(((20 + floor) / 2, (19 + floor) / 2))


def test_starter_workload_disclosure_and_trade_dollars_survive_on_the_same_row(monkeypatch, economic_table):
    import mlb.dynasty as dynasty
    import scripts.build_public_dynasty_snapshot as snapshot
    from league_values.models import PlayerProjection

    monkeypatch.setattr(dynasty, "ESTABLISHED_PLAYERS", True)
    monkeypatch.setattr(dynasty.season_config, "CONTEXT_SEASON", 2026)
    monkeypatch.setattr(dynasty.season_config, "TARGET_SEASON", 2027)
    player = PlayerProjection.from_dict({
        "id": "sp", "name": "Fixture Starter", "positions": ["SP"], "pool": "starter",
        "stats": {"IP": 75, "GS": 14, "K": 60, "W": 6, "BB": 20, "ER": 30},
        "metadata": {"mlbam_id": "1", "age": 25},
    })
    innings = {"2024": 160, "2025": 140, "2026": 35}
    history = {"schema_version": 1, "latest_completed_season": 2026,
               "coefficients": {r: {"a": 0, "b1": 1, "b2": 0} for r in ("H", "SP", "RP")},
               "players": {"1": {"SP": innings}}}
    layer = dynasty.build_mlb_dynasty_layer(
        [player], "2027-04-09", identities={"1": {"birth_date": "2002-01-01"}},
        established_history=history,
    )
    row, = snapshot._mlb_rows(layer, "2027-04-09")
    assert row["context"]["components"]["starter_workload"] == {
        "role": "SP", "latest_completed_season": 2026, "history": innings, "workload": 75,
    }
    for preset in dynasty.DYNASTY_VALUE_PRESETS:
        assert app._trade_dollar_input(SimpleNamespace(**row, is_prospect=False), preset) == (20, 19)
