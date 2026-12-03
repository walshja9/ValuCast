import json

import pytest

from mlb.playing_time_role import build_playing_time_role_tracker
from mlb.playing_time_role import role_watch_rows
from scripts.validate_playing_time_role_tracker import validate_playing_time_role_tracker


def _payload():
    return build_playing_time_role_tracker(
        projections=[
            {
                "name": "Opportunity Arm",
                "team": "SEA",
                "pool": "reliever",
                "positions": ["P"],
                "stats": {"GS": 2.0, "IP": 30.0},
                "metadata": {"mlbam_id": "901", "p_sp": 0.42},
            },
            {
                "name": "Injured Arm",
                "team": "BOS",
                "pool": "reliever",
                "positions": ["P"],
                "stats": {"GS": 3.0, "IP": 35.0},
                "metadata": {"mlbam_id": "902", "p_sp": 0.45},
            },
        ],
        roster_status={
            "profiles": [
                {"mlbam_id": "901", "active_mlb_roster": True},
                {"mlbam_id": "902", "active_mlb_roster": True},
            ]
        },
        availability={
            "profiles": [
                {
                    "mlbam_id": "901",
                    "status": "active_mlb_roster",
                    "active_injury_risk": False,
                },
                {
                    "mlbam_id": "902",
                    "status": "injured",
                    "active_injury_risk": True,
                },
            ]
        },
        generated_at="2026-07-17T12:00:00+00:00",
    )


@pytest.mark.parametrize("mutation", ["version", "ready", "rank", "value", "profile"])
def test_role_watch_invalid_contract_is_rejected(tmp_path, mutation):
    payload = _payload()
    if mutation == "version":
        payload["tracker_version"] = "old"
    elif mutation == "ready":
        payload["validation"]["ready_for_role_context"] = False
    elif mutation == "rank":
        payload["source_policy"]["feeds_live_rank"] = True
    elif mutation == "value":
        payload["source_policy"]["feeds_live_value"] = True
    else:
        payload["profiles"][0].pop("source_pool")
    path = tmp_path / "role.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    _, problems = validate_playing_time_role_tracker(path)
    assert problems


def test_role_watch_rows_only_include_eligible_explainable_pitchers():
    rows = role_watch_rows(_payload()["profiles"])
    assert [row["name"] for row in rows] == ["Opportunity Arm"]
