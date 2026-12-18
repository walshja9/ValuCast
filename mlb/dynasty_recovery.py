"""Role-correct MLB history and a roster gate for newly recovered Dynasty pitchers."""
from __future__ import annotations

from copy import deepcopy
from datetime import date
from pathlib import Path
import json

from league_values.models import PlayerPool
from league_values.playing_time import filter_by_playing_time

MIN_HITTER_PA = 100
MIN_SP_IP = 40
MIN_RP_IP = 20

ROOT = Path(__file__).resolve().parents[1]
ROSTER = ROOT / "data/mlb/dynasty_eligibility.json"
SPLITS = ROOT / "config/dynasty_pitcher_splits.json"


def volume_qualifiers(players):
    """Use the exact Dynasty floor, including the lower bar for generic pitchers."""
    return filter_by_playing_time(
        players, hitter_pa=MIN_HITTER_PA, sp_ip=MIN_SP_IP, rp_ip=MIN_RP_IP,
    )


def established_role(player):
    if player.pool is PlayerPool.HITTER:
        return "H"
    if player.pool is PlayerPool.RELIEVER or (
        player.pool is PlayerPool.PITCHER and "RP" in player.positions and "SP" not in player.positions
    ):
        return "RP"
    return "SP"


def split_history(history, data):
    latest = history["latest_completed_season"]
    if latest != data["latest"] or not data["players"]:
        raise ValueError("Rebuild pitcher splits for the current history season")
    result = deepcopy(history)
    for pid, seasons in data["players"].items():
        player = result["players"][pid]
        for year, pair in seasons.items():
            sp, rp = pair
            if not (latest - 2 <= int(year) <= latest and
                    all(type(o) is int and o >= 0 for o in pair)):
                raise ValueError(f"Invalid split for {pid} in {year}")
            total = sum(player.get(role, {}).get(year, 0) for role in ("SP", "RP"))
            if abs(total * 3 - sp - rp) > 1e-6:
                raise ValueError(f"Split disagrees with committed total for {pid} in {year}")
            for role, outs in zip(("SP", "RP"), pair):
                if outs:
                    player.setdefault(role, {})[year] = outs / 3
                else:
                    player.get(role, {}).pop(year, None)
    result["pitching_role"] = "Actual starter and relief outs in mixed seasons"
    return result


def qualifies(history, pid, role):
    latest = history["latest_completed_season"]
    rows = history["players"].get(pid, {}).get(role, {})
    return rows.get(str(latest), 0) >= 30 or sum(rows.values()) >= 60


def recovery_role(pid, stats, role, original, split, roster):
    """Called only below the normal IP floor. Never reclassify a passing pitcher."""
    if qualifies(split, pid, role):
        if qualifies(original, pid, role):
            return role
        # Newly qualified solely from the corrected history.
        return role if pid in roster["clubs"] and pid not in roster["excluded"] else None
    games = stats.get("G", 0)
    starts = stats.get("GS", 0)
    if (role == "SP" and stats.get("IP") == 1 and 0 < games < 5 and
            0 < 2 * starts < games and not qualifies(original, pid, role) and
            qualifies(split, pid, "RP") and pid in roster["clubs"] and
            pid not in roster["excluded"] and pid not in roster["prospects"]):
        return "RP"
    return None


def load_gate(day, path=ROSTER, root=ROOT):
    roster = json.loads(path.read_bytes())
    if (roster["date"] != date.fromisoformat(day).isoformat() or
            len(roster["counts"]) != 30 or not roster["clubs"]):
        raise ValueError("A complete, same-day Dynasty roster refresh is required")
    board = json.loads((root / "data/scout_release/public_dynasty_snapshot.json").read_bytes())
    roster["prospects"] = {str(row["mlbam_id"]) for row in board["players"]
                           if row["player_type"] == "prospect"}
    roster["excluded"] = set(json.loads((root / "data/manual/ineligible_players.json").read_bytes()))
    return roster
