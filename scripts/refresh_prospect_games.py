"""Private minor league history. Read official regular-season data, never roster eligibility.

One snapshot per player, role, league level and season. A complete refresh commits
atomically. Published boards and models are never written or imported here.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import date
import json
from pathlib import Path
import sqlite3
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import zlib

if __package__:
    from .prospect_game_counts import describe, reconcile_counts
else:
    from prospect_game_counts import describe, reconcile_counts

ROOT = Path(__file__).resolve().parents[1]
LEVELS = {11: "AAA", 12: "AA", 13: "A+", 14: "A", 121: "ACL", 124: "FCL", 130: "DSL"}
SPORT = {level: min(code, 16) for code, level in LEVELS.items()}
ROLES = {"pitching": "P", "hitting": "H"}
COMMON = dict(k="strikeOuts", bb="baseOnBalls", h="hits", hr="homeRuns")
FIELDS = {"H": dict(**COMMON, pa="plateAppearances", ab="atBats", hbp="hitByPitch",
                    sf="sacFlies", doubles="doubles", triples="triples", sb="stolenBases",
                    r="runs", rbi="rbi"),
          "P": dict(**COMMON, bf="battersFaced", er="earnedRuns", gs="gamesStarted")}
COLUMNS = sorted({v for fields in FIELDS.values() for v in fields.values()} | {"inningsPitched"})
FINAL = {"Final", "Completed Early"}


def check(ok, why):
    if not ok:
        raise ValueError(why)


def get_json(path, **params):
    url = "https://statsapi.mlb.com/api/v1/" + path + "?" + urlencode(params, safe=",")
    for n in range(3):
        time.sleep(0.42 + n * 2)
        try:
            with urlopen(Request(url, headers={"User-Agent": "ValuCast prospect history"}), timeout=45) as res:
                return json.load(res)
        except HTTPError as exc:
            if exc.code < 500 or n == 2:
                raise
        except (TimeoutError, URLError):
            if n == 2:
                raise


def integer(value):
    check(type(value) is int and value >= 0, "Expected a nonnegative event count")
    return value


def counts(stats, role):
    row = {k: integer(stats[v]) for k, v in FIELDS[role].items()}
    if role == "P":
        whole, part = stats["inningsPitched"].split(".")
        check(whole.isdigit() and part in ("0", "1", "2"), "Bad innings")
        row["out"] = 3 * int(whole) + int(part)
    else:
        check(row["hr"] + row["doubles"] + row["triples"] <= row["h"] <= row["ab"] <= row["pa"],
              "Invalid batting totals")
        row["tb"] = row["h"] + row.pop("doubles") + 2 * row.pop("triples") + 3 * row["hr"]
    return row


def discover(year, get):
    # Include released players and all leagues, even with no current board listing.
    result = {}
    for code, level in LEVELS.items():
        for group, role in ROLES.items():
            params = dict(stats="season", group=group, season=year, gameType="R",
                          sportId=SPORT[level], playerPool="ALL", limit=10000, offset=0)
            if code > 16:
                params["leagueId"] = code
            block, = get("stats", **params)["stats"]
            check(block["group"]["displayName"] == group and
                  len(block["splits"]) == block["totalSplits"] > 0, f"Incomplete {group} {level}")
            for item in block["splits"]:
                pid = integer(item["player"]["id"])
                key = (pid, role, level)
                check(pid and int(item["season"]) == year and item["sport"]["id"] == SPORT[level]
                      and (code < 16 or item["league"]["id"] == code)
                      and key not in result, f"Unexpected or duplicate season line {key}")
                stats = item["stat"]
                result[key] = dict(games=integer(stats["gamesPlayed"]), **counts(stats, role))
    return result


def batches(keys, size=40):
    ids = defaultdict(set)
    for pid, _, level in keys:
        ids[SPORT[level]].add(pid)
    for sport in sorted(ids):
        players = sorted(ids[sport])
        for i in range(0, len(players), size):
            yield sport, players[i:i+size]


def fetch_batch(year, sport, players, get):
    hydrate = f"stats(group=[pitching,hitting],type=[gameLog],season={year},sportId={sport},gameType=R)"
    fields = "people,id,stats,type,group,displayName,splits,date,game,gamePk,gameType,sport,league,team,stat,"
    people = get("people", personIds=",".join(map(str, players)), hydrate=hydrate,
                 fields=fields + ",".join(COLUMNS))["people"]
    check(sorted(p["id"] for p in people) == sorted(players), "Incomplete player batch")
    return people


def parse_people(year, sport, people):
    records = defaultdict(dict)
    for player in people:
        for block in player.get("stats", []):
            check(block["type"]["displayName"] == "gameLog", "Unexpected series")
            role = ROLES[block["group"]["displayName"]]
            for item in block["splits"]:
                league = item["league"]["id"]
                key = (player["id"], role, LEVELS[league if sport == 16 else sport])
                gid, team = integer(item["game"]["gamePk"]), integer(item["team"]["id"])
                check(item["gameType"] == "R" and item["sport"]["id"] == sport and gid and team
                      and date.fromisoformat(item["date"]).year == year, "Wrong game scope")
                row = dict(day=item["date"], id=gid, team=team, level=key[2],
                           **counts(item["stat"], role))
                check(records[key].setdefault(gid, row) == row, f"Conflicting game {gid}")
    return records


def difference(expected, games):
    return {k: delta for k, v in expected.items()
            if (delta := v - (len(games) if k == "games" else sum(g[k] for g in games.values())))}


def ordered(games):
    return sorted(games.values(), key=lambda row: (row["day"], row["id"]))


# A missing game can be supplied only by a final box AND a completed PA.
# Exclude baserunning events that mention the batter without finishing his turn.
PA_EVENTS = {
    "single", "double", "triple", "home_run", "field_out", "force_out",
    "strikeout", "strikeout_double_play", "strikeout_triple_play", "walk",
    "intent_walk", "hit_by_pitch", "field_error", "fielders_choice",
    "fielders_choice_out", "grounded_into_double_play", "double_play",
    "triple_play", "sac_fly", "sac_fly_double_play", "sac_bunt",
    "sac_bunt_double_play", "catcher_interf",
}


def final_games(year, level, team, get):
    # One team may have doubleheaders. Use game IDs, never just dates.
    data = get("schedule", teamId=team, sportId=SPORT[level], season=year, gameType="R",
               fields="dates,games,gamePk,gameType,officialDate,status,detailedState,teams,home,away,team,id")
    result = {}
    for day in data["dates"]:
        for item in day["games"]:
            if item["status"]["detailedState"] not in FINAL:
                continue
            check(item["gameType"] == "R" and date.fromisoformat(item["officialDate"]).year == year
                  and team in {item["teams"][side]["team"]["id"] for side in ("home", "away")},
                  "Schedule scope mismatch")
            gid = integer(item["gamePk"])
            check(result.setdefault(gid, item["officialDate"]) == item["officialDate"],
                  "Ambiguous game date")
    return result


def batting_box(get, gid, team, pid):
    field = "ID" + str(pid)
    box = get(f"game/{gid}/boxscore", fields="teams,home,away,team,id,players," + field
              + ",stats,batting,gamesPlayed,sacBunts,catchersInterference," + ",".join(COLUMNS))
    club, = [v for v in box["teams"].values() if v["team"]["id"] == team]
    if field not in club["players"]:
        return None
    stats = club["players"][field]["stats"]["batting"]
    if not stats.get("gamesPlayed"):
        return None
    row = counts(stats, "H")
    if row["pa"] != sum(row[f] for f in ("ab", "bb", "hbp", "sf")) + integer(
            stats["sacBunts"]) + integer(stats["catchersInterference"]):
        return None
    return row


def corroborate(get, gid, pid, row):
    if not row["pa"]:
        # A pinch runner can change the run total without completing a PA.
        if not row["r"] or any(v for k, v in row.items() if k not in ("r", "day", "id", "team", "level", "source")):
            return False
        data = get(f"game/{gid}/playByPlay", fields="allPlays,about,isComplete,atBatIndex,"
                   "runners,movement,end,details,runner,id,isScoringEvent,earned,rbi,playEvents,player,event,description")
        scored = [play["about"]["atBatIndex"] for play in data["allPlays"]
                  for runner in play.get("runners", [])
                  if runner["details"].get("runner", {}).get("id") == pid
                  and runner["details"]["isScoringEvent"] is True
                  and runner["movement"]["end"] == "score"]
        return len(scored) == len(set(scored)) == row["r"]
    data = get(f"game/{gid}/playByPlay",
               fields="allPlays,matchup,batter,id,about,isComplete,atBatIndex,result,eventType")
    ended = [play for play in data["allPlays"]
             if play.get("matchup", {}).get("batter", {}).get("id") == pid
             and play["about"]["isComplete"] is True
             and play["result"]["eventType"] in PA_EVENTS]
    events = Counter(p["result"]["eventType"] for p in ended)
    hits = ("single", "double", "triple", "home_run")
    return (len(ended) == len({p["about"]["atBatIndex"] for p in ended}) == row["pa"]
            and row["k"] == sum(n for e, n in events.items() if e.startswith("strikeout"))
            and row["h"] == sum(events[e] for e in hits)
            and row["tb"] == sum(i * events[e] for i, e in enumerate(hits, 1))
            and row["hr"] == events["home_run"]
            and row["bb"] == events["walk"] + events["intent_walk"]
            and row["hbp"] == events["hit_by_pitch"]
            and row["sf"] == events["sac_fly"] + events["sac_fly_double_play"])


def supplement(year, key, expected, games, get):
    """Accept a single unambiguous missing batting game. No constructed events."""
    pid, role, level = key
    gap = difference(expected, games)
    events = gap.keys() - {"games"}
    if role != "H" or not games or (gap.get("pa", 0) <= 0 and events != {"r"}):
        return games
    if any(n < 0 for k, n in gap.items() if k != "games"):
        return games
    candidates = []
    for team in sorted({g["team"] for g in games.values()}):
        schedule = final_games(year, level, team, get)
        if any(gid not in schedule for gid, g in games.items() if g["team"] == team):
            return games
        for gid in sorted(schedule.keys() - games.keys()):
            row = batting_box(get, gid, team, pid)
            if not row or not any(row.values()):
                continue
            candidates.append(dict(row, team=team, day=schedule[gid], level=level, id=gid,
                                   source="box+plays"))
    if len(candidates) == 1:
        row, = candidates
        amended = {**games, row["id"]: row}
        if (not difference(expected, amended).keys() - {"games"}
                and corroborate(get, row["id"], pid, row)):
            return amended
    return games


def encode(v):
    return json.dumps(v, allow_nan=False, separators=(",", ":"), sort_keys=True)


def schema(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS revisions(
            rev INTEGER PRIMARY KEY, season INTEGER, player INTEGER, role TEXT, level TEXT,
            observed TEXT NOT NULL, signature TEXT NOT NULL, payload BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS latest(
            season INTEGER, player INTEGER, role TEXT, level TEXT,
            rev INTEGER NOT NULL REFERENCES revisions(rev), checked TEXT, full_check TEXT,
            status TEXT NOT NULL, warning TEXT NOT NULL,
            PRIMARY KEY(season,player,role,level));
        CREATE TABLE IF NOT EXISTS pending(
            season INTEGER, player INTEGER, role TEXT, level TEXT,
            checked TEXT NOT NULL, reason TEXT NOT NULL, candidate BLOB NOT NULL,
            PRIMARY KEY(season,player,role,level));
        CREATE TABLE IF NOT EXISTS runs(
            season INTEGER, day TEXT, summary TEXT NOT NULL, PRIMARY KEY(season,day));
    """)


