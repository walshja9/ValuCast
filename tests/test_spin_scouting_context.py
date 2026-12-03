from types import SimpleNamespace

import pytest

from scouting.mlb_read import build_mlb_scouting_read
from scouting.voice import supported_scouting_sentences


def _metrics(spin):
    return [{"label": "Pitching", "metrics": [
        spin, {"label": "Whiff %", "pct": 85, "display": "32.0%"},
    ]}]


@pytest.mark.parametrize("spin", [
    {"label": "FB Spin", "pct": 99, "display": "2,465 rpm"},  # saved pre-flag metric
    {"label": "FB Spin", "pct": 1, "positional": True},
])
def test_scouting_and_llm_grounding_grade_only_performance_metrics(spin):
    from scouting.repository import _statcast_grounding_groups

    groups = _metrics(spin)
    grounded = _statcast_grounding_groups(groups)
    assert [metric["label"] for metric in grounded[0]["metrics"]] == ["Whiff %"]
    read = build_mlb_scouting_read(SimpleNamespace(role="pitcher"), groups, {"ERA": 3.58})
    assert "Whiff %" in read and "3.58 ERA" in read and "spin" not in read.lower()


def test_publisher_preserves_measured_spin_and_cached_text_without_regeneration():
    from scouting.repository import _publish_report_fields

    fact = "His fastball averaged 2,405 rpm, and his whiff rate rose."
    text = "His fastball spin carries the profile. " + fact
    row = {"player_type": "mlb", "report": "Fallback.", "report_llm": {"valid": True, "text": text}}
    _publish_report_fields([row])
    assert row["published_report"] == fact
    assert row["published_report_source"] == "llm"
    assert row["report_llm"] == {"valid": True, "text": text}
    assert supported_scouting_sentences(fact, "mlb") == fact
    two_stats = "The chart shows fastball velocity plus spin rate in rpm."
    assert supported_scouting_sentences(two_stats, "mlb") == two_stats
    assert supported_scouting_sentences(text, "prospect") == text


@pytest.mark.parametrize("claim", [
    "Statcast points to above-average FB Spin (75th pct) as the separator.",
    "The card is carried by elite FB Spin at the 99th percentile (2,465 rpm).",
    "The Statcast card is balanced, headlined by plus FB Spin at the 77th percentile.",
    "Statcast points first to Whiff %, with fb spin at the 9th pct the clearest drag.",
])
def test_known_performance_framings_are_removed_without_grading_the_measurement(claim):
    measured = "His spin rate is above average for this pitch type."
    assert supported_scouting_sentences(f"{claim} {measured}", "mlb") == measured


@pytest.mark.parametrize("source", ["published", "llm", "deterministic"])
def test_legacy_public_prose_keeps_unrelated_sentences_and_saved_record(source):
    from app import _scouting_display_report, _scouting_display_report_text

    old = "His fastball spin carries the card. He misses bats at a 32.5% clip."
    report = {"player_type": "mlb", "report": "The spin rate is the drag."}
    if source == "published":
        report.update(published_report=old, published_report_source="llm")
    elif source == "llm":
        report["report_llm"] = {"valid": True, "text": old}
    else:
        report["report"] = old
    public = _scouting_display_report(report)
    assert _scouting_display_report_text(report) == public["display_report"] == "He misses bats at a 32.5% clip."
    assert public["display_report_source"] == ("deterministic" if source == "deterministic" else "llm")
    assert "spin" not in public["report"].lower()  # templates may fall back to this public key
    assert "spin" in report["report"].lower()


def test_all_spin_published_read_falls_back_with_correct_source():
    from app import _scouting_display_report

    report = {
        "player_type": "mlb", "published_report": "His RPM is a weapon.",
        "published_report_source": "llm", "report": "He misses bats.",
    }
    public = _scouting_display_report(report)
    assert (public["display_report"], public["display_report_source"]) == ("He misses bats.", "deterministic")


def test_buy_explanation_skips_the_legacy_spin_grade_and_keeps_deterministic_source():
    from app import _first_read_sentence

    row = {"player_type": "mlb", "report": "Spin carries his card. He misses bats.",
           "published_report": "New prose from a different source."}
    assert _first_read_sentence(row) == "He misses bats."
