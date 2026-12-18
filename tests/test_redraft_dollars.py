"""Replacement dollars and their URL contract use invented, complete pools."""
import csv
import io
import re
from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from werkzeug.datastructures import MultiDict

import app as app_module
from league_values.models import (
    CategorySpec, LeagueConfig, PlayerPool, PlayerProjection, ScoringMode, ValuationResult,
)
from web.league_settings import (
    _BOUNDS, RedraftSettings, parse_redraft_settings,
)


def _result(player_id, value, pool=PlayerPool.HITTER):
    player = PlayerProjection(
        player_id, player_id, pool, {"PA": 600, "IP": 180},
        positions=("OF",) if pool == PlayerPool.HITTER else ("SP",),
    )
    return ValuationResult(player, value, {}, {}, {})


def _results():
    return sorted(
        [_result(f"h-{i}", 300 - i) for i in range(300)]
        + [_result(f"p-{i}", 150 - i, PlayerPool.STARTER) for i in range(150)],
        key=lambda result: result.total_value, reverse=True,
    )


def _dollars(results, settings=None):
    return app_module._compute_replacement_dollars(results, settings or RedraftSettings())


def test_dollars_spend_the_league_budget():
    dollars = _dollars(_results())
    assert sum(dollars.values()) == pytest.approx(2400, abs=0.05 * 276)


def test_every_rostered_player_gets_at_least_one_dollar():
    dollars = _dollars(_results())
    paid = [value for value in dollars.values() if value > 0]
    assert len(paid) == 12 * (14 + 9)
    assert min(paid) >= 1


def test_player_after_the_cutoff_gets_zero():
    dollars = _dollars(_results())
    assert dollars["h-167"] >= 1
    assert dollars["h-168"] == 0
    assert dollars["p-107"] >= 1
    assert dollars["p-108"] == 0


def test_equal_surplus_pays_equal_dollars_across_pools():
    results = [_result(f"h-{i}", value) for i, value in enumerate([5, 4, 3, 2, 1, 0.5])]
    results += [_result(f"p-{i}", value, PlayerPool.RELIEVER)
                for i, value in enumerate([4, 2, 1])]
    dollars = _dollars(results, RedraftSettings(teams=2, budget=10, hit_slots=2, pit_slots=1))
    assert dollars == {"h-0": 5, "h-1": 4, "h-2": 3, "h-3": 2,
                       "h-4": 0, "h-5": 0, "p-0": 4, "p-1": 2, "p-2": 0}


def test_dollars_monotone_within_pool():
    results = _results()
    dollars = _dollars(list(reversed(results)))
    for pool in (PlayerPool.HITTER, PlayerPool.STARTER):
        values = [dollars[r.player.id] for r in results if r.player.pool == pool]
        assert values == sorted(values, reverse=True)


def test_roto_engine_scale_preserves_replacement_dollars():
    config = LeagueConfig(
        name="Invented Roto dollars", scoring_mode=ScoringMode.ROTO,
        categories=(
            CategorySpec(id="HR", label="HR", pool=PlayerPool.HITTER, stat="HR"),
            CategorySpec(id="K", label="K", pool=PlayerPool.PITCHER, stat="K"),
        ),
    )
    players = [
        PlayerProjection(f"h-{i}", f"Hitter {i}", PlayerPool.HITTER,
                         {"HR": 300 - i, "PA": 600}, positions=("OF",))
        for i in range(300)
    ] + [
        PlayerProjection(f"p-{i}", f"Pitcher {i}", PlayerPool.STARTER,
                         {"K": 2 * (150 - i), "IP": 180}, positions=("SP",))
        for i in range(150)
    ]
    scaled = app_module._redraft_value_players(players, config)
    # A zero spread skips the divisor, reproducing the prior SGP scale.
    with patch("league_values.engine._mean_stddev", return_value=(0.0, 0.0)):
        unscaled = app_module._redraft_value_players(players, config)
    assert unscaled[0].total_value > 10 * scaled[0].total_value
    assert _dollars(scaled) == _dollars(unscaled)


def test_small_pool_uses_last_player_as_replacement():
    dollars = _dollars([_result("a", 5), _result("b", 3), _result("c", 1)])
    assert dollars == {"a": 1599, "b": 800, "c": 1}


def test_missing_pitcher_pool_does_not_crash():
    dollars = _dollars([_result(f"h-{i}", 200 - i) for i in range(200)])
    assert sum(value > 0 for value in dollars.values()) == 168
    assert sum(dollars.values()) == pytest.approx(2400, abs=0.05 * 168)
    assert _dollars([]) == {}


def test_all_equal_values_pay_only_floors():
    results = [_result(f"h-{i}", 5) for i in range(200)]
    results += [_result(f"p-{i}", 5, PlayerPool.PITCHER) for i in range(120)]
    dollars = _dollars(results)
    assert sum(dollars.values()) == 276
    assert set(dollars.values()) == {0, 1}


def test_teams_and_budget_change_dollars():
    dollars = _dollars(_results(), RedraftSettings(teams=14, budget=260))
    assert sum(value > 0 for value in dollars.values()) == 14 * 23
    assert sum(dollars.values()) == pytest.approx(3640, abs=0.05 * 14 * 23)


def test_non_finite_totals_are_ignored():
    results = _results()
    invalid = [_result("nan", float("nan")), _result("inf", float("inf")),
               _result("negative-inf", -float("inf"), PlayerPool.STARTER)]
    dollars = _dollars(invalid + results)
    assert all(dollars[r.player.id] == 0 for r in invalid)
    assert {r.player.id: dollars[r.player.id] for r in results} == _dollars(results)


