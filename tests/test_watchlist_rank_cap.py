"""Watched players resolve beyond the board's 200-row display limit."""
from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from werkzeug.datastructures import MultiDict

import app as app_module
from league_values.models import PlayerProjection


@pytest.fixture
def watchlist_board(monkeypatch):
    players = [
        PlayerProjection(
            id=f"watch-{index}", name=f"Watch {index}", pool="hitter",
            positions=("OF",), stats={"PA": 400, "HR": index + 1},
            metadata={"mlbam_id": 900000 + index},
        )
        for index in range(201)
    ]
    active = SimpleNamespace(
        as_of="synthetic-watchlist", player_count=len(players),
        get_all=lambda: list(players),
    )
    monkeypatch.setattr(app_module, "_active_store", lambda source: active)
    monkeypatch.setattr(app_module, "_ineligible_mlbam_ids", lambda: frozenset())
    monkeypatch.setattr(app_module, "_mlb_availability_by_id", lambda: {})
    monkeypatch.setattr(app_module, "_REDRAFT_BUNDLE_CACHE", OrderedDict())
    monkeypatch.setattr(app_module, "_my_players_fallbacks", lambda active: {})
    return players


def test_watchlist_resolves_redraft_player_ranked_201(watchlist_board):
    args = MultiDict({"cats": "HR", "pcats": "K"})
    board = app_module._build_context(args)
    assert len(board["results"]) == 200
    assert len(board["canonical_results"]) == 201
    assert board["canonical_results"][-1].player is watchlist_board[0]

    rows = app_module._my_players_context(args, ["900000_hitter"])["watch_rows"]

    assert len(rows) == 1
    assert rows[0]["resolved"] is True
    assert rows[0]["rank_label"] == "#201"
    assert rows[0]["value_label"] == f"{board['canonical_results'][-1].total_value:.2f}"


def test_redraft_watchlist_keeps_board_order_and_unavailable_fallback(watchlist_board):
    rows = app_module._my_players_context(
        MultiDict({"cats": "HR", "pcats": "K"}),
        ["900000_hitter", "999999_hitter", "900200_hitter"],
    )["watch_rows"]

    assert [row["key"] for row in rows] == [
        "900200_hitter", "900000_hitter", "999999_hitter",
    ]
    assert [row["resolved"] for row in rows] == [True, True, False]


@pytest.mark.parametrize("mode", ["dd_dynasty", "prospects"])
def test_watchlist_dynasty_branch_requests_full_board(monkeypatch, mode):
    monkeypatch.setattr(app_module, "SCOUT_MANIFEST", None)  # This fixture builds legacy rows.
    rows = [
        SimpleNamespace(
            id=f"dynasty-{index}", mlbam_id=900000 + index, role="hitter",
            name=f"Dynasty {index}", is_prospect=mode == "prospects",
            dynasty_rank=index + 1, prospect_rank=index + 1, scouting_rank=index + 1,
            dynasty_value=50.0, team="FA", positions=("OF",),
            availability_status_label=None, status="active",
        )
        for index in range(201)
    ]
    built = []

    def build_context(args, *, full_export=False):
        built.append(full_export)
        return {"dd_rows": rows[:] if full_export else rows[:200],
                "row_limit": None if full_export else 200}

    def apply_prospects(context, args):
        context["dd_rows"] = rows[:context["row_limit"]]
        context["prospect_valuation"] = {"rows": {
            row.id: {"rank": row.prospect_rank, "value": row.dynasty_value} for row in rows}}

    apply = Mock(side_effect=apply_prospects)
    monkeypatch.setattr(app_module, "dd_store", SimpleNamespace(is_available=True))
    monkeypatch.setattr(app_module, "_build_dynasty_context", build_context)
    monkeypatch.setattr(app_module, "_apply_prospect_board_context", apply)
    monkeypatch.setattr(app_module, "_my_players_fallbacks", lambda active: {})
    momentum = Mock(return_value=None)
    monkeypatch.setattr(app_module, "_value_momentum_label", momentum)

    watched = app_module._my_players_context(
        MultiDict({"mode": mode}), ["900200_hitter"]
    )["watch_rows"]

    assert built == [True]
    assert apply.call_count == (1 if mode == "prospects" else 0)
    assert len(watched) == 1
    assert watched[0]["key"] == "900200_hitter"
    assert watched[0]["resolved"] is True
    assert watched[0]["rank_label"] == "#201"
    momentum.assert_called_once_with(rows[-1])


def test_unwatched_redraft_players_are_not_materialised(monkeypatch):
    watched = SimpleNamespace(
        id="watched", name="Watched", pool="hitter", positions=("OF",),
        metadata={"mlbam_id": 900001},
    )
    unwatched = SimpleNamespace(pool="hitter", metadata={"mlbam_id": 900002})
    results = [SimpleNamespace(player=unwatched),
               SimpleNamespace(player=watched, total_value=12.0)]
    monkeypatch.setattr(app_module, "_build_context", lambda args: {
        "canonical_results": results, "active_store": None,
        "overall_ranks": {"watched": 2},
    })
    monkeypatch.setattr(app_module, "_my_players_fallbacks", lambda active: {})

    rows = app_module._my_players_context(MultiDict(), ["900001_hitter"])["watch_rows"]

    assert [row["key"] for row in rows] == ["900001_hitter"]
    assert rows[0]["resolved"] is True
