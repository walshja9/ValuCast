"""Verified organization evidence for draft-slot external-list identity matching."""
import hashlib
import json
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from prospects.ahead_of_consensus import CONSENSUS_RANK_CAP
from web.public_snapshot_store import current_scout_orgs, valid_draft_slot_evidence


SCOUT_ORG_PATH = Path(__file__).resolve().parents[1] / "data/prospects/raw/prospect_current_org.json"


def verified_draft_orgs(rows, captured_at):
    """Supplement only uniquely identified, qualified slot-only hitters missing an organization."""
    orgs = current_scout_orgs(SCOUT_ORG_PATH, captured_at, available_by_capture=True)
    if not orgs:
        return {}
    ids = Counter(str(row.get("mlbam_id")) for row in rows if isinstance(row, dict))
    verified = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("mlb_team") or row.get("team"):
            continue
        mid = str(row.get("mlbam_id"))
        if mid in orgs and ids[mid] == 1 and valid_draft_slot_evidence(row):
            verified[mid] = orgs[mid]
    return verified


def source_is_hitter(positions):
    parts = set(re.findall(r"[A-Z0-9]+", (positions or "").upper()))
    hitter_positions = {"C", "1B", "2B", "3B", "SS", "IF", "MI", "CI", "OF", "LF", "CF", "RF", "DH", "UTIL"}
    return bool(parts) and parts <= hitter_positions


def draft_comparisons(data_root, generated_at):
    """Read only confirmed matches from the same day's identity lookup, after grading."""
    path = Path(data_root) / "hkb/hkb_consensus_snapshot.json"
    if not path.is_file():
        return {}, None
    raw = path.read_bytes()
    source = json.loads(raw)
    if source.get("artifact") != "valucast_hkb_consensus" or not source.get("identity_as_of"):
        return {}, None
    lookup = datetime.fromisoformat(source["identity_as_of"])
    edition = datetime.fromisoformat(generated_at)
    if lookup.tzinfo is None or edition.tzinfo is None or lookup > edition:
        return {}, None
    if lookup.astimezone(timezone.utc).date() != edition.astimezone(timezone.utc).date():
        return {}, None
    matches = {}
    for mid, entry in source["players_by_mlbam"].items():
        ordinal = entry.get("hkb_rank")
        if entry.get("verified_draft_org") is True and type(ordinal) is int and 1 <= ordinal <= CONSENSUS_RANK_CAP:
            matches[mid] = ordinal
    return matches, hashlib.sha256(raw).hexdigest() if matches else None
