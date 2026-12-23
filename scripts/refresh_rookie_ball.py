"""Build the display-only Rookie Ball directory after the daily Scout build.

The reviewed 2026 registry records ID and June 30 age for Rookie-only histories
verified for this season, plus optional sourced signing context. It never grows
from a name match. A new season requires a new reviewed registry. All current
league participants count as peers, even if absent from the directory.
"""
from __future__ import annotations

import argparse
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from datetime import date
from fractions import Fraction
import json
import os
from pathlib import Path
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
CONTEXT = ROOT / "scripts/rookie_context.json"
OUTPUT = ROOT / "web/rookie_ball_2026.json"
SCOUT = ROOT / "data/scout_release/board.json"
SELECTOR = ROOT / "config/scout_release.json"
MANIFEST = SCOUT.with_name("manifest.json")
MILB = ROOT / "data/prospects/raw/milb_season_stats.json"
LEAGUES = {121: "ACL", 124: "FCL", 130: "DSL"}
MINIMUM = {"H": 100, "P": 75}
METRICS = {"H": ["OPS", "ISO", "AVG", "OBP", "SLG", "HR", "SB", "K%", "BB%"],
           "P": ["K−BB%", "K%", "BB%", "ERA", "WHIP", "K/9", "HR/9"]}
LOWER = {"H": ["K%"], "P": ["BB%", "ERA", "HR/9", "WHIP"]}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def fetch(path, **params):
    url = "https://statsapi.mlb.com/api/v1/" + path + "?" + urlencode(params, safe=",")
    request = Request(url, headers={"User-Agent": "ValuCast Rookie Ball daily refresh"})
    for attempt in range(3):
        time.sleep(0.35 + 2 * attempt)
        try:
            with urlopen(request, timeout=25) as response:
                return json.load(response)
        except HTTPError as exc:
            if exc.code < 500 or attempt == 2:
                raise
        except (TimeoutError, URLError):
            if attempt == 2:
                raise


def league_lines(get, season, league, group):
    data = get("stats", stats="season", group=group, season=season, gameType="R",
               sportId=16, playerPool="ALL", limit=5000, offset=0, leagueId=league)["stats"]
    require(len(data) == 1, "Missing or ambiguous league response")
    part = data[0]
    splits = part["splits"]
    require(len(splits) == part["totalSplits"] > 0, "Incomplete league response")
    require(part["group"]["displayName"] == group, "Wrong stat group")
    seen = set()
    for split in splits:
        pid = split["player"]["id"]
        require(int(split["season"]) == season and split["sport"]["id"] == 16
                and split["league"]["id"] == league and pid not in seen, "Wrong or repeated split")
        seen.add(pid)
        stat = split["stat"]
        role = group[0].upper()
        volume = stat["plateAppearances" if role == "H" else "battersFaced"]
        require(isinstance(volume, int) and volume >= 0, "Invalid playing time")
        if volume:
            yield pid, LEAGUES[league], role, volume, stat


def people_for(get, ids):
    people = {}
    ordered = sorted(ids)
    for start in range(0, len(ordered), 100):
        batch = ordered[start:start + 100]
        records = get("people", personIds=",".join(map(str, batch)), hydrate="currentTeam",
                      fields="people,id,currentTeam,name,fullName,birthDate,active,mlbDebutDate,"
                             "primaryPosition,abbreviation,parentOrgId,sport,league")["people"]
        require(len(records) == len(batch) and {p["id"] for p in records} == set(batch),
                "Incomplete player batch")
        for p in records:
            require(isinstance(p["active"], bool) and p["fullName"] and p["birthDate"], "Incomplete identity")
            people[p["id"]] = p
    return people


def rosters_for(get, teams, as_of):
    rosters = defaultdict(list)
    require(len(teams) == len(set(teams.values())) == 30, "Expected 30 organizations")
    for team, club in teams.items():
        lineup = get(f"teams/{team}/roster", rosterType="fullRoster", season=as_of.year,
                     date=as_of.strftime("%m/%d/%Y"))["roster"]
        # Full organizations (including affiliates) had 227–294 players at launch.
        require(len({r["person"]["id"] for r in lineup}) == len(lineup) >= 200,
                f"Incomplete or duplicate roster for {club}")
        for entry in lineup:
            require(entry["parentTeamId"] == int(team), f"Wrong organization for {club}")
            rosters[entry["person"]["id"]].append((club, entry))
    return rosters


def ratio(a, b):
    return Fraction(a, b) if b else None


