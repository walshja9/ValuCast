"""Explain game totals without manufacturing plate appearances or dropping raw records."""
from collections import defaultdict
from datetime import date


def _people(year, sport, players, get):
    # Season team splits and role-specific logs must describe the same sample.
    hydrate = (f"stats(group=[pitching,hitting,fielding],type=[gameLog,season],"
               f"season={year},sportId={sport},gameType=R)")
    fields = ("people,id,primaryPosition,abbreviation,fullName,stats,type,group,displayName,splits,"
              "season,date,game,gamePk,gameType,sport,league,team,position,stat,gamesPlayed,gamesPitched,"
              "gamesStarted,innings,inningsPitched,plateAppearances,atBats,battersFaced,runs,stolenBases,"
              "hits,baseOnBalls,strikeOuts,earnedRuns,hitByPitch,sacFlies,putOuts,assists")
    people = get("people", personIds=",".join(map(str, players)), hydrate=hydrate, fields=fields)["people"]
    if sorted(p["id"] for p in people) != sorted(players):
        raise ValueError("Incomplete game-credit batch")
    return people


def _box(get, gid, pid, team):
    fields = ("teams,home,away,team,id,players,person,fullName,stats,batting,pitching,fielding,batters,"
              "pitchers,battingOrder,position,abbreviation,innings,inningsPitched,gamesPitched,gamesPlayed,"
              "gamesStarted,atBats,plateAppearances,battersFaced,runs,stolenBases,assists,putOuts,"
              "gameStatus,isSubstitute")
    teams = get(f"game/{gid}/boxscore", fields=fields)["teams"]
    matches = [t for t in teams.values() if t["team"]["id"] == team]
    if len(matches) != 1:
        return None
    return matches[0]["players"].get("ID" + str(pid), {}).get("stats")


def _plays(get, gid):
    fields = ("allPlays,matchup,batter,pitcher,id,about,isComplete,atBatIndex,playEvents,"
              "details,eventType,event,description,player,position,abbreviation")
    return get(f"game/{gid}/playByPlay", fields=fields)["allPlays"]


def _no_credit(get, gid, pid, game, totals):
    if any(game[k] for k in totals if k != "games"):
        return False
    stats = _box(get, gid, pid, game["team"])
    pitch = (stats or {}).get("pitching", {})
    if not (pitch.get("gamesPlayed") == pitch.get("gamesPitched") == pitch.get("battersFaced") == 0
            and pitch.get("inningsPitched") == "0.0" and pitch.get("runs") == 0):
        return False
    plays = _plays(get, gid)
    # A change of pitcher can be announced without a pitch being thrown.
    # A completed matchup, pitch, pickoff or other action is not a blank row.
    administrative = {"mound_visit", "pitching_substitution", "game_advisory"}
    return bool(plays) and all(
        play["about"]["isComplete"] is False and
        all(e.get("details", {}).get("eventType") in administrative for e in play["playEvents"])
        for play in plays if play["matchup"]["pitcher"]["id"] == pid
    )


def _defense(get, gid, pid, team, position):
    stats = _box(get, gid, pid, team)
    if not stats or stats.get("batting", {}).get("plateAppearances", 0):
        return False
    plays = _plays(get, gid)
    return (not any(p["matchup"]["batter"]["id"] == pid for p in plays)
            and any(e.get("player", {}).get("id") == pid
                    and e.get("position", {}).get("abbreviation") == position
                    for play in plays for e in play.get("playEvents", [])))