def load_rows(db, year):
    return {(pid, role, level): (signature, full, json.loads(zlib.decompress(blob)))
            for pid, role, level, signature, full, blob in db.execute("""
                SELECT l.player,l.role,l.level,r.signature,l.full_check,r.payload
                FROM latest l JOIN revisions r USING(rev) WHERE l.season=?
            """, (year,))}


def validate_scope(expected, previous):
    for k in {k[1:] for k in previous}:
        count = sum(1 for row in previous if row[1:] == k)
        if count >= 20:
            check(sum(1 for row in expected if row[1:] == k) >= 0.9 * count,
                  f"Season feed lost too many rows for {k}")


def reconcile(db, as_of, year, get, force=False, reference=None):
    day = as_of.isoformat()
    newest = db.execute("SELECT MAX(day) FROM runs WHERE season=?", (year,)).fetchone()[0]
    check(not newest or day >= newest, "Refusing a stale refresh")
    previous = load_rows(db, year)
    pending = set(db.execute("SELECT player,role,level FROM pending WHERE season=?", (year,)))
    expected = discover(year, get)
    validate_scope(expected, previous)
    changed = {k for k in expected if force or k not in previous or k in pending
               or previous[k][0] != encode(expected[k])
               or (as_of - date.fromisoformat(previous[k][1])).days >= 7}
    # All network work and validation precede a pointer change. One failed batch
    # aborts this run; the prior snapshot remains available.
    logs = {}
    for sport, players in batches(changed):
        groups = parse_people(year, sport, fetch_batch(year, sport, players, get))
        logs.update({k: v for k, v in groups.items() if k in changed})

    stats = Counter(season_lines=len(expected), fetched=len(changed))
    candidates, held = {}, {}
    for key in sorted(previous.keys() | pending | expected.keys()):
        if key in expected and key not in changed:
            continue
        old = previous.get(key)
        old_games = {g["id"]: g for g in old[2]["games"]} if old else {}
        # A later feed can drop a blank substitution. It is safe to retire
        # only rows already proven uncredited. Their original revision remains.
        if old:
            for e in old[2].get("count_evidence", []):
                if e["kind"] == "uncredited":
                    old_games.pop(e["id"], None)
        games = logs.get(key, {})
        target = expected.get(key)
        if target and games:
            games = supplement(year, key, target, games, get)
        detail = dict(summary=target, games=ordered(games))
        delta = difference(target, games) if target else {}
        if target is None:
            reason = "Season line absent"
        elif not games:
            reason = "No game logs returned"
        elif old_games.keys() - games.keys():
            reason = "Prior game missing"
        elif any(g["day"] > day for g in games.values()):
            raise ValueError("Future game returned")
        elif delta.keys() - {"games"}:
            reason = "Unresolved events " + encode(delta)
        else:
            reason = ""
        if reason:
            held[key] = (reason, detail)
        else:
            candidates[key] = detail

    # Backfill older snapshots and recheck outstanding count differences daily,
    # without moving the seven-day full-log check forward for unchanged rows.
    active = {k: candidates.get(k, old[2]) for k, old in previous.items() if k not in held}
    active.update(candidates)
    gaps = {k: d for k, d in active.items() if len(d["games"]) != d["summary"]["games"]}
    reviewed = {}
    # A supplemental batting appearance already has independent evidence.
    # If those are the only exceptions there is no role credit to resolve.
    if any(not any(g.get("source") for g in d["games"]) for d in gaps.values()):
        reviewed = reconcile_counts(year, as_of, gaps, get, batches, LEVELS)
    for key, raw in gaps.items():
        candidates[key] = raw
        if key in reviewed:
            candidates[key] = dict(raw, count_evidence=reviewed[key])
        elif key in previous and previous[key][2].get("count_evidence"):
            # Never let an incomplete second source silently put an uncredited
            # game back into a rolling window. Retry this line next refresh.
            held[key] = ("Game credit needs reconfirmation", dict(summary=raw["summary"], games=raw["games"]))
            candidates.pop(key, None)
    stats["count_reviewed"] = len(gaps)
    stats["count_explained"] = len(reviewed)
    stats["uncredited_pitching"] = sum(e["kind"] == "uncredited" for proof in reviewed.values() for e in proof)
    stats["other_role_games"] = sum(e["kind"] != "uncredited" for proof in reviewed.values() for e in proof)

    # A game cannot count at two levels for one role. Include retained rows.
    occupied = {}
    for key in previous.keys() | candidates.keys():
        detail = candidates[key] if key in candidates else previous[key][2]
        for g in detail["games"]:
            token = key[:2] + (g["id"],)
            check(token not in occupied, f"Duplicate player-role game {token}")
            occupied[token] = key
    for key, (reason, detail) in held.items():
        db.execute("INSERT OR REPLACE INTO pending VALUES(?,?,?,?,?,?,?)",
                   (year, *key, day, reason, zlib.compress(encode(detail).encode())))
        db.execute("UPDATE latest SET status='held',warning=? WHERE season=? AND player=? AND role=? AND level=?",
                   (reason, year, *key))
        stats["retained" if key in previous else "withheld"] += 1

    for key, detail in candidates.items():
        db.execute("DELETE FROM pending WHERE season=? AND player=? AND role=? AND level=?", (year, *key))
        warning = ""
        n = len(detail["games"])
        target = detail["summary"]
        full = day if key in changed else previous[key][1]
        if n != target["games"] and not detail.get("count_evidence"):
            supplemental = [g for g in detail["games"] if g.get("source") == "box+plays"]
            warning = f"{n} recorded games vs {target['games']} on the season feed. Event totals agree."
            if supplemental:
                reason = "a plate appearance" if supplemental[0]["pa"] else "a pinch-running appearance"
                warning += f" The extra game includes {reason}."
        if key not in previous or previous[key][2] != detail:
            cur = db.execute("INSERT INTO revisions VALUES(NULL,?,?,?,?,?,?,?)",
                             (year, *key, day, encode(target), zlib.compress(encode(detail).encode())))
            db.execute("INSERT OR REPLACE INTO latest VALUES(?,?,?,?,?,?,?,?,?)",
                       (year, *key, cur.lastrowid, day, full, "verified", warning))
            stats["new" if key not in previous else "revised"] += 1
        else:
            db.execute("""UPDATE latest SET checked=?,full_check=?,status='verified',warning=?
                          WHERE season=? AND player=? AND role=? AND level=?""",
                       (day, full, warning, year, *key))
    db.execute("UPDATE latest SET checked=? WHERE season=? AND status='verified' AND checked!=?", (day, year, day))
    stats["recorded_games"] = len(occupied)
    stats["players"] = len({t[0] for t in occupied})
    stats["count_warnings"] = db.execute(
        "SELECT count(*) FROM latest WHERE season=? AND status='verified' AND warning!=''", (year,)
    ).fetchone()[0]
    stats["box_additions"] = sum(1 for k in previous.keys() | candidates.keys()
        for g in (candidates[k] if k in candidates else previous[k][2])["games"] if g.get("source") == "box+plays")
    confirmed = {k: v for k, v in expected.items() if k not in held}
    stats["snapshot_differences"] = crosscheck(db, year, day, confirmed, reference)
    db.execute("INSERT OR REPLACE INTO runs VALUES(?,?,?)", (year, day, encode(stats)))
    return dict(stats)