def rates(s, role, volume):
    k, bb, h, hr = (s[key] for key in ("strikeOuts", "baseOnBalls", "hits", "homeRuns"))
    require(all(isinstance(n, int) and n >= 0 for n in (k, bb, h, hr, s["gamesPlayed"]))
            and hr <= h and k + bb <= volume, "Invalid counts")
    stats = {"K%": ratio(100*k, volume), "BB%": ratio(100*bb, volume)}
    if role == "H":
        ab, tb, hbp, sf = (s[key] for key in ("atBats", "totalBases", "hitByPitch", "sacFlies"))
        obp, slg = ratio(h + bb + hbp, ab + bb + hbp + sf), ratio(tb, ab)
        stats.update(AVG=ratio(h, ab), OBP=obp, SLG=slg, ISO=ratio(tb-h, ab),
                     OPS=obp + slg if obp is not None and slg is not None else None,
                     HR=hr, SB=s["stolenBases"])
    else:
        n = s["outs"]
        require(s["inningsPitched"] == f"{n//3}.{n%3}" and 0 <= s["gamesStarted"] <= s["gamesPlayed"],
                "Invalid pitching line")
        stats.update({"K−BB%": ratio(100*(k-bb), volume), "ERA": ratio(27*s["earnedRuns"], n),
                      "WHIP": ratio(3*(h+bb), n), "K/9": ratio(27*k, n), "HR/9": ratio(27*hr, n)})
    return stats


def blocked_ids(board, milb, season, as_of):
    require(board["grading_season"] == milb["season"] == season
            and milb["fetched_date"] == as_of.isoformat(), "Unexpected Scout season or stale MiLB input")
    graded = {int(r["mlbam_id"]) for r in board["players"] if r["grade"] is not None}
    require(graded and len(graded) == sum(r["grade"] is not None for r in board["players"]),
            "Missing grades or duplicate Scout IDs")
    blocked = graded.copy()
    for role in ("hitters", "pitchers"):
        require({r["sport_id"] for r in milb[role]} == {11, 12, 13, 14}, "Missing higher level")
        blocked.update(int(r["mlbam_id"]) for r in milb[role] if r["games_played"] > 0)
    return blocked


def build(context, board, milb, as_of, get=fetch):
    season = context["season"]
    blocked = blocked_ids(board, milb, season, as_of)
    lines = [line for lg in LEAGUES for group in ("hitting", "pitching")
             for line in league_lines(get, season, lg, group)]
    people = people_for(get, {r[0] for r in lines})
    rosters = rosters_for(get, context["teams"], as_of)
    peers = defaultdict(list)
    counts = Counter()
    records = []
    for pid, lg, role, v, stat in lines:
        person = people[pid]
        birth = date.fromisoformat(person["birthDate"])
        age = season - birth.year - int(birth.month > 6)
        bucket = lg, role, age
        values = rates(stat, role, v)
        if v >= MINIMUM[role]:
            counts[bucket] += 1
            for k, value in values.items():
                require(value is not None, "Undefined qualifying rate")
                peers[bucket, k].append(value)
        if (pid in blocked or len(rosters[pid]) != 1 or not person["active"] or person.get("mlbDebutDate")
                or context["eligible"].get(str(pid)) != age):
            continue
        club, entry = rosters[pid][0]
        current = person.get("currentTeam", {})
        if current.get("parentOrgId", entry["parentTeamId"]) != entry["parentTeamId"]:
            continue
        pos = entry["position"]["abbreviation"]
        row = dict(id=pid, name=person["fullName"], club=club, lg=lg, role=role, age=age,
                   pos="—" if pos == "X" else pos, v=v, g=stat["gamesPlayed"], bb=stat["baseOnBalls"],
                   k=stat["strikeOuts"], sig=context["signings"].get(str(pid)))
        if role == "P":
            row.update(ip=stat["inningsPitched"], gs=stat["gamesStarted"])
        else:
            row.update(hits=stat["hits"])
        records.append((row, bucket, values))
    for group in peers.values():
        group.sort()
    rows = []
    for row, bucket, values in records:
        role = row["role"]
        n = counts[bucket]
        row.update(peers=n, pct={}, places={}, raw={})
        for k in METRICS[role]:
            x = values[k]
            row["raw"][k] = None if x is None else float(x)
            row["pct"][k] = None
            if row["v"] < MINIMUM[role] or n < 20:
                continue
            group = peers[bucket, k]
            left, right = bisect_left(group, x), bisect_right(group, x)
            better = left if k in LOWER[role] else n - right
            ties = right - left
            row["places"][k] = [better + 1, ties]
            row["pct"][k] = float(Fraction(100*n - 100*better - 50*ties, n))
        rows.append(row)
    return dict(season=season, as_of=as_of.isoformat(), rows=rows, clubs=context["clubs"],
                urls=context["urls"], keys=METRICS, lower=LOWER, qual=MINIMUM)


