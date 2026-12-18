"""Fetch daily MLB and minor league organization evidence before Dynasty pricing."""
from collections import defaultdict
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
from statistics import median
import sys
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from mlb.dynasty_recovery import (  # noqa: E402
    ROSTER, SPLITS, established_role, qualifies, recovery_role, split_history, volume_qualifiers,
)


def refresh_day():
    return os.environ.get("VALUCAST_REFRESH_DATE") or datetime.now(timezone.utc).date().isoformat()


def fetch(path, **params):
    url = f"https://statsapi.mlb.com/api/v1/{path}?{urlencode(params)}"
    req = Request(url, headers={"User-Agent": "ValuCast daily MLB roster check"})
    for attempt in range(3):
        try:
            with urlopen(req, timeout=15) as resp:
                return json.load(resp)
        except (OSError, ValueError):
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def roster_rows(rows, team_id, minimum):
    result = {}
    for row in rows:
        pid = str(row["person"]["id"])
        if (not pid.isdigit() or int(pid) <= 0 or pid in result
                or row.get("parentTeamId", team_id) != team_id or not row["status"]["code"]):
            raise ValueError(f"Invalid or duplicate roster entry for {team_id}")
        result[pid] = row["status"]["code"]
    if len(result) < minimum:
        raise ValueError(f"Incomplete roster for {team_id}")
    return result


def confirms_signing(move, deal, team_id):
    # Keep the signing day inclusive so a same-day release or trade wins.
    code = move.get("typeCode")
    signed = code == "SFA" if code else move.get("typeDesc", "").casefold() in {
        "signed", "signed as free agent", "signed as a free agent",
    }
    return (signed and (move.get("effectiveDate") or move.get("date")) == deal["signed"]
            and (move.get("toTeam") or {}).get("id") == team_id)


def collect(day, history, signings, prior, get=fetch):
    season = date.fromisoformat(day).year
    if prior and prior["date"] > day:
        raise ValueError("Cannot roll back a newer roster")
    teams = get("teams", sportId=1, season=season)["teams"]
    if len(teams) != 30 or len({t["id"] for t in teams}) != 30:
        raise ValueError("Expected all 30 MLB teams")
    counts, major, assignments, team_ids = {}, {}, defaultdict(list), {}
    expected = defaultdict(set)
    temporary = set(prior.get("temporary", []))
    for pid, club in prior.get("clubs", {}).items():
        if pid not in temporary:
            expected[club].add(pid)
    aliases = {"AZ": "ARI", "CWS": "CHW", "WSH": "WSN", "TB": "TBR",
               "KC": "KCR", "SD": "SDP", "SF": "SFG"}
    for team in teams:
        tid = team["id"]
        club = aliases.get(team["abbreviation"], team["abbreviation"])
        if not club or club in counts:
            raise ValueError("Invalid team abbreviation")

        team_ids[club] = tid
        previous = prior.get("counts", {}).get(club, (0, 0))

        def read(kind, floor, last_count):
            # A plausible-looking prefix can still contain the entire 40-man roster.
            # Retry a loss greater than 10% once before rejecting this day's build.
            minimum = max(floor, last_count * 0.90)

            def request():
                return get(f"teams/{tid}/roster", rosterType=kind, date=day, season=season)["roster"]

            rows = request()
            if len(rows) < minimum:
                return roster_rows(request(), tid, minimum)
            result = roster_rows(rows, tid, minimum)
            # A single missing affiliate can evade every count check. Confirm the
            # omission before removing a pitcher, even when the total is unchanged.
            if kind == "fullRoster" and expected[club] - result.keys():
                repeat = roster_rows(request(), tid, minimum)
                if expected[club] - result.keys() != expected[club] - repeat.keys():
                    raise ValueError(f"Inconsistent roster departures for {club}")
            return result

        forty = read("40Man", 25, previous[0])
        full = read("fullRoster", 150, previous[1])
        if not forty.keys() <= full.keys() or major.keys() & forty.keys():
            raise ValueError(f"Inconsistent 40-man roster for {club}")
        counts[club] = [len(forty), len(full)]
        for pid, status in forty.items():
            major[pid] = club if status == "A" and full[pid] == "A" else None
        for pid, status in full.items():
            assignments[pid].append((club, status))

    # Also catch outliers on the first refresh, when no prior counts exist.
    for index in (0, 1):
        floor = 0.80 * median(pair[index] for pair in counts.values())
        for club, pair in counts.items():
            if pair[index] < floor:
                raise ValueError(f"Incomplete roster for {club} relative to other clubs")

    # Duplicate minor-league assignments can span organizations. Only a unique
    # active affiliation or an unambiguous MLB roster takes precedence.
    clubs = {}
    for pid, rows in assignments.items():
        if pid in major:
            if major[pid]:
                clubs[pid] = major[pid]
        elif len(rows) == 1 and rows[0][1] == "A":
            clubs[pid] = rows[0][0]

    # A dated deal may precede its first appearance in the roster feed.
    # Once superseded, that same report must never restore a released player.
    ended = set(prior.get("superseded", []))
    bridged = []
    for pid, deal in signings.items():
        start, end = deal["signed"], deal["through"]
        key = f"{pid}/{start}"
        if not (0 <= (date.fromisoformat(end) - date.fromisoformat(start)).days <= 30
                and deal["club"] in counts and deal["source"].startswith("https://")):
            raise ValueError("Invalid temporary contract evidence")
        if pid in assignments or day > end:
            ended.add(key)
        if key in ended or day < start:
            continue
        moves = get("transactions", playerId=pid, startDate=start, endDate=day)["transactions"]
        if not isinstance(moves, list) or any(str(m["person"]["id"]) != pid for m in moves):
            raise ValueError("Incomplete contract check")
        if any(not confirms_signing(m, deal, team_ids[deal["club"]]) for m in moves):
            ended.add(key)
        else:
            clubs[pid] = deal["club"]
            bridged.append(pid)

    # Only completed-season pitchers can enter through this exception.
    eligible = {pid: club for pid, club in clubs.items()
                if {"SP", "RP"} & history["players"].get(pid, {}).keys()}
    if not eligible:
        raise ValueError("Roster and history have no pitchers in common")
    return dict(date=day, counts=counts, clubs=eligible, superseded=sorted(ended),
                temporary=sorted(bridged))


