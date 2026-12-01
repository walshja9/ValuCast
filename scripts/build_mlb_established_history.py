"""Build the explicit R1/R2' input offline from MLB level-file history."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from collections import defaultdict
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_PATH = ROOT / "data" / "models" / "valucast_mlb_established_history.json"


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def nonnegative_integer(row: dict, key: str) -> int:
    value = float(row[key])
    if not math.isfinite(value) or value < 0 or not value.is_integer():
        raise ValueError(f"Invalid {key}: expected a finite nonnegative integer")
    return int(value)


def build_history(hitting: Path, pitching: Path, coefficients: Path, latest_season: int) -> dict:
    frozen_hash = sha256(coefficients)
    frozen = json.loads(coefficients.read_text(encoding="ascii"))
    if frozen["training_target_seasons"] != [2016, 2017, 2018, 2019]:
        raise ValueError("R2' coefficients must be frozen from targets 2016-2019")
    fitted = {role: {key: frozen["roles"][role][key] for key in ("a", "b1", "b2")}
              for role in ("H", "SP", "RP")}
    for role, values in fitted.items():
        for key, value in values.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"Invalid R2' coefficient {role}.{key}")
    players: dict = {}
    sources = {}
    for kind, path in (("H", hitting), ("P", pitching)):
        before = sha256(path)
        totals = defaultdict(lambda: [0, 0, 0])
        with path.open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                year = int(row["yearID"])
                if row["level"] != "MLB" or not latest_season - 2 <= year <= latest_season:
                    continue
                player = row["playerID"]
                if not player.isdigit():
                    raise ValueError("Expected an MLBAM playerID")
                values = totals[player, year]
                values[0] += nonnegative_integer(row, "plateAppearances" if kind == "H" else "outs")
                if kind == "P":
                    values[1] += nonnegative_integer(row, "gamesPlayed")
                    values[2] += nonnegative_integer(row, "gamesStarted")
        if before != sha256(path):
            raise ValueError("Level input changed during the build")
        sources[kind] = {"file": path.name, "sha256": before}
        for (player, year), (work, games, starts) in sorted(totals.items()):
            if kind == "P" and (starts > games or (games == 0 and work > 0)):
                raise ValueError("Inconsistent pitching games and workload")
            role = "H" if kind == "H" else ("SP" if 2 * starts >= games else "RP")
            role_history = players.setdefault(player, {}).setdefault(role, {})
            role_history[str(year)] = work if kind == "H" else work / 3
    if frozen_hash != sha256(coefficients):
        raise ValueError("Frozen coefficients changed during the build")
    return {
        "schema_version": 1,
        "latest_completed_season": latest_season,
        "method": "R1 same-role MLB history; R2' frozen OLS targets 2016-2019, prediction floor zero",
        "pitching_role": "SP if summed gamesStarted >= half summed gamesPlayed; otherwise RP",
        "coefficient_sha256": frozen_hash,
        "coefficients": fitted,
        "sources": sources,
        "players": players,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hitting-levels", required=True, type=Path)
    parser.add_argument("--pitching-levels", required=True, type=Path)
    parser.add_argument("--coefficients", required=True, type=Path)
    parser.add_argument("--latest-season", required=True, type=int)
    parser.add_argument("--out", type=Path, default=ARTIFACT_PATH)
    args = parser.parse_args()
    payload = build_history(args.hitting_levels, args.pitching_levels, args.coefficients, args.latest_season)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="ascii")
    print(json.dumps({"output": str(args.out), "sha256": sha256(args.out), "players": len(payload["players"]),
                      "latest_completed_season": args.latest_season, "coefficient_sha256": payload["coefficient_sha256"]}))


if __name__ == "__main__":
    main()
