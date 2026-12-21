"""Read-only Rookie Ball routes. Search and detail use the same atomic snapshot."""
from datetime import date, datetime, timezone
from functools import lru_cache
import json
from pathlib import Path
import re

from flask import Blueprint, jsonify, render_template, request

from web.search_fold import fold

rookie_ball = Blueprint("rookie_ball", __name__, url_prefix="/prospects/rookie-ball")
SNAPSHOT = Path(__file__).with_name("rookie_ball_2026.json")
MANIFEST = SNAPSHOT.parents[1] / "data/scout_release/manifest.json"


def _key(text):
    return re.sub("[^a-z0-9]", "", fold(text))


@lru_cache(maxsize=2)
def _read(path, version):
    # The writer publishes by atomic rename. Cache the data and index as one unit.
    data = json.loads(path.read_bytes())
    date.fromisoformat(data["as_of"])
    players = {}
    for row in data["rows"]:
        entry = players.setdefault(row["id"], {
            "id": row["id"], "name": row["name"], "club": row["club"],
            "pos": row["pos"], "age": row["age"], "leagues": [],
        })
        if row["lg"] not in entry["leagues"]:
            entry["leagues"].append(row["lg"])
    index = sorted((_key(p["name"]), p["id"], p) for p in players.values())
    return data, index


def _snapshot():
    try:
        stat = SNAPSHOT.stat()
        return _read(SNAPSHOT, (stat.st_ino, stat.st_mtime_ns, stat.st_size))
    except (OSError, KeyError, ValueError, TypeError):
        return None, []


def _stale(as_of):
    try:
        if json.loads(MANIFEST.read_bytes())["release_date"] > as_of.isoformat():
            return True
    except (OSError, KeyError, ValueError, TypeError):
        pass
    return (datetime.now(timezone.utc).date() - as_of).days > 1


@rookie_ball.after_request
def revalidate(response):
    response.headers["Cache-Control"] = "no-cache"
    return response


@rookie_ball.get("")
def leaderboard():
    data, index = _snapshot()
    if not data or not index:
        return render_template("rookie_ball.html", rookie_data=None, methodology_page=True), 503
    day = date.fromisoformat(data["as_of"])
    return render_template("rookie_ball.html", rookie_data=data, methodology_page=True,
                           player_count=f"{len(index):,}", stale=_stale(day),
                           snapshot_date=f"{day:%b} {day.day}, {day.year}")


@rookie_ball.get("/search")
def search():
    data, index = _snapshot()
    term = _key(request.args.get("q", "")[:96])
    matches = []
    if len(term) >= 2:
        matches = [
            (0 if term in (key, str(pid)) else 1 if key.startswith(term) else 2, key, pid, player)
            for key, pid, player in index
            if term == str(pid) or term in key
        ]
        matches.sort()
    return jsonify(players=[m[-1] for m in matches[:6]], total=len(matches),
                   as_of=data["as_of"] if data else None)
