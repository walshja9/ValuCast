"""Tests for the fixed V9 MLB value table and display curves."""

import hashlib
import json
from copy import deepcopy

import pytest

import mlb.value_table as value_table_module
from mlb.value_table import (
    AGES,
    EXPECTED_DISCOUNT,
    EXPECTED_LEAGUE,
    EXPECTED_ORDER_WEIGHT,
    HORIZON_YEARS,
    KNOTS,
    ROLES,
    VALUE_TABLE_PATH,
    VALUE_TABLE_SHA256,
    cached_value_table,
    check_table,
    curve,
    load_value_table,
    order_value,
    predict,
    score,
    shape_gates,
    table_sha256,
    table_value,
    total,
)


@pytest.fixture(scope="module")
def artifact():
    return json.loads(VALUE_TABLE_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def synthetic_artifact(artifact):
    table = deepcopy(artifact)
    table["values"] = {
        role: {
            str(age): [
                [float(age - AGES[0] + k + 2)] + [0.0] * (HORIZON_YEARS - 1)
                for k in range(len(KNOTS))
            ]
            for age in AGES
        }
        for role in ROLES
    }
    return table


def test_shipped_artifact_loads():
    table = load_value_table()
    payload = {"ages": table["ages"], "knots": table["knots"], "values": table["values"]}
    reference_hash = hashlib.sha256(json.dumps(payload).encode()).hexdigest()
    assert reference_hash == table_sha256(table) == VALUE_TABLE_SHA256
    assert table["league"] == EXPECTED_LEAGUE
    assert table["discount"] == EXPECTED_DISCOUNT
    assert table["order_weight"] == EXPECTED_ORDER_WEIGHT
    gates = shape_gates(table)
    assert gates["g1_rises_with_dollars"]
    assert gates["g2_one_peak_in_age"]
    assert gates["g1_violations"] == gates["g2_violations"] == 0


@pytest.mark.parametrize("contents", [None, "{"], ids=["missing-file", "invalid-json"])
def test_loader_rejects_bad_files(tmp_path, contents):
    path = tmp_path / "value-table.json"
    if contents is not None:
        path.write_text(contents, encoding="utf-8")
    with pytest.raises(ValueError) as error:
        load_value_table(path)
    if contents is None:
        assert str(path) in str(error.value)


@pytest.mark.parametrize(
    "corrupt",
    [
        pytest.param(lambda a: a["ages"].pop(), id="wrong-ages"),
        pytest.param(lambda a: a["knots"].pop(), id="wrong-knots"),
        pytest.param(lambda a: a["values"].pop("RP"), id="missing-role"),
        pytest.param(lambda a: a["values"]["H"].pop("20"), id="missing-age"),
        pytest.param(lambda a: a["values"]["H"]["20"].pop(), id="wrong-row-count"),
        pytest.param(lambda a: a["values"]["H"]["20"][0].pop(), id="nine-year-row"),
        pytest.param(
            lambda a: a["values"]["H"]["20"][0].__setitem__(0, float("nan")), id="nan-value"
        ),
        pytest.param(
            lambda a: a["values"]["H"]["20"][0].__setitem__(0, float("inf")), id="infinite-value"
        ),
        pytest.param(lambda a: a["values"]["H"]["20"][0].__setitem__(0, 200), id="value-200"),
        pytest.param(lambda a: a["values"]["H"]["20"][0].__setitem__(0, -1), id="negative-value"),
        pytest.param(lambda a: a["values"]["H"]["20"][0].__setitem__(0, True), id="bool-value"),
        pytest.param(lambda a: a["display_knots"].pop("points"), id="missing-preset"),
        pytest.param(
            lambda a: a["display_knots"]["5x5"][1].__setitem__(0, -1.3), id="non-increasing-x"
        ),
        pytest.param(lambda a: a["display_knots"]["5x5"][0].pop(), id="malformed-curve-pair"),
        pytest.param(
            lambda a: a["display_knots"].__setitem__("5x5", [[0, 0]]), id="one-curve-knot"
        ),
        pytest.param(
            lambda a: a["display_knots"]["5x5"][0].__setitem__(0, float("nan")), id="nan-curve-x"
        ),
        pytest.param(
            lambda a: a["display_knots"]["5x5"][0].__setitem__(1, float("inf")),
            id="infinite-curve-score",
        ),
        pytest.param(
            lambda a: a["display_knots"]["5x5"][1].__setitem__(0, True), id="bool-curve-x"
        ),
        pytest.param(
            lambda a: a["display_knots"]["5x5"][0].__setitem__(1, True), id="bool-curve-score"
        ),
        pytest.param(
            lambda a: a["display_knots"]["5x5"][0].__setitem__(1, -0.1), id="negative-curve-score"
        ),
        pytest.param(
            lambda a: a["display_knots"]["5x5"][0].__setitem__(1, 100.1), id="curve-score-over-100"
        ),
        pytest.param(lambda a: a["league"].__setitem__("teams", 16), id="changed-league"),
        pytest.param(lambda a: a.__setitem__("discount", 0.73), id="changed-discount"),
        pytest.param(lambda a: a.__setitem__("order_weight", 0.2), id="changed-order-weight"),
        pytest.param(
            lambda a: a["values"]["H"]["20"][0].__setitem__(
                0, a["values"]["H"]["20"][0][0] + 0.01
            ),
            id="changed-table-hash",
        ),
    ],
)
def test_loader_rejects_corrupt_artifacts(tmp_path, artifact, corrupt):
    broken = deepcopy(artifact)
    corrupt(broken)
    path = tmp_path / "value-table.json"
    path.write_text(json.dumps(broken), encoding="utf-8")
    with pytest.raises(ValueError):
        load_value_table(path)


def test_synthetic_table_passes_gates(synthetic_artifact):
    check_table(synthetic_artifact)
    assert shape_gates(synthetic_artifact) == {
        "g1_rises_with_dollars": True,
        "g1_violations": 0,
        "g1_examples": [],
        "g2_one_peak_in_age": True,
        "g2_violations": 0,
        "g2_examples": [],
    }


@pytest.mark.parametrize("gate", ["g1", "g2"])
def test_loader_rejects_failed_shape_gate(tmp_path, synthetic_artifact, gate):
    broken = deepcopy(synthetic_artifact)
    if gate == "g1":
        broken["values"]["H"]["27"][5][0] = broken["values"]["H"]["27"][4][0] - 1.0
    else:
        for age in (25, 35):
            for row in broken["values"]["H"][str(age)]:
                row[0] += 40.0
    gates = shape_gates(broken)
    other_gate = "g2" if gate == "g1" else "g1"
    assert gates[f"{gate}_violations"] > 0
    assert gates[f"{other_gate}_violations"] == 0
    path = tmp_path / "value-table.json"
    path.write_text(json.dumps(broken), encoding="utf-8")
    with pytest.raises(ValueError, match=rf"{gate}_violations=[1-9]\d*"):
        load_value_table(path)


@pytest.mark.parametrize("role", ROLES)
def test_predict_at_knots_and_between_them(artifact, role):
    k = KNOTS.index(5)
    rows = artifact["values"][role]["27"]
    assert predict(artifact, role, 27, 5) == rows[k]
    expected = [(x + y) / 2 for x, y in zip(rows[k], rows[k + 1])]
    assert predict(artifact, role, 27, 6) == pytest.approx(expected)


@pytest.mark.parametrize("dollars,row", [(-99, 0), (-15, 0), (60, -1), (99, -1)])
def test_predict_holds_flat_outside_dollar_knots(artifact, dollars, row):
    assert predict(artifact, "H", 27, dollars) == artifact["values"]["H"]["27"][row]


@pytest.mark.parametrize("age,expected_age", [(19, 20), (43, 42), (25.9, 25)])
def test_predict_clamps_and_truncates_age(artifact, age, expected_age):
    assert predict(artifact, "SP", age, 7.5) == predict(artifact, "SP", expected_age, 7.5)


def test_predict_rejects_unknown_role(artifact):
    with pytest.raises(ValueError):
        predict(artifact, "unknown", 27, 5)


def test_total_discounted_ten_years():
    expected = (1 - 0.72**10) / (1 - 0.72)
    assert total([1.0] * 10) == pytest.approx(expected, rel=0, abs=1e-12)


@pytest.mark.parametrize("dollars,expected", [(7.5, 7.5), (-3.0, 0.0)])
def test_table_value_without_seasonal_age(artifact, dollars, expected):
    assert table_value(artifact, "H", None, dollars) == expected


def test_table_value_uses_artifact_discount(artifact):
    table = deepcopy(artifact)
    table["discount"] = 0.5
    yearly = predict(table, "RP", 30, 6)
    expected = sum(0.5**j * value for j, value in enumerate(yearly))
    assert table_value(table, "RP", 30, 6) == pytest.approx(expected)


@pytest.mark.parametrize("dollars,expected", [(-4, 9.6), (4, 10.0)])
def test_order_value(dollars, expected):
    assert order_value(10, dollars, 0.1) == pytest.approx(expected)


@pytest.mark.parametrize(
    "order,expected", [(-5, 10), (0, 10), (5, 20), (10, 30), (15, 60), (20, 90), (21, 96), (40, 100)]
)
def test_curve_interpolation_and_ends(order, expected):
    assert curve([[0, 10.0], [10, 30.0], [20, 90.0]], order) == expected


def test_curve_caps_negative_last_slope_at_zero():
    assert curve([[0, 50.0], [10, 40.0]], 100) == 0.0


def test_score_rounds_to_two_decimals(artifact):
    assert curve(artifact["display_knots"]["5x5"], 0.1234) == pytest.approx(5.0702)
    assert score(artifact, "5x5", 0.1234) == 5.07


@pytest.mark.parametrize("key,reference", [
    ("7x7_losses_svhld", "7x7_ops"), ("5x5_obp_qs", "obp"),
    ("6x6_ops_qs", "6x6"), ("7x7_hits_ops", "7x7"),
])
def test_additional_presets_reuse_their_reference_curves(key, reference):
    table = {"display_knots": {reference: [[0, 3], [10, 20], [25, 70]]}}
    for order in (-50, 0, 5, 10, 17.3, 25, 100):
        assert score(table, key, order) == score(table, reference, order)


def test_score_rejects_unknown_preset(artifact):
    with pytest.raises(ValueError):
        score(artifact, "unknown", 10)


def test_cache_uses_resolved_path(tmp_path, artifact, monkeypatch):
    monkeypatch.setattr(value_table_module, "_CACHE", {})
    path = tmp_path / "value-table.json"
    path.write_text(json.dumps(artifact), encoding="utf-8")
    first = cached_value_table(path)
    path.write_text("{", encoding="utf-8")
    assert cached_value_table(str(path.resolve())) is first
    assert value_table_module._CACHE == {str(path.resolve()): first}
