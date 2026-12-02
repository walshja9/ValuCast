"""Established-player membership and frozen calibrated workload."""

import json
from copy import deepcopy
from dataclasses import replace

import pytest

from league_values.models import PlayerPool, PlayerProjection
import mlb.dynasty as dynasty


@pytest.fixture(autouse=True)
def _fixed_season(monkeypatch):
    monkeypatch.setattr(dynasty.season_config, "CONTEXT_SEASON", 2026)
    monkeypatch.setattr(dynasty.season_config, "TARGET_SEASON", 2027)


def _player(role="H", volume=10, mlbam="1"):
    pool = {"H": PlayerPool.HITTER, "SP": PlayerPool.STARTER, "RP": PlayerPool.RELIEVER}[role]
    stats = {"PA": volume, "AB": volume * .8, "H": volume * .24, "HR": volume * .04,
             "R": volume * .13, "RBI": volume * .13, "SB": volume * .02, "SO": volume * .2,
             "BB": volume * .1, "1B": volume * .15, "2B": volume * .04, "3B": volume * .01,
             "AVG": .3, "OBP": .36, "SLG": .5, "OPS": .86} if role == "H" else {
                 "IP": volume, "K": volume, "W": volume / 12, "QS": volume / 9,
                 "SV": 0, "HLD": 0, "ER": volume / 3, "BB": volume / 4,
                 "H_ALLOWED": volume, "ERA": 3., "WHIP": 1.25, "K_BB": 4., "K_9": 9., "BB_9": 2.25}
    return PlayerProjection(id=f"p-{mlbam}-{role}", name=f"Player {mlbam}", pool=pool,
                            stats=stats, positions=("SS" if role == "H" else role,), metadata={"mlbam_id": mlbam})


def _history(role="H", latest=150, previous=0, older=0):
    return {"schema_version": 1, "latest_completed_season": 2026,
            "coefficients": {r: {"a": 5., "b1": .7, "b2": .1} for r in ("H", "SP", "RP")},
            "players": {"1": {role: {"2024": older, "2025": previous, "2026": latest}}}}


def _admit(player, history):
    eligible = dynasty.filter_by_playing_time([player], hitter_pa=100, sp_ip=40, rp_ip=20)
    return dynasty._established_players([player], eligible, history)


@pytest.mark.parametrize("role,annual,total", [("H", 150, 300), ("SP", 30, 60), ("RP", 30, 60)])
@pytest.mark.parametrize("case", ["annual_equal", "annual_below", "sum_equal", "sum_below"])
def test_r1_role_boundaries(role, annual, total, case):
    player = _player(role)
    history = {"annual_equal": _history(role, annual), "annual_below": _history(role, annual - .01),
               "sum_equal": _history(role, 0, total / 2, total / 2),
               "sum_below": _history(role, 0, total / 2, total / 2 - .01)}[case]
    assert bool(_admit(player, history)) is (case in {"annual_equal", "sum_equal"})


@pytest.mark.parametrize("role,latest,previous", [("H", 400, 300), ("SP", 120, 100), ("RP", 60, 50)])
def test_r2p_arithmetic_scales_all_counts_and_preserves_rates(role, latest, previous):
    player = _player(role)
    original = deepcopy(player.stats)
    admitted = _admit(player, _history(role, latest, previous))[0]
    expected = 5 + .7 * latest + .1 * previous
    for stat, value in original.items():
        assert admitted.stats[stat] == pytest.approx(value if stat in dynasty.ROS_RATE_STATS else value * expected / 10)
    assert player.stats == original
    assert admitted.metadata["established_workload"]["workload"] == pytest.approx(expected)


def test_r2p_zero_floor():
    history = _history()
    history["coefficients"]["H"] = {"a": -200., "b1": 0., "b2": 0.}
    assert _admit(_player(), history)[0].stats["PA"] == 0


@pytest.mark.parametrize("role,volume", [("H", 100), ("SP", 40), ("RP", 20)])
def test_passing_floor_player_is_unchanged_even_if_history_qualifies(role, volume):
    player = _player(role, volume)
    admitted = _admit(player, _history(role, 1000))
    assert admitted == [player]
    assert admitted[0] is player
    assert "established_workload" not in admitted[0].metadata


