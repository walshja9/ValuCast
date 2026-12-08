"""Map the verified clean list to the two Scout archive readers.

These private release inputs carry only dated Scout measures. The legacy rank
payload remains the source for Buys, Recent Signal and archived pricing.
"""
from __future__ import annotations

from datetime import date

CLEAN_METHOD = "clean_2026_season_end"


def edition_history_day(launch_day: str, snapshot_day: str, *, opening: bool) -> str:
    """Date public observations on launch or the later refresh that supplied them."""
    launch = date.fromisoformat(launch_day)
    snapshot = date.fromisoformat(snapshot_day)
    lag = (launch - snapshot).days
    if lag > 1 or (opening and lag < 0):
        raise ValueError("Scout launch requires its current or previous day's snapshot")
    return max(launch, snapshot).isoformat()


def valid_archive_date(value) -> bool:
    try:
        return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def clean_history_inputs(board: dict, archive_date: str, roles_by_id: dict | None = None) -> tuple[dict, dict]:
    """Return the Scout-only Movers input and the rank-history archive input."""
    date.fromisoformat(archive_date)
    roles_by_id = roles_by_id or {}
    rows = []
    projections = []
    for player in board["players"]:
        pid = player["mlbam_id"]
        rank = player["clean_rank"]
        grade = player["grade"]
        role = player["forecast_role"] or player["listed_role"] or roles_by_id.get(pid)
        if rank is not None and (role not in {"hitter", "pitcher"} or grade is None):
            raise ValueError(f"Ranked player {pid} is missing his verified role or grade")
        identity = {"mlbam_id": pid, "name": player["name"], "role": role, "scout_list_rank": rank}
        rows.append({**identity, "score": grade})
        projections.append(identity)
    common = {"generated_at": archive_date + "T00:00:00+00:00", "scout_list_method": board["scout_list_method"]}
    return (
        {**common, "date": archive_date, "board": rows},
        {**common, "projection_version": "selected_scout_ranks", "projections": projections,
         "validation": {"projection_count": len(projections)}},
    )
