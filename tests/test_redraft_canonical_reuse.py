"""Redraft callers reuse the full canonical board, independent of display filters."""
from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from bs4 import BeautifulSoup
from werkzeug.datastructures import MultiDict

import app as app_module
from league_values.models import PlayerProjection


@pytest.fixture
def synthetic_board(monkeypatch):
    players = [
        PlayerProjection(
            id=f"canonical-{index}", name=f"Canonical {index}", pool="hitter",
            positions=("OF",) if index == 0 else ("SS",),
            stats={"PA": 400, "HR": index + 1},
        )
        for index in range(201)
    ]
    below_floor = PlayerProjection(
        id="below-floor", name="Below Floor", pool="hitter", positions=("OF",),
        stats={"PA": 1, "HR": 0},
    )
    players.append(below_floor)
    by_id = {player.id: player for player in players}
    active = SimpleNamespace(
        as_of="synthetic-canonical-reuse", player_count=len(players),
        get_all=lambda: list(players), get_by_id=by_id.get,
    )
    monkeypatch.setattr(app_module, "_active_store", lambda source: active)
    monkeypatch.setattr(app_module, "_ineligible_mlbam_ids", lambda: frozenset())
    monkeypatch.setattr(app_module, "_REDRAFT_BUNDLE_CACHE", OrderedDict())
    monkeypatch.setattr(app_module, "_card_extras", lambda *args: {})
    monkeypatch.setattr(app_module, "_dynasty_snapshot_row_for", lambda *args: None)
    monkeypatch.setattr(app_module, "render_template", lambda template, **ctx: ctx)
    valuation = Mock(wraps=app_module._redraft_value_players)
    monkeypatch.setattr(app_module, "_redraft_value_players", valuation)
    return players[0], below_floor, valuation


def _serve(consumer, player_id, args):
    with app_module.app.test_request_context(
        "/", query_string=args, headers={"HX-Request": "true"},
    ):
        if consumer == "detail":
            ctx = app_module.player_detail(player_id)
            return ctx["result"], ctx
        if consumer == "compare":
            ctx = app_module.compare()
            assert ctx["r1"] is ctx["r2"]
            return ctx["r1"], ctx
        ctx, status = app_module._build_redraft_player_card_context(player_id, args)
        assert status == 200
        return ctx["dyn_result"], ctx


@pytest.mark.parametrize("consumer", ["detail", "compare", "card"])
def test_canonical_consumer_values_once_cold_and_reuses_filtered_full_board(
    synthetic_board, consumer,
):
    target, _, valuation = synthetic_board
    args = MultiDict({"cats": "HR", "pcats": "K", "position": "SS",
                      "p1": target.id, "p2": target.id})

    result, served = _serve(consumer, target.id, args)

    assert valuation.call_count == 1
    ctx = app_module._build_context(args)
    assert len(ctx["results"]) == ctx["total_rows"] == 200
    assert len(ctx["canonical_results"]) == 201
    assert target.id not in {row.player.id for row in ctx["results"]}
    assert ctx["canonical_results"][-1].player.id == target.id
    assert result is ctx["canonical_results"][-1]
    if consumer in ("detail", "card"):
        assert served["redraft_value_scale"] is ctx["redraft_value_scale"]
    if consumer == "detail":
        assert served["redraft_score"] == app_module._redraft_scaled_value(
            result.total_value, ctx["redraft_value_scale"]
        )

    valuation.reset_mock()
    args["position"] = "OF"
    repeated, _ = _serve(consumer, target.id, args)

    assert valuation.call_count == 0
    assert repeated is result
    assert len(ctx["canonical_results"]) == 201


@pytest.mark.parametrize("consumer", ["detail", "compare", "card"])
def test_search_extra_stays_below_floor_for_canonical_consumers(
    synthetic_board, consumer,
):
    _, below_floor, valuation = synthetic_board
    args = MultiDict({"cats": "HR", "pcats": "K", "search": below_floor.name,
                      "p1": below_floor.id, "p2": below_floor.id})
    ctx = app_module._build_context(args)
    assert [row.player.id for row in ctx["results"]] == [below_floor.id]
    assert below_floor.id not in ctx["canonical_ids"]
    valuation.reset_mock()

    result, _ = _serve(consumer, below_floor.id, args)

    assert result is None
    # Search still values its explicit display extra; there is no second full-board run.
    assert valuation.call_count == 1
    assert len(ctx["canonical_results"]) == 201
    assert all(row.player.id != below_floor.id for row in ctx["canonical_results"])


def test_redraft_counts_distinguish_capped_and_exactly_200_matches(synthetic_board, monkeypatch):
    from flask import render_template

    monkeypatch.setattr(app_module, "render_template", render_template)
    client = app_module.app.test_client()
    for position, count in (("", "Top 200 of 201 players"), ("SS", "200 players")):
        response = client.get("/rankings", query_string={"cats": "HR", "pcats": "K", "position": position})
        page = BeautifulSoup(response.data, "html.parser")
        assert page.select_one(".results-meta span").get_text(strip=True) == count
        # A capped board pages to the rest instead of telling the reader to search for it.
        pager = page.select_one("table + nav.board-pager")
        assert (pager is not None) == (position == "")
        if pager:
            assert "1–200 of 201 players" in pager.get_text(" ", strip=True)
            assert pager.find("a", string="Next →")["href"].endswith("page=2")
            assert pager.find("a", string="← Previous") is None
        assert "Search or filter to find the rest" not in page.get_text()


def test_filtered_board_and_both_cards_keep_raw_value_in_the_card_explanation(synthetic_board, monkeypatch):
    from flask import render_template

    target, _, _ = synthetic_board
    monkeypatch.setattr(app_module, "render_template", render_template)
    args = {"mode": "categories", "cats": "HR", "pcats": "K", "position": "OF", "search": target.name}
    ctx = app_module._build_context(MultiDict(args))
    result = ctx["results"][0]
    assert result.player.id == target.id and result.total_value < 0
    expected = app_module._redraft_scaled_value(result.total_value, ctx["redraft_value_scale"])
    client = app_module.app.test_client()
    card = f"/player/{target.id}"
    for path, headers in [("/redraft", {}), (card, {}), (card, {"HX-Request": "true"})]:
        response = client.get(path, query_string=args, headers=headers)
        assert response.status_code == 200
        page = BeautifulSoup(response.data, "html.parser")
        score = f"{expected:.1f}"
        if path == "/redraft":
            cell = page.select_one("tr.player-row td.col-value")
            assert cell.strong.get_text(strip=True) == score
            assert page.select_one(".results-meta").get_text(" ", strip=True).endswith("1 player")
            assert cell["data-sort-value"] == str(result.total_value)
            assert "raw season value" not in page.get_text(" ", strip=True).lower()
        else:
            detail = page.select_one(".player-detail")
            assert detail.select_one(".card-kpis strong").get_text(strip=True) == f"{score}/100"
            assert detail.select_one(".card-rank-note").get_text(" ", strip=True) == (
                "Overall is his rank on this Redraft board. Ranks follow your league's scoring settings."
            )
            explanation = detail.find("summary", string="How we got this").parent.extract()
            assert "open" not in explanation.attrs
            assert f"raw season value of {result.total_value:.2f}" in explanation.get_text(" ", strip=True)
            assert "raw season value" not in detail.get_text(" ", strip=True).lower()