def validate(data, previous=None):
    rows = data["rows"]
    require(len(data["clubs"]) == 30 and set(data["clubs"]) == {p["club"] for p in rows},
            "Missing organization")
    require(len({(r["id"], r["lg"], r["role"]) for r in rows}) == len(rows), "Duplicate lines")
    require(all(u.startswith(("https://www.mlb.com/", "https://www.thescore.com/"))
                for u in data["urls"].values()), "Invalid source URL")
    require(data["keys"] == METRICS and data["qual"] == MINIMUM and data["lower"] == LOWER,
            "Invalid directory schema")
    for r in rows:
        role = r["role"]
        require(r["lg"] in LEAGUES.values() and r["v"] > 0 and 16 <= r["age"] <= 25, "Invalid line")
        require(not r["sig"] or all(str(i) in data["urls"] for i in r["sig"]["sources"]), "Unknown source")
        for k in METRICS[role]:
            q = r["pct"][k]
            if r["v"] < MINIMUM[role] or r["peers"] < 20:
                require(q is None and k not in r["places"], "Ineligible percentile")
            else:
                place, tied = r["places"][k]
                require(1 <= place <= place+tied-1 <= r["peers"] and 0 <= q <= 100,
                        "Invalid percentile or place")
    def sizes(snapshot):
        return Counter((p["lg"], p["role"]) for p in snapshot["rows"])
    current = sizes(data)
    require(len(current) == 6, "Missing league or role")
    if previous:
        require(previous["season"] == data["season"] and previous["as_of"] <= data["as_of"],
                "Wrong season or older snapshot")
        for key, count in sizes(previous).items():
            require(current[key] >= 0.9 * count, "Unexpected directory loss, review before replacing")


def publish(data, path):
    validate(data, json.loads(path.read_bytes()) if path.exists() else None)
    body = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        pending = Path(temp.name)
    try:
        pending.write_bytes(body.encode("utf-8"))
        require(json.loads(pending.read_bytes()) == data, "Failed round-trip")
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def refresh(as_of, target=OUTPUT, get=fetch, milb_path=MILB, board_path=SCOUT, context_path=CONTEXT,
            selector_path=SELECTOR, manifest_path=MANIFEST):
    require(json.loads(selector_path.read_bytes())["active"] == "clean"
            and json.loads(manifest_path.read_bytes())["release_date"] == as_of.isoformat(),
            "Expected today's active Scout release")
    context, board, milb = (json.loads(p.read_bytes()) for p in (context_path, board_path, milb_path))
    data = build(context, board, milb, as_of, get)
    publish(data, target)
    return data


def private_history(as_of, directory, *, context_path=CONTEXT, milb_path=MILB, get=fetch):
    """Optional local history run. Read the configured season, never the roster."""
    if not directory:
        return
    if __package__:
        from .refresh_prospect_games import refresh as collect, season_reference
    else:
        from refresh_prospect_games import refresh as collect, season_reference
    season = json.loads(context_path.read_bytes())["season"]
    reference = season_reference(json.loads(milb_path.read_bytes()), season, as_of) if milb_path.exists() else None
    counts = collect(directory, as_of, season, get, reference=reference)
    roster = Path(directory) / f"comparison-roster-{season}.json"
    if roster.is_file():
        if __package__:
            from .prospect_comparison import export_comparison
        else:
            from prospect_comparison import export_comparison
        export_comparison(directory, season, roster, as_of)
    print("Private prospect history", json.dumps(counts, sort_keys=True))
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", type=date.fromisoformat, required=True)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--history-dir", type=Path,
                        default=os.environ.get("VALUCAST_PROSPECT_HISTORY_DIR") or None,
                        help="Local history storage outside the checkout (off by default)")
    args = parser.parse_args()
    if args.history_dir:
        try:
            private_history(args.date, args.history_dir)
        except Exception as exc:
            # The comparison export follows the ledger commit. A failed export
            # leaves its previous file intact and can be retried independently.
            print(f"::warning::Private history refresh failed ({type(exc).__name__}). "
                  "Check the private ledger and export before using this refresh.")
    result = refresh(args.date, args.output)
    print(f"Rookie Ball {result['as_of']} | {len(result['rows'])} lines, "
          f"{len({p['id'] for p in result['rows']})} players")
