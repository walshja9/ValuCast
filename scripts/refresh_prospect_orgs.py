"""Refresh the prospect current-org cache from MLB StatsAPI (network step).

The board's `mlb_team` was historically inferred from the affiliate team on a
player's selected stat line (universe.MINOR_TEAM_MLB_AFFILIATES). That is the
team a line was EARNED under, not the org the player belongs to today: a traded
player kept his old org until a threshold sample accrued at the new one
(2026-07-14 audit: 24 stale orgs among 2847 board rows, incl. the 7/11
deadline cluster -- Clarke BOS->STL, Gonzalez CHW->PIT, Curet TBR->DET).

This script fetches currentTeam for every input-contract player and resolves
it to the MLB parent org, writing a committed cache that the (network-free)
universe builder consults FIRST, before the stat-line affiliate fallback:

  data/prospects/raw/prospect_current_org.json

The same response carries birthDate, cached as `birth_dates` for the display age
on the public snapshot. The MLB identity store doesn't cover prospects.
When the Scout board is present, scout_orgs stores this run's verified active
affiliations for its player IDs, including signed picks outside the legacy pool.
Before losing a previously reported Scout club, retry incomplete player/team
details. Confirmed inactive or non-affiliated players leave the Scout cache.

Guards:
- currentTeam outside the affiliated ladder (foreign/winter league) -> keep
  the prior cache entry; never map through a non-MLB parent.
- Fetch failures keep prior entries (never overwrite a good org with nothing).
- Catastrophic run (resolved < half of requested ids) -> refuse to write.

Org codes are normalized via consensus_join_util.normalize_org so they compare
equal to board/affiliate-map codes. Runs nightly in daily-public-data.yml
right after the MiLB stat refreshes; the raw dir is already in the commit list.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.consensus_join_util import normalize_org  # noqa: E402
from web.buy_score import TEAM_IDS  # noqa: E402

INPUTS_PATH = ROOT / "data" / "prospects" / "prospect_model_inputs.json"
SCOUT_BOARD_PATH = ROOT / "data" / "scout_release" / "board.json"
OUT_PATH = ROOT / "data" / "prospects" / "raw" / "prospect_current_org.json"

# MLB + the affiliated MiLB ladder (AAA/AA/A+/A/Rookie incl. complex + DSL).
AFFILIATED_SPORT_IDS = (1, 11, 12, 13, 14, 16)
BATCH_SIZE = 100
MIN_RESOLVED_FRACTION = 0.5


def _get_json(path: str, params: dict) -> dict:
    query = urllib.parse.urlencode(params)
    request = urllib.request.Request(
        f"https://statsapi.mlb.com/api/v1/{path}?{query}",
        headers={"User-Agent": "valucast-prospect-orgs/1.0"},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def build_team_org_map(teams_payload: dict) -> dict[int, str]:
    """team_id -> normalized MLB parent-org abbreviation, affiliated ladder only."""
    sport1_abbrev: dict[int, str] = {}
    for team in teams_payload.get("teams") or []:
        if (team.get("sport") or {}).get("id") == 1 and team.get("abbreviation"):
            sport1_abbrev[team["id"]] = normalize_org(team["abbreviation"])
    org_by_team: dict[int, str] = dict(sport1_abbrev)
    for team in teams_payload.get("teams") or []:
        if (team.get("sport") or {}).get("id") not in AFFILIATED_SPORT_IDS:
            continue
        parent = team.get("parentOrgId")
        if team.get("id") not in org_by_team and parent in sport1_abbrev:
            org_by_team[team["id"]] = sport1_abbrev[parent]
    return org_by_team


def resolve_orgs(
    person_team_ids: dict[int, int], team_org_map: dict[int, str]
) -> dict[str, str]:
    """mlbam_id (str) -> org for players whose currentTeam is on the ladder."""
    return {
        str(pid): team_org_map[tid]
        for pid, tid in person_team_ids.items()
        if tid in team_org_map
    }


def merge_preserving_prior(prior: dict, fetched: dict) -> dict:
    """Fetched wins; ids that failed/left the ladder keep their prior org."""
    return {**prior, **fetched}


def _input_ids() -> list[int]:
    current = json.loads(INPUTS_PATH.read_text(encoding="utf-8")).get("current") or {}
    ids = {
        int(row["mlbam_id"])
        for key in ("hitters", "pitchers")
        for row in current.get(key) or []
        if row.get("mlbam_id")
    }
    return sorted(ids)


def _fetch_person_team_ids(
    ids: list[int],
) -> tuple[dict[int, int], dict[str, str], int, dict[int, tuple[bool, int | None]]]:
    """For Scout, an explicit status with no active club differs from a missing response."""
    mapping: dict[int, int] = {}
    birth_dates: dict[str, str] = {}
    confirmed_teams: dict[int, tuple[bool, int | None]] = {}
    failed = 0
    for start in range(0, len(ids), BATCH_SIZE):
        batch = ids[start : start + BATCH_SIZE]
        try:
            payload = _get_json(
                "people",
                {"personIds": ",".join(map(str, batch)), "hydrate": "currentTeam",
                 "fields": "people,id,birthDate,active,currentTeam"},
            )
        except Exception as exc:  # noqa: BLE001 -- keep prior entries, count it
            failed += 1
            print(f"  batch at {start} failed ({exc}); prior entries kept")
            continue
        for person in payload.get("people") or []:
            pid = person.get("id")
            if pid not in batch:
                continue
            team_id = (person.get("currentTeam") or {}).get("id")
            if team_id:
                mapping[pid] = int(team_id)
            if isinstance(person.get("active"), bool):
                confirmed_teams[pid] = (person["active"], mapping.get(pid))
            if person.get("birthDate"):
                birth_dates[str(pid)] = person["birthDate"]
    return mapping, birth_dates, failed, confirmed_teams


def _load_prior(key: str = "orgs") -> dict:
    try:
        payload = json.loads(OUT_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    entries = payload.get(key)
    return entries if isinstance(entries, dict) else {}


def _individual_record(resource: str, identifier: int, params: dict) -> dict:
    records = _get_json(f"{resource}/{identifier}", params).get(resource)
    if (not isinstance(records, list) or len(records) != 1 or not isinstance(records[0], dict)
            or type(records[0].get("id")) is not int or records[0]["id"] != identifier):
        raise SystemExit(f"Unconfirmed MLB {resource}/{identifier}; prior cache left untouched")
    return records[0]


def _confirmed_individual_team(pid: int) -> int | None:
    person = _individual_record("people", pid, {"hydrate": "currentTeam"})
    active = person.get("active")
    team = person.get("currentTeam")
    if active is False or (active is True and team is None):
        return None
    if active is True and isinstance(team, dict):
        team_id = team.get("id")
        if type(team_id) is int and team_id > 0:
            return team_id
    raise SystemExit(f"Unconfirmed currentTeam for Scout player {pid}; prior cache left untouched")


def _scout_orgs(scout_ids, assignments, team_org_map, prior):
    """Use cheap directory hits first; corroborate a previous club's disappearance."""
    missing = sorted(pid for pid in scout_ids - assignments.keys() if str(pid) in prior)
    if missing:
        raise SystemExit(f"Missing MLB status for {len(missing)} previously confirmed Scout players "
                         f"(first IDs: {missing[:10]}); prior cache left untouched")

    @cache
    def team_detail(team_id):
        return _individual_record("teams", team_id, {})

    @cache
    def resolved_detail(team_id):
        team = team_detail(team_id)
        sport = (team.get("sport") or {}).get("id")
        if type(sport) is not int or sport <= 0:
            raise SystemExit(f"Missing MLB sport for team {team_id}; prior cache left untouched")
        if sport not in AFFILIATED_SPORT_IDS:
            return None
        if sport != 1:
            parent = team.get("parentOrgId")
            if type(parent) is not int or parent <= 0:
                raise SystemExit(f"Missing MLB parent for team {team_id}; prior cache left untouched")
            team = team_detail(parent)
        org = normalize_org(team.get("abbreviation"))
        if (team.get("sport") or {}).get("id") != 1 or TEAM_IDS.get(org) != team["id"]:
            raise SystemExit(f"Unconfirmed MLB parent for team {team_id}; prior cache left untouched")
        return org

    orgs = {}
    for pid in sorted(scout_ids & assignments.keys()):
        active, team_id = assignments[pid]
        if not active:
            continue
        previous = str(pid) in prior
        if previous and team_id is None:
            team_id = _confirmed_individual_team(pid)
        org = team_org_map.get(team_id)
        if previous and team_id is not None and org is None:
            org = resolved_detail(team_id)
        if org:
            orgs[str(pid)] = org
    return orgs


