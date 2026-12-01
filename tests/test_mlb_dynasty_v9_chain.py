"""Tests for V9 replacement pricing and the MLB dynasty value chain."""

from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest

import mlb.dynasty as dynasty
import scraper.season as season_config
from league_values.models import ValuationResult
from mlb.playing_time_role import _dynasty_lookup
from mlb.value_table import (
    EXPECTED_LEAGUE,
    HORIZON_YEARS,
    PRESETS,
    cached_value_table,
    order_value,
    score,
    table_value,
)
from test_mlb_dynasty_layer import _hitter, _pitcher, _reliever, preseason_phase


def _result(player, value):
    return ValuationResult(player, float(value), {}, {}, {})


@pytest.fixture
def full_pool():
    hitters = [
        _result(
            replace(_hitter(player_id=f"h{i}", mlbam_id=str(1000 + i)), positions=("DH",)),
            229 - i,
        )
        for i in range(229)
    ]
    hitters += [
        _result(
            replace(_hitter(player_id=f"c{i}", mlbam_id=str(2000 + i)), positions=("C",)),
            -i,
        )
        for i in range(16)
    ]
    pitchers = [
        _result(_pitcher(player_id=f"p{i}", mlbam_id=str(3000 + i)), 148 - i)
        for i in range(148)
    ]
    return hitters, pitchers


def test_dollar_step_position_level_binds_below_overall_replacement(full_pool):
    hitters, pitchers = full_pool
    priced = dynasty._dollar_step(hitters, pitchers, points=False, league=EXPECTED_LEAGUE)

    assert priced["hitter_replacement"] == 1.0
    assert priced["position_replacement"] == {"C": -15.0}
    rate = priced["dollars_per_unit"]["hitter"]
    assert priced["hitter_dollars"][229] == pytest.approx(1.0 + 15.0 * rate)
    assert priced["hitter_dollars"][-1] == 1.0
    assert priced["hitter_dollars"][228] == 1.0


def test_dollar_step_full_pool_category_rates(full_pool):
    hitters, pitchers = full_pool
    priced = dynasty._dollar_step(hitters, pitchers, points=False, league=EXPECTED_LEAGUE)
    positive_h = sum(range(229)) + sum(range(16))
    positive_p = sum(range(148))
    rate_h = (0.67 * 3900 - 228) / positive_h
    rate_p = (0.33 * 3900 - 147) / positive_p

    assert priced["pitcher_replacement"] == 1.0
    assert priced["dollars_per_unit"] == pytest.approx({"hitter": rate_h, "pitcher": rate_p})
    assert priced["hitter_dollars"][0] == pytest.approx(1.0 + 228.0 * rate_h)
    assert priced["pitcher_dollars"][0] == pytest.approx(1.0 + 147.0 * rate_p)


def test_dollar_step_points_uses_one_rate(full_pool):
    hitters, pitchers = full_pool
    priced = dynasty._dollar_step(hitters, pitchers, points=True, league=EXPECTED_LEAGUE)
    positive_h = sum(range(229)) + sum(range(16))
    positive_p = sum(range(148))
    rate = (3900 - 375) / (positive_h + positive_p)

    assert priced["dollars_per_unit"] == pytest.approx({"hitter": rate, "pitcher": rate})
    assert priced["hitter_dollars"][0] == pytest.approx(1.0 + 228.0 * rate)
    assert priced["pitcher_dollars"][0] == pytest.approx(1.0 + 147.0 * rate)


@pytest.mark.parametrize("points", [False, True])
@pytest.mark.parametrize("role,slots,share", [("hitter", 228, 0.67), ("pitcher", 147, 0.33)])
def test_dollar_step_small_single_role_pool(points, role, slots, share):
    player = replace(_hitter(), positions=("DH",)) if role == "hitter" else _pitcher()
    results = [_result(player, value) for value in (8, 3, 1)]
    hitters, pitchers = (results, []) if role == "hitter" else ([], results)
    priced = dynasty._dollar_step(hitters, pitchers, points=points, league=EXPECTED_LEAGUE)
    rate = (3900 * 2 / 375 - 2) / 9 if points else (share * 3900 * 2 / slots - 2) / 9
    other = "pitcher" if role == "hitter" else "hitter"

    assert priced[f"{role}_replacement"] == 1.0
    assert priced[f"{other}_replacement"] is None
    assert priced[f"{role}_dollars"] == pytest.approx([1 + 7 * rate, 1 + 2 * rate, 1])
    assert priced[f"{other}_dollars"] == []
    assert priced["dollars_per_unit"] == pytest.approx({role: rate, other: 0.0})


