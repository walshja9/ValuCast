"""Regression coverage for stat attribution in reviewed scouting reports."""

import pytest

from scouting.voice import level_attribution_problems, projection_problems


def test_reviewed_reports_pass_public_label_check():
    from scouting.report_generator import EDITION_WORD
    from scouting.repository import _reviewed_edition
    from scripts.check_scout_release import BANNED

    reports = _reviewed_edition()["reports"]
    assert reports
    assert not [key for key, entry in reports.items() if BANNED.search(entry["text"])]
    assert EDITION_WORD.search("He needs more clean innings.")
    assert not EDITION_WORD.search("He bats cleanup.")


MLB = {
    "name": "Test Player",
    "role": "pitcher", "player_type": "mlb",
    "stat_line_stats": {"label": "projection", "stats": {
        "IP": 52.7, "ERA": 3.88, "HLD": 5, "AVG": .280, "SLG": .456, "PA": 155.6,
    }},
    "statcast_groups": [{"metrics": [
        {"label": "xSLG", "display": ".522"}, {"label": "xBA", "display": ".234"},
        {"label": "Barrel %", "display": "14.0%"}, {"label": "K %", "display": "13.5%"},
    ]}],
}


@pytest.mark.parametrize("text", [
    "He has a .522 expected slugging mark.", "A .234 expected batting average.",
    "Whether that ERA of 3.88 holds depends on his walks.",
    "It suits him better than one-inning leverage spots.",
    "One inning hides the traffic.", "A middle-inning arm rather than a ninth-inning one.",
    "He projects for 5 holds and 52.7 innings.",
])
def test_apparent_forecast_collisions(text):
    assert not projection_problems(text, MLB)


@pytest.mark.parametrize("text", [
    "He projects for 52.2 innings.", "Steamer projects 155 PA.", "He projects for one inning.",
    "He projects for 4 holds.", "His .456 expected slugging is strong.",
    "His .522 projected slugging is strong.", "A .280 expected batting average.",
])
def test_wrong_stat_stays_blocked(text):
    assert projection_problems(text, MLB)



def test_level_aliases_without_losing_pooled_check():
    g = {"card_display_line": {"levels": ["AA", "A+", "A"], "source_kind": "combined_season_line"}}
    assert not level_attribution_problems("At Double-A, High-A and Low-A he hit 12 homers.", g)
    assert not level_attribution_problems("At Single-A, Double-A and High-A he hit 12 homers.", g)
    assert level_attribution_problems("At Double-A and High-A he hit 12 homers.", g)
    assert level_attribution_problems("At Double-A he hit 12 homers.", g)