def _prove(key, detail, teams, logs, get):
    pid, role, level = key
    games = {g["id"]: g for g in detail["games"]}
    totals = detail["summary"]
    if set(games) != set(logs[role]) or sum(teams.values()) != totals["games"]:
        return None
    if set(teams) != {g["team"] for g in games.values()}:
        return None
    seen = {team: set() for team in teams}
    evidence = []
    for gid, game in games.items():
        team = game["team"]
        row = logs[role][gid]
        if (row["team"]["id"], row["date"]) != (team, game["day"]):
            return None
        stat = row["stat"]
        credit = stat["gamesPlayed"]
        if credit not in (0, 1) or (role == "P" and stat["gamesPitched"] != credit):
            return None
        if credit:
            seen[team].add(gid)
        elif (role == "P" and stat["battersFaced"] == 0 and stat["inningsPitched"] == "0.0"
              and _no_credit(get, gid, pid, game, totals)):
            evidence.append(dict(id=gid, team=team, day=game["day"], kind="uncredited"))
        else:
            return None

    if role == "H":
        # Restrict to teams on the batting line, including after a trade.
        for gid in sorted((logs["P"].keys() | logs["F"].keys()) - games.keys()):
            pitcher = logs["P"].get(gid)
            field = logs["F"].get(gid)
            row = pitcher or field
            team = row["team"]["id"]
            if team not in teams:
                continue
            if (not field or field["stat"]["gamesPlayed"] != 1
                    or (field["team"]["id"], field["date"]) != (team, row["date"])):
                return None
            position = field["position"]["abbreviation"]
            if pitcher:
                if position != "P" or not (pitcher["stat"]["gamesPitched"] == pitcher["stat"]["gamesPlayed"] == 1):
                    return None
                kind = "pitching"
            else:
                if (position not in {"C", "1B", "2B", "3B", "SS", "LF", "CF", "RF"}
                        or float(field["stat"]["innings"]) <= 0
                        or not _defense(get, gid, pid, team, position)):
                    return None
                kind = "defense"
            seen[team].add(gid)
            evidence.append(dict(id=gid, team=team, day=row["date"], kind=kind))
    if ({t: len(ids) for t, ids in seen.items()} != teams
            or len(evidence) != abs(totals["games"] - len(games))):
        return None
    return sorted(evidence, key=lambda e: (e["day"], e["id"]))


def reconcile_counts(year, as_of, gaps, get, batches, levels):
    """Return only complete proofs. Transport failures abort the enclosing refresh."""
    proven = {}
    for sport, players in batches(gaps, 30):
        for person in _people(year, sport, players, get):
            pid = person["id"]
            groups = defaultdict(lambda: defaultdict(dict))
            teams = defaultdict(dict)
            ambiguous = set()
            for block in person["stats"]:
                role = {"pitching": "P", "hitting": "H", "fielding": "F"}[block["group"]["displayName"]]
                for item in block["splits"]:
                    if not item.get("league"):
                        continue
                    level = levels[item["league"]["id"] if sport == 16 else sport]
                    if int(item["season"]) != year or item["sport"]["id"] != sport:
                        raise ValueError("Out of scope game-credit record")
                    if block["type"]["displayName"] == "season":
                        if item.get("team") and role != "F":
                            team = item["team"]["id"]
                            if team in teams[role, level]:
                                ambiguous.add(level)
                            teams[role, level][team] = item["stat"]["gamesPlayed"]
                        continue
                    if (block["type"]["displayName"] != "gameLog" or item["gameType"] != "R"
                            or not date(year, 1, 1) <= date.fromisoformat(item["date"]) <= min(as_of, date(year, 12, 31))):
                        raise ValueError("Out of scope game-credit log")
                    gid = item["game"]["gamePk"]
                    old = groups[level][role].setdefault(gid, item)
                    if old != item:
                        # Fielding splits can list several positions in one game.
                        if role != "F" or old["team"]["id"] != item["team"]["id"] or old["date"] != item["date"]:
                            ambiguous.add(level)
                        elif item["position"]["abbreviation"] == "P":
                            groups[level][role][gid] = item
            for level, logs in groups.items():
                for role in ("H", "P"):
                    key = pid, role, level
                    if key in gaps and level not in ambiguous:
                        proof = _prove(key, gaps[key], teams[role, level], logs, get)
                        if proof:
                            proven[key] = proof
    return proven


def describe(detail):
    n = len(detail["games"])
    target = detail["summary"]["games"]
    kinds = {e["kind"] for e in detail.get("count_evidence", [])}
    if kinds == {"uncredited"}:
        days = ", ".join(date.fromisoformat(e["day"]).strftime("%b %d") for e in detail["count_evidence"])
        unit = "outing" if target == 1 else "outings"
        return f"{target} credited {unit}. No pitching credit on {days}."
    if kinds:
        reason = "pitching or defense" if len(kinds) > 1 else "pitching" if "pitching" in kinds else "defense"
        unit = "game" if target - n == 1 else "games"
        return f"{n} batting logs. The season total of {target} includes {target-n} {unit} with {reason} only."
    return ""
