"""Restore exact pitcher counts from saved MLB Stats API minor-league leaderboard responses."""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.refresh_milb_card_history import CARD_HISTORY_PATH, write_card_history
from scripts.refresh_milb_season_stats import SPORT_LEVELS, _pitcher_row

IDENTITY = ("mlbam_id", "season", "level", "team")
WITNESS = (
    "innings_pitched",
    "games_started",
    "bb_per_9",
    "k_per_9",
    "k_bb_pct",
    "era",
    "whip",
)


def key(record):
    return tuple(record.get(field) for field in IDENTITY)


def restore(history, cache_dir):
    """Repair existing rows only. Require a unique physical line, matching recorded rates and volume."""
    pitchers = [
        row
        for rows in history["players"].values()
        for row in rows
        if row["role"] == "pitcher"
    ]
    wanted = {key(row) for row in pitchers}
    seen = defaultdict(list)
    for year in sorted({row["season"] for row in pitchers}):
        for sport in SPORT_LEVELS:
            path = cache_dir / f"{year}_{sport}_pitching.json"
            for split in json.loads(path.read_bytes()):
                if (
                    str(split.get("season")) != str(year)
                    or (split.get("sport") or {}).get("id") != sport
                ):
                    raise ValueError(f"Unexpected year/sport in {path.name}")
                candidate = _pitcher_row(split, sport, "")
                candidate["season"] = year
                stat = split.get("stat") or {}
                outs = stat.get("outs")
                if (
                    type(outs) is not int
                    or outs != round(3 * candidate["innings_pitched"])
                    or type(stat.get("gamesStarted")) is not int
                    or not stat.get("inningsPitched")
                ):
                    candidate.pop("verified_pitcher_counts", None)
                if key(candidate) in wanted:
                    seen[key(candidate)].append(candidate)
    report = []
    for row in pitchers:
        candidates = seen.get(key(row), [])
        matches = [
            c for c in candidates if all(row.get(k) == c.get(k) for k in WITNESS)
        ]
        if len(matches) == 1 and matches[0].get("verified_pitcher_counts"):
            facts = matches[0]["verified_pitcher_counts"]
            existing = row.get("verified_pitcher_counts")
            if existing is not None and existing != facts:
                raise ValueError(
                    f"Conflicting verified historical counts for {key(row)}"
                )
            row["verified_pitcher_counts"] = facts
            status = "verified"
        else:
            if not candidates:
                status = "no matching identity"
            elif not matches:
                status = "stored rates or sample differ"
            elif len(matches) > 1:
                status = "ambiguous"
            else:
                status = "missing reported counts"
        report.append({**{k: row.get(k) for k in IDENTITY}, "status": status})
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir", required=True, type=Path)
    parser.add_argument("--input", type=Path, default=CARD_HISTORY_PATH)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--audit", required=True, type=Path)
    args = parser.parse_args()
    history = json.loads(args.input.read_bytes())
    report = restore(history, args.cache_dir)
    write_card_history(history, args.output)
    args.audit.write_text(json.dumps(report, indent=2), encoding="utf8")
    print(dict(Counter(x["status"] for x in report)))


if __name__ == "__main__":
    main()
