"""Regression checks for finite-number build and publication guards."""
import pytest

from quality.finite import (
    NonFiniteValueError,
    dumps_strict,
    non_finite_paths,
    require_all_finite,
    require_finite,
    require_finite_inputs,
)


def test_require_finite_accepts_numbers_and_rejects_nan_inf():
    assert require_finite(3, "x") == 3.0
    assert require_finite("2.5", "x") == 2.5
    for bad in (float("nan"), float("inf"), float("-inf"), "not a number"):
        with pytest.raises(NonFiniteValueError, match="x: non-finite"):
            require_finite(bad, "x")


def test_require_all_finite_names_the_bad_index():
    require_all_finite([1, "2.5"], "scores")
    with pytest.raises(NonFiniteValueError, match=r"scores\[1\]: non-finite"):
        require_all_finite(iter([1, float("inf")]), "scores")


def test_require_finite_inputs_checks_nested_numeric_values_and_keeps_missing_values_legal():
    require_finite_inputs({"rows": [{"ops": None}, {"ops": ""}, {"ops": "missing"}]}, "input")
    for bad in (float("nan"), float("inf"), float("-inf"), "NaN", "Infinity"):
        with pytest.raises(NonFiniteValueError, match=r"input\.rows\[1\]\.ops: non-finite"):
            require_finite_inputs({"rows": [{"ops": 0.9}, {"ops": bad}]}, "input")


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_dumps_strict_names_the_path(bad):
    assert dumps_strict({"a": [1.0, 2.5]}) == '{"a": [1.0, 2.5]}'
    with pytest.raises(NonFiniteValueError, match=r"payload: non-finite.*\$\.a\[1\]"):
        dumps_strict({"a": [1.0, bad]})


def test_non_finite_paths_walks_nested_containers_and_limits_output():
    payload = {"a": [float("nan"), {"b": (float("inf"), float("-inf"))}]}
    assert non_finite_paths(payload) == ["$.a[0]", "$.a[1].b[0]", "$.a[1].b[1]"]
    assert non_finite_paths(payload, limit=1) == ["$.a[0]"]