def crosscheck(db, year, day, series, snapshot):
    """Compare overlapping event counts without replacing an official snapshot."""
    db.execute("""CREATE TABLE IF NOT EXISTS source_differences(
        season INTEGER, day TEXT, player INTEGER, role TEXT, level TEXT,
        source TEXT, field TEXT, snapshot INTEGER, confirmed INTEGER,
        PRIMARY KEY(season,day,player,role,level,source,field))""")
    if not snapshot:
        return 0
    db.execute("DELETE FROM source_differences WHERE season=? AND day=?", (year, day))
    changes = []
    for key, (source, values) in snapshot.items():
        if key not in series:
            continue
        for field, old in values.items():
            current = series[key][field]
            if old is not None and current != old:
                changes.append((year, day, *key, source, field, old, current))
    db.executemany("INSERT INTO source_differences VALUES(?,?,?,?,?,?,?,?,?)", changes)
    return len(changes)


def season_reference(milb, year, as_of):
    # The same-day MiLB artifact is built before the private step. It can
    # predate a scoring change. It is never used to manufacture any games.
    if milb.get("season") != year or milb.get("fetched_date") != as_of.isoformat():
        return {}
    fields = dict(k="strikeouts", bb="walks", h="hits", hr="home_runs")
    result = {}
    for role, group in (("P", "pitchers"), ("H", "hitters")):
        mappings = {**fields, **(dict(bf="batters_faced", er="earned_runs")
                                if role == "P" else dict(pa="plate_appearances", ab="at_bats", sb="stolen_bases"))}
        for item in milb[group]:
            key = (item["mlbam_id"], role, item["level"])
            check(key not in result, "Duplicate pre-refresh sample")
            result[key] = ("MiLB season file", {k: item.get(v) for k, v in mappings.items()})
    return result


