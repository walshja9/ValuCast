import copy
import json

import pytest

from prospects import model, universal
from prospects.pitcher_history_counts import METHOD, scoring_line, verified_api_counts
from prospects.raw_input_builder import _sanitize_current_row
from scripts import refresh_milb_card_history as card
from scripts import refresh_milb_season_stats as season
from scripts.restore_milb_pitcher_counts import restore


def split():
    return {
        "season": "2025",
        "sport": {"id": 12},
        "player": {"id": 91, "fullName": "Test Pitcher"},
        "team": {"name": "Club A"},
        "position": {"abbreviation": "P"},
        "stat": {
            "age": 21,
            "inningsPitched": "20.0",
            "outs": 60,
            "gamesPlayed": 5,
            "gamesStarted": 5,
            "strikeOuts": 23,
            "baseOnBalls": 7,
            "hits": 15,
            "homeRuns": 0,
            "battersFaced": 80,
            "strikeoutsPer9Inn": "10.35",
            "walksPer9Inn": "3.15",
            "era": "1.80",
            "whip": "1.10",
        },
    }


def historical():
    raw = season._pitcher_row(split(), 12, "2026-12-05")
    return card._slim_row(raw, 2025)


def test_observed_zero_and_missing_do_not_collide():
    raw = split()
    assert verified_api_counts(raw["stat"])["home_runs"] == 0
    for invalid in (None, False, -1, 0.5, "0"):
        assert verified_api_counts({**raw["stat"], "homeRuns": invalid}) is None
    del raw["stat"]["homeRuns"]
    assert "verified_pitcher_counts" not in season._pitcher_row(raw, 12, "2026-12-05")


def test_grading_receives_only_verified_counts_after_both_selectors_have_run():
    row = _sanitize_current_row(
        historical(),
        "pitcher",
        {},
        2025,
        "2026-12-05",
        "milb_card_history",
        "latest_milb_history",
    )
    assert "hits" not in row and "batters_faced" not in row
    old = {k: v for k, v in row.items() if k != "verified_pitcher_counts"}
    assert model._select_current_records({"pitchers": [old]}, "pitcher") == [old]
    for selector in (model, universal):
        chosen = selector._select_current_records({"pitchers": [row]}, "pitcher")[0]
        enriched = scoring_line(chosen, "pitcher")
        assert (
            enriched["hits"] == 15
            and enriched["batters_faced"] == 80
            and enriched["home_runs"] == 0
        )
        assert enriched["innings_pitched"] == old["innings_pitched"]
        assert "hits" not in row
    # A short current appearance still excludes the old incomplete native line,
    # while the universal head retains the original historical anchor.
    short = {
        **old,
        "innings_pitched": 2.0,
        "source_kind": "current_season",
        "sample_season": 2026,
    }
    assert model._select_current_records({"pitchers": [row, short]}, "pitcher") == []
    assert universal._select_current_records({"pitchers": [row, short]}, "pitcher") == [
        row
    ]
    assert scoring_line(short, "pitcher") is short
    assert scoring_line(old, "pitcher") is old
    with pytest.raises(ValueError, match="conflict"):
        scoring_line({**row, "hits": 1}, "pitcher")


def test_history_rewrite_preserves_only_the_matching_evidence(tmp_path):
    path = tmp_path / "old.json"
    row = historical()

    def save(r):
        card.write_card_history(
            {"_meta": {"players": 1}, "players": {"test": [r]}}, path
        )
        return json.loads(path.read_bytes())

    assert save(dict(row))["_meta"]["pitcher_counts_method"] == METHOD
    bare = {k: v for k, v in row.items() if k != "verified_pitcher_counts"}
    assert (
        save(dict(bare))["players"]["test"][0]["verified_pitcher_counts"]["home_runs"]
        == 0
    )
    with pytest.raises(ValueError, match="disagree"):
        save(
            {
                **bare,
                "verified_pitcher_counts": {
                    **row["verified_pitcher_counts"],
                    "home_runs": 2,
                },
            }
        )
    assert (
        "verified_pitcher_counts"
        not in save({**bare, "innings_pitched": 21.0})["players"]["test"][0]
    )


def test_backfill_requires_matching_identity_and_witnesses_and_is_repeatable(tmp_path):
    raw = split()
    row = historical()
    row.pop("verified_pitcher_counts")
    for sport in season.SPORT_LEVELS:
        (tmp_path / f"2025_{sport}_pitching.json").write_text(
            json.dumps([raw] if sport == 12 else [])
        )
    controls = [
        {**row, "team": "Club B"},
        {**row, "innings_pitched": 19.0},
        {**row, "k_per_9": 9.0},
    ]
    history = {"players": {"test": [row, *controls]}}
    assert [r["status"] for r in restore(history, tmp_path)] == [
        "verified",
        "no matching identity",
        "stored rates or sample differ",
        "stored rates or sample differ",
    ]
    assert all("verified_pitcher_counts" not in r for r in controls)
    old = copy.deepcopy(history)
    restore(history, tmp_path)
    assert history == old
    (tmp_path / "2025_12_pitching.json").write_text(json.dumps([raw, raw]))
    assert (
        restore({"players": {"test": [controls[0] | {"team": "Club A"}]}}, tmp_path)[0][
            "status"
        ]
        == "ambiguous"
    )


def test_missing_original_outs_cannot_prove_a_stint(tmp_path):
    raw = split()
    del raw["stat"]["outs"]
    for sport in season.SPORT_LEVELS:
        (tmp_path / f"2025_{sport}_pitching.json").write_text(
            json.dumps([raw] if sport == 12 else [])
        )
    row = historical()
    del row["verified_pitcher_counts"]
    assert (
        restore({"players": {"test": [row]}}, tmp_path)[0]["status"]
        == "missing reported counts"
    )
    assert "verified_pitcher_counts" not in row
