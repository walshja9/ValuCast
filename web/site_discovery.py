"""Public URLs use the production origin, regardless of Host or league preferences."""
from functools import lru_cache
import re
from urllib.parse import quote
from xml.sax.saxutils import escape

from flask import Response

ORIGIN = "https://valucast.app"
BOARDS = {
    "/dynasty": "Compare dynasty baseball rankings, long-term player values, prospects and projected stats for your league.",
    "/redraft": "Compare fantasy baseball redraft rankings, projected stats and auction prices by league format.",
    "/prospects": "Explore VC Scout prospect grades, full-time and impact season odds, minor league records and player comparisons.",
    "/methodology": "Learn how to read ValuCast rankings, auction prices, projections and VC Scout milestone odds.",
    "/boards": "Find ValuCast dynasty, redraft and prospect rankings, team lists and scoring formats.",
    "/clubs": "Explore Major League Baseball teams and their player projections on ValuCast.",
    "/track-record": "Follow ValuCast's published prospect forecasts and see when each milestone can be assessed.",
}
DEFAULT = "Dynasty, prospect and redraft rankings with league settings, player values and the methods behind them."
_SCOUT_ALIAS = re.compile(r"(?:vc_prospect_)?(\d+)(?:_(hitter|pitcher|scout))?")
_NOT_PLAYER = re.compile(r"[/\\\x00-\x1f\x7f]")


def player_path(identifier, horizon):
    key = str(identifier)
    if not key or key in (".", "..") or _NOT_PLAYER.search(key):
        return None
    if horizon == "prospects":
        return "/scout/players/" + key if key.isascii() and key.isdecimal() else None
    mode = "dd_dynasty" if horizon == "dynasty" else "categories"
    return f"/player/{quote(key, safe='')}?mode={mode}"


def metadata(path, horizon="", name="", identifier="", mode=""):
    if name and horizon in ("dynasty", "redraft", "prospects"):
        about = {
            "dynasty": "Dynasty Value, long-term rank and fantasy baseball outlook",
            "redraft": "redraft ranking, projected stats and auction value",
            "prospects": "VC Scout grade, six-year MLB outlook and playing history",
        }
        canonical = player_path(identifier, horizon)
        if canonical and horizon == "redraft" and mode in ("points", "roto"):
            canonical = canonical.replace("?mode=categories", "?mode=" + mode)
        return canonical, f"See the {about[horizon]} for {name} on ValuCast."
    if path in ("/", "/prospects", "/scout/", "/dynasty", "/redraft"):
        if path == "/":
            path = {"redraft": "/redraft", "prospects": "/prospects"}.get(horizon, "/dynasty")
        if path == "/scout/":
            path = "/prospects"
        suffix = f"?mode={mode}" if path == "/redraft" and mode in ("points", "roto") else ""
        return path + suffix, BOARDS[path]
    return (path, BOARDS[path]) if path in BOARDS else (None, DEFAULT)


def public_paths(dynasty, redraft, scout_ids):
    yield from BOARDS
    yield "/redraft?mode=points"
    yield "/redraft?mode=roto"
    for pid in scout_ids:
        yield player_path(pid, "prospects")
    for row in dynasty:
        # These aliases are routed directly to the Scout card by player_detail.
        alias = _SCOUT_ALIAS.fullmatch(str(row.id))
        if alias and int(alias[1]) in scout_ids:
            continue
        yield player_path(row.id, "dynasty")
    for row in redraft:
        yield player_path(row.id, "redraft")


def sitemap_xml(paths):
    urls = sorted({p for p in paths if p})
    if len(urls) > 50000:
        raise ValueError("Split the sitemap before serving this many URLs")
    entries = "".join(f"<url><loc>{escape(ORIGIN + path)}</loc></url>\n" for path in urls)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            + entries + "</urlset>\n").encode("utf-8")


def register(app, dynasty, redraft):
    app.jinja_env.globals["vc_metadata"] = metadata

    @lru_cache(maxsize=1)
    def build(dynasty_edition, redraft_edition, scout_edition):
        scout = app.extensions.get("public_scout")
        return sitemap_xml(public_paths(dynasty.get_all() if dynasty and dynasty.is_available else (),
                                        redraft.get_all(), scout.by_id if scout else {}))

    @app.get("/sitemap.xml")
    def public_sitemap():
        from flask import request

        payload = build(dynasty.generated_at if dynasty and dynasty.is_available else None,
                        redraft.as_of, id(app.extensions.get("public_scout")))
        response = Response(payload, mimetype="application/xml")
        response.cache_control.public = True
        response.cache_control.max_age = 3600
        response.add_etag()
        return response.make_conditional(request)