@pytest.mark.parametrize("points", [False, True])
@pytest.mark.parametrize("role", ["hitter", "pitcher"])
def test_dollar_step_one_row(points, role):
    result = _result(_hitter() if role == "hitter" else _pitcher(), -7)
    hitters, pitchers = ([result], []) if role == "hitter" else ([], [result])
    priced = dynasty._dollar_step(hitters, pitchers, points=points, league=EXPECTED_LEAGUE)

    assert priced[f"{role}_replacement"] == -7.0
    assert priced[f"{role}_dollars"] == [1.0]
    assert priced["dollars_per_unit"] == {"hitter": 0.0, "pitcher": 0.0}


@pytest.mark.parametrize("points", [False, True])
def test_dollar_step_equal_values_have_zero_rates(points):
    priced = dynasty._dollar_step(
        [_result(_hitter(), 4), _result(_hitter(), 4)],
        [_result(_pitcher(), -7), _result(_reliever(), -7)],
        points=points,
        league=EXPECTED_LEAGUE,
    )

    assert priced["hitter_dollars"] == priced["pitcher_dollars"] == [1.0, 1.0]
    assert priced["dollars_per_unit"] == {"hitter": 0.0, "pitcher": 0.0}


@pytest.mark.parametrize("points", [False, True])
def test_dollar_step_empty_pool(points):
    assert dynasty._dollar_step([], [], points=points, league=EXPECTED_LEAGUE) == {
        "hitter_dollars": [],
        "pitcher_dollars": [],
        "hitter_replacement": None,
        "pitcher_replacement": None,
        "position_replacement": {},
        "dollars_per_unit": {"hitter": 0.0, "pitcher": 0.0},
    }


@pytest.mark.parametrize("points", [False, True])
def test_dollar_step_preserves_inputs_and_output_order(points):
    hitters = [_result(_hitter(player_id=f"h{i}"), value) for i, value in enumerate((2, 7, 4))]
    pitchers = [_result(_pitcher(player_id=f"p{i}"), value) for i, value in enumerate((9, 1, 6))]
    league = deepcopy(EXPECTED_LEAGUE)
    before = deepcopy((hitters, pitchers, league))
    priced = dynasty._dollar_step(hitters, pitchers, points=points, league=league)
    if points:
        rate_h = rate_p = (3900 * 4 / 375 - 4) / 20
    else:
        rate_h = (0.67 * 3900 * 2 / 228 - 2) / 7
        rate_p = (0.33 * 3900 * 2 / 147 - 2) / 13

    assert (hitters, pitchers, league) == before
    assert priced["hitter_dollars"] == pytest.approx([1, 1 + 5 * rate_h, 1 + 2 * rate_h])
    assert priced["pitcher_dollars"] == pytest.approx([1 + 8 * rate_p, 1, 1 + 5 * rate_p])


def test_order_term_distinguishes_flat_table_regions():
    table = cached_value_table()
    low = table_value(table, "H", 27, -20)
    assert low == table_value(table, "H", 27, -30)
    assert order_value(low, -20, 0.1) == pytest.approx(low - 2.0)
    assert order_value(low, -30, 0.1) == pytest.approx(low - 3.0)
    high = table_value(table, "H", 27, 65)
    assert high == table_value(table, "H", 27, 70)
    assert order_value(high, 65, 0.1) == order_value(high, 70, 0.1) == high
    assert order_value(low, 0, 0.1) == low


