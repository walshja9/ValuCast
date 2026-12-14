"""Select the reviewed Scout edition at application startup."""
import hashlib
import json
from pathlib import Path

from flask import current_app, make_response, request, url_for

from prospects.scout_history import edition_history_day
from web import scout_comps
from web.private_scout_store import load_pair
from web.rank_history_store import RankHistoryStore
from web.scout_rehearsal_views import blueprint, outcome_percentages, public_query_args, scout_history_date


ROOT = Path(__file__).resolve().parents[1]
RELEASE_DIR = ROOT / "data" / "scout_release"
SELECTOR = ROOT / "config" / "scout_release.json"
SCOUT_FILES = ("board.json", "prices.json", "card-details.json")
FILES = {*SCOUT_FILES, "rank-history.json", "price-history.json", "public_dynasty_snapshot.json"}
APPROVED_BOARD = "5c52fab689a053fefb5ef24240c00e478da86fac994d5f85245fa061347c00b6"
APPROVED_DETAILS = "ec1f3c59fae1c7f4b618feed106b6868c550a6509d69ca36ed6894dc4651d333"


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def selected_manifest(selector, directory, *, legacy_path=None, legacy_hash=None):
    active = json.loads(selector.read_bytes())["active"]
    if active == "legacy":
        return None
    if active != "clean":
        raise ValueError("Unknown Scout release selector")
    manifest = json.loads((directory / "manifest.json").read_bytes())
    if manifest["legacy_sha256"] != (legacy_hash or sha256(legacy_path)):
        raise ValueError("Scout release used a different legacy snapshot")
    edition_history_day(manifest["launch_date"], manifest["release_date"], opening=False)
    hashes = manifest["files"]
    if set(hashes) != FILES:
        raise ValueError("Incomplete Scout release files")
    if hashes["board.json"] != APPROVED_BOARD or hashes["card-details.json"] != APPROVED_DETAILS:
        raise ValueError("Scout board or card details differ from the reviewed edition")
    for name in FILES:
        if sha256(directory / name) != hashes[name]:
            raise ValueError(f"Scout release fingerprint mismatch for {name}")
    if manifest.get("comps_sha256") != scout_comps.APPROVED_SHA256:
        raise ValueError("Scout comparisons fingerprint missing or different from the reviewed edition")
    return manifest


def register(app, manifest, directory):
    paths = [directory / name for name in SCOUT_FILES]
    edition, _ = load_pair(paths, [manifest["files"][name] for name in SCOUT_FILES])
    if edition.prices["snapshot_sha256"] != manifest["legacy_sha256"]:
        raise ValueError("Scout prices belong to another snapshot")
    for row in edition.board["players"]:
        if row["grade"] is not None:
            outcome_percentages(row["p_established"], row["p_regular"], row["p_star"])
    app.config["SCOUT_COMPS"] = scout_comps.load(directory.parent, edition.board, APPROVED_BOARD, manifest["comps_sha256"])
    app.register_blueprint(blueprint, url_prefix="/scout")
    app.extensions["public_scout"] = edition
    launch = manifest["launch_date"]
    history = RankHistoryStore(directory / "rank-history.json", scout_history_start=launch)
    app.config["SCOUT_RANK_HISTORY"] = lambda pid: {**history.trend_for(pid), "public_start_date": launch}
    if manifest.get("release_date"):
        day = edition_history_day(launch, manifest["release_date"], opening=False)
        app.config["SCOUT_RANK_CHANGES"] = history.latest_rank_changes(day, edition.board["players"])
    app.config["SCOUT_PRICING_DATE"] = scout_history_date(launch)
    prices = json.loads((directory / "price-history.json").read_bytes())
    app.config["DYNASTY_PRICE_HISTORIES"] = {
        (key, fmt): values for key, formats in prices.items() for fmt, values in formats.items()
    }
    events_path = directory.parent / "mlb" / "scout_price_events.json"
    if events_path.is_file():
        events = json.loads(events_path.read_bytes())
        if events["price_history_sha256"] == manifest["files"]["price-history.json"]:
            app.config["SCOUT_ROSTER_EVENTS"] = events["players"]
    return history


def scout_page(endpoint, **route):
    name = f"scout_release.{endpoint}"
    response = make_response(current_app.view_functions[name](**route))
    inline_list = endpoint == "scout_list" and request.headers.get("HX-Target") == "rankings-container"
    if request.headers.get("HX-Request") == "true" and endpoint not in ("card", "download") and not inline_list:
        args = public_query_args()
        args.pop("mode", None)
        args.update(route)
        response.headers["HX-Redirect"] = url_for(name, **args)
    return response
