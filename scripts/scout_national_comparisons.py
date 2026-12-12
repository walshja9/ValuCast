"""Attach national comparisons to the matching prospect role at publication."""
import csv
import hashlib
import io
import json
from datetime import date, datetime
from pathlib import Path

NATIONAL_INPUTS = (
    "pipeline/pipeline_top100.json",
    "pipeline/pipeline_consensus_snapshot.json",
    "fangraphs/fg_board_hitters.csv",
    "fangraphs/fg_board_pitchers.csv",
    "fangraphs/fg_fv_snapshot.json",
)
# FanGraphs' national scouting export includes all farm systems in each of its two tool tabs.
FARM_SYSTEMS = frozenset("ARI ATH ATL BAL BOS CHC CHW CIN CLE COL DET HOU KCR LAA LAD MIA MIL MIN NYM NYY PHI PIT SDP SEA SFG STL TBR TEX TOR WSN".split())
PITCHER_POSITIONS = {"P", "SP", "RP", "MIRP", "SIRP", "RHP", "LHP"}
HITTER_POSITIONS = {"C", "1B", "2B", "3B", "SS", "IF", "MI", "CI", "OF", "LF", "CF", "RF", "DH", "UTIL"}


def _fg_slots(content):
    rows = csv.DictReader(io.StringIO(content.decode("utf-8-sig"), newline=""))
    slots = {}
    organizations = set()
    for row in rows:
        organizations.add(row["Org"].strip())
        slot = (row["Top 100"] or "").strip()
        if not slot or slot in {"-", "0"}:
            continue
        player = row["PlayerId"].strip()
        if not player or player in slots:
            raise ValueError("FanGraphs national entries require distinct publisher IDs")
        slots[player] = (int(slot), row["Pos"].strip())
    return slots if FARM_SYSTEMS <= organizations else {}


def _identity_available(stamp, edition):
    try:
        lookup = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return False
    return lookup.tzinfo is not None and edition.tzinfo is not None and lookup <= edition


def national_inputs(data_root, edition_day):
    """Older archives may predate publisher IDs. Only use verifiable complete editions."""
    files = [Path(data_root) / name for name in NATIONAL_INPUTS]
    if not all(f.is_file() for f in files):
        return None
    raw = [f.read_bytes() for f in files]
    pipeline = json.loads(raw[0])
    edition = datetime.fromisoformat(edition_day)
    capture = pipeline.get("observed_on")
    if not capture or date.fromisoformat(capture) > edition.date():
        return None
    pipeline_join = json.loads(raw[1])
    if pipeline_join["as_of"] != pipeline["as_of"] or date.fromisoformat(pipeline["as_of"]) > date.fromisoformat(capture):
        raise ValueError("Pipeline comparison and editorial editions disagree")
    entries = pipeline["players"]
    by_id = {str(p["mlbam_id"]): p for p in entries}
    if (len(entries) != 100 or len(by_id) != 100
            or not all(pid.isascii() and pid.isdecimal() and not pid.startswith("0") for pid in by_id)
            or {p["rank"] for p in entries} != set(range(1, 101))):
        raise ValueError("Pipeline national edition must cover each of its 100 slots")
    slots = _fg_slots(raw[2])
    pitching_slots = _fg_slots(raw[3])
    if min(len(slots), len(pitching_slots)) < 100:
        # All clubs can appear even when most national slots are missing.
        return None
    if slots != pitching_slots or {n for n, _ in slots.values()} != set(range(1, len(slots) + 1)):
        raise ValueError("FanGraphs national exports disagree or have incomplete slots")
    ranks = {}
    for pid, match in pipeline_join["players_by_mlbam"].items():
        p = by_id.get(pid)
        if not p or p["rank"] != match["pipeline_rank"] or p["role"] not in {"hitter", "pitcher"}:
            raise ValueError("Pipeline match disagrees with the publisher ID, role or slot")
        ranks[(pid, p["role"])] = {"pipeline": p["rank"]}
    matched_fg_ids = set()
    snapshot = json.loads(raw[4])
    allow_draft_org = _identity_available(snapshot.get("identity_as_of"), edition)
    for pid, match in snapshot["players_by_mlbam"].items():
        n = match.get("fg_top100")
        if not n:
            continue
        pos = match["pos"]
        fg_id = match["fg_player_id"]
        if pid != str(match["mlbam_id"]) or slots.get(fg_id) != (n, pos) or fg_id in matched_fg_ids:
            raise ValueError("FanGraphs match disagrees with the national export")
        matched_fg_ids.add(fg_id)
        if match.get("verified_draft_org") and not allow_draft_org:
            continue
        if pos in PITCHER_POSITIONS:
            role = "pitcher"
        elif pos in HITTER_POSITIONS:
            role = "hitter"
        else:
            # One undifferentiated two-way slot does not rank either role separately.
            continue
        ranks.setdefault((pid, role), {})["fg_ord"] = n
    return ranks, {name: hashlib.sha256(blob).hexdigest() for name, blob in zip(NATIONAL_INPUTS, raw)}


def attach_national_comparison(row, sources):
    ctx = row["context"]
    ctx.pop("national_baseball_lists_verified", None)
    if sources is None:
        return
    fresh = sources[0].get((str(row["mlbam_id"]), row["role"]), {})
    ranks = dict(ctx.get("source_ranks") or {})
    ranks.pop("pipeline", None)
    ranks.pop("fg_ord", None)
    ranks.update(fresh)
    if ranks:
        ctx["source_ranks"] = ranks
    elif ctx.get("source_ranks"):
        ctx["source_ranks"] = {}
    if fresh.keys() == {"pipeline", "fg_ord"}:
        ctx["national_baseball_lists_verified"] = True