def test_scores_rank_by_unrounded_order_then_name_then_text_mlbam(monkeypatch, preseason_phase):
    players = [
        _hitter(player_id="z", mlbam_id="1", name="Zed", metadata={"seasonal_age": 27}),
        _hitter(player_id="a2", mlbam_id="2", name="Alpha", metadata={"seasonal_age": 27}),
        _hitter(player_id="a10", mlbam_id=10, name="Alpha", metadata={"seasonal_age": 27}),
        _hitter(player_id="numeric", mlbam_id="3", name=7, metadata={"seasonal_age": 27}),
        _hitter(player_id="higher", mlbam_id="4", name="Zulu", metadata={"seasonal_age": 28}),
    ]
    engine = SimpleNamespace(value_players=lambda eligible, league: [_result(p, 0) for p in eligible])
    monkeypatch.setattr(
        dynasty, "table_value", lambda table, role, age, dollars: 10.12345649 if age == 28 else 10.12345641
    )
    details = {}
    orders = {}
    scores = dynasty._scores_for_config(
        engine, players, dynasty._dynasty_preset_league("5x5"), 2027, details=details,
        preset_id="5x5", order_by_key=orders,
    )

    rows = details["rows"]
    assert [str(row["result"].player.metadata["mlbam_id"]) for row in rows] == ["4", "3", "10", "2", "1"]
    assert [row["rank"] for row in rows] == [1, 2, 3, 4, 5]
    assert len({round(row["chain"]["order"], 6) for row in rows}) == 1
    assert sorted(set(orders.values())) == [10.12345641, 10.12345649]
    assert len(set(scores.values())) == 1


@pytest.mark.parametrize(
    "birth_date,expected",
    [("2000-05-15", 27), ("2000-06-30", 27), ("2000-07-01", 26),
     (None, None), ("", None), ("not-a-date", None), ("2000-06", None), (20000630, None)],
)
def test_seasonal_age_uses_completed_years_on_june_30(birth_date, expected):
    assert dynasty._seasonal_age(birth_date, 2027) == expected


@pytest.mark.parametrize("preseason,expected", [(True, None), (False, 27)])
def test_attach_seasonal_age_falls_back_only_in_season(monkeypatch, preseason, expected):
    monkeypatch.setattr(season_config, "CONTEXT_SEASON", 2026)
    monkeypatch.setattr(season_config, "TARGET_SEASON", 2027 if preseason else 2026)
    player = _hitter(metadata={"age": 27})
    enriched = dynasty._attach_ages([player], {}, 2027)[0]

    assert enriched.metadata["seasonal_age"] == expected
    assert "seasonal_age" not in player.metadata


@pytest.mark.parametrize("preseason,expected", [(True, None), (False, 27)])
def test_attach_seasonal_age_unparsable_birth_date_falls_back_like_a_missing_one(monkeypatch, preseason, expected):
    monkeypatch.setattr(season_config, "CONTEXT_SEASON", 2026)
    monkeypatch.setattr(season_config, "TARGET_SEASON", 2027 if preseason else 2026)
    player = _hitter(metadata={"age": 27, "mlbam_id": "123"})
    enriched = dynasty._attach_ages([player], {"123": {"birth_date": "not-a-date"}}, 2027)[0]

    assert enriched.metadata["seasonal_age"] == expected


def test_layer_without_seasonal_age_uses_this_season_dollars(preseason_phase):
    payload = dynasty.build_mlb_dynasty_layer(
        [_hitter(metadata={"age": 27}), _hitter(player_id="h2", mlbam_id="2", hr=10, sb=2)],
        "2026-11-29",
    )

    assert payload["validation"]["seasonal_age_count"] == 0
    for row in payload["players"]:
        chain = row["components"]["chain"]
        assert row["age"] is None
        assert chain["seasonal_age"] is None
        assert chain["table_value"] == max(0, chain["dollars"])
    assert max(row["components"]["chain"]["dollars"] for row in payload["players"]) > 1


def test_layer_values_two_way_rows_separately_and_keeps_default_preset_parity(preseason_phase):
    players = [
        _hitter(player_id="two_way_h", mlbam_id="42", name="Two Way"),
        _pitcher(player_id="two_way_p", mlbam_id="42", name="Two Way"),
        _hitter(player_id="peer_h", mlbam_id="43", hr=10, sb=2),
        _pitcher(player_id="peer_p", mlbam_id="44", strikeouts=120, era=4.80),
        _reliever(),
    ]
    identities = {str(player.metadata["mlbam_id"]): {"birth_date": "2000-05-15"} for player in players}
    payload = dynasty.build_mlb_dynasty_layer(players, "2026-11-29", identities=identities)
    two_way = [row for row in payload["players"] if str(row["mlbam_id"]) == "42"]
    table = cached_value_table()

    assert len(payload["players"]) == 5
    assert {row["id"] for row in two_way} == {"vc_mlb_42_hitter", "vc_mlb_42_pitcher"}
    assert {row["components"]["chain"]["table_role"] for row in two_way} == {"H", "SP"}
    assert next(row for row in payload["players"] if row["pool"] == "reliever")["components"]["chain"]["table_role"] == "RP"
    for row in payload["players"]:
        chain = row["components"]["chain"]
        assert row["value_by_preset"]["5x5"] == row["value"] == row["score"]
        assert set(row["value_by_preset"]) == set(PRESETS)
        assert chain["table_value"] == pytest.approx(
            table_value(table, chain["table_role"], 27, chain["dollars"]), abs=1e-6
        )
    assert payload["validation"]["duplicate_identity_count"] == 0


