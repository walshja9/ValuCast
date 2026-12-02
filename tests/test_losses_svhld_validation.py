import pytest

from web.public_snapshot_store import validate_public_snapshot_payload


PRESET = "7x7_losses_svhld"
LEGACY = ["5x5", "obp", "6x6", "sv_hld", "7x7", "7x7_ops", "points"]


def snapshot():
    players = []
    for number, (kind, role) in enumerate([
        ("mlb", "hitter"), ("prospect", "pitcher"), ("mlb", "two_way")
    ], 1):
        row = {
            "id": f"test-{number}", "player_type": kind, "name": f"Test {number}",
            "mlbam_id": number, "role": role, "positions": ["UT"],
            "rank": number, "value": 40, "value_scale": "0-100",
            "value_source": "internal_curve", "confidence": "medium", "updated_at": "2026-12-02",
            "value_by_preset": {**dict.fromkeys(LEGACY, 40), PRESET: 0},
            "context": {},
        }
        if kind == "prospect":
            row.update(prospect_rank=1, score_source="internal_curve", stat_line={"source": "fixture"})
            row["context"]["stat_line_source"] = "fixture"
        elif role != "two_way":
            row["context"]["order_by_preset"] = {PRESET: -3.75}
        players.append(row)
    return {
        "schema_version": "1.1", "artifact": "valucast_public_dynasty_snapshot",
        "generated_at": "2026-12-02", "players": players,
        "source_policy": {"dd_values_used": False, "dd_ranks_used": False,
                          "external_rankings_used_for_score": False, "market_values_used_for_score": False},
        "validation": {"dynasty_value_presets": [*LEGACY, PRESET]},
    }


def test_complete_snapshot_accepts_zero_scores_and_negative_mlb_order():
    assert validate_public_snapshot_payload(snapshot()) == []


@pytest.mark.parametrize("menu_present", [False, True])
def test_legacy_snapshot_remains_valid(menu_present):
    payload = snapshot()
    for row in payload["players"]:
        del row["value_by_preset"][PRESET]
    del payload["players"][0]["context"]["order_by_preset"][PRESET]
    payload["validation"] = {"dynasty_value_presets": LEGACY} if menu_present else {}
    assert validate_public_snapshot_payload(payload) == []


@pytest.mark.parametrize("index", [0, 1, 2])
def test_missing_one_advertised_score_is_rejected(index):
    payload = snapshot()
    del payload["players"][index]["value_by_preset"][PRESET]
    assert any(f"players[{index}].value_by_preset.{PRESET}" in e for e in validate_public_snapshot_payload(payload))


def test_missing_all_advertised_scores_is_rejected():
    payload = snapshot()
    for row in payload["players"]:
        row["value_by_preset"] = {}
    assert any(PRESET in e for e in validate_public_snapshot_payload(payload))


@pytest.mark.parametrize("value", [None, True, "17.5", float("nan"), float("inf"), -0.1, 100.1])
def test_malformed_advertised_score_is_rejected(value):
    payload = snapshot()
    payload["players"][0]["value_by_preset"][PRESET] = value
    assert any(f"value_by_preset.{PRESET}" in e for e in validate_public_snapshot_payload(payload))


@pytest.mark.parametrize("orders", [{}, None, {PRESET: float("inf")}, {PRESET: True}, {PRESET: 10**500}])
def test_missing_or_invalid_single_role_mlb_order_is_rejected(orders):
    payload = snapshot()
    payload["players"][0]["context"]["order_by_preset"] = orders
    assert any(f"order_by_preset.{PRESET}" in e for e in validate_public_snapshot_payload(payload))


@pytest.mark.parametrize("menu", [None, [], PRESET, ["5x5", PRESET, PRESET], ["5x5", {}]])
def test_malformed_preset_menu_is_rejected(menu):
    payload = snapshot()
    payload["validation"]["dynasty_value_presets"] = menu
    assert any("dynasty_value_presets" in e for e in validate_public_snapshot_payload(payload))


@pytest.mark.parametrize("menu_present", [False, True])
def test_unadvertised_new_values_are_rejected(menu_present):
    payload = snapshot()
    payload["validation"] = {"dynasty_value_presets": LEGACY} if menu_present else {}
    assert any("dynasty_value_presets" in e for e in validate_public_snapshot_payload(payload))


def test_unpriced_callup_bridge_holds_only_the_optional_preset():
    payload = snapshot()
    payload["players"][0]["active_mlb_callup_bridge"] = True
    # A fallback copied from a different calculation cannot qualify this format.
    assert any("bridge" in e for e in validate_public_snapshot_payload(payload))
    payload["validation"]["dynasty_value_presets"] = LEGACY
    for row in payload["players"]:
        del row["value_by_preset"][PRESET]
    # Even an orphaned internal order must not declare availability by accident.
    assert any("dynasty_value_presets" in e for e in validate_public_snapshot_payload(payload))
    del payload["players"][0]["context"]["order_by_preset"][PRESET]
    assert validate_public_snapshot_payload(payload) == []


def test_existing_governor_veto_still_applies_to_complete_format():
    payload = snapshot()
    payload["validation"]["ready_for_live_consumers"] = True
    assert any("quality_governor" in e for e in validate_public_snapshot_payload(payload))


@pytest.mark.parametrize("key", ["5x5_obp_qs", "6x6_ops_qs", "7x7_hits_ops"])
def test_declared_formats_validate_independently(key):
    payload = snapshot()
    payload["validation"]["dynasty_value_presets"].append(key)
    for row in payload["players"]:
        row["value_by_preset"][key] = 20
    payload["players"][0]["context"]["order_by_preset"][key] = 1.5
    assert validate_public_snapshot_payload(payload) == []
    del payload["players"][1]["value_by_preset"][key]
    assert any(f"value_by_preset.{key}" in problem for problem in validate_public_snapshot_payload(payload))
    payload["validation"]["dynasty_value_presets"].remove(key)
    assert any("absent from validation" in problem for problem in validate_public_snapshot_payload(payload))
