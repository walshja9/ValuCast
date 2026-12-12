"""Build the Pipeline comparison from a saved national edition.

Official MLB person IDs can identify graded Scout players even when the older name
index lacks a row or contains namesakes. Older name-only editions still require a
unique board or universe identity. Run out of band when refreshing the saved list.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from prospects.raw_input_builder import _normalize_name  # noqa: E402
from scripts.consensus_join_util import build_candidate_index, resolve_mlbam  # noqa: E402

SOURCE_PATH = ROOT / "data" / "pipeline" / "pipeline_top100.json"
SNAPSHOT_PATH = ROOT / "data" / "pipeline" / "pipeline_consensus_snapshot.json"
RANK_V1_PATH = ROOT / "data" / "models" / "valucast_prospect_rank_v1.json"
UNIVERSE_PATH = ROOT / "data" / "models" / "valucast_prospect_universe.json"
SCOUT_BOARD_PATH = ROOT / "data" / "scout_release" / "board.json"


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8")) or {}
    except (OSError, ValueError):
        return {}


def _name_index() -> dict[str, list[dict]]:
    """normalized_name -> [candidate identities], from the board (ranked + graduated)
    then universe. First writer per id wins on collision."""
    board = _load(RANK_V1_PATH)
    rows = list(board.get("board") or []) + list(board.get("active_mlb_roster_board") or [])
    universe = _load(UNIVERSE_PATH)
    rows += list(universe.get("players") or universe.get("candidates") or [])
    return build_candidate_index(rows, _normalize_name)


def _official_id(value) -> str | None:
    token = str(value)
    if token.isascii() and token.isdecimal() and not token.startswith("0"):
        return token
    return None


def _graded_scout_names() -> dict[str, str]:
    board = json.loads(SCOUT_BOARD_PATH.read_bytes())
    return {
        str(row["mlbam_id"]): _normalize_name(row["name"])
        for row in board["players"]
        if row.get("clean_rank") is not None and row.get("grade") is not None
    }


def build_pipeline_consensus_snapshot() -> dict:
    source = _load(SOURCE_PATH)
    players = source.get("players") or []
    index = _name_index()
    graded_names = _graded_scout_names() if any("mlbam_id" in p for p in players) else {}
    official_ids: set[str] = set()

    players_by_mlbam: dict[str, dict] = {}
    unmatched: list[dict] = []
    for entry in players:
        rank = entry.get("rank")
        name = entry.get("name")
        if rank is None or not name:
            continue
        normalized = _normalize_name(name)
        mlbam = resolve_mlbam(index.get(normalized, []))
        if "mlbam_id" in entry:
            official = _official_id(entry["mlbam_id"])
            if official in official_ids:
                raise ValueError("Duplicate MLB person ID in Pipeline source")
            if official is not None:
                official_ids.add(official)
            if official in graded_names:
                mlbam = official if normalized == graded_names[official] else None
            elif mlbam != official:
                mlbam = None
        if mlbam is None:
            unmatched.append({"rank": rank, "name": name})
            continue
        prior = players_by_mlbam.get(mlbam)
        if prior is not None and mlbam in official_ids:
            raise ValueError("Duplicate resolved MLB person ID in Pipeline source")
        # Legacy name-only editions kept the better rank for repeated identities.
        if prior is None or rank < prior["pipeline_rank"]:
            players_by_mlbam[mlbam] = {"pipeline_rank": rank, "name": name}

    payload = {
        "artifact": "valucast_pipeline_consensus",
        "source": source.get("source") or "MLB Pipeline Top 100",
        "as_of": source.get("as_of"),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "input_count": len(players),
        "matched_count": len(players_by_mlbam),
        "unmatched_count": len(unmatched),
        "unmatched": unmatched,
        "players_by_mlbam": players_by_mlbam,
    }
    SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = SNAPSHOT_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(SNAPSHOT_PATH)
    return payload


def main() -> int:
    payload = build_pipeline_consensus_snapshot()
    print(
        f"ValuCast Pipeline consensus snapshot: matched={payload['matched_count']}/"
        f"{payload['input_count']} unmatched={payload['unmatched_count']} -> {SNAPSHOT_PATH}"
    )
    for row in payload["unmatched"]:
        print(f"  UNMATCHED #{row['rank']} {row['name']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
