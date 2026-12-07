"""Build the season-line files the stint loader reads.

Saved pulls of MLB Stats API season totals (one JSON file per season, level and
group, named `<season>_<sportId>_<group>.json`) are the source wherever they
exist: they carry the club count and show a missing field as missing. The older
exported file fills every line no pull has. Its rows have no club
count and its exporter wrote 0 for a missing field, so they are marked
unverified. Birth dates come from the Chadwick register (people-*.csv).

Known gaps in both saved sources: Dominican Summer League 2005, Appalachian and
Pioneer leagues 2019.
"""
from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path

from prospects.scout_clean.stints import FIRST_SEASON, KEY_COLUMNS

SPORT_LEVEL = {1: "MLB", 11: "AAA", 12: "AA", 13: "A+", 14: "A", 15: "A-", 16: "R"}
COUNTS = {
    "hitting": ("plateAppearances", "atBats", "runs", "hits", "doubles", "triples", "homeRuns", "rbi",
                "stolenBases", "caughtStealing", "baseOnBalls", "strikeOuts", "hitByPitch", "sacFlies",
                "sacBunts", "gamesPlayed"),
    "pitching": ("outs", "battersFaced", "wins", "losses", "saves", "holds", "strikeOuts", "baseOnBalls", "hits",
                 "homeRuns", "earnedRuns", "runs", "hitBatsmen", "gamesPlayed", "gamesStarted"),
}


def _births(register_dir: Path) -> dict:
    """MLBAM id -> ISO birth date, for people whose register entry has a full, real date."""
    births = {}
    for path in sorted(register_dir.glob("people-*.csv")):
        with path.open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                parts = [row["key_mlbam"], row["birth_year"], row["birth_month"], row["birth_day"]]
                if not all(parts):
                    continue
                try:
                    births[int(float(parts[0]))] = date(*(int(float(p)) for p in parts[1:])).isoformat()
                except ValueError:
                    continue
    return births


def build_source(raw_dir, legacy_dir, register_dir, out_dir, through_season: int | None = None) -> dict:
    """Write hitting.csv and pitching.csv to out_dir; return row counts by where each row came from.

    With through_season, no later season's pull is opened and no later line is written.
    """
    raw_dir, legacy_dir, out_dir = Path(raw_dir), Path(legacy_dir), Path(out_dir)
    births = _births(Path(register_dir))
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = {}
    for group, counts in COUNTS.items():
        keys, cells = set(), set()
        pulled = older = inside = 0
        with (out_dir / f"{group}.csv").open("w", newline="", encoding="utf8") as handle:
            writer = csv.writer(handle)
            writer.writerow(KEY_COLUMNS + counts)
            for path in sorted(raw_dir.glob(f"*_{group}.json")):
                season, sport = (int(part) for part in path.stem.split("_")[:2])
                if season < FIRST_SEASON or (through_season is not None and season > through_season):
                    continue
                level = SPORT_LEVEL[sport]
                for line in json.loads(path.read_text(encoding="utf8")):
                    stat, player_id = line["stat"], line["player"]["id"]
                    filed = (str(line.get("season")), (line.get("sport") or {}).get("id"))
                    if filed != (str(season), sport):
                        raise ValueError(f"{path.name}: player {player_id} is filed under season and sport {filed}")
                    if line.get("numTeams") == 1 and not (line.get("team") or {}).get("id"):
                        # The interim formula names a league only for one club with a team on record.
                        raise ValueError(f"{path.name}: player {player_id} has one club and no team")
                    keys.add((season, level, player_id))
                    cells.add((season, level))
                    writer.writerow([player_id, season, level, (line.get("league") or {}).get("name", ""),
                                     line.get("numTeams", ""), stat.get("age", ""), births.get(player_id, ""),
                                     (line.get("position") or {}).get("abbreviation", ""), 1]
                                    + [stat.get(name, "") for name in counts])
                    pulled += 1
            with (legacy_dir / f"{group}.csv").open(encoding="utf-8-sig", newline="") as old:
                for row in csv.DictReader(old):
                    season, player_id = int(row["yearID"]), int(row["playerID"])
                    # Line by line, so an empty or partial pull cannot erase a line the older file has.
                    if (season < FIRST_SEASON or (through_season is not None and season > through_season)
                            or (season, row["level"], player_id) in keys):
                        continue
                    writer.writerow([player_id, season, row["level"], row["league"], "", row["age"],
                                     births.get(player_id, ""), row["position"], 0]
                                    + [row[name] for name in counts])
                    older += 1
                    inside += (season, row["level"]) in cells
        summary[group] = {"pull": pulled, "older file": older, "older file, inside a pulled season-level": inside}
    return summary
