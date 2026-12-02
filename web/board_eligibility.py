"""Editorial MLBAM exclusions shared by the redraft and public dynasty boards."""
import json
from pathlib import Path


INELIGIBLE_PLAYERS_PATH = Path(__file__).resolve().parents[1] / "data" / "manual" / "ineligible_players.json"


def read_ineligible_ids(path=None):
    """An unavailable manual list keeps the existing fail-soft board policy."""
    try:
        payload = json.loads((path or INELIGIBLE_PLAYERS_PATH).read_text(encoding="utf-8"))
        return frozenset(str(key) for key in payload)
    except (OSError, ValueError, TypeError):
        return frozenset()


def eligible_board_records(records, excluded):
    return [row for row in records if str(row.get("mlbam_id")) not in excluded]
