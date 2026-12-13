"""Recorded minor-league stat lines for display on native Scout player cards."""
from collections import defaultdict
from functools import lru_cache
import json
from pathlib import Path


HISTORY = Path(__file__).resolve().parents[1] / "data/prospects/raw/milb_card_history.json"
LEVELS = {"A": 1, "A+": 2, "AA": 3, "AAA": 4}


@lru_cache(maxsize=1)
def _index(path):
    try:
        source = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return {}
    groups = source.get("players") if isinstance(source, dict) else None
    if not isinstance(groups, dict):
        return {}
    records = defaultdict(list)
    # Buckets are named by the collector. Only the ID and role on the row identify a player.
    for rows in groups.values():
        if not isinstance(rows, list):
            continue
        for row in rows:
            if (isinstance(row, dict) and type(row.get("mlbam_id")) is int
                    and row.get("role") in ("hitter", "pitcher") and type(row.get("season")) is int
                    and row["season"] > 0 and row.get("level") in LEVELS):
                records[row["mlbam_id"], row["role"]].append(row)
    for rows in records.values():
        rows.sort(key=lambda row: (row["season"], LEVELS[row["level"]]), reverse=True)
    return records


def for_card(player_id, role, grading_season):
    return [row for row in _index(HISTORY).get((player_id, role), ()) if row["season"] < grading_season]
