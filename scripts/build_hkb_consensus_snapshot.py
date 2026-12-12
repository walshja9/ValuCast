"""Resolve the Harry Knows Ball (HKB) prospect list (rank + name) into an mlbam-keyed
consensus snapshot, mirroring the Pipeline/STS/FG/PL snapshots that
prospects/rank_v1.py merges into context_only.source_ranks.

HKB is external context (no supported API). The source is the committed CSV data/hkb/hkb_source.csv
(Rank,Name,... columns). Names are joined to mlbam_id against ValuCast's own board +
universe (the repo joins on mlbam_id, never name) via the same _normalize_name used to
build normalized_name everywhere else.

The daily refresh fetches a candidate source and promotes source + snapshot only
after this builder succeeds. The committed pair remains the network-free serving layer.
"""
from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from prospects.raw_input_builder import _normalize_name  # noqa: E402
from scripts.consensus_join_util import (  # noqa: E402
    build_candidate_index,
    normalize_org,
    parse_age,
    resolve_mlbam,
)
from scripts.draft_slot_comparisons import source_is_hitter, verified_draft_orgs  # noqa: E402

SOURCE_CSV = ROOT / "data" / "hkb" / "hkb_source.csv"
SNAPSHOT_PATH = ROOT / "data" / "hkb" / "hkb_consensus_snapshot.json"
RANK_V1_PATH = ROOT / "data" / "models" / "valucast_prospect_rank_v1.json"
UNIVERSE_PATH = ROOT / "data" / "models" / "valucast_prospect_universe.json"


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8")) or {}
    except (OSError, ValueError):
        return {}


def _name_index(captured_at) -> dict[str, list[dict]]:
    """normalized_name -> [candidate identities] from the board (ranked + graduated)
    then universe. Candidates carry org + age so the join can gate on them."""
    board = _load(RANK_V1_PATH)
    rows = list(board.get("board") or []) + list(board.get("active_mlb_roster_board") or [])
    draft_orgs = verified_draft_orgs(rows, captured_at)
    universe = _load(UNIVERSE_PATH)
    universe_rows = list(universe.get("players") or universe.get("candidates") or [])
    index = build_candidate_index(rows + universe_rows, _normalize_name)
    for row in rows:
        mid = str(row.get("mlbam_id")) if isinstance(row, dict) else None
        if mid in draft_orgs:
            key = row.get("normalized_name") or _normalize_name(row.get("name"))
            for candidate in index.get(key, []):
                if candidate["mlbam_id"] == mid:
                    candidate["draft_org"] = draft_orgs[mid]
    return index


def build_hkb_snapshot(*, identity_as_of=None) -> dict:
    identity_as_of = identity_as_of or datetime.now(timezone.utc).isoformat()
    index = _name_index(identity_as_of)
    players: dict[str, dict] = {}
    unmatched: list[dict] = []
    draft_matches: dict[str, list[dict]] = {}
    input_count = 0
    with open(SOURCE_CSV, encoding="utf-8-sig", newline="") as fh:
        for entry in csv.DictReader(fh):
            try:
                rank = int(entry["Rank"])
            except (KeyError, ValueError, TypeError):
                continue
            name = (entry.get("Name") or "").strip()
            if not name:
                continue
            input_count += 1
            # HKB carries Team + Age (no role): require org equality AND age +/-1.
            # A row missing team/age falls back to unique-name resolution (that gate
            # is skipped), so an absent attribute never re-routes onto a twin.
            candidates = index.get(_normalize_name(name), [])
            org = normalize_org(entry.get("Team"))
            age = parse_age(entry.get("Age"))
            draft_ids = set()
            if org and age is not None and source_is_hitter(entry.get("Positions")):
                draft_ids = {c["mlbam_id"] for c in candidates if "draft_org" in c}
                candidates = [{**c, "org": c["draft_org"]} if "draft_org" in c else c for c in candidates]
            mlbam = resolve_mlbam(
                candidates,
                ext_org=org,
                ext_age=age,
                require_org=True,
                require_age=True,
            )
            if mlbam is None:
                unmatched.append({"rank": rank, "name": name})
                continue
            if mlbam in draft_ids:
                draft_matches.setdefault(mlbam, []).append({"rank": rank, "name": name})
                continue
            prior = players.get(mlbam)
            if prior is None or rank < prior["hkb_rank"]:
                players[mlbam] = {"hkb_rank": rank, "name": name}

    for mid, entries in draft_matches.items():
        if mid in players or len(entries) != 1:
            unmatched.extend(entries)
        else:
            entry = entries[0]
            players[mid] = {"hkb_rank": entry["rank"], "name": entry["name"], "verified_draft_org": True}

    payload = {
        "artifact": "valucast_hkb_consensus",
        "source": "Harry Knows Ball (HKB) prospect list",
        "identity_as_of": identity_as_of,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "input_count": input_count,
        "matched_count": len(players),
        "unmatched_count": len(unmatched),
        "unmatched": unmatched,
        "players_by_mlbam": players,
    }
    SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = SNAPSHOT_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(SNAPSHOT_PATH)
    return payload


def main() -> int:
    payload = build_hkb_snapshot()
    print(
        f"HKB consensus snapshot: matched={payload['matched_count']}/{payload['input_count']} "
        f"unmatched={payload['unmatched_count']} -> {SNAPSHOT_PATH}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