def candidate_birth_dates(gate, history, corrected, projections, get=fetch):
    """The ordinary identity backfill skips pitchers below the IP floor."""
    ids = set()
    passing = {id(player) for player in volume_qualifiers(projections)}
    for player in projections:
        if id(player) in passing:
            continue
        role = established_role(player)
        pid = str(player.metadata.get("mlbam_id"))
        if (role != "H" and pid in gate["clubs"] and player.stats.get("IP", 0) > 0
                and not qualifies(history, pid, role)
                and recovery_role(pid, player.stats, role, history, corrected, gate)):
            ids.add(pid)
    dates = {}
    ordered = sorted(ids)
    for start in range(0, len(ordered), 100):
        batch = ordered[start:start + 100]
        people = get("people", personIds=",".join(batch))["people"]
        for person in people:
            pid = str(person["id"])
            if pid not in batch or pid in dates:
                raise ValueError("Unexpected MLB identity in recovery response")
            dates[pid] = date.fromisoformat(person["birthDate"]).isoformat()
    if dates.keys() != ids:
        raise ValueError("Missing MLB birth date for a recovered pitcher")
    return dates


def attach_candidate_dates(gate, root=ROOT, get=fetch):
    history = json.loads((root / "data/models/valucast_mlb_established_history.json").read_bytes())
    corrected = split_history(history, json.loads(SPLITS.read_bytes()))
    from web.projection_store import ProjectionStore

    projections = ProjectionStore(root / "data/projections/current.json").get_all()
    gate["birth_dates"] = candidate_birth_dates(gate, history, corrected, projections, get)


def refresh(day, history, signings, path=ROSTER, get=fetch):
    prior = json.loads(path.read_bytes()) if path.exists() else {}
    data = collect(day, history, signings, prior, get)
    path.parent.mkdir(exist_ok=True, parents=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return data


if __name__ == "__main__":
    result = refresh(
        refresh_day(),
        json.loads((ROOT / "data/models/valucast_mlb_established_history.json").read_bytes()),
        json.loads((ROOT / "config/dynasty_signings.json").read_bytes()),
    )
    print(f"Verified {len(result['counts'])} organizations, {len(result['clubs'])} pitchers, "
          f"{len(result['temporary'])} temporary contract reports")
