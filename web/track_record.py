"""Read one reviewed Scout edition independently of later board updates."""
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path

from flask import abort, current_app, render_template, request

from web.scout_rehearsal_views import display_name, outcome_labels
from web.search_fold import fold


ARCHIVES = Path(__file__).resolve().parents[1] / "data" / "manual" / "track_record"
# Set a dated filename and SHA-256 only after approval of that exact board.
# Neither a nightly refresh nor a file appearing in the directory selects an edition.
APPROVED_SCOUT: tuple[str, str] | None = (
    "2027-scout-2026-12-12.json",
    "20e50f021a78eefb68ae7a3ddb1f20217804c0eae2f587820f5fd9f4366c2efa",
)
PAGE_SIZE = 25


def read_edition():
    if APPROVED_SCOUT is None:
        return None
    filename, digest = APPROVED_SCOUT
    path = ARCHIVES / filename
    try:
        stat = path.stat()
        identity = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        return _read_verified(path, digest, identity)
    except OSError:
        return None


@lru_cache(maxsize=2)
def _read_verified(path, digest, identity):
    # The file identity invalidates parsed rows when an edition is replaced or repaired.
    raw = path.read_bytes().replace(b'\r\n', b'\n')
    if sha256(raw).hexdigest() != digest:
        return None
    doc = json.loads(raw)
    by_player = {}
    for call in doc["calls"]:
        by_player.setdefault(call["id"], []).append(call)
    doc["by_player"] = by_player
    return doc


def card_record(pid, role, primary):
    if not primary:
        return None
    if APPROVED_SCOUT is None:
        row = current_app.extensions["public_scout"].by_id.get(pid)
        return {"provisional": True} if row and row.get("clean_rank") is not None else None
    doc = read_edition()
    if doc and pid in doc["by_player"]:
        return {"forecast_date": doc["date"], "provisional": False}
    return None


def _preview(board):
    calls = [
        {"id": row["mlbam_id"], "name": display_name(row), "rank": row["clean_rank"],
         "milestones": (row["p_established"], row["p_regular"], row["p_star"])}
        for row in board["players"] if row.get("clean_rank") is not None
    ]
    return {"window": board["forecast_window"], "calls": sorted(calls, key=lambda c: c["rank"])}


def record_page(qualified, scout_active):
    edition = request.args.get("edition", "scout")
    if edition != "scout":
        abort(404)
    provisional = APPROVED_SCOUT is None
    doc = None
    if qualified and scout_active:
        # Once approved, fail closed if the pinned copy is missing or damaged.
        doc = _preview(current_app.extensions["public_scout"].board) if provisional else read_edition()
    query = request.args.get("q", "").strip()
    folded = fold(query)
    calls = doc["calls"] if doc else []
    if folded:
        calls = [c for c in calls if folded in fold(c["name"]) or str(c["id"]) == folded]
    count = len(calls)
    pages = max(1, (count + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(1, min(request.args.get("page", 1, type=int), pages))
    start = (page - 1) * PAGE_SIZE
    return render_template("track_record.html", methodology_page=True, doc=doc, edition=edition, query=query,
                           rows=calls[start:start + PAGE_SIZE], count=count, start=start + 1,
                           end=min(count, start + PAGE_SIZE), page=page, pages=pages,
                           provisional=provisional, percentages=outcome_labels)
