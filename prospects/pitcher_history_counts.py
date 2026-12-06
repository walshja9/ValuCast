"""Verified counting stats for one physical historical MiLB pitching line."""

from __future__ import annotations

from collections.abc import Mapping

METHOD = "verified_pitcher_history_counts_v1"
RANK_VERSION = "0.2.12"
SCOUT_LIST_METHOD = "current_scout_positions_verified_pitcher_counts_v1"

API_FIELDS = {
    "batters_faced": "battersFaced",
    "strikeouts": "strikeOuts",
    "walks": "baseOnBalls",
    "hits": "hits",
    "home_runs": "homeRuns",
    "games_played": "gamesPlayed",
}


def verified_api_counts(stat):
    """Preserve an explicit zero, and return no evidence if a field was not supplied."""
    values = {key: stat.get(source) for key, source in API_FIELDS.items()}
    if any(type(value) is not int or value < 0 for value in values.values()):
        return None
    return values


def scoring_line(record, role):
    """Apply complete same-stint counts only AFTER the incumbent selected its grading line."""
    if role != "pitcher" or record.get("source_kind") != "latest_milb_history":
        return record
    facts = record.get("verified_pitcher_counts")
    if facts is None:
        return record
    if not isinstance(facts, Mapping) or set(facts) != set(API_FIELDS):
        raise ValueError("Incomplete historical pitcher counting evidence")
    if any(type(n) is not int or n < 0 for n in facts.values()):
        raise ValueError("Invalid historical pitcher counting evidence")
    if any(record.get(key) not in (None, value) for key, value in facts.items()):
        raise ValueError("Historical pitcher counts conflict with the selected stint")
    return {**record, **facts}
