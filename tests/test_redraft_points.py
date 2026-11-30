"""Partial points controls override the preset without dropping other rules."""
from collections import OrderedDict
from types import SimpleNamespace

import pytest
from werkzeug.datastructures import MultiDict

import app as app_module
from league_values.engine import value_players
from league_values.models import PlayerPool, PlayerProjection, PointRule
from web.category_registry import POINTS_PRESETS
from web.config_builder import build_config


@pytest.fixture
def points_players():
    return [
        PlayerProjection(
            "bat", "Invented Bat", "hitter",
            {"PA": 600, "R": 3, "HR": 2, "BB": 10},
        ),
        PlayerProjection(
            "arm", "Invented Starter", "starter",
            {"IP": 180, "K": 100, "W": 10, "ER": 50,
             "H_ALLOWED": 120, "HR": 2, "BB": 10},
        ),
        PlayerProjection(
            "pen", "Invented Reliever", "reliever", {"IP": 65, "BB": 10},
        ),
    ]


def _scores(players, config):
    return {result.player.id: result.total_value for result in value_players(players, config)}


def test_lone_pt_override_keeps_the_rest_of_the_preset():
    config = build_config(mode="points", pt_params={"HR": 6.0})
    rules = {(rule.stat, rule.pool.value): rule.points for rule in config.point_rules}

    assert rules[("HR", "hitter")] == 6.0
    assert rules[("IP", "pitcher")] == 3.0
    assert rules[("W", "pitcher")] == 5.0
    assert len(config.point_rules) == len(POINTS_PRESETS["default"])
    assert all(
        rules[(rule.stat, rule.pool.value)] == rule.points
        for rule in POINTS_PRESETS["default"] if rule.stat != "HR"
    )


def test_pt_only_changes_the_named_stat(points_players):
    before = _scores(points_players, build_config(mode="points"))
    after = _scores(points_players, build_config(mode="points", pt_params={"HR": 6.0}))

    assert after["arm"] == before["arm"]
    assert after["pen"] == before["pen"]
    assert after["bat"] == before["bat"] + 4.0


def test_full_form_submission_matches_old_behaviour(points_players):
    form_defaults = {
        "R": 1, "RBI": 1, "1B": 1, "2B": 2, "3B": 3,
        "HR": 4, "BB": 1, "SB": 2, "CS": -1,
        "IP": 3, "K": 1, "W": 5, "SV": 5, "HLD": 0,
        "QS": 0, "ER": -2, "BB_P": -0.5, "H_ALLOWED": -0.5,
    }
    config = build_config(mode="points", pt_params=form_defaults)

    assert len(form_defaults) == 18
    assert config.point_rules == POINTS_PRESETS["default"] + (
        PointRule(stat="HLD", points=0, pool=PlayerPool.PITCHER),
        PointRule(stat="QS", points=0, pool=PlayerPool.PITCHER),
    )
    assert _scores(points_players, config) == _scores(points_players, build_config(mode="points"))


def test_points_context_lone_hr_override_keeps_positive_pitchers(monkeypatch, points_players):
    active = SimpleNamespace(
        as_of="synthetic-partial-points", player_count=len(points_players),
        get_all=lambda: list(points_players),
    )
    monkeypatch.setattr(app_module, "_active_store", lambda source: active)
    monkeypatch.setattr(app_module, "_ineligible_mlbam_ids", lambda: frozenset())
    monkeypatch.setattr(app_module, "_REDRAFT_BUNDLE_CACHE", OrderedDict())

    context = app_module._build_context(MultiDict([("mode", "points"), ("pt_HR", "5")]))

    assert any(
        result.player.pool in (PlayerPool.PITCHER, PlayerPool.STARTER, PlayerPool.RELIEVER)
        and result.total_value > 0
        for result in context["canonical_results"]
    )


@pytest.mark.parametrize("overrides,expected_deltas", [
    ({"BB": 2}, {"bat": 10, "arm": 0, "pen": 0}),
    ({"BB_P": -1}, {"bat": 0, "arm": -5, "pen": -5}),
])
def test_bb_is_role_specific(points_players, overrides, expected_deltas):
    before = _scores(points_players, build_config(mode="points"))
    after = _scores(points_players, build_config(mode="points", pt_params=overrides))

    assert {key: after[key] - before[key] for key in before} == expected_deltas


def test_legacy_rules_keep_their_explicit_all_pool_contract(points_players):
    config = build_config(mode="points", rules_str="HR:6,BB:2")

    assert config.point_rules == (PointRule(stat="HR", points=6), PointRule(stat="BB", points=2))
    assert _scores(points_players, config) == {"bat": 32, "arm": 32, "pen": 20}


@pytest.mark.parametrize("points", ["garbage", "nan", "inf", "-inf"])
def test_invalid_pt_override_keeps_default_preset(points):
    config = build_config(mode="points", pt_params={"HR": points})

    assert config.point_rules == POINTS_PRESETS["default"]