def test_redraft_settings_defaults_and_valid_params():
    assert parse_redraft_settings({}) == RedraftSettings(12, 200, 14, 9)
    settings = parse_redraft_settings({"teams": "10", "budget": "300",
                                      "hit_slots": "13", "pit_slots": "8"})
    assert settings == RedraftSettings(10, 300, 13, 8)
    assert settings.total_budget == 3000


def test_redraft_settings_clamp_and_keep_dynasty_bounds_separate():
    assert parse_redraft_settings({"teams": "99", "budget": "5",
                                  "hit_slots": "99", "pit_slots": "0"}) == RedraftSettings(30, 100, 20, 3)
    assert parse_redraft_settings({"teams": "0", "budget": "9999",
                                  "hit_slots": "0", "pit_slots": "99"}) == RedraftSettings(4, 1000, 5, 15)
    assert "hit_slots" not in _BOUNDS and "pit_slots" not in _BOUNDS


def test_redraft_settings_garbage_uses_defaults():
    assert parse_redraft_settings({"teams": "abc", "budget": None,
                                  "hit_slots": "", "pit_slots": "9.5"}) == RedraftSettings()


@pytest.fixture
def dollar_board(monkeypatch):
    results = _results()
    active = SimpleNamespace(as_of="invented-dollar-board", player_count=len(results))
    monkeypatch.setattr(app_module, "_active_store", lambda source: active)
    monkeypatch.setattr(app_module, "_valuation_players", lambda **kwargs: [])
    monkeypatch.setattr(app_module, "_redraft_value_players", lambda players, config: list(results))
    monkeypatch.setattr(app_module, "_REDRAFT_BUNDLE_CACHE", OrderedDict())
    return app_module.app.test_client()


def test_bundle_settings_change_cache_key_and_preserve_positional_callers(dollar_board):
    args = MultiDict({"teams": "12", "budget": "200"})
    first = app_module._build_context(args)
    assert len(first["results"]) == 200
    assert len(first["dollar_values"]) == 450
    assert sum(value > 0 for value in first["dollar_values"].values()) == 276
    assert first["dollar_values"] is app_module._build_context(args)["dollar_values"]
    for name, value in (("teams", "14"), ("budget", "260"),
                        ("hit_slots", "15"), ("pit_slots", "10")):
        changed = app_module._build_context(MultiDict({**dict(args), name: value}))
        assert changed["dollar_values"] is not first["dollar_values"]
        assert changed["dollar_values"] != first["dollar_values"]
    active = app_module._active_store("")
    legacy = app_module._redraft_board_bundle(
        active, first["config"], "steamer", active.as_of, "categories",
        tuple(first["cats"]), tuple(first["pcats"]), "", (), False, (),
    )
    assert legacy["dollar_values"] is first["dollar_values"]


def test_export_spends_requested_budget_and_summary_uses_settings(dollar_board):
    response = dollar_board.get("/export?teams=10&budget=300")
    assert response.status_code == 200
    rows = list(csv.DictReader(io.StringIO(response.get_data(as_text=True))))
    assert len(rows) == 450
    assert sum(float(row["Auction $"]) for row in rows) == pytest.approx(3000, abs=0.05 * 230)
    context = app_module._build_context(MultiDict({"teams": "10", "budget": "300"}))
    assert "10 teams \u00b7 $300 budget" in context["config_summary"]
    assert context["redraft_settings"] == RedraftSettings(teams=10, budget=300)
    for mode in ("points", "roto"):
        context = app_module._build_context(MultiDict({"teams": "10", "budget": "300", "mode": mode}))
        assert "10 teams \u00b7 $300 budget" in context["config_summary"]


def test_export_keeps_filters_without_the_display_cap(dollar_board):
    response = dollar_board.get("/export?pool=hitter")
    rows = list(csv.DictReader(io.StringIO(response.get_data(as_text=True))))
    assert len(rows) == 300
    assert all(row["Player"].startswith("h-") for row in rows)


def test_redraft_url_settings_survive_form_and_replaced_url(dollar_board):
    query = "teams=10&budget=300&hit_slots=13&pit_slots=8"
    response = dollar_board.get("/?" + query)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    for name, value in (("teams", 10), ("budget", 300), ("hit_slots", 13), ("pit_slots", 8)):
        # League settings are visible fields in the Set my league panel, not hidden inputs.
        assert f'type="number" name="{name}" value="{value}"' in html
        assert f'type="hidden" name="{name}"' not in html
    response = dollar_board.get("/rankings?" + query, headers={"HX-Request": "true"})
    assert response.status_code == 200
    assert response.headers["HX-Replace-Url"] == "/redraft?" + query
    default = dollar_board.get("/rankings", headers={"HX-Request": "true"})
    assert default.headers["HX-Replace-Url"] == "/redraft"


def test_slot_params_have_distinct_png_cache_keys():
    with app_module.app.test_request_context("/invented.png"):
        default = app_module._png_cache_key()
    for query in ("hit_slots=15", "pit_slots=10"):
        with app_module.app.test_request_context("/invented.png?" + query):
            assert app_module._png_cache_key() != default


def test_ranking_template_rounds_dollars(dollar_board):
    context = app_module._build_context(MultiDict())
    context["results"] = context["results"][:1]
    context["dollar_values"] = {context["results"][0].player.id: 5.9}
    with app_module.app.test_request_context("/"):
        html = app_module.render_template("partials/rankings_table.html", **context)
    assert re.search(r'class="col-dollars[^\"]*">\s*\$6\s*</td>', html)