def refresh(write: bool) -> dict:
    ids = _input_ids()
    prior = _load_prior()
    team_org_map = build_team_org_map(
        _get_json("teams", {"sportIds": ",".join(map(str, AFFILIATED_SPORT_IDS))})
    )
    person_team_ids, birth_dates, failed_batches, confirmed_teams = _fetch_person_team_ids(ids)
    fetched = resolve_orgs(person_team_ids, team_org_map)
    merged = merge_preserving_prior(prior, fetched)

    counts = {
        "requested": len(ids),
        "resolved_this_run": len(fetched),
        "off_ladder_or_missing": len(ids) - len(fetched),
        "failed_batches": failed_batches,
        "total_cached": len(merged),
    }
    print(json.dumps(counts, indent=2))
    if len(fetched) < MIN_RESOLVED_FRACTION * len(ids):
        raise SystemExit(
            f"refusing to write: resolved {len(fetched)}/{len(ids)} "
            f"(< {MIN_RESOLVED_FRACTION:.0%}); prior cache left untouched"
        )

    payload = {
        "artifact": "prospect_current_org",
        "schema_version": "1.0",
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "source": "mlb_statsapi_people_currentTeam",
        "counts": counts,
        "orgs": merged,
        "birth_dates": merge_preserving_prior(_load_prior("birth_dates"), birth_dates),
    }
    if SCOUT_BOARD_PATH.exists():
        board = json.loads(SCOUT_BOARD_PATH.read_bytes())
        scout_ids = {int(row["mlbam_id"]) for row in board["players"]}
        _, _, _, extra_teams = _fetch_person_team_ids(sorted(scout_ids.difference(ids)))
        confirmed_teams.update(extra_teams)
        prior_scout_orgs = _load_prior("scout_orgs").get("orgs", {})
        payload["scout_orgs"] = {
            "fetched_at": payload["fetched_at"],
            "orgs": _scout_orgs(scout_ids, confirmed_teams, team_org_map, prior_scout_orgs),
        }
    if write:
        OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = OUT_PATH.with_suffix(OUT_PATH.suffix + ".tmp")
        tmp.write_text(
            json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8"
        )
        os.replace(tmp, OUT_PATH)
        print("wrote", OUT_PATH)
    else:
        print("(dry run; pass --write to emit", OUT_PATH.name, ")")
    return payload


if __name__ == "__main__":
    refresh(write="--write" in sys.argv)
