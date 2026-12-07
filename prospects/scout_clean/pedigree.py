"""Draft pedigree: which pick a player was, from what kind of school, at what age.

`strip_feed` reduces one MLB draft feed to seven pedigree fields per pick, in
memory. The feed's person record also carries the MLB debut date and whether
the player is still active. Those are career results; they are never kept, and
the raw feed is never written to disk. `write_year` saves one stripped year and
`build_draft_picks` combines the requested years, checking every one before the
combined file is replaced.

A player drafted more than once is credited with the latest pick known by the
forecast date and no later than his first observed professional season. That
is a stand-in for the pick he signed after; the seven fields do not say he
signed. A player with no such pick has no draft record found, which is not the
same as never drafted.

The feeds for 1998 to 2012 carry no signing bonus and no slot value.
"""
from __future__ import annotations

import csv
import os
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from prospects.scout_clean.stints import age_on_july_1

COLUMNS = ("playerID", "draftYear", "pickNumber", "round", "school", "schoolClass", "birthDate")
_HIGH_SCHOOL = re.compile(r"\bHS\b|\bHigh School\b", re.IGNORECASE)
_UNCLEAR = re.compile(r"\bAcademy\b|\bSchool\b|\bPrep\b", re.IGNORECASE)  # not marked HS, could be either


@dataclass(frozen=True)
class Pick:
    year: int
    number: int  # overall pick number
    round: str  # as the feed labels it, supplemental rounds included
    high_school: bool | None  # None when the school is not recorded or its kind is unclear
    age: float | None  # on July 1 of the draft year


def strip_feed(feed: dict, year: int) -> tuple[list[dict], list[tuple]]:
    """The seven pedigree fields of every pick with a player id, and the (year, pick) of exact repeats.

    Stops on a feed for another year, a pick number given to two players, one pick recorded twice with
    different details, or a field that cannot be right.
    """
    drafts = feed["drafts"]
    if str(drafts.get("draftYear")) != str(year):
        raise ValueError(f"the feed is for {drafts.get('draftYear')}, not {year}")
    rows: dict = {}
    repeated = []
    for group in drafts["rounds"]:
        for pick in group["picks"]:
            number = pick.get("pickNumber")
            if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
                raise ValueError(f"{year}: pick {number} is not a positive whole number")
            person, school = pick.get("person") or {}, pick.get("school") or {}
            player_id = person.get("id")
            if pick.get("isPass") or not player_id:
                continue
            if not isinstance(player_id, int) or isinstance(player_id, bool) or player_id < 0:
                raise ValueError(f"{year}: pick {number} has an invalid player id")
            born = person.get("birthDate") or ""
            try:
                date.fromisoformat(born) if born else None
            except ValueError:
                raise ValueError(f"{year}: pick {number} has an invalid birth date") from None
            row = {"playerID": player_id, "draftYear": year, "pickNumber": number,
                   "round": str(pick.get("pickRound") or ""), "school": " ".join((school.get("name") or "").split()),
                   "schoolClass": school.get("schoolClass") or "", "birthDate": born}
            if not row["round"]:
                raise ValueError(f"{year}: pick {number} has no round")
            if number in rows:
                if rows[number]["playerID"] != player_id:
                    raise ValueError(f"{year}: pick {number} is given to two players")
                if rows[number] != row:
                    raise ValueError(f"{year}: pick {number} is recorded twice with different details")
                repeated.append((year, number))
                continue
            rows[number] = row
    return list(rows.values()), repeated


def _write(rows, path: Path) -> None:
    """Write beside the target and swap it in, so a failure never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", newline="", encoding="utf8") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    os.replace(temporary, path)


def write_year(rows: list[dict], year_dir, year: int) -> Path:
    path = Path(year_dir) / f"draft_{year}.csv"
    _write(rows, path)
    return path


def build_draft_picks(year_dir, out_path, years) -> dict:
    """Combine the stripped files of exactly `years` into out_path; return rows by year.

    Every requested year is read and checked first. On any problem the existing out_path is left untouched.
    """
    combined, summary = [], {}
    for year in sorted(years):
        path = Path(year_dir) / f"draft_{year}.csv"
        if not path.exists():
            raise ValueError(f"no stripped draft file for {year}")
        with path.open(encoding="utf8", newline="") as handle:
            reader = csv.DictReader(handle)
            if tuple(reader.fieldnames or ()) != COLUMNS:
                raise ValueError(f"{path.name}: columns are not the seven pedigree fields")
            rows = list(reader)
        if not rows:
            raise ValueError(f"{path.name}: no picks")
        numbers = [row["pickNumber"] for row in rows]
        if any(row["draftYear"] != str(year) or not row["playerID"].isdigit() or not row["pickNumber"].isdigit()
               for row in rows) or len(set(numbers)) != len(numbers):
            raise ValueError(f"{path.name}: rows do not belong to {year} or repeat a pick")
        combined += rows
        summary[year] = len(rows)
    _write(combined, Path(out_path))
    return summary


def _high_school(school: str, school_class: str) -> bool | None:
    if school_class == "NS":  # the feed's code for no school
        return None
    if school_class:  # "HS" in 2009; "HS SR", "4YR JR", "JC J2" and the like from 2018
        return school_class.startswith("HS")
    if not school or (_UNCLEAR.search(school) and not _HIGH_SCHOOL.search(school)):
        return None
    return bool(_HIGH_SCHOOL.search(school))


def load_draft_picks(path) -> dict:
    """player id -> his picks, earliest first."""
    picks: dict = {}
    with Path(path).open(encoding="utf8", newline="") as handle:
        for row in csv.DictReader(handle):
            year = int(row["draftYear"])
            picks.setdefault(int(row["playerID"]), []).append(Pick(
                year, int(row["pickNumber"]), row["round"], _high_school(row["school"], row["schoolClass"]),
                age_on_july_1(year, date.fromisoformat(row["birthDate"])) if row["birthDate"] else None))
    for own in picks.values():
        own.sort(key=lambda p: (p.year, p.number))
    return picks


def pedigree_for(picks: dict, player_id: int, first_pro_season: int, known_by: int | None = None) -> Pick | None:
    """The latest pick known by the forecast date and no later than his first professional season.

    None means no draft record was found for him, not that he was never drafted.
    """
    limit = first_pro_season if known_by is None else min(first_pro_season, known_by)
    earlier = [p for p in picks.get(player_id, ()) if p.year <= limit]
    return earlier[-1] if earlier else None