def test_ordinary_starter_workload_note_reaches_snapshot_without_changing_price(monkeypatch):
    from scripts.build_public_dynasty_snapshot import _mlb_rows
    from web.public_snapshot_models import PublicSnapshotRow

    monkeypatch.setattr(dynasty, "ESTABLISHED_PLAYERS", True)
    players = [_player("SP", volume=60), _player("H", volume=500, mlbam="2")]
    identities = {key: {"birth_date": "1997-07-14"} for key in ("1", "2")}
    run = dict(generated_at="2026-12-02", identities=identities)
    history = _history("SP", latest=35, previous=160, older=140)
    baseline = dynasty.build_mlb_dynasty_layer(players, established_history=dict(history, players={}), **run)
    candidate = dynasty.build_mlb_dynasty_layer(players, established_history=history, **run)
    records = _mlb_rows(candidate, run["generated_at"], identities)
    row = PublicSnapshotRow.from_snapshot(next(r for r in records if r["mlbam_id"] == 1))
    assert row.starter_workload == {"projected": 60, "seasons": [(2026, "35"), (2025, "160"), (2024, "140")]}
    assert "established_workload" not in row.context["components"]
    for record in candidate["players"]:
        record["components"].pop("starter_workload", None)
    assert candidate == baseline


@pytest.mark.parametrize("projected,latest,previous,older,relief", [
    (100, 75, 150, 150, 0),  # exactly half the reference last season
    (120, 35, 160, 160, 0),  # exactly 75% of reference projected
    (60, 0, 150, 150, 80),   # last season spent in relief still counts
    (60, 30, 119, 100, 0),   # neither season reached a starter's reference workload
])
def test_ordinary_starter_requires_evidence_of_a_sharp_drop(projected, latest, previous, older, relief):
    history = _history("SP", latest=latest, previous=previous, older=older)
    history["players"]["1"]["RP"] = {"2026": relief}
    assert dynasty._starter_workload_drop(_player("SP", volume=projected), history) is None


def test_missing_id_and_other_historical_role_do_not_admit():
    assert _admit(_player(mlbam=""), _history()) == []
    assert _admit(_player("SP"), _history("RP", 100)) == []


@pytest.mark.parametrize("pool,positions,role", [(PlayerPool.STARTER, ("RP",), "SP"),
    (PlayerPool.RELIEVER, ("SP",), "RP"), (PlayerPool.PITCHER, ("SP", "RP"), "SP"),
    (PlayerPool.PITCHER, ("RP",), "RP")])
def test_projection_pool_controls_role(pool, positions, role):
    player = replace(_player("SP"), pool=pool, positions=positions)
    assert _admit(player, _history(role, 100))[0].metadata["established_workload"]["role"] == role


def test_zero_projected_workload_does_not_invent_rates():
    assert _admit(_player(volume=0), _history()) == []


@pytest.mark.parametrize("missing_pa", [False, True])
def test_positive_ab_cannot_supply_missing_or_zero_pa(missing_pa):
    player = _player()
    stats = dict(player.stats, PA=0)
    if missing_pa:
        del stats["PA"]
    player = replace(player, stats=stats)
    assert _admit(player, _history()) == []


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1, "150", True])
def test_invalid_history_workload_is_rejected(value):
    with pytest.raises(ValueError, match="history workload"):
        _admit(_player(), _history(latest=value))


def test_stale_history_and_nonfinite_coefficients_are_rejected():
    history = _history()
    history["latest_completed_season"] = 2025
    with pytest.raises(ValueError, match="season"):
        _admit(_player(), history)
    history = _history()
    history["coefficients"]["H"]["a"] = float("nan")
    with pytest.raises(ValueError, match="coefficient"):
        _admit(_player(), history)


def test_flag_off_ignores_history_and_serialized_payload_is_identical(monkeypatch):
    monkeypatch.setattr(dynasty, "ESTABLISHED_PLAYERS", False)
    monkeypatch.setattr(dynasty, "ESTABLISHED_HISTORY_PATH", None)
    players = [_player(volume=600), _player("SP", volume=180, mlbam="2")]
    base = dynasty.build_mlb_dynasty_layer(players, "2026-12-01")
    with_bad_history = dynasty.build_mlb_dynasty_layer(players, "2026-12-01", established_history={"invalid": True})
    assert json.dumps(base, sort_keys=True) == json.dumps(with_bad_history, sort_keys=True)


def test_build_admits_established_player_through_existing_availability_chain(monkeypatch):
    monkeypatch.setattr(dynasty, "ESTABLISHED_PLAYERS", True)
    players = [_player("H", volume=10), _player("SP", volume=180, mlbam="2")]
    availability = {"validation": {"ready_for_mlb_dynasty_layer": True, "profile_count": 1},
                    "profiles": [{"mlbam_id": 1, "status": "injured", "list_type": "60-day injured list"}]}
    payload = dynasty.build_mlb_dynasty_layer(players, "2026-12-01", established_history=_history(latest=400),
        identities={"1": {"birth_date": "2000-01-01"}, "2": {"birth_date": "1998-01-01"}}, availability=availability)
    row = next(p for p in payload["players"] if p["mlbam_id"] == 1)
    assert row["stat_line"]["stats"]["PA"] == 285
    assert row["components"]["established_workload"]["workload"] == 285
    chain = row["components"]["chain"]
    assert chain["availability_discount"] == .08
    assert chain["T"] == pytest.approx(chain["table_value"] * .92, abs=1e-6)