def test_layer_chain_keys_and_six_place_rounding(monkeypatch, preseason_phase):
    unrounded = {}
    original_row = dynasty._row

    def capture_row(result, score, chain, *args, **kwargs):
        unrounded[dynasty.identity_key(result.player)] = dict(chain)
        return original_row(result, score, chain, *args, **kwargs)

    monkeypatch.setattr(dynasty, "_row", capture_row)
    payload = dynasty.build_mlb_dynasty_layer(
        [_hitter(), _hitter(player_id="h2", mlbam_id="2", hr=15, sb=5)],
        "2026-11-29",
        identities={"1": {"birth_date": "2000-05-15"}, "2": {"birth_date": "1998-05-15"}},
        availability={"profiles": [{"mlbam_id": "1", "status": "injured", "list_type": "10-day IL"}]},
    )
    expected_keys = {"table_role", "seasonal_age", "dollars", "table_value", "availability_discount", "T", "order"}
    for row in payload["players"]:
        raw = unrounded[(str(row["mlbam_id"]), row["role"])]
        chain = row["components"]["chain"]
        assert set(chain) == expected_keys
        assert chain == {key: round(value, 6) if isinstance(value, float) else value for key, value in raw.items()}
        assert type(chain["seasonal_age"]) is int
        assert raw["T"] == raw["table_value"] * (1 - raw["availability_discount"])
        assert raw["order"] == raw["T"] + 0.1 * min(0, raw["dollars"])
        assert row["value"] == score(cached_value_table(), "5x5", raw["order"])
    assert any(
        value != round(value, 4)
        for chain in unrounded.values() for value in chain.values() if isinstance(value, float)
    )
    injured = next(row for row in payload["players"] if str(row["mlbam_id"]) == "1")
    assert injured["components"]["chain"]["availability_discount"] == 0.06


def test_layer_v9_constants_and_ten_year_contract(preseason_phase):
    assert dynasty.LAYER_VERSION == "0.7.0"
    assert dynasty.VALUE_METHOD_REVISION == 2
    assert dynasty.VALUE_SOURCE == "valucast_mlb_dynasty_horizon_v0_7"
    assert not any(
        text in dynasty.VALUE_SOURCE.lower()
        for text in ("dd_", "dd-", "dynasty_value", "external", "consensus", "market", "cfr", "hkb", "pipeline")
    )
    payload = dynasty.build_mlb_dynasty_layer([], "2026-11-29")
    contract = payload["value_contract"]
    assert HORIZON_YEARS == dynasty.HORIZON_YEARS == 10
    assert contract["horizon_years"] == payload["validation"]["horizon_year_count"] == 10
    assert contract["horizon_year_weights"] == [{"offset": j, "weight": 0.72 ** j} for j in range(10)]
    assert contract["chain"]["league"] == EXPECTED_LEAGUE
    assert contract["chain"]["discount"] == 0.72
    assert contract["chain"]["order_weight"] == 0.1
    assert payload["players"] == []
    assert payload["validation"]["seasonal_age_count"] == 0


def test_playing_time_lookup_uses_track_record_without_role_adjustments():
    row = {
        "mlbam_id": 42,
        "components": {
            "playing_time_reliability": 80.0,
            "availability_risk_discount": 0.06,
            "track_record": {"present": True, "track_record_certainty": 91.5, "experience_band": "established"},
        },
    }
    legacy = deepcopy(row)
    legacy["components"].pop("track_record")
    legacy["components"]["role_adjustments"] = {
        "track_record_certainty": 91.5, "track_record_experience_band": "established"
    }

    assert "role_adjustments" not in row["components"]
    assert _dynasty_lookup({"players": [row]}) == _dynasty_lookup({"players": [legacy]}) == {
        "42": {"reliability": 80.0, "track_record_certainty": 91.5,
               "availability_risk_discount": 0.06, "experience_band": "established"}
    }
