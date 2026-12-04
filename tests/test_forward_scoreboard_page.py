"""Forward scorecard confidence intervals and cohort labels."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import app as app_module  # noqa: E402

_FIXTURE = Path(__file__).parent / "fixtures" / "forward_scoreboard.json"


def test_env_flag_held_default_and_off_values():
    """Default (unset) = HELD; only explicit off values serve."""
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.delenv("SCOREBOARD_TEST_FLAG", raising=False)
        assert app_module._env_flag_held("SCOREBOARD_TEST_FLAG") is True
        for off in ("0", "off", "false", "FALSE", "No"):
            monkeypatch.setenv("SCOREBOARD_TEST_FLAG", off)
            assert app_module._env_flag_held("SCOREBOARD_TEST_FLAG") is False
        for on in ("1", "true", "yes", ""):
            monkeypatch.setenv("SCOREBOARD_TEST_FLAG", on)
            assert app_module._env_flag_held("SCOREBOARD_TEST_FLAG") is True
    finally:
        monkeypatch.undo()


# --- unheld with the fixture artifact -------------------------------------------


def test_scoreboard_view_labels_registered_cohort_count():
    payload = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    payload["cohorts"]["cohort_count"] = 1
    assert app_module._scoreboard_view(payload)["cohort_label"] == "1 registered cohort"

    payload["cohorts"]["cohort_count"] = 2
    assert app_module._scoreboard_view(payload)["cohort_label"] == "2 registered cohorts"


# --- missing artifact -> honest collecting state --------------------------------


# --- CI-band verdict logic on BOTH sides of zero (pure function) -----------------

def test_ci_label_straddles_zero_not_significant():
    label = app_module._scoreboard_ci_label(
        {"ci_low": -6.0, "ci_high": 13.0, "provisional": False}
    )
    assert label == "leading, not yet significant"


def test_ci_label_clear_of_zero_significant():
    label = app_module._scoreboard_ci_label(
        {"ci_low": 3.0, "ci_high": 13.0, "provisional": False}
    )
    assert label == "clear of zero"


def test_ci_label_mirrors_sign_test_when_artifact_carries_it():
    # Post-7/21 artifacts gate the verdict on the exact sign test; the page must
    # mirror it even when the bootstrap CI would have said "clear of zero".
    base = {
        "ci_low": 3.0,
        "ci_high": 13.0,
        "median_lead_days": 5.0,
        "provisional": False,
    }
    label = app_module._scoreboard_ci_label(
        {**base, "sign_test": {"p_value": 0.2, "direction": "leading", "significant": False}}
    )
    assert label == "leading, not yet significant"
    label = app_module._scoreboard_ci_label(
        {**base, "sign_test": {"p_value": 0.01, "direction": "leading", "significant": True}}
    )
    assert label == "significant - sign test clear of coin-flip"
    label = app_module._scoreboard_ci_label(
        {**base, "sign_test": {"p_value": 0.3, "direction": "behind", "significant": False}}
    )
    assert label == "behind, not yet significant"


def test_ci_label_reports_significant_behind_and_even_results_honestly():
    base = {"ci_low": -3.0, "ci_high": 3.0, "median_lead_days": -1.0, "provisional": False}

    assert app_module._scoreboard_ci_label({
        **base,
        "sign_test": {"p_value": 0.01, "direction": "behind", "significant": False},
    }) == "behind, significant"
    assert app_module._scoreboard_ci_label({
        **base,
        "median_lead_days": 0.0,
        "sign_test": {"p_value": 1.0, "direction": "even", "significant": False},
    }) == "even, not yet significant"


def test_ci_label_recomputes_significance_instead_of_trusting_the_flag():
    label = app_module._scoreboard_ci_label({
        "ci_low": -3.0,
        "ci_high": 3.0,
        "median_lead_days": 1.0,
        "provisional": False,
        "sign_test": {"p_value": 0.2, "direction": "leading", "significant": True},
    })

    assert label == "leading, not yet significant"


def test_ci_label_provisional_takes_precedence():
    # A band clear of zero is still reported provisional while the expiry window is
    # closed — the loss lane hasn't been able to fire yet.
    label = app_module._scoreboard_ci_label(
        {"ci_low": 3.0, "ci_high": 13.0, "provisional": True}
    )
    assert "provisional" in label


def test_ci_label_empty_pool_collecting():
    label = app_module._scoreboard_ci_label(
        {"ci_low": None, "ci_high": None, "provisional": True}
    )
    assert "collecting" in label
