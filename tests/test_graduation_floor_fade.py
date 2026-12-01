from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from mlb.value_table import score
from scripts.build_public_dynasty_snapshot import _apply_graduation_transition_floor, _assign_global_ranks


TABLE = {"display_knots": {
    "5x5": [(-2, 0), (0, 4.7), (10, 25), (40, 65)],
    "points": [(-3, 0), (0, 12.1), (10, 35), (35, 80)],
}}
DEBUT = date(2027, 4, 1)
GRADUATE = {"rank": 8, "mlbam_id": "1", "role": "hitter", "value": 50.0}
TARGET = 0.75 * 52.609684140697 * 8 ** -0.401


@pytest.mark.parametrize("days", [0, 90, 179, 180, 181])
def test_lift_fades_toward_each_presets_own_raw_order(days):
    orders = {"5x5": -1.6, "points": -2.5}
    original_values = {preset: score(TABLE, preset, order) for preset, order in orders.items()}
    row = {"mlbam_id": "1", "value": original_values["5x5"],
           "value_by_preset": original_values, "context": {"order_by_preset": orders}}
    applied = _apply_graduation_transition_floor(
        [row], [GRADUATE], debut_by_id={"1": DEBUT.isoformat()},
        as_of_date=(DEBUT + timedelta(days=days)).isoformat(), table=TABLE,
    )
    remaining = max(0.0, 1.0 - days / 180)
    adjusted = {preset: order + remaining * (TARGET - order) for preset, order in orders.items()}
    expected = {preset: score(TABLE, preset, order) for preset, order in adjusted.items()}
    assert row["value_by_preset"] == expected
    assert row["value"] == expected["5x5"]
    assert row["context"]["order_by_preset"] == pytest.approx(adjusted)
    assert original_values == {"5x5": 0.94, "points": 2.02}
    assert applied == int(expected != original_values)


@pytest.mark.parametrize("ratio", [0.5, 1.0])
def test_older_rows_fade_to_stored_display_value_without_creating_presets(ratio):
    graduate = {**GRADUATE, "context": {"graduation_context": {"ratio": ratio}}}
    row = {"mlbam_id": "1", "value": 3.0}
    _apply_graduation_transition_floor([row], [graduate], table=TABLE)
    assert row["value"] == round(3.0 + (1.0 - ratio) * (score(TABLE, "5x5", TARGET) - 3.0), 2)
    assert not row.get("value_by_preset")
    assert row["graduation_transition"]["decay_basis"] == "rookie_eligibility_ratio_fallback"


def test_preset_tie_uses_its_raw_order_without_moving_incomparable_rows():
    from web.public_snapshot_models import sort_dynasty_preset_rows

    def player(name, rank, points, order):
        orders = {} if order is None else {"points": order, "5x5": -order}
        return SimpleNamespace(name=name, dynasty_rank=rank, context={"order_by_preset": orders},
                               value_for=lambda preset: points)

    rows = [player("A", 1, 50, 10.0000001), player("Legacy", 2, 50, None),
            player("B", 3, 50, 10.0000002), player("Lower", 4, 49, 10.1)]
    assert [row.name for row in sort_dynasty_preset_rows(rows, "points")] == ["B", "Legacy", "A", "Lower"]


def test_default_rank_uses_effective_order_after_the_floor_on_ties():
    rows = [
        {"id": "raw", "player_type": "mlb", "rank": 1, "value": 25.0,
         "context": {"order_by_preset": {"5x5": 9.99999}}},
        {"id": "graduate", "player_type": "mlb", "rank": 2, "value": 25.0,
         "context": {"order_by_preset": {"5x5": 10.0}}},
    ]
    assert [row["id"] for row in _assign_global_ranks(rows)] == ["graduate", "raw"]