def comparison_rows(directory, year, *, include_context=False):
    """Read only accepted games. Return the warnings alongside the numbers."""
    path = (Path(directory) / "history.sqlite3").resolve()
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        db.execute("BEGIN")
        alerts = defaultdict(list)
        for pid, role, level, field, old, new in db.execute("""
                SELECT player,role,level,field,snapshot,confirmed FROM source_differences
                WHERE season=? AND day=(SELECT MAX(day) FROM runs WHERE season=?)""", (year, year)):
            alerts[pid, role, level].append(
                f"{level} {field.upper()} · Season snapshot {old}, refreshed feed {new}.")
        for pid, role, level, checked, status, warning, blob in db.execute("""
                SELECT l.player,l.role,l.level,l.checked,l.status,l.warning,r.payload
                FROM latest l JOIN revisions r USING(rev) WHERE l.season=?""", (year,)):
            key = pid, role, level
            detail = json.loads(zlib.decompress(blob))
            omit = {e["id"] for e in detail.get("count_evidence", []) if e["kind"] == "uncredited"}
            games = [g for g in detail["games"] if g["id"] not in omit]
            notes = [] if status == "held" else alerts[key]
            if status == "held":
                notes.append(f"Showing the last verified {level} record from {checked}.")
            if warning:
                notes.append(level + " · " + warning)
            for game in games:
                if game.get("source") == "box+plays":
                    notes.append(f"{game['day']} · Appearance verified from the box score and play-by-play.")
            if include_context:
                yield key, games, notes, describe(detail)
            else:
                yield key, games, notes
    finally:
        db.close()


def refresh(directory, as_of, year, get=get_json, force=False, reference=None):
    directory = Path(directory).resolve()
    check(not directory.is_relative_to(ROOT.resolve()), "Private history must be outside the checkout")
    check(2000 <= year <= as_of.year, "Bad season")
    directory.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(directory / "history.sqlite3", timeout=2)
    try:
        db.execute("PRAGMA foreign_keys = ON")
        schema(db)
        with db:
            db.execute("BEGIN IMMEDIATE")
            return reconcile(db, as_of, year, get, force, reference)
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", type=date.fromisoformat, required=True)
    parser.add_argument("--season", type=int, required=True)
    parser.add_argument("--history-dir", type=Path, required=True)
    parser.add_argument("--full", action="store_true")
    args = parser.parse_args()
    print(encode(refresh(args.history_dir, args.date, args.season, force=args.full)))


if __name__ == "__main__":
    main()
