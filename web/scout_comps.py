"""Verify the seasonal Scout comparisons once, before serving player cards."""
import hashlib
import json
import math
import re
from pathlib import Path


ASSET = Path("models/valucast_scout_comps.json")
RULES_SHA256 = "57eb10e5928a5658f0540c3f0b06b9dccc4a627ffcb27d5aed5f4a6d93296200"
APPROVED_SHA256 = "bd4b8ecc5cbd180debfedc3db797446f3235e25a50ca88d438526cdfb9ddb9dc"
LEVELS = {"A", "A+", "AA", "AAA", "MLB"}


def load(data_root, board, board_sha, edition_sha):
    raw = (data_root / ASSET).read_bytes()
    if edition_sha != APPROVED_SHA256 or hashlib.sha256(raw).hexdigest() != APPROVED_SHA256:
        raise ValueError("Scout comparisons fingerprint mismatch")
    doc = json.loads(raw)
    inputs = doc["input_hashes"]
    if (doc["schema_version"] != 1 or doc["grading_season"] != board["grading_season"]
            or doc["board_sha256"] != board_sha or doc["rules_sha256"] != RULES_SHA256
            or not inputs or not all(re.fullmatch(r"[0-9a-f]{64}", digest) for digest in inputs.values())):
        raise ValueError("Scout comparisons belong to a different board, season or ruleset")
    players = doc["players"]
    if set(players) != {str(row["mlbam_id"]) for row in board["players"]}:
        raise ValueError("Scout comparisons do not cover the complete Scout board")
    for pid, profile in players.items():
        status, matches = profile["status"], profile["comps"]
        role, year, level = profile["role"], profile["target_season"], profile["target_level"]
        if status == "insufficient_playing_time" and not matches and year is None and level is None:
            continue
        if (role not in {"hitter", "pitcher"} or type(year) is not int or year > doc["grading_season"]
                or level not in LEVELS or status != ("matched" if matches else "no_match") or len(matches) > 5):
            raise ValueError(f"Invalid Scout comparison profile for player {pid}")
        outcomes = {"Impact season", "Reached the majors", "Didn't stick",
                    "Everyday player" if role == "hitter" else "Rotation starter"}
        order = []
        for comp in matches:
            distance, comp_id = comp["distance"], comp["id"]
            if (type(comp_id) is not int or comp_id <= 0 or not comp["name"].strip()
                    or not 2012 <= comp["season"] <= 2019 or comp["level"] not in LEVELS
                    or comp["outcome"] not in outcomes or not math.isfinite(distance) or distance < 0):
                raise ValueError(f"Invalid historical Scout comparison for player {pid}")
            order.append((distance, comp_id))
        if order != sorted(order) or len({identifier for _, identifier in order}) != len(matches):
            raise ValueError(f"Unordered or duplicate Scout comparisons for player {pid}")
    return {int(pid): profile for pid, profile in players.items()}
