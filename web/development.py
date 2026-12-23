"""Public comparison pages. Read one published edition and serve selected games only."""
from functools import lru_cache
from datetime import date
import json
from pathlib import Path
from zipfile import ZipFile

from flask import Blueprint, abort, jsonify, render_template, send_file

development = Blueprint("development", __name__, url_prefix="/prospects/development")
ROOT = Path(__file__).parent
ARCHIVE = ROOT / "development_2026.zip"


@lru_cache(maxsize=1)
def _edition():
    # The deployment is immutable. All workers see the same edition until redeploy.
    with ZipFile(ARCHIVE) as archive:
        meta = json.loads(archive.read("directory"))
        batting = json.loads(archive.read("batting"))
    return meta, {p["key"]: p for p in meta["index"]}, batting


def configure(app):
    meta, players, batting = _edition()
    app.config["PROSPECT_COMPARISON_URL"] = development.url_prefix
    app.config["PROSPECT_RATE_NOTES"] = {
        k: " ".join(p["flags"]) for k, p in players.items() if p["flags"]
    }
    return batting


@development.get("")
def page():
    meta, _, _ = _edition()
    return render_template("development.html", updated=date.fromisoformat(meta["as_of"]).strftime("%b %d, %Y"))


@development.get("/players")
def players():
    return jsonify(_edition()[0])


@development.get("/games/<key>")
def games(key):
    player = _edition()[1].get(key)
    if player is None:
        abort(404)
    if not player["n"]:
        return jsonify([])
    with ZipFile(ARCHIVE) as archive:
        raw = archive.read(key)
    return raw, {"Content-Type": "application/json"}


@development.get("/Anton.ttf")
def headline_font():
    return send_file(ROOT / "scout_art/Anton.ttf", mimetype="font/ttf")


@development.get("/banner.png")
def banner():
    return send_file(ROOT / "scout_art/LAA.png")
