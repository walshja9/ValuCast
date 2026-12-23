from __future__ import annotations

from base64 import b64encode
from bisect import bisect_left, insort
from collections import OrderedDict
from contextlib import nullcontext
import csv
import gzip
import io
import json
import logging
import math
import os
import re
import sys
import threading
import time
from datetime import date, datetime, timezone
import hashlib
from functools import lru_cache
from html import escape
from pathlib import Path
from statistics import fmean, median, pstdev
from types import SimpleNamespace
import secrets
from urllib.parse import quote, urlencode, urlparse

from flask import Flask, abort, render_template, request, make_response, jsonify, redirect, url_for, has_request_context
from jinja2 import pass_context

from dataclasses import replace as dc_replace

from league_values.engine import ValuationEngine, strikeout_walk_ratio
from league_values.post_processors import VolumeMultiplier
from league_values.playing_time import filter_by_playing_time
from league_values.models import PlayerPool, PlayerProjection, ValuationResult
from mlb.dynasty import _percentile, _scale_value
from mlb.value_table import cached_value_table
from mlb.playing_time_role import role_watch_rows
from projections.export.valucast_hp_run import in_house_season_context
from scraper.season import context_season
from scripts.validate_playing_time_role_tracker import validate_playing_time_role_tracker
from scouting.voice import supported_scouting_sentences, uncalibrated_projection_claims

from web.projection_catalog import ProjectionCatalog
from web.position_matching import has_hitter_position, has_pitcher_position
from web.category_registry import (
    HITTING_CATEGORIES,
    PITCHING_CATEGORIES,
    CATEGORY_PRESETS,
    DYNASTY_VALUE_PRESETS,
    POINTS_PRESETS,
    DEFAULT_CATS,
    DEFAULT_PCATS,
)
from web.config_builder import POINT_ABS_MAX, build_config, build_url_params, clamp_weight, parse_list
from web import club_projections
from web.public_snapshot_models import sort_dynasty_preset_rows
from web.public_snapshot_store import PublicSnapshotStore
from web.trade_dollars import dollar_trade_totals, player_contribution
from web.roster_event_display import qualified_appearance_display, qualified_roster_display, roster_event_badges
from web.site_metrics import PRIVATE_ACTIONS, SiteMetricsStore
from web.traffic_monitor import Monitor
from web.valucast_buy_store import ValuCastBuyStore
from web.league_settings import (
    _BOUNDS, DEFAULT_REDRAFT_SETTINGS, RedraftSettings,
    parse_league_settings, parse_redraft_settings,
)
from web.league_import import import_league, ImportError_
from web.season_outlook import (
    build_outlook_match_index,
    find_season_outlook,
    find_season_outlook_split,
    find_outlook_projections,
    split_outlook,
)
from web.statcast_store import StatcastStore
from web.pitch_discipline_store import PitchDisciplineStore
from web.aaa_statcast_store import AaaStatcastStore
from web.level_tracking import LevelTracking
from web.rank_history_store import RankHistoryStore
from web.player_links import build_player_links
from web.search_fold import fold as fold_search
from web.rookie_ball import rookie_ball
from web.development import development, configure as configure_development
from web.prospect_display_rates import build_index as _rate_index, display_row as _display_row
from web.prospect_context import prospect_fantasy_tier
from web.prospect_league_ranks import format_ranks_for
from web.value_spark import build_spark, chart_value_history, movement_value_history
from web.mlb_images import TEAM_ALIASES as _TEAM_BOARD_ORG_ALIASES, TEAM_NAMES as _TEAM_BOARD_ORG_NAMES
from web.mlb_images import headshot_id, initials, team_info
from web import buy_score
from web import prospect_percentiles
from web.field_comparison import public_comparison_rows, public_field_comparison
from web.share_pages import build_share_preview_html
from prospects.availability import LEVEL_ORDER
from prospects.availability import eta_window as prospect_eta_window
from prospects.availability import eta_window_label
from prospects.forward_scoreboard import scoreboard_verdict_label
from prospects.universe import MINOR_TEAM_MLB_AFFILIATES
from scouting.mlb_read import build_mlb_scouting_read, projection_summary, stat_line_stats, statcast_sentence
from scouting.repository import current_mlb_writeup, current_prospect_writeup, reviewed_entry

app = Flask(__name__)
app.register_blueprint(rookie_ball)
app.register_blueprint(development)
app.config["MLB_IMAGES"] = os.environ.get("VALUCAST_MLB_IMAGES", "on").strip().lower() not in {"0", "false", "off", "no"}
# Headshots stay off until MLB's image host serves real photos (it returned its generic placeholder on 2026-12-04).
app.config["MLB_HEADSHOTS"] = os.environ.get("VALUCAST_MLB_HEADSHOTS", "off").strip().lower() not in {"0", "false", "off", "no"}
app.jinja_env.globals.update(team_info=team_info, headshot_id=headshot_id, player_initials=initials,
                             mlb_images_enabled=lambda: app.config["MLB_IMAGES"],
                             mlb_headshots_enabled=lambda: app.config["MLB_IMAGES"] and app.config["MLB_HEADSHOTS"])
PUBLIC_BASE_URL = os.environ.get("VALUCAST_PUBLIC_URL", "https://valucast.app").rstrip("/")
# Deliberate public hold of the buys/AOTC surface until release; flip to False (and redeploy) to re-enable.
AHEAD_OF_THE_CURVE_HOLD = False
# Call-up receipts board: held 7/1 on a too-thin 4-0 sample; flipped public 7/9
# after the detector fixes (flip detection, 40-man paperwork dates, at-promotion
# standard), a 12-agent row-by-row verification, and the label-honesty batch --
# board stands at 8 ahead / 0 behind / 22 no-claims with archive-provable lead
# times. Flip back to True (and redeploy) to re-hold the page/nav/share-card;
# the daily build computes the artifact either way.
RECEIPTS_HOLD = False
_WATCH_KEY_RE = re.compile(r"^[1-9]\d{0,9}_(?:hitter|pitcher|scout)$")


def _identity_key(mlbam_id, role) -> str | None:
    if mlbam_id in (None, "") or role in (None, ""):
        return None
    return f"{mlbam_id}_{str(role).lower()}"


def _parse_watch_keys(values, limit: int = 50) -> list[str]:
    accepted = []
    seen = set()
    for value in values:
        if not isinstance(value, str) or not _WATCH_KEY_RE.fullmatch(value):
            continue
        if value in seen:
            continue
        seen.add(value)
        accepted.append(value)
        if len(accepted) >= limit:
            break
    return accepted


def _env_flag_held(name: str) -> bool:
    """Env-gated public hold. DEFAULT (unset/blank) = HELD (True). Only the explicit
    off values 0/off/false/no (any case) serve the surface. Ships dark; flipped after
    two clean nightlies by setting the env var to 0."""
    raw = os.environ.get(name)
    if raw is None:
        return True
    return raw.strip().lower() not in ("0", "off", "false", "no")


# Forward-ledger scoreboard (plan 030 S4). Held dark by default until two clean
# nightlies land the real artifact; set SCOREBOARD_HOLD=0 (and redeploy) to serve.
SCOREBOARD_HOLD = _env_flag_held("SCOREBOARD_HOLD")
_GZIP_MIN_BYTES = 1024
_GZIP_MIMETYPES = {
    "application/javascript",
    "application/json",
    "image/svg+xml",
    "text/css",
    "text/html",
    "text/javascript",
    "text/plain",
    "text/xml",
}
_CSP_POLICY = (
    "default-src 'self'; "
    "base-uri 'self'; "
    "object-src 'none'; "
    "frame-ancestors 'none'; "
    "img-src 'self' data: https://img.mlbstatic.com https://www.mlbstatic.com https://midfield.mlbstatic.com; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "form-action 'self'"
)
_PROSPECT_CARD_VERSION = "vc-scout-3"
_RECEIPTS_CARD_VERSION = "aggregate-1"
_PNG_CACHE_MAX = 32  # ~32 x ~0.5MB PNGs: bound worst-case RAM on the 512MB Render box
_PNG_CACHE: OrderedDict[tuple, tuple[bytes, dict[str, str]]] = OrderedDict()
# gunicorn runs --threads 4: every _PNG_CACHE mutation must be atomic. Without
# this lock the store path did `_PNG_CACHE[key]=...` then `move_to_end(key)` as
# two statements; a concurrent request could pop the key in between, and
# move_to_end on an absent key raises KeyError inside after_request -> a 500 on
# a request that had already rendered a valid PNG (exactly what unfurl bots hit
# with concurrent same-key fetches). The lock only guards dict ops on
# already-built bytes -- no Pillow render ever runs while it's held.
_PNG_CACHE_LOCK = threading.Lock()


def _append_vary(response, value):
    existing = response.headers.get("Vary")
    if not existing:
        response.headers["Vary"] = value
        return
    values = [part.strip() for part in existing.split(",")]
    if value.lower() not in {part.lower() for part in values}:
        response.headers["Vary"] = existing + ", " + value


def _png_cache_generation():
    parts = []
    for name, attr in (
        ("dd_store", "generated_at"),
        ("store", "as_of"),
        ("valucast_buy_store", "generated_at"),
    ):
        obj = globals().get(name)
        parts.append(str(getattr(obj, attr, "") or ""))
    parts.append(_prospect_publication_status())
    return "|".join(parts)


# Every param ANY PNG renderer reads (board/share/player cards run the full
# valuation via _build_context, category state via fit_cats, league settings
# via teams/budget/...). Keying the cache on the FULL query string let
# `?junk=1,2,3...` defeat the cache and force a fresh Pillow render per
# request — an unauthenticated CPU hammer on the single 512MB Render worker
# (7/2 audit). But the allowlist must cover ALL render-affecting params, or
# two legitimately different cards collapse to one key and users get the
# WRONG cached image (adversarial review of the first fix). Unknown params
# still collapse to the canonical key.
#
# The w_*/pt_* weight & point-rule params are open-suffixed: keying on the
# prefix alone let `?w_junk1=1&w_junk2=1...` mint unlimited distinct keys →
# guaranteed miss, full render per request, and eviction of all 32 real
# entries. So the SUFFIX is validated against a registry-derived vocabulary
# (below): only real category / point-rule stat ids fold into the key; unknown
# w_/pt_ suffixes collapse to the canonical key like any other junk param.
_PNG_CACHE_PARAMS = frozenset({
    "n", "limit", "pool", "position", "search", "callups",
    "mode", "source", "cats", "pcats", "rules", "split_rp", "display",
    "fit_cats", "preset", "format", "rank_by",
    "teams", "budget", "roster", "pslots", "hit_slots", "pit_slots",
    "window",           # /movers/share-card.png renders 7/14/21/30d rows from this;
    # omitting it collapsed every window to one key and served the first-rendered
    # (e.g. 7d) image to a visitor asking for 21d (cross-user poisoning). Bounded
    # to 4 values by _parse_spark_window, so no unbounded-key risk.
    "level", "metric",  # Plan 029: the discipline card renders from these;
    # omitting them collapses every level x metric board to the first cached PNG.
    "league", "give", "get",  # /trade V2 opt-in + resolved player sides; all MUST be
    # in the cache key or every trade collapses to one key and the first-rendered
    # card is served to everyone (cross-user poisoning). Fixed names, not prefixed.
})
# The complete points-mode stat vocabulary: every stat id a pt_<stat> param may
# legitimately score. Single source of truth shared by the cache key below AND
# the pt_ parse in _build_context — the parse DROPS any pt_ suffix outside this
# set, which is what makes collapsing unknown pt_ keys to the canonical cache
# key sound. Without that parse guard, `?pt_AB=1` (AB is a real key in
# player.stats that the engine's `stats.get(rule.stat)` would score) changes
# the rendered card but not the cache key — the poisoned PNG gets cached under
# the canonical key and served to every legit request (cache-poisoning, worse
# than the DoS). Invariant: any param that affects rendering must be in the
# cache-key vocabulary.
_POINT_STAT_IDS = frozenset(
    {c.id for c in (*HITTING_CATEGORIES, *PITCHING_CATEGORIES)}
    | {rule.stat for rules in POINTS_PRESETS.values() for rule in rules}
    | {"BB_P"}
)
# w_<cat id> = category weight (_build_context weights[key[2:]]; split-RP looks
#   the weight up by BASE id, so w_SP_K/w_RP_K variants never exist — only base
#   category ids, per web/config_builder.py:80-85; unknown w_ suffixes are
#   render-inert because build_config only reads weights by category id).
# pt_<stat> = points-mode point value (build_config makes a PointRule per stat).
#   The points UI (templates/partials/setup_points.html) only emits stats that
#   are either a category id or a POINTS_PRESETS point-rule stat — the union
#   in _POINT_STAT_IDS covers all of them (verified against that template).
# Deriving from the registry means a new category id is picked up automatically.
_PNG_CACHE_PREFIXED_KEYS = frozenset(
    {f"w_{c.id}" for c in (*HITTING_CATEGORIES, *PITCHING_CATEGORIES)}
    | {f"pt_{stat}" for stat in _POINT_STAT_IDS}
)


def _png_cache_key():
    if request.method != "GET" or not request.path.endswith(".png"):
        return None
    if request.endpoint == "scout_organizations_png":
        if "public_scout" not in app.extensions:
            return None
        return (_png_cache_generation(), request.path, SCOUT_MANIFEST["files"]["board.json"])
    if request.endpoint == "prospect_player_card_png":
        player = _scout_share_player(request.view_args["player_id"])
        if player:
            row, requested = player
            edition = app.extensions["public_scout"]
            role = scout_views.display_role(edition, row) if requested in (None, "scout") else requested
            _, tracking_key = _scout_share_tracking(row["mlbam_id"], role)
            return (_png_cache_generation(), request.path, "clean", SCOUT_MANIFEST["release_date"],
                    scout_views.selected_format(edition), _scout_share_style(), tracking_key)
    if request.endpoint == "prospects_share_card_png" and SCOUT_MANIFEST:
        edition = app.extensions["public_scout"]
        filters = scout_views.list_filters(edition)
        # Use the same parsed first values as the list. The download filename
        # and the longer graphics also display the original position and search.
        return (
            _png_cache_generation(), request.path, "clean", SCOUT_MANIFEST["release_date"],
            _prospect_share_limit(request.args), scout_views.selected_format(edition),
            tuple(sorted(filters.items())), (request.args.get("position") or "all").lower(),
            request.args.get("search") or "",
        )
    args = _dynasty_board_args(request.args) if request.endpoint == "dynasty_share_card_png" else request.args
    params = [
        (k, "custom" if k == "format" and v not in DYNASTY_VALUE_PRESETS and v not in ("", "roto_5x5") else v)
        for k, v in args.items(multi=True)
        if (k in _PNG_CACHE_PARAMS or k in _PNG_CACHE_PREFIXED_KEYS
            or (k == "universe" and request.endpoint == "dynasty_share_card_png"))
        and k != "league"
    ]
    if request.args.get("league") == "1":
        params.append(("league", "1"))
    if request.endpoint in {"dynasty_player_card_png", "redraft_player_card_png"}:
        params.append(("forecast", _card_forecast_choice(request.args)))
    if request.endpoint == "prospect_player_card_png":
        params.append(("card_version", _PROSPECT_CARD_VERSION))
    if request.endpoint == "receipts_share_card_png":
        params.append(("card_version", _RECEIPTS_CARD_VERSION))
    return (
        _png_cache_generation(),
        request.path,
        tuple(sorted(params)),
    )


@app.before_request
def _observe_traffic():
    # Check before serving cached graphics or doing any rendering. The
    # after-request hook records denials in private request counts only.
    if traffic_monitor is not None and site_metrics.enabled:
        try:
            observation = traffic_monitor.observe(request)
        except Exception:
            return None
        request.environ["vc.observation"] = observation
        if observation is not None and observation.blocked:
            return "Forbidden\n", 403, {"Cache-Control": "private, no-store",
                                         "Content-Type": "text/plain; charset=utf-8"}


@app.before_request
def _serve_cached_png():
    if request.url_rule is None or app.config.get("TESTING"):
        return None
    key = _png_cache_key()
    if key is None:
        return None
    with _PNG_CACHE_LOCK:
        cached = _PNG_CACHE.pop(key, None)  # pop-or-None: check-then-pop races under gunicorn --threads 4
        if cached is None:
            return None
        _PNG_CACHE[key] = cached  # re-insert as most-recently-used (LRU)
    body, headers = cached
    response = make_response(body)
    for name, value in headers.items():
        response.headers[name] = value
    return response


def _maybe_cache_png(response):
    if response.status_code != 200 or response.mimetype != "image/png":
        return response
    # 10 min, not 6h (7/2): a 6h edge/browser cache served day-old share cards
    # after layout fixes and holds yesterday's board after the daily refresh.
    response.headers.setdefault("Cache-Control", "public, max-age=600")
    if app.config.get("TESTING"):
        return response
    key = _png_cache_key()
    if key is None or response.direct_passthrough:
        return response
    body = response.get_data()
    headers = {
        name: value
        for name, value in response.headers.items()
        if name in {"Content-Type", "Content-Disposition", "Cache-Control"}
    }
    with _PNG_CACHE_LOCK:
        _PNG_CACHE.pop(key, None)
        _PNG_CACHE[key] = (body, headers)  # fresh insert is always last: LRU preserved, no absent-key move_to_end
        while len(_PNG_CACHE) > _PNG_CACHE_MAX:
            _PNG_CACHE.popitem(last=False)
    return response


def _maybe_gzip(response):
    if (
        request.method == "HEAD"
        or response.status_code < 200
        or response.status_code >= 300
        or response.direct_passthrough
        or response.headers.get("Content-Encoding")
        or response.mimetype not in _GZIP_MIMETYPES
    ):
        return response
    body = response.get_data()
    if len(body) < _GZIP_MIN_BYTES:
        return response
    _append_vary(response, "Accept-Encoding")
    if not request.accept_encodings["gzip"]:
        return response
    response.set_data(gzip.compress(body))
    response.headers["Content-Encoding"] = "gzip"
    response.headers["Content-Length"] = str(len(response.get_data()))
    return response


@app.after_request
def _security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Content-Security-Policy", _CSP_POLICY)
    response = _maybe_cache_png(response)
    return _maybe_gzip(response)


# --- First-party site metrics (owner-scoped, 2026-07-30) ---------------------
# Narrow by design: pageviews by route pattern, anonymous unique/returning
# visitors (random first-party vc_vid cookie), referrer domain + UTM, X-visit
# classification, five click events and private engagement counts. No raw IP, no stored user
# agent, no fingerprinting; the CSP is untouched (same-origin script + beacon).
# Disabled entirely (no cookie, no writes) unless VALUCAST_ANALYTICS_DB points
# at the persistent disk — without durable storage "returning visitor" would
# be knowingly false after every deploy.
site_metrics = SiteMetricsStore(os.environ.get("VALUCAST_ANALYTICS_DB"))
traffic_monitor = Monitor.configured(os.environ, site_metrics)

_METRICS_COOKIE = "vc_vid"
_METRICS_COOKIE_MAX_AGE = 60 * 60 * 24 * 365
_METRICS_CLICK_ALLOWED = frozenset({
    "share_card", "trade_analyzer", "outbound", "watch_player", "unwatch_player",
})
_METRICS_VID_RE = re.compile(r"^[0-9a-f]{32}$")
# UA substrings that mark automated traffic; the UA is inspected, never stored.
_METRICS_BOT_UA = (
    "bot", "crawl", "spider", "preview", "headless", "python-requests", "curl",
)
_X_REFERRER_DOMAINS = frozenset({
    "t.co", "x.com", "www.x.com", "twitter.com", "www.twitter.com",
    "mobile.twitter.com",
})
_X_UTM_SOURCES = frozenset({"x", "twitter", "x.com", "twitter.com"})


def _metrics_referrer_domain():
    """Cross-site referrer domain only — same-site navigation is not a
    referral, and anything beyond the domain is more than we track."""
    ref = request.referrer
    if not ref:
        return None
    domain = urlparse(ref).netloc.lower().split(":")[0]
    if not domain or domain == request.host.split(":")[0].lower():
        return None
    return domain


def _metrics_is_bot() -> bool:
    """UA inspected only, never stored."""
    ua = (request.user_agent.string or "").lower()
    return any(token in ua for token in _METRICS_BOT_UA)


@app.after_request
def _record_site_metrics(response):
    try:
        if not site_metrics.enabled:
            return response
        observation = request.environ.get("vc.observation")
        if observation and observation.excluded:
            return response
        if request.method != "GET" or response.status_code != 200:
            return response
        if response.mimetype != "text/html":
            return response
        # HTMX fragments (board filters, search, player-detail panels) are
        # interactions inside one pageview, not pageviews (review F1).
        if request.headers.get("HX-Request") == "true":
            return response
        rule = request.url_rule
        if (
            rule is None
            or request.endpoint == "static"
            or rule.rule.startswith("/metrics")
            or rule.rule.startswith("/health")
        ):
            return response
        if _metrics_is_bot():
            return response   # UA inspected only; never stored
        vid = request.cookies.get(_METRICS_COOKIE)
        is_new = not (vid and _METRICS_VID_RE.match(vid))
        if is_new:
            vid = secrets.token_hex(16)
            response.set_cookie(
                _METRICS_COOKIE, vid,
                max_age=_METRICS_COOKIE_MAX_AGE,
                secure=request.is_secure,
                httponly=True,
                samesite="Lax",
            )
        referrer_domain = _metrics_referrer_domain()
        utm_source = request.args.get("utm_source") or None
        from_x = (
            referrer_domain in _X_REFERRER_DOMAINS
            or (utm_source or "").lower() in _X_UTM_SOURCES
        )
        site_metrics.record_pageview(
            observation=request.environ.pop("vc.observation", None),
            route=rule.rule,
            vid=vid,
            is_new_visitor=is_new,
            referrer_domain=referrer_domain,
            utm_source=utm_source,
            utm_medium=request.args.get("utm_medium") or None,
            utm_campaign=request.args.get("utm_campaign") or None,
            from_x=from_x,
        )
    except Exception:
        pass   # metrics must never break a page
    finally:
        # Other requests (e.g. images, fragments, known bots) get counts only.
        observation = request.environ.pop("vc.observation", None)
        if observation is not None:
            try:
                site_metrics.record_observation(observation)
            except Exception:
                pass  # monitor failure must leave the original response intact
    return response


@app.route("/metrics/event", methods=["POST"])
def metrics_event():
    """Beacon target for the named interaction events. Always 204 — the
    endpoint is not an oracle for probing the allowlist, and a metrics
    failure must never surface client-side."""
    try:
        observation = request.environ.get("vc.observation")
        if site_metrics.enabled and not (observation and observation.excluded):
            payload = request.get_json(silent=True) or {}
            metric = payload.get("metric")
            if metric in PRIVATE_ACTIONS:
                # Never create a visitor from a beacon or save its payload.
                vid = request.cookies.get(_METRICS_COOKIE, "")
                if (observation and observation.signal == "unflagged" and not observation.over
                        and request.headers.get("Sec-Fetch-Site", "same-origin") == "same-origin"
                        and _METRICS_VID_RE.fullmatch(vid) and not _metrics_is_bot()):
                    site_metrics.record_click(
                        observation=request.environ.pop("vc.observation"), metric=metric, vid=vid,
                    )
            elif metric in _METRICS_CLICK_ALLOWED:
                target = payload.get("target")
                target_domain = None
                if metric not in {"watch_player", "unwatch_player"} and isinstance(target, str) and target:
                    target_domain = (
                        target.lower().split("/")[0].split(":")[0] or None
                    )
                vid = request.cookies.get(_METRICS_COOKIE)
                if not (vid and _METRICS_VID_RE.match(vid)):
                    vid = None
                site_metrics.record_click(
                    observation=request.environ.pop("vc.observation", None),
                    metric=metric, target_domain=target_domain, vid=vid,
                )
    except Exception:
        pass
    return "", 204


@app.route("/metrics/summary")
def metrics_summary():
    """Public, aggregates-only summary — never event rows or visitor ids."""
    days = request.args.get("days", type=int) or 30
    days = min(max(days, 1), 90)
    response = jsonify(site_metrics.summary(days=days))
    response.headers["Cache-Control"] = "public, max-age=300"
    return response


@app.context_processor
def _snapshot_staleness():
    """Every dd_store-backed surface gets the same honest stale flag — the banner
    used to exist only on the home board while map/backfields/buys/movers served
    the identical stale data silently (7/2)."""
    generated_at = public_snapshot_store.generated_at
    try:
        age_days = (date.today() - date.fromisoformat(str(generated_at)[:10])).days
    except (TypeError, ValueError):
        age_days = None
    return {
        "snapshot_stale": not _artifact_is_fresh(generated_at),
        "snapshot_as_of": str(generated_at or "")[:10],
        "snapshot_age_days": age_days,
        "ros_retained": store.ros_status == "retained",
        "served_season": context_season(),
        "preseason": store.projection_phase == "preseason_full_season",
        "target_season": store.target_season,
        "hp_season_context": in_house_season_context(),
        "hp_paused": not _inhouse_source_current(),
        "dynasty_vc_season": _dynasty_vc_season(),
    }


@app.context_processor
def _aotc_hold_context():
    return {
        "aotc_hold": AHEAD_OF_THE_CURVE_HOLD,
        "receipts_hold": RECEIPTS_HOLD,
        "scoreboard_hold": SCOREBOARD_HOLD,
    }


def _public_url(path):
    """Absolute public URL for social cards and share wrappers."""
    if not path:
        return PUBLIC_BASE_URL
    if path.startswith(("http://", "https://")):
        return path
    if not path.startswith("/"):
        path = "/" + path
    return PUBLIC_BASE_URL + path


def _browser_direct_partial_request() -> bool:
    return (
        request.headers.get("HX-Request") != "true"
        and "text/html" in request.headers.get("Accept", "")
    )


def _redirect_home(args) -> object:
    query = urlencode(args, doseq=True)
    return redirect("/" + (f"?{query}" if query else ""))


_BOARD_PATHS = {"dd_dynasty": "/dynasty", "prospects": "/prospects"}
_REDRAFT_LINK_FIELDS = {"cats", "pcats", "rules", "source", "display", "split_rp", "hit_slots",
                       "pit_slots", "teams", "budget", "pool", "position", "search"}
_BOARD_LINK_FIELDS = _REDRAFT_LINK_FIELDS | {"forecast", "roster", "pslots", "rank_by", "preset", "format", "limit",
                                            "callups", "fit_cats"}


def _dynasty_board_args(args):
    """Normalize the former five-way pool before filtering or building a board URL."""
    if "pool" not in args and "universe" not in args:
        return args
    args = args.copy()
    pool = args.get("pool", "")
    universe = args.get("universe", "")
    if pool in ("prospect", "mlb"):
        pool, universe = "", pool
    args["pool"] = pool if pool in ("hitter", "pitcher") else ""
    args["universe"] = universe if universe in ("prospect", "mlb") else ""
    return args


def _board_link_params(args, mode=None):
    if mode == "dd_dynasty":
        args = _dynasty_board_args(args)
    values = args.to_dict(flat=False) if hasattr(args, "getlist") else args
    return {key: value for key, value in values.items()
            if key in _BOARD_LINK_FIELDS or key in _PNG_CACHE_PREFIXED_KEYS
            or (key == "universe" and mode == "dd_dynasty")}


def _board_url(mode, args):
    params = _board_link_params(args, mode)
    if mode in ("points", "roto"):
        params["mode"] = mode
    query = urlencode(params, doseq=True)
    return _BOARD_PATHS.get(mode, "/redraft") + ("?" + query if query else "")


def _home_board_mode(args):
    if "mode" in args:
        return args["mode"]
    if any(key in args for key in ("preset", "pslots", "roster", "universe")) or args.get("pool") in ("prospect", "mlb"):
        return "dd_dynasty"
    # Old redraft bookmarks often omitted the default categories mode.
    if any(k in _REDRAFT_LINK_FIELDS or k in _PNG_CACHE_PREFIXED_KEYS for k in args):
        return "categories"
    return "dd_dynasty"


# Per-category projected-stat formatting for the rankings columns.
_RATE_3DP = {"AVG", "OBP", "SLG", "OPS"}            # .280
_RATE_2DP = {"ERA", "WHIP", "K_BB", "K_9", "BB_9"}  # 3.24
_DECIMAL_1 = {"IP"}                                  # 182.1

_MONTH_NAMES = (
    "JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE",
    "JULY", "AUGUST", "SEPTEMBER", "OCTOBER", "NOVEMBER", "DECEMBER",
)


def _paste_brand_mark(img, x, y, size=58):
    """Use the seven-stitch cut for the mark beside the wordmark."""
    from PIL import Image

    with Image.open(Path(__file__).parent / "static/brand/stitched-v-48.png") as master:
        mark = master.resize((size, size), Image.Resampling.LANCZOS)
    img.paste(mark, (x, y), mark)


def _editorial_date(value, *, short=False):
    """Format feed dates for share graphics."""
    date_text = (value or "")[:10]
    try:
        month = int(date_text[5:7])
        day = int(date_text[8:10])
    except (TypeError, ValueError):
        return date_text
    if 1 <= month <= 12 and len(date_text) >= 10:
        name = _MONTH_NAMES[month - 1]
        return f"{name[:3].title() if short else name} {day}, {date_text[:4]}"
    return date_text


# External boards stay initials-only on public surfaces (Alex ruling 7/3):
# single-rank citation is defensible, but two of the five sources are paid
# products and naming them advertises competitors on our own cards.
app.jinja_env.globals["exceptionally_young_for_level"] = (
    prospect_percentiles.exceptionally_young_for_level
)


@app.template_filter("format_stat")
def format_stat(value, cat_id):
    """Format a projected stat for display, keyed by category id."""
    if value is None:
        return "—"  # em dash
    if cat_id in _RATE_3DP:
        s = f"{value:.3f}"
        return s.replace("0.", ".", 1) if s.startswith(("0.", "-0.")) else s
    if cat_id in _RATE_2DP:
        return f"{value:.2f}"
    if cat_id in _DECIMAL_1:
        return f"{value:.1f}"
    return f"{value:.0f}"


@app.template_filter("humanize_since")
def humanize_since(value):
    """Relative freshness, e.g. 'just now' / '8h ago' / 'yesterday' / '3 days ago'."""
    if not value:
        return ""
    from datetime import datetime, timezone
    try:
        ts = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return ""
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    secs = (datetime.now(timezone.utc) - ts).total_seconds()
    if secs < 3600:
        return "just now"
    if secs < 86400:
        return f"{int(secs // 3600)}h ago"
    days = int(secs // 86400)
    return "yesterday" if days == 1 else f"{days} days ago"

# Projection sources. Steamer (season outlook) is the default; ValuCast H+P is the
# opt-in combined in-house source. App only LOADS committed runs — no runtime model.
DATA_PATH = Path(__file__).parent / "data" / "projections" / "current.json"
VALUCAST_HP_PATH = (
    Path(__file__).parent / "projections" / "runs" / "valucast_hp_2026_v2" / "projections.json"
)
MLB_AVAILABILITY_PATH = Path(__file__).parent / "data" / "models" / "valucast_mlb_availability.json"
CATALOG = ProjectionCatalog(
    {"steamer": str(DATA_PATH), "valucast": str(VALUCAST_HP_PATH)}, default="steamer")
store = CATALOG.store_for("steamer")   # module-level default (kept for existing imports)

# A full-season forecast used for Dynasty display, independent of the valuation sources.
DYNASTY_VC_PATH = Path(__file__).parent / "projections/runs/valucast_hp_2027_preseason/projections.json"


def _dynasty_vc_season():
    if store.target_season == 2027 and store.projection_phase == "preseason_full_season":
        return store.target_season
    return None


@lru_cache(maxsize=1)
def _dynasty_vc_by_id():
    with DYNASTY_VC_PATH.open(encoding="utf-8") as forecast:
        lines = {entry["id"]: PlayerProjection.from_dict(entry) for entry in json.load(forecast)}
    # Layer the club forecasts over the previous display file, never over the pricing store.
    lines.update(club_projections.snapshot()[1])
    lines = club_projections.apply_workloads(lines, os.environ.get("VC_HP_WORKLOADS"))
    return club_projections.add_callup_scenarios(lines, os.environ.get("VC_HP_CALLUPS"))

def _forecast_choice(args):
    return "hp" if args.get("forecast") == "hp" and _dynasty_vc_season() else "steamer"


def _card_forecast_choice(args):
    # Both is a card comparison, never a board sort or a valuation source.
    if args.get("forecast") == "both" and _dynasty_vc_season():
        return "both"
    return _forecast_choice(args)


def _hp_line(mlbam, role):
    suffix = "P" if role in ("pitcher", "pitching") else "H"
    if not mlbam:
        return None
    return _dynasty_vc_by_id().get(f"mlbam_{mlbam}_{suffix}")


@app.template_global()
def hp_tag(mlbam, role):
    return club_projections.display_note(_hp_line(mlbam, role))[0]


@app.template_global()
def forecast_note(mlbam, role):
    return club_projections.display_note(_hp_line(mlbam, role))[1]


@lru_cache(maxsize=1)
def _steamer_index(provider):
    """Do not guess by name or use one side of a two-way player for the other."""
    index = {}
    for player in provider.get_all():
        pid = _mlbam_id(player)
        if pid:
            key = pid, _watch_role_for_pool(player.pool)
            index[key] = player if key not in index else None
    return index


def _steamer_match(pid, role):
    if pid and _dynasty_vc_season():
        return _steamer_index(store).get((str(pid), role))
    return None


def _outlook_directory():
    reader = app.jinja_env.globals.get("career_outlook")
    if not reader or not dd_store.is_available:
        return {}
    scout = app.extensions.get("public_scout")
    return reader.outside_board(dd_store.get_all(), scout.by_id if scout else ())


@app.template_global()
def outlook_matches(search, pool, position, universe):
    """Separate links only. No extra rows enter board sorting, exports or pricing."""
    def normalized(s):
        return re.sub(r"[^a-z0-9]", "", fold_search(s))
    query = normalized(search)
    if not query or universe not in ("", "mlb"):
        return []
    matches = []
    for card in _outlook_directory().values():
        if pool and pool != card["role"]:
            continue
        if query not in normalized(card["name"]) and query != card["mlbam_id"]:
            continue
        if position:
            projection = _steamer_match(card["mlbam_id"], card["role"])
            if not projection or position not in projection.positions:
                continue
        matches.append(card)
    return sorted(matches, key=lambda card: fold_search(card["name"]))


def _outlook_only_card(player_id):
    reader = app.jinja_env.globals.get("career_outlook")
    if not re.fullmatch(r"vc_mlb_[0-9]+_(hitter|pitcher)", player_id):
        abort(404)
    if not reader:
        if app.config.get("outlook_index"):
            return _outlook_unavailable()
        abort(404)
    card = _outlook_directory().get(player_id)
    if not card:
        abort(404)
    pid, role = card["mlbam_id"], card["role"]
    outlook = reader(pid, role)
    if not outlook:
        abort(404)
    season = _dynasty_vc_season()
    hp = _hp_line(pid, role) if season else None
    source = _steamer_match(pid, role)
    side, unit = ("pitching", "IP") if role == "pitcher" else ("hitting", "PA")
    return render_template(
        "outlook_only.html", row=card, mode="dd_dynasty", horizon="dynasty",
        outlook=outlook, forecast_only=True, vc_forecast_season=season,
        vc_forecast_split={side: hp.stats} if hp else {},
        workload=source.stats.get(unit) if source else None, unit=unit,
        relief=bool(source and source.pool.value == "reliever"),
        earlier=bool(hp and not hp.metadata.get("chart_source")),
        split_note=hp.metadata.get("role_split") if hp else None,
        starts=hp.stats.get("GS") if hp else None,
        earlier_starter=bool(hp and hp.pool.value == "starter"),
    )


def _season_forecasts(pid, roles, season, *, active_split=None):
    """The pricing source and both display choices have independent lifetimes."""
    if season != 2027 or season != _dynasty_vc_season():
        return None
    pair = {"steamer": {}, "valucast": {}}
    for role in roles:
        side = {"hitter": "hitting", "pitcher": "pitching"}[role]
        if active_split is not None:
            # Use the selected Steamer player's own ID even when the crosswalk is ambiguous.
            if active_split.get(side):
                pair["steamer"][side] = active_split[side]
        elif match := _steamer_match(pid, role):
            pair["steamer"][side] = match.stats
        if hp := _hp_line(pid, role):
            pair["valucast"][side] = hp.stats
    return pair if any(pair.values()) else None


app.config["SCOUT_SEASON_FORECASTS"] = _season_forecasts


@app.get("/clubs")
def clubs():
    teams = club_projections.snapshot()[0]
    code = request.args.get("club", "SEA").upper()
    if code not in teams:
        abort(404)
    club = club_projections.club_view(
        code, _steamer_match, lambda pid: url_for("player_detail", player_id=pid, mode="categories"),
    )
    return render_template("clubs.html", clubs_data={code: club}, mode="clubs", horizon="clubs",
                           club_names={k: v["name"] for k, v in teams.items()}, methodology_page=True)




def _dynasty_vc_projections(row):
    if not row.mlbam_id or _dynasty_vc_season() is None:
        return []
    suffixes = {"two_way": ("H", "P"), "hitter": ("H",), "pitcher": ("P",)}.get(getattr(row, "role", None), ())
    return [line for suffix in suffixes
            if (line := _hp_line(row.mlbam_id, "pitcher" if suffix == "P" else "hitter"))]

# Committed Statcast percentile snapshot (Baseball Savant) for player cards.
# Missing artifact -> cards simply render without the percentile section.
statcast = StatcastStore()

# Committed plate-discipline snapshot (MLB StatsAPI play-by-play) for prospect cards.
# Observe-only display context; missing artifact -> no plate-discipline section.
pitch_discipline_store = PitchDisciplineStore()

# Committed AAA-Statcast snapshot (Baseball Savant) for prospect cards. Pitch shape for
# pitchers, contact quality for hitters -- MEASURED (no est. tag), AAA only. A parallel
# labeled source alongside pitch_discipline (which ESTIMATES zone at AAA): this one
# measures it. Observe-only; missing artifact -> no AAA-Statcast section.
aaa_statcast_store = AaaStatcastStore()
level_tracking_store = LevelTracking(os.environ.get("VC_LEVEL_TRACKING"), context_season())

# Committed FanGraphs FV + tool-grade snapshot (The Board) for player cards.
# Display-only scouting reference; never feeds rank/value/score (independence).

_PITCHER_POOLS = (PlayerPool.PITCHER, PlayerPool.STARTER, PlayerPool.RELIEVER)
REDRAFT_PITCHER_ANCHOR = 0.92  # demote the pitcher tier on the redraft board, mirroring dynasty's PITCHER_PRODUCTION_ANCHOR


def _card_extras(name, pool, metadata):
    """Statcast percentile groups + outbound links for a player card."""
    mlbam_id = (metadata or {}).get("mlbam_id")
    fangraphs_id = (metadata or {}).get("fangraphs_id")
    return {
        "statcast_groups": statcast.display_groups(
            mlbam_id, prefer_pitching=pool in _PITCHER_POOLS),
        "statcast_asof": statcast.as_of,
        "player_links": build_player_links(
            name, mlbam_id=mlbam_id, fangraphs_id=fangraphs_id),
    }


class SourceError(Exception):
    """Raised when a requested ?source= is unknown or its run is unavailable."""


def _active_store(source):
    """Resolve a request's projection source. None/empty/'steamer' -> default store.
    Unknown source or a single-pool/missing valucast run -> SourceError (clean 400);
    never a silent fallback."""
    if not source or source == "steamer":
        return store
    try:
        s = CATALOG.store_for(source)
    except (KeyError, FileNotFoundError):
        raise SourceError(source)
    if source == "valucast":
        pools = {p.pool.value for p in s.get_all()}
        if "hitter" not in pools or not ({"starter", "reliever", "pitcher"} & pools):
            raise SourceError(source)
    return s


def _inhouse_source_current():
    """True when the in-house run is for the season the board serves. Otherwise the run
    is a leftover (what is still to come in a season that is over) and the redraft board
    pauses the opt-in source. Reads the season context the rest of the site labels with."""
    # ponytail: after the target season's regular season ends and before the next flip, a rest-of-season
    # run is a leftover again; scraper/season.py has no helper to tell, so this does not pause then.
    season = in_house_season_context()
    return season["in_house_season"] == season["target_season"]


def _effective_source(source):
    """The source a request is served from: 'valucast' becomes the default (Steamer)
    while the in-house source is paused; anything else passes through unchanged."""
    return "" if source == "valucast" and not _inhouse_source_current() else source


@app.errorhandler(SourceError)
def _handle_source_error(_e):
    return "<div class='error'>Unknown or unavailable projection source.</div>", 400


@app.errorhandler(404)
def _handle_not_found(_e):
    return render_template(
        "error.html", code=404,
        message="That page doesn't exist — the boards live on the home page."), 404


@app.errorhandler(500)
def _handle_server_error(_e):
    return render_template(
        "error.html", code=500,
        message="Something broke on our end. Try again in a minute."), 500


@app.errorhandler(503)
def _handle_unavailable(error):
    if request.headers.get("HX-Request") == "true":
        return f'<div class="notice" role="alert">{escape(error.description)}</div>', 503
    return render_template("error.html", code=503, message=error.description), 503


@app.route("/robots.txt")
def robots_txt():
    if traffic_monitor is not None and traffic_monitor.robots_policy:
        return traffic_monitor.robots_policy, 200, {
            "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-cache",
        }
    return app.send_static_file("robots.txt")


@app.route("/favicon.ico")
def favicon():
    return app.send_static_file("favicon.ico")


# Engine with volume adjustment
engine = ValuationEngine(post_processors=[VolumeMultiplier()])

# Playing-time floor: drop low-sample filler before valuation so category
# baselines are computed from real players only. VolumeMultiplier still
# discounts the partial-season players that survive these floors.
MIN_HITTER_PA = 100
MIN_SP_IP = 40
MIN_RP_IP = 20

_UNAVAILABLE_STATUS_RE = re.compile(r"(?:^|_)(?:injur\w*|il\d*|rehab\w*)(?:_|$)")


def _is_unavailable_status(raw):
    return bool(_UNAVAILABLE_STATUS_RE.search(_enum_key(raw)))

_INELIGIBLE_PLAYERS_PATH = Path(__file__).parent / "data" / "manual" / "ineligible_players.json"


@lru_cache(maxsize=1)
def _ineligible_mlbam_ids():
    """Players editorially removed from every served board (restricted list,
    bans). The availability feeds carry no roster/IL status for them -- no
    active roster, no IL stint -- so nothing upstream excludes them and their
    stale projections keep generating value. Manual by design: rare,
    judgment-call events. Fail-soft: unreadable file = empty set, never a 500."""
    from web.board_eligibility import read_ineligible_ids

    return read_ineligible_ids(_INELIGIBLE_PLAYERS_PATH)


@lru_cache(maxsize=1)
def _mlb_availability_by_id():
    if not MLB_AVAILABILITY_PATH.exists():
        return {}
    try:
        payload = json.loads(MLB_AVAILABILITY_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    out = {}
    for row in payload.get("profiles") or []:
        mlbam_id = row.get("mlbam_id")
        if mlbam_id in (None, ""):
            continue
        out[str(mlbam_id)] = row
    return out


def _has_current_actual_stats(player):
    return bool((player.metadata or {}).get("stats_actual"))


def _mlbam_id(player):
    value = (player.metadata or {}).get("mlbam_id")
    if value in (None, ""):
        return None
    return str(value)


def _is_live_redraft_projection(player):
    """Projection-only rows on IL/rehab should not become live redraft cards."""
    if _has_current_actual_stats(player):
        return True
    mlbam_id = _mlbam_id(player)
    if not mlbam_id:
        return True
    profile = _mlb_availability_by_id().get(mlbam_id) or {}
    # A hold keeps a value discount on an activated player; it never removes them from the board.
    if profile.get("offseason_hold") is True:
        return True
    return not any(
        _is_unavailable_status(profile.get(key))
        for key in ("status", "availability_status")
    )


def _offseason_hold_note(player):
    mlbam_id = str(getattr(player, "mlbam_id", None) or _mlbam_id(player) or "")
    profile = _mlb_availability_by_id().get(mlbam_id) or {}
    return profile.get("hold_note") if profile.get("offseason_hold") is True else None


def _valuation_players(always_keep=None, active_store=None):
    """Engine input: all projections minus sub-threshold filler.

    `always_keep` is a set of player ids (display id, suffixed id, or base_id)
    that are retained regardless of playing time, with two-way siblings joined
    on shared base_id inside filter_by_playing_time. `active_store` defaults to the
    module Steamer store (so existing callers/imports are unchanged).
    """
    players = filter_by_playing_time(
        (active_store or store).get_all(),
        hitter_pa=MIN_HITTER_PA,
        sp_ip=MIN_SP_IP,
        rp_ip=MIN_RP_IP,
        always_keep=always_keep or frozenset(),
    )
    ineligible = _ineligible_mlbam_ids()
    return [
        player for player in players
        if _is_live_redraft_projection(player) and _mlbam_id(player) not in ineligible
    ]


PUBLIC_SNAPSHOT_PATH = Path(os.environ.get(
    "VALUCAST_PUBLIC_SNAPSHOT_PATH",
    str(Path(__file__).parent / "data" / "public" / "public_dynasty_snapshot.json"),
))
VALUCAST_BUYS_PATH = Path(os.environ.get(
    "VALUCAST_BUYS_PATH",
    str(Path(__file__).parent / "data" / "models" / "valucast_prospect_buys.json"),
))
VALUCAST_MOVERS_PATH = Path(os.environ.get(
    "VALUCAST_MOVERS_PATH",
    str(Path(__file__).parent / "data" / "models" / "valucast_prospect_movers.json"),
))
VALUCAST_RECEIPTS_PATH = Path(os.environ.get(
    "VALUCAST_RECEIPTS_PATH",
    str(Path(__file__).parent / "data" / "models" / "valucast_call_up_receipts.json"),
))
PROSPECT_COMPS_PATH = Path(
    Path(__file__).parent / "data" / "models" / "valucast_prospect_comps.json"
)
CONSENSUS_GAP_PATH = Path(
    Path(__file__).parent / "data" / "models" / "valucast_consensus_gap.json"
)
GAPS_CLAIM_LEDGER_PATH = Path(
    Path(__file__).parent / "data" / "models" / "valucast_gaps_claim_ledger.json"
)


def _native_prospect_movers_strip(limit: int = 8, path: Path = VALUCAST_MOVERS_PATH) -> list[dict]:
    """Inline movers strip from the ValuCast-native movers board (no DD data).

    Reads the denoised valucast_prospect_movers.json and surfaces the biggest
    score moves (risers + fallers), so the strip carries zero DD-sourced fields.
    """
    data = _load_artifact(Path(path))
    if not isinstance(data, dict):
        return []
    strip = []
    for row in (data.get("rising") or []) + (data.get("cooling") or []):
        delta = row.get("score_delta")
        if not isinstance(delta, (int, float)) or not row.get("name"):
            continue
        strip.append({
            "id": row.get("player_id") or row.get("id"),
            "name": row.get("name"),
            "change": int(round(delta)),
        })
    strip.sort(key=lambda m: (-abs(m["change"]), m["name"]))
    return strip[:limit]


from web import scout_org_share, scout_release, scout_rehearsal_views as scout_views, site_discovery

SCOUT_MANIFEST = scout_release.selected_manifest(
    scout_release.SELECTOR, scout_release.RELEASE_DIR, legacy_path=PUBLIC_SNAPSHOT_PATH)
public_snapshot_store = PublicSnapshotStore(
    scout_release.RELEASE_DIR / "public_dynasty_snapshot.json" if SCOUT_MANIFEST else PUBLIC_SNAPSHOT_PATH,
    prospect_org=Path(__file__).parent / "data" / "prospects" / "raw" / "prospect_current_org.json")
if SCOUT_MANIFEST and not public_snapshot_store.ready_for_live_consumers:
    raise ValueError("The selected Scout dynasty snapshot has not passed publication checks")


def _outlook_unavailable():
    return ("Career Outlook is temporarily unavailable. Please try again shortly.",
            503, {"Retry-After": "30", "Cache-Control": "no-store"})


def outlook_index():
    import json
    from flask import render_template
    reader = app.jinja_env.globals.get('career_outlook')
    if not reader:
        return _outlook_unavailable()
    reader.reload()
    extra = _outlook_directory()
    board = {(str(row.mlbam_id), row.role): row.id for row in dd_store.get_all()}
    rows = {}
    with reader.lock:
        for k, profile in reader.profiles.items():
            role = 'pitcher' if k[0] == 'p' else 'hitter'
            pid = k[1:]
            rid = board.get((pid, role)) or board.get((pid, 'two_way'))
            if not rid:
                rid = 'vc_mlb_' + pid + '_' + role
                if rid not in extra:
                    continue
            row = rows.setdefault(rid, dict(
                id=rid, role="two_way" if (pid, "two_way") in board else role,
                keys=[], team=profile["org"] or profile["exit"],
                label=reader.team_label(profile), name=profile["name"], only=rid in extra,
            ))
            row['keys'].append(k)
        stamp = reader.checked
        stale = reader.stale
    return render_template('outlook_index_private.html', records=sorted(rows.values(), key=lambda x: fold_search(x['name'])), total=len(extra), stamp=stamp, stale=stale)

# Register by configuration, never by the outcome of a per-worker file read.
# An unavailable optional package leaves ordinary cards and pricing operational.
if SCOUT_MANIFEST and os.environ.get("VC_CAREER_OUTLOOK_DIR"):
    from web.career_outlook import open_edition
    _outlook_lock = threading.Lock()
    _outlook_retry_after = 0.0
    app.config["outlook_index"] = True
    app.add_url_rule("/career-outlook", view_func=outlook_index)

    def _ensure_outlook():
        global _outlook_retry_after
        if "career_outlook" in app.jinja_env.globals:
            return
        with _outlook_lock:
            if "career_outlook" in app.jinja_env.globals or time.monotonic() < _outlook_retry_after:
                return
            try:
                reader = open_edition(
                    os.environ["VC_CAREER_OUTLOOK_DIR"], Path(__file__).resolve().parent,
                    SCOUT_MANIFEST, os.environ.get("VC_CAREER_OUTLOOK_ROSTER"),
                )
            except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError):
                _outlook_retry_after = time.monotonic() + 30
                app.logger.exception("Career Outlook unavailable. Retrying after 30 seconds.")
            else:
                app.jinja_env.globals["career_outlook"] = reader

    _ensure_outlook()

    @app.before_request
    def _retry_outlook():
        if request.endpoint in ("outlook_index", "player_detail", "rankings", "index"):
            _ensure_outlook()


valucast_buy_store = ValuCastBuyStore(VALUCAST_BUYS_PATH)

# Universal prospect profiles for the live settings-aware re-ranking adapter —
# parsed lazily on FIRST USE, not at import: the artifact is ~11MB and workers
# recycle every ~300 requests, so an import-time parse taxed every boot even
# when no prospect re-rank ever ran. Keyed (int(mlbam_id), role) -> profile,
# mirroring prospects.forward_shadow._profile_index. If the artifact is
# missing/empty the feature degrades to unavailable and the board still serves
# its default order (every path returns 200).
UNIVERSAL_PROSPECT_MODEL_PATH = Path(os.environ.get(
    "VALUCAST_UNIVERSAL_PROSPECT_MODEL_PATH",
    str(Path(__file__).parent / "data" / "models" / "valucast_universal_prospect_model.json"),
))


def _load_universal_prospect_profiles(path):
    """Return ((mlbam_id:int, role) -> profile, available:bool)."""
    try:
        snapshot = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, False
    index = {}
    for profile in snapshot.get("profiles") or []:
        mlbam_id = profile.get("mlbam_id")
        role = profile.get("role")
        if not isinstance(mlbam_id, int) or role not in {"hitter", "pitcher"}:
            continue
        index.setdefault((mlbam_id, role), profile)
    return index, bool(index)


@lru_cache(maxsize=1)
def _universal_prospect_profiles_cached():
    """One-time lazy parse of the universal model (thread-safe: worst case
    under --threads 4 is a duplicate parse, never a torn read)."""
    return _load_universal_prospect_profiles(UNIVERSAL_PROSPECT_MODEL_PATH)


# Availability gate = a cheap existence stat, so routes can branch without
# triggering the 11MB parse. (A present-but-corrupt artifact now parses to an
# empty index on first use instead of flipping this flag at import — the
# adapter path degrades the same way: no re-rank, still 200.)
_UNIVERSAL_PROSPECT_AVAILABLE = UNIVERSAL_PROSPECT_MODEL_PATH.exists()
# Null-object served when no ValuCast snapshot is usable: is_available is False, so
# routes fall through to their existing "unavailable" handling. DD is NEVER served as
# a valuation source — only a ready or stale-but-valid ValuCast snapshot, else this.
_UNAVAILABLE_DYNASTY_STORE = PublicSnapshotStore(
    PUBLIC_SNAPSHOT_PATH.parent / "__no_such_snapshot__.json"
)
# ponytail: 7d is a taste dial — the daily build means older than this signals a
# broken pipeline, so go unavailable rather than serve very stale values.
MAX_SNAPSHOT_STALE_DAYS = 7


def _within_stale_window(generated_at, max_days=MAX_SNAPSHOT_STALE_DAYS):
    try:
        gen = date.fromisoformat(str(generated_at)[:10])
    except (TypeError, ValueError):
        return False
    return (date.today() - gen).days <= max_days


def _select_dynasty_store(snapshot_candidate, use_public_snapshot=None):
    """Serve a ready ValuCast snapshot, else a stale-but-valid one (labeled), else an
    explicit unavailable state. DD is never returned as a valuation fallback."""
    enabled = (
        os.environ.get("VALUCAST_USE_PUBLIC_SNAPSHOT", "1") == "1"
        if use_public_snapshot is None
        else bool(use_public_snapshot)
    )
    if enabled and snapshot_candidate.is_available:
        generated_at = getattr(snapshot_candidate, "generated_at", None)
        if snapshot_candidate.dynasty_ready:
            # "Ready" is a flag BAKED INTO the snapshot at build time — it says
            # nothing about age. Without the window check here, a silently-broken
            # refresh serves week-old values labeled current with no banner
            # (7/2 audit). A ready snapshot past the window still serves (it
            # passed validation once) but wears the stale label.
            if _within_stale_window(generated_at):
                return snapshot_candidate, "valucast_public_snapshot"
            return snapshot_candidate, "valucast_public_snapshot_stale"
        if _within_stale_window(generated_at):
            return snapshot_candidate, "valucast_public_snapshot_stale"
    return _UNAVAILABLE_DYNASTY_STORE, "unavailable"


def _select_buy_source(
    buy_candidate,
    *,
    use_valucast_buys=None,
    public_snapshot_active=None,
):
    if AHEAD_OF_THE_CURVE_HOLD:
        return _UNAVAILABLE_DYNASTY_STORE, "unavailable"
    enabled = (
        os.environ.get("VALUCAST_USE_VALUCAST_BUYS", "1") == "1"
        if use_valucast_buys is None
        else bool(use_valucast_buys)
    )
    snapshot_active = (
        dynasty_data_source == "valucast_public_snapshot"
        if public_snapshot_active is None
        else bool(public_snapshot_active)
    )
    if (
        enabled
        and snapshot_active
        and buy_candidate.is_available
        and buy_candidate.ready_for_live_consumers
    ):
        return buy_candidate, "valucast_buys"
    # Never fall back to DD-derived buys — unavailable instead.
    return _UNAVAILABLE_DYNASTY_STORE, "unavailable"


def _buy_source_copy(source: str) -> dict[str, str]:
    if source == "valucast_buys":
        return {
            "label": "ValuCast buy signal",
            "note": "Ranks prospects by model strength, momentum, buy window, and runway.",
            "formula": "buy score = model strength + momentum + buy window + runway",
        }
    return {
        "label": "Prospect buy signal",
        "note": "Ranks prospects by signal strength, recent movement, and runway.",
        "formula": "buy score = momentum + breakout + market gap + runway",
    }


def _buy_spark_label(spark: dict | None) -> str:
    if not spark:
        return ""
    try:
        delta = float(spark.get("delta") or 0.0)
    except (TypeError, ValueError):
        return ""
    direction = "UP" if delta > 0 else ("DOWN" if delta < 0 else "FLAT")
    try:
        first = date.fromisoformat(str(spark.get("first_date")))
        last = date.fromisoformat(str(spark.get("last_date")))
        days = max((last - first).days, 1)
    except (TypeError, ValueError):
        days = None
    if direction == "FLAT":
        return f"FLAT OVER {days}D" if days else "FLAT"
    suffix = f" OVER {days}D" if days else ""
    return f"{direction} {delta:+.1f}{suffix}"


def _value_momentum_label(row, *, for_chart=False, preset=None) -> str:
    history = chart_value_history(row, preset) if for_chart else movement_value_history(row)
    return _buy_spark_label(build_spark(history))


dd_store, dynasty_data_source = _select_dynasty_store(public_snapshot_store)


def _card_rates(row):
    return _display_row(row, app.config.get("PROSPECT_DISPLAY_COUNTS", {}))


def _card_percentiles(row):
    # Legacy rows lack a verified side, so keep them with their unadjusted peers.
    pool = display_prospect_pool if getattr(row, "role", None) in ("pitcher", "hitter") else prospect_pool
    return prospect_percentiles.card_percentiles(pool, row)


app.config["SCOUT_DISPLAY_ROW"] = _card_rates
rank_history_store = RankHistoryStore(withheld_ids=(
    row.mlbam_id for row in dd_store.get_all()
    if (getattr(row, "context", None) or {}).get("stale_scout_sample_season")
))


def _scout_outside_median(pid, role):
    """Use only ranks on the player-role row in the dated public snapshot."""
    native = _dynasty_snapshot_identity_index(public_snapshot_store).get((str(pid), role))
    rank, count = None, None
    national_both = False
    if native is not None and native.role == role:
        rank, count = _card_consensus(native, None)
        if native.context.get("national_baseball_lists_verified") is True:
            ranks = native.public_source_ranks
            pipeline, fg = ranks.get("pipeline"), ranks.get("fg_ord")
            national_both = type(pipeline) is int and 1 <= pipeline <= 100 and type(fg) is int and fg > 0
    day = (public_snapshot_store.generated_at or "")[:10]
    try:
        snapshot_date = date.fromisoformat(day).isoformat()
    except ValueError:
        snapshot_date = None
    return {"rank": rank, "count": count, "date": snapshot_date, "national_both": national_both}


def _scout_pitching_line(pid, season):
    """Use the existing single-level record when there is no combined pitching line."""
    rows = [r for r in MILB_SEASON_STATS_BY_MLBAM.get(str(pid), ())
            if r.get("role") == "pitcher" and str(r.get("season")) == str(season)]
    if len(rows) == 1:
        row = rows[0]
        return {**row, "levels": [row.get("level")], "ip": row.get("innings_pitched")}
    return None


def _scout_player_report(native, *, debut=None):
    if native is None or not native.is_prospect:
        return None
    line = prospect_percentiles.scouting_line(native, prospect_pool)
    if not line:
        return None
    source, text = line
    if prospect_percentiles.card_line(native).line:
        report = reviewed_entry(native)
        written = current_prospect_writeup(report, native, prospect_pool, debut=debut)
        if not written:
            report = _scouting_entry(native)
            written = current_prospect_writeup(report, native, prospect_pool, debut=debut)
        if written:
            day = _editorial_date(report["report_llm"]["written_at"], short=True)
            return {"source": f"{source} · AI summary written {day}", "text": written}
    return {"source": f"{source} · Playing record", "text": text}


def _scout_debut_note(pid, role, year):
    from web.scout_debut import debut_note
    return debut_note(pid, role, year, _appearance_ids().get(str(pid)), store, context_season())


def _scout_card_measurements(pid, role):
    group_label = {"hitter": "Batting", "pitcher": "Pitching"}.get(role)
    groups = statcast.display_groups(pid) if group_label else ()
    return {
        "statcast_groups": [group for group in groups if group["label"] == group_label],
        "statcast_asof": statcast.as_of,
        "plate_discipline": pitch_discipline_store.groups_for(pid) if role == "hitter" else [],
        "level_tracking": level_tracking_store.for_card(pid, role),
        "aaa_pitch_shape": aaa_statcast_store.pitch_shape_for(pid) if role == "pitcher" else {},
        "aaa_contact_quality": aaa_statcast_store.contact_quality_for(pid) if role == "hitter" else {},
    }


if SCOUT_MANIFEST:
    from web.scout_prior_seasons import for_card as prior_milb_seasons
    from web.track_record import card_record

    app.config["SCOUT_CARD_RECORD"] = card_record
    app.config["SCOUT_PRIOR_MILB_SEASONS"] = prior_milb_seasons
    app.config["SCOUT_DEBUTED_IDS"] = lambda: _debuted_prospect_ids()
    app.config["SCOUT_CURRENT_ORGS"] = public_snapshot_store.scout_current_orgs
    app.config["SCOUT_PUBLICATION"] = lambda: (_prospect_publication_status(), _prospect_gate_notice())
    app.config["SCOUT_FACT_SOURCES"] = lambda: (
        _dynasty_snapshot_identity_index(),
        (_load_artifact(_ACTIVE_ROSTER_PULSE_PATH) or {}).get("by_identity") or {},
    )
    app.config["SCOUT_CARD_MEASUREMENTS"] = _scout_card_measurements
    app.config["SCOUT_PLAYER_REPORT"] = _scout_player_report
    app.config["SCOUT_DEBUT_NOTE"] = _scout_debut_note
    app.config["SCOUT_OUTSIDE_MEDIAN"] = _scout_outside_median
    app.config["SCOUT_PITCHING_LINE"] = _scout_pitching_line
    rank_history_store = scout_release.register(app, SCOUT_MANIFEST, scout_release.RELEASE_DIR)

# Only published snapshot rows and the default public Redraft store are eligible.
site_discovery.register(app, public_snapshot_store if dd_store is public_snapshot_store else None, store)

_DYNASTY_SNAPSHOT_IDENTITY_INDEX_CACHE = {}


def _dynasty_snapshot_identity_index(snapshot_store=None):
    snapshot_store = snapshot_store or dd_store
    if not getattr(snapshot_store, "is_available", False):
        return {}
    rows = snapshot_store.get_all()
    signature = (
        id(snapshot_store),
        getattr(snapshot_store, "generated_at", None),
        len(rows),
    )
    cached = _DYNASTY_SNAPSHOT_IDENTITY_INDEX_CACHE.get(signature)
    if cached is not None:
        return cached

    index = {}
    for row in rows:
        mlbam_id = getattr(row, "mlbam_id", None)
        role = getattr(row, "role", None)
        if mlbam_id in (None, ""):
            continue
        roles = ("hitter", "pitcher") if role == "two_way" else (role,)
        for row_role in roles:
            if row_role in {"hitter", "pitcher"}:
                index.setdefault((str(mlbam_id), row_role), row)
    if len(_DYNASTY_SNAPSHOT_IDENTITY_INDEX_CACHE) > 8:
        _DYNASTY_SNAPSHOT_IDENTITY_INDEX_CACHE.clear()
    _DYNASTY_SNAPSHOT_IDENTITY_INDEX_CACHE[signature] = index
    return index


@lru_cache(maxsize=1)
def _display_rate_pools(snapshot, generated_at):
    from web.card_rate_context import CardRateContext
    return CardRateContext(_dynasty_snapshot_identity_index(snapshot))


@app.template_global()
def card_rate_peers(row, translated=False):
    if not getattr(row, "is_prospect", False):
        return {}
    return _display_rate_pools(dd_store, getattr(dd_store, "generated_at", None)).for_card(row, translated)


def _dynasty_snapshot_row_for(mlbam_id, role):
    if mlbam_id in (None, "") or role not in {"hitter", "pitcher"}:
        return None
    return _dynasty_snapshot_identity_index().get((str(mlbam_id), role))

# Refuse to promote a deploy whose snapshot is MISSING/CORRUPT: the boot failure
# makes the candidate deploy fail health checks so Render keeps the prior healthy
# deploy live. But an AGED-OUT snapshot must NOT raise — prod runs a single worker
# without --preload and recycles at --max-requests, so a wall-clock age-out would
# re-import app.py mid-deploy and crash-loop the LIVE site into a 503 (7/2 audit).
# Aged-out serves the explicit unavailable state instead. DD is never a fallback.
if (
    os.environ.get("VALUCAST_USE_PUBLIC_SNAPSHOT", "1") == "1"
    and dynasty_data_source == "unavailable"
):
    if not public_snapshot_store.is_available:
        raise RuntimeError(
            "Public snapshot missing or unreadable. Refusing to start so the "
            "prior healthy Render deploy stays live."
        )
    logging.getLogger(__name__).critical(
        "ValuCast snapshot is not ready and aged past the stale window; serving "
        "the explicit unavailable state. The daily refresh has likely been "
        "broken for %s+ days.", MAX_SNAPSHOT_STALE_DAYS,
    )

def _compute_dynasty_dollars(rows, settings, value_of=None):
    """Replacement-adjusted auction dollars for a league shaped by `settings`.

    Rostered pool = top (teams x roster) by dynasty value. Replacement value =
    the value at the cutoff rank. Every rostered player gets a $1 floor; the
    remaining budget is split proportionally to value ABOVE replacement.
    Below the cutoff = $0. Total payout == teams x budget (the league's cash), except the degenerate all-equal-values pool where only the $1 floors are paid.
    """
    value_of = value_of or (lambda r: r.dynasty_value)
    ordered = sorted(rows, key=value_of, reverse=True)
    cutoff = min(settings.roster_cutoff, len(ordered))
    rostered, bench = ordered[:cutoff], ordered[cutoff:]
    dollars = {r.id: 0.0 for r in bench}
    if not rostered:
        return dollars
    replacement = value_of(rostered[-1])
    surplus = {r.id: value_of(r) - replacement for r in rostered}
    total_surplus = sum(surplus.values())
    spendable = settings.total_budget - len(rostered)  # $1 floor reserved each
    for r in rostered:
        share = (surplus[r.id] / total_surplus * spendable) if total_surplus > 0 else 0.0
        dollars[r.id] = round(1.0 + share, 1)
    return dollars


DYNASTY_ELITE_FLOOR = 95.0


def _compute_dynasty_tiers(rows, num_tiers=8, value_of=None):
    """Assign tiers from dynasty value gaps.

    Values >= DYNASTY_ELITE_FLOOR (the 95+ band on the 0-100 dynasty value scale)
    are always tier 1 — elite is an absolute badge, never merged into the tier
    below by the min-3 rule. Gap-based tiering applies below the floor, starting
    at tier 2. The floor is scale-specific: the served snapshot is a 0-100 score
    (value_scale = 0_100_valucast_dynasty_score, max 100); if the snapshot ever
    moves off 0-100 this floor and its liveness test must move with it.
    """
    value_of = value_of or (lambda r: r.dynasty_value)
    if len(rows) < 2:
        return {r.id: 1 for r in rows}
    elite = [r for r in rows if value_of(r) >= DYNASTY_ELITE_FLOOR]
    if not elite:
        return _gap_tiers(rows, num_tiers, value_of=value_of)
    tiers = {r.id: 1 for r in elite}
    rest = [r for r in rows if value_of(r) < DYNASTY_ELITE_FLOOR]
    if rest:
        for pid, t in _gap_tiers(rest, num_tiers - 1, value_of=value_of).items():
            tiers[pid] = t + 1
    return tiers


def _tier_breaks(values, num_tiers=8, min_size=3):
    """Choose largest positive gaps without creating undersized tiers."""
    n = len(values)
    if n < 3:
        min_size = 1
    gaps = sorted(
        ((values[i] - values[i + 1], i) for i in range(n - 1)
         if values[i] - values[i + 1] > 0),
        key=lambda gap: (-gap[0], gap[1]),
    )
    breaks = []
    for _gap, i in gaps:
        if len(breaks) >= num_tiers - 1:
            break
        pos = bisect_left(breaks, i)
        left = breaks[pos - 1] + 1 if pos else 0
        right = breaks[pos] if pos < len(breaks) else n - 1
        if i - left + 1 >= min_size and right - i >= min_size:
            insort(breaks, i)
    return breaks


def _gap_tiers(rows, num_tiers=8, value_of=None):
    """Gap-based tiering; allow smaller tiers only on boards with fewer than three rows."""
    value_of = value_of or (lambda r: r.dynasty_value)
    if len(rows) < 2:
        return {r.id: 1 for r in rows}
    break_indices = set(_tier_breaks([value_of(row) for row in rows], num_tiers))
    tiers = {}
    current_tier = 1
    for i, r in enumerate(rows):
        tiers[r.id] = current_tier
        if i in break_indices:
            current_tier += 1
    return tiers


def _dynasty_tiers_for(rows, settings, value_of=None):
    """Tiers over the rostered pool; below-cutoff rows are lumped into the LAST
    tier (never 0 — the template renders tier badges and 'T0' is nonsense)."""
    value_of = value_of or (lambda r: r.dynasty_value)
    ordered = sorted(rows, key=value_of, reverse=True)
    cutoff = min(settings.roster_cutoff, len(ordered))
    pool, bench = ordered[:cutoff], ordered[cutoff:]
    tiers = _compute_dynasty_tiers(pool, value_of=value_of)
    last = max(tiers.values()) if tiers else 1
    for r in bench:
        tiers[r.id] = last
    return tiers


_DYNASTY_METADATA_CACHE: OrderedDict[tuple, tuple] = OrderedDict()
# settings fields are clamped user input and presets are a fixed vocabulary, but
# the cross product is still user-driven — bound the LRU like the redraft bundle.
_DYNASTY_METADATA_MAX = 16
_DYNASTY_PRESET_RANK_CACHE: OrderedDict[tuple, dict] = OrderedDict()


def _active_value_preset(args):
    raw = args.get("preset")
    enabled = os.environ.get("VALUCAST_DYNASTY_PRESET_VALUE", "1") == "1"
    return raw if enabled and raw in DYNASTY_VALUE_PRESETS else None


def _preset_rank_by_id(preset):
    if not preset:
        return {}
    key = (dd_store.generated_at, preset)
    hit = _DYNASTY_PRESET_RANK_CACHE.get(key)
    if hit is not None:
        return hit
    rows = sort_dynasty_preset_rows(dd_store.get_all(), preset)
    ranks = {row.id: position for position, row in enumerate(rows, 1)}
    _DYNASTY_PRESET_RANK_CACHE[key] = ranks
    while len(_DYNASTY_PRESET_RANK_CACHE) > _DYNASTY_METADATA_MAX:
        try:
            _DYNASTY_PRESET_RANK_CACHE.popitem(last=False)
        except KeyError:
            break
    return ranks


def _dynasty_metadata(settings, preset=None):
    """Dynasty $ and tiers computed on the FULL DD universe shaped by league
    settings, so they don't change when the displayed rows are filtered.

    Memoized per (feed generation, settings, preset): `preset` — not a value_of
    callable — is the cache identity because it fully determines the sort key
    (`row.value_for(preset)` when set, `row.dynasty_value` otherwise), and
    LeagueSettings is a frozen dataclass whose four fields are its whole state.
    A daily refresh restamps `generated_at`, so the key can never serve stale
    rows within a process. Returned dicts are read-only to all consumers."""
    key = (
        dd_store.generated_at,
        (settings.teams, settings.budget, settings.roster, settings.pslots),
        preset,
    )
    hit = _DYNASTY_METADATA_CACHE.get(key)
    if hit is not None:
        return hit
    value_of = (
        (lambda r: r.value_for(preset)) if preset else (lambda r: r.dynasty_value)
    )
    all_rows = dd_store.get_all()
    if preset:
        ranks = _preset_rank_by_id(preset)
        all_rows = sorted(all_rows, key=lambda row: ranks[row.id])
    else:
        all_rows = sorted(all_rows, key=value_of, reverse=True)
    result = (
        _compute_dynasty_dollars(all_rows, settings, value_of=value_of),
        _dynasty_tiers_for(all_rows, settings, value_of=value_of),
    )
    _DYNASTY_METADATA_CACHE[key] = result  # single-reference assign, fully built
    while len(_DYNASTY_METADATA_CACHE) > _DYNASTY_METADATA_MAX:
        try:
            _DYNASTY_METADATA_CACHE.popitem(last=False)
        except KeyError:
            break
    return result


FIT_CATS = ("R", "HR", "RBI", "SB", "AVG", "OBP", "OPS", "SLG", "H", "BB",
            "SO", "TB", "NSB")
FIT_PCATS = ("W", "L", "K", "QS", "SV", "HLD", "SV_HLD", "ERA", "WHIP",
             "K_BB", "IP", "K_9", "BB_9")
FIT_QUERY_ALIASES = {
    "SV+HLD": "SV_HLD",
    "K/BB": "K_BB",
    "K/9": "K_9",
    "BB/9": "BB_9",
}
DYNASTY_DEFAULT_CATS = ("R", "HR", "RBI", "SB", "SO", "AVG", "OPS")
DYNASTY_DEFAULT_PCATS = ("ERA", "WHIP", "K", "SV", "HLD", "K_BB", "QS")
DD_DYNASTY_CATS = ("R", "HR", "RBI", "SB", "AVG", "OPS", "SO")
DD_DYNASTY_PCATS = ("L", "K", "QS", "SV_HLD", "ERA", "WHIP", "K_BB")
DYNASTY_CATEGORY_PRESETS = {
    "7x7": {
        "cats": list(DYNASTY_DEFAULT_CATS),
        "pcats": list(DYNASTY_DEFAULT_PCATS),
    },
    "DD 7x7": {
        "cats": list(DD_DYNASTY_CATS),
        "pcats": list(DD_DYNASTY_PCATS),
    },
    **CATEGORY_PRESETS,
}
# Setup buttons submit category lists, so their captions can use display names.
_CATEGORY_BUTTON_LABELS = {"5x5": "Standard 5×5", "6x6": "6×6 (OBP/QS)"}
_DYNASTY_CATEGORY_BUTTONS = {
    _CATEGORY_BUTTON_LABELS.get(name, name.replace("x", "×")): preset
    for name, preset in DYNASTY_CATEGORY_PRESETS.items()
}
_FIT_STAT_SPACE_FLIP = frozenset({"SO", "ERA", "WHIP", "L", "BB_9"})
BOARD_HITTER_CATS = ("R", "HR", "RBI", "SB", "AVG", "OPS", "SO")
BOARD_PITCHER_CATS = ("K", "QS", "SV", "HLD", "ERA", "WHIP", "K_BB")
# Canonical id -> display label for board column headers (SV_HLD -> SV+HLD).
_CAT_DISPLAY_LABELS = {v: k for k, v in FIT_QUERY_ALIASES.items()}
_DYN_Z_CACHE = {"key": None, "map": {}, "stats": {}}


def _dynasty_z_map():
    return _dynasty_match_maps()[0]


def _dynasty_stats_map():
    """Raw stats from the same matched projections as the Dynasty category-fit scores."""
    return _dynasty_match_maps()[1]


def _listed_position_ranks(players):
    counts, ranks = {}, {}
    for player in players:
        if player.positions:
            primary = player.positions[0]
            counts[primary] = counts.get(primary, 0) + 1
            ranks[player.id] = counts[primary]
    return ranks


def _dynasty_position_ranks(preset_ranks):
    rows = sorted(dd_store.get_all(), key=lambda row: preset_ranks.get(row.id, row.dynasty_rank))
    return _listed_position_ranks(rows)


# ponytail: fixed comparison pool (about a 12-team league with 25-man rosters), so colours do not
# change with league settings; rebuilt per request, cache it if the board ever feels slow.
_TINT_POOL_RANK = 300
_TINT_MIN_PLAYERS = 20
_TINT_DEAD_ZONE = 0.5


def _dynasty_vc_stats(row, role):
    """The displayed forecast and its comparison group: hitter, starter or reliever."""
    for projection in _dynasty_vc_projections(row):
        if _watch_role_for_pool(projection.pool) == role:
            group = role if role == "hitter" else "reliever" if projection.pool == PlayerPool.RELIEVER else "starter"
            return projection.stats, group
    positions = getattr(row, "positions", None) or ()
    return {}, role if role == "hitter" else "reliever" if "RP" in positions and "SP" not in positions else "starter"


def _dynasty_vc_reference(hit, pit):
    """Mean and spread of each displayed forecast among top MLB hitters, starters and relievers."""
    samples = {}
    for row in dd_store.get_all():
        if row.is_prospect or row.dynasty_rank > _TINT_POOL_RANK:
            continue
        role = "hitter" if has_hitter_position(row) else "pitcher"
        stats, group = _dynasty_vc_stats(row, role)
        for cat in hit if role == "hitter" else pit:
            value = stats.get(cat)
            if isinstance(value, (float, int)) and math.isfinite(value):
                samples.setdefault(group, {}).setdefault(cat, []).append(value)
    reference = {}
    for group, categories in samples.items():
        for cat, values in categories.items():
            # A stat almost nobody in the group records (a starter's saves) says nothing: leave it plain.
            if sum(1 for value in values if value) >= _TINT_MIN_PLAYERS and (sd := pstdev(values)) > 0:
                reference.setdefault(group, {})[cat] = (fmean(values), sd)
    return reference


def _dynasty_display_projection(row, role, vc_season, stats, stat_z, reference=None):
    """Only apply category tints when they measure the projection being displayed."""
    if not vc_season:
        return stats, stat_z, None
    stats, group = _dynasty_vc_stats(row, role)
    return stats, _projection_tints(stats, group, reference), group


def _projection_tints(stats, group, reference):
    """Use the displayed line for colour without changing the player's valuation."""
    scores = {}
    for cat, (mean, sd) in (reference or {}).get(group, {}).items():
        value = stats.get(cat)
        if isinstance(value, (int, float)) and math.isfinite(value) and abs(z := (value - mean) / sd) >= _TINT_DEAD_ZONE:
            scores[cat] = z
    return scores


def _dynasty_board_cells(cats, stats, stat_z, group=None):
    cells = []
    for cat in cats:
        # The board's fit payload is in stat space. Undo that conversion to
        # recover the engine's fantasy-value orientation used on the card.
        z = stat_z.get(cat)
        if not isinstance(z, (int, float)) or not math.isfinite(z):
            z = None
        # Walks and home runs are good for a hitter and bad for a pitcher.
        lower = cat in _FIT_STAT_SPACE_FLIP or (cat in ("BB", "HR") and group in ("starter", "reliever"))
        cells.append(dict(id=cat, label=_CAT_DISPLAY_LABELS.get(cat, cat), raw=stats.get(cat),
                          z=-z if z is not None and lower else z, vs=group))
    return cells


def _redraft_board_cells(result, cats, columns, display):
    cells = []
    for cat in cats:
        col = columns.get(cat)
        raw = result.player.stats.get(cat)
        z = None
        if col:
            ids = [c.id for c in col["categories"] if c.applies_to(result.player.pool)]
            use_id = next((i for i in ids if result.raw_values.get(i) is not None), next(iter(ids), cat))
            raw = result.raw_values.get(use_id)
            z = result.z_scores.get(use_id)
            if display == "values":
                raw = sum(result.category_values.get(i, 0) for i in ids) if _category_applies(result, col["categories"]) else None
        cells.append(dict(id=cat, label=_CAT_DISPLAY_LABELS.get(cat, cat), raw=raw, z=z,
                          description=col["label"] if col else cat))
    return cells


def _dynasty_prospect_rank(row, preset):
    """Use the published player-role rank for this format, before any board filters."""
    if not row.is_prospect:
        return None
    if not preset or preset == "5x5":
        return getattr(row, "prospect_rank", None)
    ranks = (getattr(row, "context", None) or {}).get("fantasy_prospect_rank_by_preset") or {}
    return ranks.get(preset)


@app.template_global()
@pass_context
def board_table(ctx):
    """Present the selected board without changing its scores, export or rank order."""
    mode = ctx.get("mode")
    dd = mode in ("dd_dynasty", "prospects")
    prospect = mode == "prospects"
    pool = ctx.get("pool")
    source = ctx.get("dd_rows" if dd else "results", [])
    if prospect:
        hit = pit = ()
    elif dd:
        hit = list(ctx.get("cats") or BOARD_HITTER_CATS)
        pit = list(ctx.get("pcats") or BOARD_PITCHER_CATS)
        if set(hit) == set(BOARD_HITTER_CATS):
            hit = list(BOARD_HITTER_CATS)
        if set(pit) == set(BOARD_PITCHER_CATS):
            pit = list(BOARD_PITCHER_CATS)
    else:
        columns = {col["id"]: col for col in ctx.get("display_columns", [])}
        hit = [cat for cat in ctx.get("cats", []) if cat in columns] or list(BOARD_HITTER_CATS)
        pit = [cat for cat in ctx.get("pcats", []) if cat in columns] or list(BOARD_PITCHER_CATS)
        identities = _dynasty_snapshot_identity_index()
    rows = []
    group_start = 0
    preset = ctx.get("active_preset")
    fantasy_order = prospect and ctx.get("prospect_rank_by") == "fantasy"
    reordered = not prospect and (preset or ctx.get("rank_by") == "now")
    previous_rank = 0
    vc_season = ctx.get("board_vc_season") if mode == "dd_dynasty" else None
    show_hp = not dd and ctx.get("forecast") == "hp" and ctx.get("display") != "values"
    reference = _dynasty_vc_reference(hit, pit) if vc_season or show_hp else None
    for index, item in enumerate(source, 1):
        player = item if dd else item.player
        pid = player.id
        role = ("hitter" if has_hitter_position(player) else "pitcher") if dd else _watch_role_for_pool(player.pool)
        cats = pit if role == "pitcher" else hit
        headline_ids = ("K", "ERA", "WHIP") if role == "pitcher" else ("HR", "SB", "OPS")
        tier = (ctx.get("tiers") or {}).get(pid)
        if dd:
            snapshot = player
            z = (ctx.get("dyn_z_map") or {}).get(pid) or player.z_scores or {}
            stats = (ctx.get("dyn_stats_map") or {}).get(pid) or {}
            stats, display_z, group = _dynasty_display_projection(player, role, vc_season, stats, z, reference)
            cells = _dynasty_board_cells(cats, stats, display_z, group)
            rank = ((ctx.get("preset_rank_by_id") or {}).get(pid) or player.dynasty_rank)
            if prospect:
                valuation = ctx.get("prospect_valuation")
                published = (valuation["rows"].get(pid, {}) if valuation is not None else
                             {"rank": getattr(player, "fantasy_prospect_rank", None),
                              "value": getattr(player, "prospect_fantasy_value", None)})
                rank, value = published.get("rank"), published.get("value")
                if not fantasy_order:
                    tier = None
            else:
                value = player.value_for(preset) if hasattr(player, "value_for") else player.dynasty_value
                tier = tier if preset else player.tier or tier
            dollars = (ctx.get("dynasty_dollars") or {}).get(pid, 0)
            headline = [(cat, stats.get(cat)) for cat in headline_ids]
            if prospect:
                preferred = headline_ids if role == "pitcher" else (*headline_ids, "OBP", "AVG")
                headline = [(cat, stats[cat]) for cat in dict.fromkeys((*preferred, *cats))
                            if cat in cats and stats.get(cat) is not None][:3]
            mlbam_id = getattr(player, "mlbam_id", None)
            team = player.team
        else:
            mlbam_id = _mlbam_id(player)
            snapshot = identities.get((mlbam_id, role))
            rank = (ctx.get("overall_ranks") or {}).get(pid)
            eligible = pid in ctx.get("canonical_ids", {pid})
            value = item.total_value if eligible else None
            dollars = (ctx.get("dollar_values") or {}).get(pid)
            if show_hp:
                line = _hp_line(mlbam_id, role)
                stats, z = (line.stats if line else {}), {}
                group = line.pool.value if line else None
                cells = _dynasty_board_cells(cats, stats, _projection_tints(stats, group, reference), group)
                headline = [(cat, stats.get(cat)) for cat in headline_ids]
            else:
                cells = _redraft_board_cells(item, cats, columns, ctx.get("display"))
                headline = [(cat, item.raw_values.get(cat, player.stats.get(cat))) for cat in headline_ids]
                stats, z = player.stats, {}
            team = player.metadata.get("team")
        confidence = getattr(snapshot, "confidence", None)
        if isinstance(confidence, dict):
            confidence = confidence.get("level")
        cutoff_rank = index if reordered else rank
        cutoff = ctx.get("cutoff_rank") if not prospect or fantasy_order else None
        divider = bool(dd and cutoff and cutoff_rank and previous_rank and previous_rank <= cutoff < cutoff_rank)
        previous_rank = cutoff_rank
        row = dict(player=player, team=team, age=getattr(snapshot, "age", None), rank=rank,
                   prospect_rank=_dynasty_prospect_rank(player, preset) if mode == "dd_dynasty" else None,
                   tier=tier, span=0, divider=divider, value=value, dollars=dollars, cells=cells, z=z,
                   headshot_id=mlbam_id or (pid if pid.startswith("vc_mlb_") else None),
                   confidence=confidence, role=role, headline=headline,
                   no_projection=dd and player.is_prospect and not stats,
                   hp_tag=hp_tag(mlbam_id, role) if vc_season or show_hp else "",
                   missing_vc=bool((vc_season or show_hp) and not stats))
        if prospect:
            row["overall"] = published.get("overall")
            if value is None:
                row["dollars"] = None
        elif not dd:
            row["redraft_score"] = _redraft_scaled_value(value, ctx["redraft_value_scale"])
        rows.append(row)
        if len(rows) == 1 or divider or tier != rows[-2]["tier"]:
            group_start = len(rows) - 1
        rows[group_start]["span"] += 2  # each player owns an inline detail row
    headers = hit if pool == "hitter" else pit if pool == "pitcher" else []
    nstats = 1 if prospect else max([len(headers)] + [len(row["cells"]) for row in rows])
    return dict(rows=rows, headers=headers, nstats=nstats, labels=_CAT_DISPLAY_LABELS)


def _dynasty_match_maps():
    """Per-player z's for the dynasty board's Category Fit panel, plus raw
    projected stats for the board's stat columns.

    The feed's z_scores field has never been produced (DD-producer gap), so
    matched projections are scored app-side across the fit panel's category
    union — same engine as the cards, so board and card numbers agree.
    The data-z-scores contract is STAT-SPACE (the fit JS sign-flips its
    FIT_INVERSE cats), while the engine emits value-oriented z's — flip
    those here. Cached per feed generation; ~0.1s to build."""
    if not dd_store.is_available:
        return {}, {}
    key = dd_store.generated_at
    if _DYN_Z_CACHE.get("key") == key:
        return _DYN_Z_CACHE["map"], _DYN_Z_CACHE["stats"]
    config = build_config(
        mode="categories", cats=list(FIT_CATS), pcats=list(FIT_PCATS),
        rules_str="", pt_params=None, split_rp=False, weights=None,
    )
    results = _redraft_value_players(_valuation_players(active_store=store), config)
    by_id = {}
    for res in results:
        by_id[res.player.id] = res
        base = res.player.metadata.get("base_id")
        if base:
            by_id.setdefault(base, res)
    match_index = build_outlook_match_index(store.get_all())
    z_map = {}
    stats_map = {}
    for row in dd_store.get_all():
        matches = find_outlook_projections(row, match_index) or []
        res = next((by_id[m.id] for m in matches if m.id in by_id), None)
        if res is None:
            res = next(
                (by_id[m.metadata.get("base_id") or m.id] for m in matches
                 if (m.metadata.get("base_id") or m.id) in by_id), None)
        if res is None:
            continue
        # Full FIT-union stats — the board shows whichever slice the active
        # category selection asks for, so cache everything once.
        stats = {
            cat: raw for cat, raw in res.raw_values.items()
            if isinstance(raw, (int, float))
        }
        if stats:
            stats_map[row.id] = stats
        if not res.z_scores:
            continue
        z_map[row.id] = {
            cat: round(-z if cat in _FIT_STAT_SPACE_FLIP else z, 2)
            for cat, z in res.z_scores.items()
            if isinstance(z, (int, float))
        }
    _DYN_Z_CACHE["key"] = key
    _DYN_Z_CACHE["map"] = z_map
    _DYN_Z_CACHE["stats"] = stats_map
    return z_map, stats_map


def _prospect_tiers():
    """Rank-band tiers for the prospect-only board.

    Prospect scores are intentionally smoother than the old DD feed values, so
    gap hunting collapses the board into a tiny number of tiers. Rank bands keep
    the badge language stable without feeding public ranks into the model.
    """
    tiers = {}
    for row in _prospect_rows():
        tier = prospect_fantasy_tier(row.prospect_rank)
        if tier is not None:
            tiers[row.id] = tier
    return tiers


def _prospect_value_format(args):
    explicit = args.get("format")
    if explicit:
        return "5x5" if explicit == "roto_5x5" else explicit
    preset = args.get("preset")
    if args.get("rules") or any(key in _PNG_CACHE_PREFIXED_KEYS for key in args):
        return "custom"
    if (args.get("cats") or args.get("pcats")) and preset not in PROSPECT_CATEGORY_PRESETS:
        return "custom"
    if not preset or preset == "roto_5x5":
        preset = "5x5"
    return preset


def _prospect_production_cats(args):
    """Use the displayed value's categories, or the selected role-fit categories for custom leagues."""
    preset = DYNASTY_VALUE_PRESETS.get(_prospect_value_format(args))
    if preset is not None:
        if preset["mode"] == "points":
            return (), ()
        return preset["cats"], preset["pcats"]
    fit_preset = args.get("preset")
    if fit_preset in PROSPECT_CATEGORY_PRESETS:
        hitters, pitchers = _prospect_preset_cats(fit_preset)
    else:
        hitters, pitchers = _prospect_custom_cats(args)
    return tuple(dict(hitters)), tuple(dict(pitchers))


def _published_rank_denominator(ranks):
    """A saved rank may outlive the full cohort that produced it."""
    recorded = [rank for rank in ranks if type(rank) is int and rank > 0]
    if recorded and min(recorded) == 1 and max(recorded) == len(recorded) == len(set(recorded)):
        return len(recorded)
    return None


def _rank_pool_label(rows, label):
    return label + (" entries" if len(_unique_prospect_rows(rows)) != len(rows) else "s")


def _published_prospect_rank_index(snapshot, preset):
    rows = snapshot.get_all()
    prospects = [row for row in rows if row.is_prospect]
    scouting_order = [(row, getattr(row, "scouting_rank", None) or getattr(row, "draft_estimate_rank", None))
                      for row in prospects]
    scouts = [row for row, rank in scouting_order if rank is not None]
    scout_total = _published_rank_denominator(rank for _, rank in scouting_order if rank is not None)
    totals = {"scout_pool_size": scout_total, "scout_pool_label": _rank_pool_label(scouts, "prospect"),
              "fantasy_pool_size": None, "fantasy_pool_label": "prospects", "has_fantasy_ranks": False,
              "overall_pool_size": None, "overall_pool_label": "players"}
    if preset is None:
        return {}, totals
    if preset == "5x5":
        # Preserve the publisher's rank and historical gaps, including two-way rows.
        priced = {row.id: {"rank": getattr(row, "fantasy_prospect_rank", None),
                           "overall": row.dynasty_rank, "value": getattr(row, "prospect_fantasy_value", None)}
                  for row in prospects}
        for result in priced.values():
            value = result["value"]
            if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 100:
                result.update(value=None, overall=None)
        eligible = rows
        prospects = [row for row in prospects if priced[row.id]["rank"] is not None]
        totals["fantasy_pool_size"] = _published_rank_denominator(priced[row.id]["rank"] for row in prospects)
        totals["overall_pool_size"] = _published_rank_denominator(row.dynasty_rank for row in rows)
    else:
        # value_for falls back to base on older snapshots. Only explicitly priced rows
        # belong to this format. Use the same tie order as the full Dynasty board.
        eligible = []
        for row in rows:
            value = (getattr(row, "value_by_preset", {}) or {}).get(preset)
            if type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 100:
                eligible.append(row)
        priced = {}
        prospect_rank = 0
        for overall, row in enumerate(sort_dynasty_preset_rows(eligible, preset), 1):
            if row.is_prospect:
                prospect_rank += 1
                priced[row.id] = {"rank": prospect_rank, "overall": overall, "value": row.value_by_preset[preset]}
        prospects = [row for row in eligible if row.is_prospect]
        totals.update(fantasy_pool_size=len(priced) or None, overall_pool_size=len(eligible) or None)
    totals.update(fantasy_pool_label=_rank_pool_label(prospects, "prospect"), has_fantasy_ranks=bool(prospects),
                  overall_pool_label=_rank_pool_label(eligible, "player"))
    return priced, totals


@lru_cache(maxsize=4)
def _cached_prospect_rank_index(snapshot, generation, preset):
    return _published_prospect_rank_index(snapshot, preset)


def _prospect_valuation(args):
    """Published dynasty values, independent of scouting order and within-role League Fit."""
    formats = {key: label.replace("x", "×") for key, label in _TRADE_PRESET_LABELS.items()}
    selected = _prospect_value_format(args)
    # League Fit's ops_7x7 counts SV and HLD separately; the priced 7x7_ops uses SV+HLD and W.
    preset = selected if selected in formats else None
    if preset != "5x5" and os.environ.get("VALUCAST_DYNASTY_PRESET_VALUE", "1") != "1":
        preset = None
    if isinstance(dd_store, PublicSnapshotStore) and dd_store.generated_at and not app.config["TESTING"]:
        priced, totals = _cached_prospect_rank_index(dd_store, dd_store.generated_at, preset)
    else:
        priced, totals = _published_prospect_rank_index(dd_store, preset)
    return {"preset": preset, "format": selected if selected in formats else "custom",
            "label": formats.get(selected, "Custom"), "formats": formats,
            "rows": priced, **totals}


def _prospect_uses_fantasy_order(args, valuation):
    return args.get("rank_by") == "fantasy" and valuation["has_fantasy_ranks"]


def _show_release_scout(mode):
    return SCOUT_MANIFEST is not None and mode == "prospects"


def _prospect_rows(position=None, search=None, row_filter=None, limit=200, *, scouting=None, pool=None,
                   valuation=None):
    """Sort before choosing each asset's best role and applying the display limit."""
    rows = dd_store.filter(pool="prospect", position=position, search=search)
    if scouting:
        rows = [row for row in rows if not (getattr(row, "context", None) or {}).get("stale_scout_sample_season")]
    if row_filter is not None:
        rows = [row for row in rows if row_filter(row)]

    def order(row):
        rank = row.prospect_rank
        if scouting:
            rank = getattr(row, "scouting_rank", None) or getattr(row, "draft_estimate_rank", None)
        elif scouting is False:
            rank = (valuation["rows"].get(row.id, {}).get("rank") if valuation is not None
                    else getattr(row, "fantasy_prospect_rank", None))
        return rank is None, rank or 0, row.dynasty_rank

    rows = _unique_prospect_rows(sorted(rows, key=order))
    if pool == "hitter":
        rows = [row for row in rows if has_hitter_position(row)]
    elif pool == "pitcher":
        rows = [row for row in rows if has_pitcher_position(row)]
    return rows[:limit]


def _unique_prospect_rows(rows):
    """Keep the best-ranked role of each prospect asset, in the supplied order."""
    unique = {}
    for row in rows:
        player_id = getattr(row, "mlbam_id", None)
        key = str(player_id) if player_id not in (None, "") else f"name:{row.name.casefold()}"
        unique.setdefault(key, row)
    return list(unique.values())


def _dynasty_category_state(args):
    """Canonical dynasty category params and whether custom scoring is active."""
    from web.category_registry import canonicalize_cats
    cats_present = bool(args.getlist("cats"))
    pcats_present = bool(args.getlist("pcats"))
    default_cats = canonicalize_cats(list(DYNASTY_DEFAULT_CATS))
    default_pcats = canonicalize_cats(list(DYNASTY_DEFAULT_PCATS))
    cats = canonicalize_cats(parse_list(args.getlist("cats"))) or default_cats
    pcats = canonicalize_cats(parse_list(args.getlist("pcats"))) or default_pcats
    active = (
        (cats_present or pcats_present)
        and (cats != default_cats or pcats != default_pcats)
    )
    return cats, pcats, active


def _dynasty_detail_category_state(args):
    """Use active Category Fit controls for detail cards when supplied."""
    from web.category_registry import canonicalize_cats
    fit_values = parse_list(args.getlist("fit_cats"))
    if not fit_values:
        cats, pcats, _ = _dynasty_category_state(args)
        return cats, pcats, False

    category_ids = [FIT_QUERY_ALIASES.get(cat, cat) for cat in fit_values]
    cats = canonicalize_cats([cat for cat in category_ids if cat in FIT_CATS])
    pcats = canonicalize_cats([cat for cat in category_ids if cat in FIT_PCATS])
    if not cats and not pcats:
        cats, pcats, _ = _dynasty_category_state(args)
        return cats, pcats, False
    return cats, pcats, True


def _dynasty_category_summary(cats, pcats):
    from web.category_registry import canonicalize_cats
    for name, preset in DYNASTY_CATEGORY_PRESETS.items():
        if (
            cats == canonicalize_cats(preset["cats"])
            and pcats == canonicalize_cats(preset["pcats"])
        ):
            if name == "6x6":
                return "6×6 (OBP, QS)"
            return name.replace("x", "×")
    extras = [cat for cat in cats if cat not in DYNASTY_DEFAULT_CATS]
    extras += [cat for cat in pcats if cat not in DYNASTY_DEFAULT_PCATS]
    detail = ", ".join(extras or list(cats) + list(pcats))
    return f"Custom {len(cats)}×{len(pcats)} ({detail})"


@lru_cache(maxsize=16)
def _custom_dynasty_values(cats, pcats, teams, budget):
    """Feed-row id -> this-season auction dollars for a custom category tuple."""
    config = build_config(mode="categories", cats=list(cats), pcats=list(pcats))
    results = _redraft_value_players(_valuation_players(active_store=store), config)
    dollars = _compute_replacement_dollars(results, RedraftSettings(teams=teams, budget=budget))
    result_by_projection_id = {}
    for result in results:
        result_by_projection_id[result.player.id] = result
        base_id = str(result.player.metadata.get("base_id") or "").strip()
        if base_id:
            result_by_projection_id[base_id] = result

    match_index = build_outlook_match_index(store.get_all())
    mapped = {}
    for row in dd_store.get_all():
        if row.is_prospect:
            continue
        for projection in match_index.find(row):
            result = result_by_projection_id.get(projection.id)
            if result is None:
                base_id = str(projection.metadata.get("base_id") or "").strip()
                result = result_by_projection_id.get(base_id)
            if result is not None:
                mapped[row.id] = dollars.get(result.player.id, 0.0)
                break
    return mapped


# Board vocabulary uses SV_HLD / K_BB; the adapter vocabulary uses SV+HLD / K/BB.
# FIT_QUERY_ALIASES already maps adapter -> board (SV+HLD -> SV_HLD); invert it for
# board -> adapter so the memoized re-scorer can hand the adapter its own keys.
_BOARD_TO_ADAPTER_CATEGORY = {board: adapter for adapter, board in FIT_QUERY_ALIASES.items()}

# Prospect-board presets, sourced from the shipped adapter PRESETS so the board and
# the adapter never drift. Categories are stored in board vocabulary (the URL/state
# contract); _custom_prospect_ranks canonicalizes them back to adapter vocabulary.


def _to_board_category(name):
    return FIT_QUERY_ALIASES.get(name, name)


def _to_adapter_category(name):
    return _BOARD_TO_ADAPTER_CATEGORY.get(name, name)


def _prospect_preset_cats(preset_key):
    """Return ((cat, weight), ...) pairs in board vocabulary for a preset.

    Weights (including the negative signs on SO/ERA/WHIP/L) come straight from the
    shipped adapter PRESETS, so the board never re-derives or drifts from them.
    """
    from prospects.adapters import PRESETS as _ADAPTER_PRESETS
    preset = _ADAPTER_PRESETS[preset_key]
    cats = tuple((_to_board_category(cat), weight) for cat, weight in preset["hitter"].items())
    pcats = tuple((_to_board_category(cat), weight) for cat, weight in preset["pitcher"].items())
    return cats, pcats


PROSPECT_CATEGORY_PRESETS = {
    "ops_7x7": "7x7 OPS",
    "roto_5x5": "Standard 5x5",
}


def _prospect_canonical_signs():
    """Per-category sign (+1/-1) in board vocabulary for arbitrary user picks.

    Signs are DERIVED from the shipped adapter PRESETS — every category's
    direction is consistent across presets. Supported categories absent from every
    preset inherit the existing dynasty fit direction, so retiring a preset cannot
    silently flip a custom category such as lower-is-better L. Keyed by board
    vocabulary (SV_HLD / K_BB) to match the URL/state contract.
    """
    from prospects.adapters import (
        PRESETS as _ADAPTER_PRESETS,
        SUPPORTED_CATEGORIES as _SUPPORTED_CATEGORIES,
    )
    signs = {}
    for preset in _ADAPTER_PRESETS.values():
        for role in ("hitter", "pitcher"):
            for cat, weight in preset[role].items():
                signs[_to_board_category(cat)] = 1 if weight >= 0 else -1
    for categories in _SUPPORTED_CATEGORIES.values():
        for cat in categories:
            board_cat = _to_board_category(cat)
            signs.setdefault(
                board_cat,
                -1 if board_cat in _FIT_STAT_SPACE_FLIP else 1,
            )
    return signs


_PROSPECT_CANONICAL_SIGNS = _prospect_canonical_signs()


def _prospect_supported_cats():
    """SUPPORTED prospect categories in board vocabulary, split by role.

    The adapter's projectable universe (prospects.adapters.SUPPORTED_CATEGORIES)
    mapped to board vocabulary — the allowlist for arbitrary user picks and the UI
    chips. Anything outside this set cannot be projected, so it is dropped from
    custom selections (and the coverage guard catches any that slip through).
    """
    from prospects.adapters import SUPPORTED_CATEGORIES as _SUPPORTED
    return {
        role: {_to_board_category(cat) for cat in cats}
        for role, cats in _SUPPORTED.items()
    }


_PROSPECT_SUPPORTED_CATS = _prospect_supported_cats()


@lru_cache(maxsize=16)
def _custom_prospect_ranks(cats_tuple, pcats_tuple):
    """Settings-aware adapter re-rank over the universal prospect pool.

    cats_tuple/pcats_tuple are (category, weight) pairs in BOARD vocabulary. They
    are canonicalized to the adapter vocabulary (SV_HLD -> SV+HLD, K_BB -> K/BB),
    fed to the within-role adapter, and returned as
    {(mlbam_id:int, role): {"adapter_rank","adapter_score"}} plus per-role
    status / missing_categories. Inputs are hashable tuples so the cache is keyed
    by the actual category set. The adapter output is a downstream VIEW only and is
    never fed back into the universal index or rank_v1.
    """
    from prospects.adapters import adapt_categories
    hitter_cats = {_to_adapter_category(cat): weight for cat, weight in cats_tuple}
    pitcher_cats = {_to_adapter_category(cat): weight for cat, weight in pcats_tuple}
    profiles = list(_universal_prospect_profiles_cached()[0].values())
    result = adapt_categories(
        profiles,
        name="prospect_board",
        categories={"hitter": hitter_cats, "pitcher": pitcher_cats},
    )
    ranks = {}
    role_status = {}
    for role in ("hitter", "pitcher"):
        role_result = result["roles"][role]
        role_status[role] = {
            "status": role_result["status"],
            "missing_categories": role_result.get("missing_categories") or [],
        }
        for player in role_result["players"]:
            mlbam_id = player.get("mlbam_id")
            adapter_rank = player.get("adapter_rank")
            if not isinstance(mlbam_id, int) or adapter_rank is None:
                continue
            ranks[(mlbam_id, role)] = {
                "adapter_rank": adapter_rank,
                "adapter_score": player.get("adapter_score"),
            }
    return {"ranks": ranks, "role_status": role_status}


def _prospect_custom_cats(args):
    """Arbitrary user-picked prospect cats/pcats as ((cat, weight), ...) pairs.

    Reads cats/pcats from the URL in board vocabulary (comma-separated, like the
    dynasty path) and attaches the canonical sign (magnitude 1.0) so
    lower-is-better cats re-rank correctly. Pure garbage (anything outside the
    recognized league vocabulary FIT_CATS/FIT_PCATS) is dropped here; a recognized
    league category the model cannot project (e.g. a hand-edited W / SV) is kept so
    the adapter's coverage guard in _apply_prospect_board_context explains why the
    board can't re-rank and keeps the default order. The UI chips only ever offer
    the SUPPORTED set, so normal selections never reach that guard.
    """
    picked_cats = parse_list(args.getlist("cats"))
    picked_pcats = parse_list(args.getlist("pcats"))
    cats = tuple(
        (cat, float(_PROSPECT_CANONICAL_SIGNS.get(cat, 1)))
        for cat in picked_cats
        if cat in FIT_CATS
    )
    pcats = tuple(
        (cat, float(_PROSPECT_CANONICAL_SIGNS.get(cat, 1)))
        for cat in picked_pcats
        if cat in FIT_PCATS
    )
    return cats, pcats


def _prospect_category_state(args):
    """Canonical prospect re-ranking params (presets or arbitrary custom cats).

    Returns (cats, pcats, custom_active, preset_label). With rank_by=league a
    named preset wins; otherwise arbitrary cats/pcats (board vocabulary) flow
    through with canonical signs and a "Custom" label. A garbage preset or an
    empty/unsupported custom set falls back to the default board (custom_active
    False) so every path serves 200.
    """
    rank_by = args.get("rank_by", "default")
    if rank_by != "league":
        return (), (), False, ""
    preset_key = (args.get("preset") or "").strip()
    if preset_key in PROSPECT_CATEGORY_PRESETS:
        cats, pcats = _prospect_preset_cats(preset_key)
        return cats, pcats, True, PROSPECT_CATEGORY_PRESETS[preset_key]
    if preset_key:
        # A named-but-unknown preset is garbage, not an invitation to read cats.
        return (), (), False, ""
    cats, pcats = _prospect_custom_cats(args)
    if not cats and not pcats:
        return (), (), False, ""
    return cats, pcats, True, "Custom"


def _apply_prospect_board_context(ctx, args):
    """Apply dedicated prospect-board rows and metadata to a DD context."""
    # Filter on recorded MLB appearances before slicing, so each view can fill
    # the board to its requested depth.
    raw_callups = args.get("callups") or ""
    callups = {"milb": "undebuted"}.get(raw_callups, raw_callups)
    if callups not in ("debuted", "undebuted"):
        callups = ""
    debuted_ids = _debuted_prospect_ids()
    pulse_keys = _call_up_pulse_keys()

    row_filter = None
    if callups == "undebuted":
        row_filter = lambda row: not _prospect_has_debuted(row, debuted_ids, pulse_keys)  # noqa: E731
    elif callups == "debuted":
        row_filter = lambda row: _prospect_has_debuted(row, debuted_ids, pulse_keys)  # noqa: E731
    valuation = _prospect_valuation(args)
    ctx["prospect_valuation"] = valuation
    fantasy_order = _prospect_uses_fantasy_order(args, valuation)
    rows = _prospect_rows(
        position=ctx.get("position") or None,
        search=ctx.get("search") or None,
        row_filter=row_filter,
        limit=None,
        scouting=not fantasy_order,
        pool=ctx.get("pool"),
        valuation=valuation,
    )
    ctx["total_rows"] = len(rows)
    ctx["callups"] = callups
    settings = parse_league_settings(args)
    priced_preset = valuation["preset"]
    if priced_preset:
        ctx["dynasty_dollars"], _ = _dynasty_metadata(settings, preset=None if priced_preset == "5x5" else priced_preset)
    else:
        ctx["dynasty_dollars"] = {}
    ctx["tiers"] = _prospect_tiers() if fantasy_order and priced_preset == "5x5" else {}
    ctx["cutoff_rank"] = settings.prospect_cutoff if fantasy_order else None
    ctx["mode"] = "prospects"
    ctx["horizon"] = "prospects"
    ctx["prospect_movers"] = (
        _native_prospect_movers_strip()
        if not ctx.get("search") and not ctx.get("position") and not ctx.get("pool")
        else []
    )
    # Recent-form momentum chips: only the prominent movers (top-25 heating/cooling)
    # earn a board chip so it stays meaningful. Display-only -- never touches score.
    recent_form = _load_artifact(
        Path(__file__).parent / "data" / "models" / "valucast_recent_form_signal.json"
    ) or {}
    form_by_key = {}
    for entry in (recent_form.get("heating_up") or []) + (recent_form.get("cooling_off") or []):
        key = _identity_key(entry.get("mlbam_id"), entry.get("role"))
        if key:
            form_by_key[key] = entry
    ctx["momentum_by_id"] = {
        row.id: form_by_key[key]
        for row in rows
        if (key := _row_identity_key(row)) in form_by_key
    }
    # Same-day call-up pulse: board prospects already on a fresh MLB active roster
    # (called up after the morning build). Display-only "Called up" badge.
    call_up = _load_artifact(
        Path(__file__).parent / "data" / "models" / "valucast_call_up_pulse.json"
    ) or {}
    call_up_by_key = call_up.get("by_identity") or {}
    ctx["call_up_by_id"] = {
        row.id: call_up_by_key[key]
        for row in rows
        if (key := _row_identity_key(row)) in call_up_by_key
    }
    # Recorded MLB service, shared with the Backfields roster-status display.
    ctx["mlb_debut_by_id"] = {
        row.id: debuted_ids[str(row.mlbam_id)]
        for row in rows
        if str(getattr(row, "mlbam_id", "")) in debuted_ids
    }

    # Opt-in league re-ranking changes row order only; it never touches
    # dynasty_value, P#, or the prospect score.
    cats, pcats, custom_active, preset_label = _prospect_category_state(args)
    ctx["custom_cats_active"] = False
    ctx["prospect_preset"] = (args.get("preset") or "").strip()
    ctx["prospect_rank_by"] = "league" if custom_active else "fantasy" if fantasy_order else "default"
    rank_pool = "fantasy" if fantasy_order else "scout"
    if not custom_active and valuation[f"{rank_pool}_pool_label"] == "prospect entries":
        ctx["prospect_rank_entries"] = valuation[f"{rank_pool}_pool_size"]
    ctx["prospect_preset_label"] = preset_label
    # Board-vocabulary allowlist + selection echo for the custom category chips.
    ctx["prospect_supported_cats"] = sorted(_PROSPECT_SUPPORTED_CATS["hitter"])
    ctx["prospect_supported_pcats"] = sorted(_PROSPECT_SUPPORTED_CATS["pitcher"])
    ctx["prospect_selected_cats"] = {cat for cat, _ in cats}
    ctx["prospect_selected_pcats"] = {cat for cat, _ in pcats}
    if custom_active and _UNIVERSAL_PROSPECT_AVAILABLE:
        scored = _custom_prospect_ranks(cats, pcats)
        role_status = scored["role_status"]
        missing = sorted({
            cat
            for role in ("hitter", "pitcher")
            if role_status[role]["status"] == "insufficient_category_coverage"
            for cat in role_status[role]["missing_categories"]
        })
        if missing:
            # Refuse partial coverage: keep the DEFAULT order and tell the user
            # which categories the universal model cannot rank (roto_5x5 hits this
            # because the model has no W / SV projections).
            ctx["coverage_notice"] = (
                f"{preset_label} re-ranking needs categories ValuCast's prospect "
                f"model doesn't project yet ({', '.join(missing)}). Showing the "
                "default prospect order."
            )
        else:
            adapter_ranks = {}
            for row in rows:
                key = _prospect_adapter_key(row)
                hit = scored["ranks"].get(key) if key else None
                if hit:
                    adapter_ranks[row.id] = hit["adapter_rank"]
            # Ranked rows lead; unmatched rows keep their relative default order.
            rows = sorted(rows, key=lambda r: (r.id not in adapter_ranks, adapter_ranks.get(r.id, 0)))
            ctx["league_adapter_ranks"] = adapter_ranks
            ctx["custom_cats_active"] = True
    # Bind the prospects publication gate: the build computes a per-surface
    # readiness verdict (surface_readiness.prospects) but serving only ever
    # honored the dynasty verdict. When the governor marks the prospect board
    # not-ready, say so on the surface instead of shipping it as if it passed
    # (7/9 claims-register: a gate that fires "not ready" and ships anyway is
    # the brand-worst failure). Display-only — never reorders or drops rows.
    # `is False` (not falsy) on purpose: a MISSING key (older snapshot schema
    # or the unavailable-store null object whose surface_readiness is {}) must
    # NOT raise a banner — only an explicit False verdict does. getattr for the
    # same reason: duck-typed stores (test fakes, legacy feeds) may not expose
    # the gate at all — unknown gate means no banner, never a crash.
    ctx["prospect_gate_notice"] = _prospect_gate_notice()
    ctx["dd_rows"] = rows[:ctx.get("row_limit", 200)]
    full_prospects = _prospect_rows(limit=None, scouting=not fantasy_order, valuation=valuation)
    ctx["listed_position_ranks"] = _listed_position_ranks(full_prospects)
    ctx["prospect_ranks"] = {row.id: valuation["rows"].get(row.id, {}).get("rank") for row in full_prospects}
    ctx["player_link_query"] = urlencode({"mode": "prospects", **_board_link_params(args)}, doseq=True)


def _prospect_gate_notice():
    if _prospect_publication_status() != "preliminary":
        return ""
    blockers = getattr(dd_store, "surface_blockers", {}).get("prospects") or []
    reason = "; ".join(str(b) for b in blockers) or "not yet promoted for public view"
    return f"Preliminary — publication gate not met: {reason}"


def _prospect_publication_status():
    gate = getattr(dd_store, "surface_readiness", {}).get("prospects")
    if gate is False:
        return "preliminary"
    if gate is True:
        return "qualified"
    return "unknown"


@app.context_processor
def _prospect_publication_context():
    return {
        "prospect_preliminary": _prospect_publication_status() == "preliminary",
        "prospect_surface": request.endpoint == "index",
    }


def _prospect_adapter_key(row):
    """(int(mlbam_id), role) join key for a prospect row, or None when unusable."""
    mlbam_id = getattr(row, "mlbam_id", None)
    role = getattr(row, "role", None)
    if mlbam_id in (None, "") or role not in {"hitter", "pitcher"}:
        return None
    try:
        return (int(mlbam_id), role)
    except (TypeError, ValueError):
        return None


def _share_list_rank(row, index):
    if hasattr(row, "share_rank"):
        return f"#{row.share_rank:,}" if row.share_rank is not None else "—"
    mark = "*" if getattr(row, "is_draft_slot_only", False) else ""
    return f"#{index}{mark}"


def _share_facts(*parts):
    return " · ".join(part for part in parts if part not in (None, "", "-", "—"))


def _scout_share_font_size(label, size, available, family="display"):
    width = _graphic_font(size, bold=family == "display", family=family).getlength(label)
    return max(1, min(size, int(size * available / max(width, 1))))


def _scout_fit_body_font(text, size, width):
    font = _graphic_font(size)
    while size > 1 and font.getlength(text) > width:
        size -= 1
        font = _graphic_font(size)
    return font


def _scout_share_caption(text):
    size = max(24, _scout_share_font_size(text, 32, 968, "body"))
    font = _graphic_font(size)
    if font.getlength(text) <= 968:
        return text, size
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if font.getlength(text[:mid] + "…") <= 968:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + "…", size


def _scout_grade_share_svg(rows, valuation, position, search):
    title, subtitle, footer = _scout_grade_share_labels(valuation, position, search)
    rank_note = _scout_share_png_labels(valuation, 10, len(rows), False)[3] if _any_share_rank(rows) else ""
    lift = 16 if rank_note else 0  # room for the rank note under the footer
    body = "Public Sans, sans-serif"
    display = "Bricolage Grotesque, sans-serif"
    title_size = _scout_share_font_size(title, 72, 685)
    visible_subtitle, subtitle_size = _scout_share_caption(subtitle)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="1080" height="1350" viewBox="0 0 1080 1350" '
        f'role="img" aria-label="{escape(title)}" font-family="{body}" fill="#1A2426">',
        f'<desc>{escape(subtitle)}</desc>',
        f'<defs><style>{_graphic_svg_font()}text {{font-variant-numeric:tabular-nums}}</style>'
        f'<g id="grade-ball">{_graphic_svg_brand_asset("grade-ball-22.svg")}</g></defs>',
        '<rect width="1080" height="1350" fill="#F4F2EB"/><rect width="1080" height="12" fill="#1E6B4A"/>',
        f'<text x="56" y="91" font-family="{display}" font-size="{title_size}" font-weight="700" '
        f'letter-spacing="-.015em">{escape(title)}</text>',
        f'<g transform="translate(782 56) scale(1.166667)">{_graphic_svg_brand_asset("stitched-v-48.svg")}</g>',
        f'<text x="1024" y="99" text-anchor="end" font-family="{display}" font-size="44" '
        'font-weight="700" letter-spacing="-.015em">ValuCast</text>',
        f'<text x="56" y="139" fill="#546064" font-size="{subtitle_size}" font-weight="500">{escape(visible_subtitle)}</text>',
    ]
    if not rows:
        parts.append('<text x="56" y="239" font-size="32" fill="#546064">No prospects found for this filter.</text>')
    for index, row in enumerate(rows):
        rank = _share_list_rank(row, index + 1)
        rank_size = _scout_share_font_size(rank, 56, 76)
        meta = _share_facts("/".join(row.positions or ()), row.team, row.level)
        name_width = _graphic_font(40, bold=True).getlength(row.name)
        meta_width = _graphic_font(32).getlength(meta)
        scale = min(1, 710 / max(name_width + meta_width, 1))
        grade = row.scout_grade
        grade_label = "—" if grade is None else f"{grade:.2f}"
        parts.extend([
            f'<g class="scout-row" transform="translate(56 {168 + 104 * index})">',
            '<path d="M0 1H968" fill="none" stroke="#E2DFD3" stroke-width="2"/>',
            f'<text class="rank" y="49" fill="#1E6B4A" font-family="{display}" font-size="{rank_size}" '
            f'font-weight="700">{rank}</text>',
            f'<text x="84" y="48" font-size="{40 * scale:.2f}" font-weight="600">{escape(row.name)}</text>',
            f'<text x="{100 + name_width * scale:.2f}" y="48" fill="#546064" font-size="{32 * scale:.2f}" '
            f'font-weight="500">{escape(meta)}</text>',
            f'<text class="grade" x="968" y="51" text-anchor="end" font-family="{display}" font-size="48" '
            f'font-weight="700">{grade_label}</text>',
        ])
        if grade is not None:
            fill = 884 * grade / 100
            parts.extend([
                '<rect x="84" y="76" width="884" height="10" rx="5" fill="#C2D1C7"/>',
                f'<rect class="grade-fill" x="84" y="76" width="{fill:.3f}" height="10" rx="5" fill="#1E6B4A"/>',
                f'<use href="#grade-ball" x="{73 + fill:.3f}" y="70"/>',
            ])
        parts.append('</g>')
    parts.extend([
        '<path d="M56 1209H1024" fill="none" stroke="#E2DFD3" stroke-width="2"/>',
        f'<text x="56" y="{1266 - lift}" font-size="32" font-weight="700" fill="#1E6B4A">valucast.app</text>',
        f'<text x="1024" y="{1266 - lift}" text-anchor="end" font-size="26" font-weight="600" fill="#1E6B4A">{escape(scout_org_share.POSITIONING)}</text>' if _any_share_rank(rows) else "",
        f'<text x="56" y="{1305 - lift}" font-size="28" fill="#546064">{escape(footer)}</text>',
        f'<text x="56" y="1322" font-size="22" fill="#546064">{escape(rank_note)}</text>' if rank_note else "",
        '</svg>',
    ])
    return "".join(parts)


def _prospect_graphic_svg(rows, *, limit, position=None, search=None, noun="Prospects", footer_note=None, valuation=None):
    """Render a stand-alone Day-theme board graphic."""
    if guide := (valuation or {}).get("org_guide"):
        return guide.svg(rows)
    if limit == 10 and (valuation or {}).get("scout_grade_date"):
        return _scout_grade_share_svg(rows, valuation, position, search)
    width = 1080
    header_height = 245
    footer_height = 92
    dense = limit >= 50
    if dense:
        cols = 2 if limit <= 50 else 5
        cell_h = 42 if cols == 2 else 52
        dense_rows = max(1, math.ceil(len(rows) / cols))
        height = header_height + dense_rows * cell_h + footer_height
    else:
        row_height = 58 if limit == 20 else 78
        height = header_height + max(len(rows), 1) * row_height + footer_height
    scope = f"{position} " if position else ""
    title = f"Top {limit} {scope}{noun}"
    if search:
        title += f" | {search}"
    updated = dd_store.generated_at[:10] if dd_store.generated_at else "current feed"
    rank_kind = (getattr(rows[0], "share_rank_name", None) if rows else None) or (f"{position.upper()} RANK" if position else "LIST RANK")
    board = noun if noun in {"Dynasty", "Redraft"} else "Prospects"
    section = "Top Prospects" if board == "Prospects" else f"{board} board"
    if (valuation or {}).get("scout_grade_date") and _any_share_rank(rows):
        section = scout_org_share.POSITIONING
    board_name = "prospect" if board == "Prospects" else board
    empty_subject = "prospects" if board == "Prospects" else "players"

    def svg_value_label(row):
        try:
            value = (valuation["rows"].get(row.id, {}).get("value") if valuation is not None
                     else getattr(row, "prospect_fantasy_value", row.value) if getattr(row, "is_prospect", False) else row.value)
            return f"{float(value):.1f}"
        except (TypeError, ValueError):
            return "--"

    def svg_abbrev_name(name):
        parts = (name or "").split()
        if len(parts) > 1:
            return f"{parts[0][0]}. {' '.join(parts[1:])}"
        return name or "Unknown"

    def svg_clip(label, max_chars):
        label = str(label or "")
        return label if len(label) <= max_chars else label[: max_chars - 3].rstrip() + "..."

    def svg_tag(row):
        if board == "Prospects":
            return _share_facts("/".join(row.positions or ()), row.team, row.level)
        pieces = ["/".join(row.positions[:2]) if row.positions else "UT"]
        lvl = row.level or (None if getattr(row, "is_draft_slot_only", False) else "MLB" if row.status == "mlb" else "PRO")
        if lvl:
            pieces.append(str(lvl))
        return " ".join(pieces)

    estimates = [row.name for row in rows if getattr(row, "is_draft_slot_only", False)]
    legend = "* Draft estimate. " if estimates else ""
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" font-family="Public Sans, sans-serif" role="img" aria-label="{escape(title)}">',
        f'<desc>Draft estimates: {escape(", ".join(estimates))}.</desc>' if estimates else "",
        "<defs>",
        f'<style>{_graphic_svg_font()}text {{font-variant-numeric:tabular-nums}}</style>',
        "</defs>",
        '<rect width="1080" height="100%" fill="#F4F2EB"/>',
        '<rect width="1080" height="12" fill="#1E6B4A"/>',
        f'<g transform="translate(64 26)">{_graphic_svg_brand_asset("stitched-v-48.svg")}</g>',
        '<text x="120" y="62" fill="#1A2426" font-family="Bricolage Grotesque, sans-serif" font-size="38" '
        'font-weight="700" letter-spacing="-0.015em">ValuCast</text>',
        f'<text x="64" y="90" fill="#546064" font-size="18" font-weight="700" letter-spacing="0">{escape(section)}</text>',
        f'<text x="68" y="174" fill="#1A2426" font-family="Bricolage Grotesque, sans-serif" font-size="32" font-weight="700">{escape(title)}</text>',
        f'<text x="68" y="207" fill="#546064" font-size="17" font-weight="500">Filtered from the current {escape(board_name)} board | Updated {escape(updated)}</text>',
    ]

    if not rows:
        parts.extend([
            '<rect x="64" y="245" width="952" height="108" rx="10" fill="#FBFAF6" stroke="#E2DFD3" stroke-width="1"/>',
            f'<text x="112" y="310" fill="#546064" font-size="30" font-weight="600">No {empty_subject} found for this filter.</text>',
        ])
    elif dense:
        cols = 2 if limit <= 50 else 5
        cell_w = 984 / cols
        cell_h = 42 if cols == 2 else 52
        n_rows = max(1, math.ceil(len(rows) / cols))
        table_h = n_rows * cell_h
        start_x, start_y = 48, header_height
        parts.append(
            f'<rect x="{start_x}" y="{start_y}" width="984" height="{table_h}" fill="#FBFAF6" stroke="#E2DFD3" stroke-width="1"/>'
        )
        for i, row in enumerate(rows):
            # Column-major: 1..n_rows down the first column, then the next.
            col, r = i // n_rows, i % n_rows
            x, y = start_x + col * cell_w, start_y + r * cell_h
            fill = "#FFFFFF" if r % 2 == 0 else "#FBFAF6"
            parts.append(
                f'<rect x="{x:.1f}" y="{y}" width="{cell_w:.1f}" height="{cell_h}" fill="{fill}"/>'
            )
            if col:
                parts.append(
                    f'<line x1="{x:.1f}" y1="{y}" x2="{x:.1f}" y2="{y + cell_h}" stroke="#E2DFD3" stroke-width="1"/>'
                )
            if r:
                parts.append(
                    f'<line x1="{x:.1f}" y1="{y}" x2="{x + cell_w:.1f}" y2="{y}" stroke="#E2DFD3" stroke-width="1"/>'
                )
            rank = _share_list_rank(row, i + 1)
            value = svg_value_label(row)
            if cols == 2:
                tag = svg_clip(svg_tag(row), 20 if board == "Prospects" else 12)
                parts.extend([
                    f'<text x="{x + 12:.1f}" y="{y + 27}" fill="#1E6B4A" font-size="15" font-weight="700">{rank}</text>',
                    f'<text x="{x + 68:.1f}" y="{y + 27}" fill="#1A2426" font-size="16" font-weight="600">{escape(svg_clip(row.name, 26))}</text>',
                    f'<text x="{x + 292:.1f}" y="{y + 27}" fill="#546064" font-size="12" font-weight="500">{escape(tag)}</text>',
                    f'<text x="{x + cell_w - 12:.1f}" y="{y + 27}" text-anchor="end" fill="#1A2426" font-size="16" font-weight="700">{escape(value)}</text>',
                ])
            else:
                parts.extend([
                    f'<text x="{x + 10:.1f}" y="{y + 30}" fill="#1E6B4A" font-size="13" font-weight="700">{rank}</text>',
                    f'<text x="{x + 48:.1f}" y="{y + 30}" fill="#1A2426" font-size="13" font-weight="600">{escape(svg_clip(svg_abbrev_name(row.name), 12))}</text>',
                    f'<text x="{x + cell_w - 10:.1f}" y="{y + 30}" text-anchor="end" fill="#1A2426" font-size="13" font-weight="700">{escape(value)}</text>',
                ])
    else:
        for i, row in enumerate(rows):
            y = header_height + i * row_height
            card_h = row_height - 10
            rank = _share_list_rank(row, i + 1)
            if board == "Prospects":
                detail = svg_tag(row)
            else:
                positions = ", ".join(row.positions) if row.positions else "N/A"
                team = row.team or "FA"
                age = row.age if row.age is not None else "N/A"
                detail = f"{positions} | {team} | Age {age}"
            name_size = 25 if limit == 10 else 21
            detail_size = 15 if limit == 10 else 12
            rank_box = card_h - 12
            parts.extend([
                f'<rect x="64" y="{y}" width="952" height="{card_h}" rx="10" fill="#FBFAF6" stroke="#E2DFD3" stroke-width="1"/>',
                f'<rect x="82" y="{y + 6}" width="{rank_box}" height="{rank_box}" rx="8" fill="#E0EEE5"/>',
                f'<text x="{82 + rank_box / 2}" y="{y + card_h / 2 + 9}" text-anchor="middle" fill="#1E6B4A" font-size="{18 if limit == 20 else 22}" font-weight="700">{rank}</text>',
                f'<text x="154" y="{y + (31 if limit == 10 else 24)}" fill="#1A2426" font-size="{name_size}" font-weight="600">{escape(row.name)}</text>',
                f'<text x="154" y="{y + (57 if limit == 10 else 41)}" fill="#546064" font-size="{detail_size}" font-weight="500">{escape(detail)}</text>',
                f'<text x="842" y="{y + card_h / 2 + 8}" fill="#546064" font-size="{18 if limit == 20 else 21}" font-weight="600">{escape(rank_kind)}</text>',
            ])

    if (_prospect_publication_status() == "preliminary"
            and noun != "Redraft"
            and (noun != "Dynasty" or any(getattr(row, "is_prospect", False) for row in rows))):
        parts.append(
            f'<text x="1016" y="{height - 20}" text-anchor="end" fill="#1A2426" '
            'font-size="20" '
            'font-weight="600">Preliminary</text>'
        )
    scout_filters = (valuation or {}).get("scout_share_filters") or {}
    rank_note = ("Rank numbers are local to this graphic." if rows and not hasattr(rows[0], "share_rank")
                 else "" if not _any_share_rank(rows)
                 else "Ranks count within this filtered list."
                 if any(scout_filters.get(key) for key in scout_views.NARROWING_FILTERS)
                 else "Ranks shown are from the full board.")
    parts.extend([
        f'<text x="64" y="{height - 44}" fill="#546064" font-size="16" font-weight="500">{legend}Generated from the {board} tab filters. {rank_note}</text>',
        f'<text x="64" y="{height - 20}" fill="#1E6B4A" font-size="14" font-weight="600">valucast.app</text>',
        "</svg>",
    ])
    return "".join(parts)


def _draw_scout_png_caption(draw, parts):
    color = _GRAPHIC_PALETTE["muted"]
    caption = " · ".join(parts)
    font = _graphic_font(24)
    if font.getlength(caption) <= 968:
        draw.text((56, 139), caption, anchor="ls", font=_scout_fit_body_font(caption, 32, 968), fill=color)
        return 0

    split = 1
    while split < len(parts) - 1 and font.getlength(" · ".join(parts[:split + 1])) <= 968:
        split += 1
    draw.text((56, 139), " · ".join(parts[:split]), anchor="ls", font=font, fill=color)
    remaining = " · ".join(parts[split:])
    if font.getlength(remaining) <= 968:
        draw.text((56, 171), remaining, anchor="ls", font=font, fill=color)
    else:
        # Only a free-text search can exceed the second line. Keep its label and date legible.
        prefix = " · ".join([*parts[split:-2], "search: "])
        search = parts[-2].removeprefix("search: ")
        date = " · " + parts[-1]
        from PIL import Image, ImageDraw

        x = 56 + math.ceil(font.getlength(prefix))
        available = max(1, math.floor(1024 - x - font.getlength(date)))
        left, top, right, bottom = font.getbbox(search, anchor="ls")
        ink = Image.new("L", (max(1, right - left), max(1, bottom - top)))
        ImageDraw.Draw(ink).text((-left, -top), search, anchor="ls", font=font, fill=255)
        draw.text((56, 171), prefix, anchor="ls", font=font, fill=color)
        draw.bitmap((x, 171 + top), ink.resize((available, ink.height), Image.Resampling.LANCZOS), fill=color)
        draw.text((1024, 171), date, anchor="rs", font=font, fill=color)
    return 32


def _draw_scout_share_headings(draw, y, rank_x, name_x, number_x, metric, font, rank_font):
    muted = _GRAPHIC_PALETTE["muted"]
    draw.text((rank_x, y), "Rank", anchor="lm", font=rank_font, fill=muted)
    draw.text((name_x, y), "Player", anchor="lm", font=font, fill=muted)
    draw.text((number_x, y), metric, anchor="rm", font=font, fill=muted)


def _draw_scout_share_grid(draw, rows, limit, top, bottom, metric, numbers):
    c = _GRAPHIC_PALETTE
    columns = 2 if limit <= 50 else 4
    per_column = limit // columns
    cell_width = 968 // columns
    gap = 8
    name_size, rank_size, facts_size = {
        20: (26, 22, 17), 50: (16, 15, 12), 100: (13, 12, 0), 200: (13, 12, 0),
    }[limit]
    rank_font = _graphic_font(rank_size, bold=True)
    number_font = _graphic_font(name_size, bold=True)
    heading_font = _graphic_font(16 if limit == 20 else 12)
    ranks = [_share_list_rank(row, index) for index, row in enumerate(rows, 1)]
    rank_width = max(rank_font.getbbox(rank)[2] for rank in ranks)
    rank_gap = 12 if columns == 4 else gap
    rank_heading_font = _scout_fit_body_font("Rank", heading_font.size, rank_width + rank_gap - 2)
    number_width = max(heading_font.getlength(metric), max(number_font.getlength(n) for n in numbers))
    name_offset = gap + rank_width + rank_gap
    name_width = cell_width - name_offset - 2 * gap - number_width - 2
    if facts_size:
        facts = [(_share_facts("/".join(row.positions or ())) or "—")
                 + (f" · {row.team}" if _share_facts(row.team) else "") for row in rows]
        facts_font = _graphic_font(facts_size)
        widest_fact = max(facts_font.getlength(label) for label in facts)
        facts_width = min(cell_width // 4, max(widest_fact, heading_font.getlength("Pos · Team")))
        name_width -= facts_width + gap
    else:
        name_font = _graphic_font(name_size)
        surnames = [row.name.partition(" ")[2] or row.name for row in rows]
        while name_font.size > 1 and any(name_font.getbbox(s)[2] > name_width for s in surnames):
            name_font = _graphic_font(name_font.size - 1)
        position_font = _graphic_font(max(1, name_font.size - 1))

    for start in range(0, len(rows), per_column):
        column = start // per_column
        left = 56 + column * cell_width
        right = left + cell_width
        rank_x = left + gap
        name_x = left + name_offset
        number_x = right - gap
        _draw_scout_share_headings(draw, top - 19, rank_x, name_x, number_x, metric, heading_font, rank_heading_font)
        if facts_size:
            facts_x = number_x - number_width - gap - facts_width
            draw.text((facts_x, top - 19), "Pos · Team", anchor="lm", font=heading_font, fill=c["muted"])

        for offset, row in enumerate(rows[start:start + per_column]):
            index = start + offset
            y = top + offset * (bottom - top) // per_column
            next_y = top + (offset + 1) * (bottom - top) // per_column
            center = (y + next_y) // 2
            if offset % 2 == 0:
                draw.rectangle((left, y, right - 1, next_y - 1), fill=c["card_2"])
            draw.line((left, y, right - 1, y), fill=c["border"])
            if column:
                draw.line((left, y, left, next_y - 1), fill=c["line_strong"] if columns == 4 else c["border"])

            position = _share_facts(row.positions[0]) if not facts_size and row.positions else ""
            name = row.name
            first, space, rest = name.partition(" ")
            short = f"{first[:1]}. {rest}" if space else name
            if columns == 4:
                tag_width = position_font.getbbox(position)[2] if position else 0
                for candidate in (name, short):
                    width = (name_font.getlength(candidate + " ") + tag_width if position
                             else name_font.getbbox(candidate)[2])
                    if width <= name_width:
                        name = candidate
                        break
                else:
                    position = ""
                    name = short if name_font.getbbox(short)[2] <= name_width else rest or name
            else:
                name_font = _graphic_font(name_size)
                if _graphic_text_width(draw, name, name_font) > name_width:
                    name = short
                    while name_font.size > 11 and _graphic_text_width(draw, name, name_font) > name_width:
                        name_font = _graphic_font(name_font.size - 1)
                    name = _graphic_fit_text(draw, name, name_font, name_width)
            draw.text((rank_x, center), ranks[index], anchor="lm", font=rank_font, fill=c["green"])
            draw.text((name_x, center), name, anchor="lm", font=name_font, fill=c["text"])
            if position:
                position_x = name_x + name_font.getlength(name + " ")
                draw.text((position_x, center), position, anchor="lm", font=position_font, fill=c["muted"])
            if facts_size:
                facts_font = _scout_fit_body_font(facts[index], facts_size, facts_width)
                draw.text((facts_x, center), facts[index], anchor="lm", font=facts_font, fill=c["muted"])
            draw.text((number_x, center), numbers[index], anchor="rm", font=number_font, fill=c["text"])


def _scout_share_number(value, fantasy, missing="—"):
    if value is None:
        return missing
    return f"{value:.1f}" if fantasy else f"{value:.2f}"


def _scout_grade_share_png(rows, valuation, limit):
    from PIL import Image, ImageDraw

    c = _GRAPHIC_PALETTE
    height = 2400 if limit == 200 else 1350
    image = Image.new("RGB", (1080, height), c["bg"])
    draw = ImageDraw.Draw(image)
    fantasy = valuation["scout_share_filters"]["rank_by"] == "fantasy"
    title, caption_parts, descriptor, rank_note = _scout_share_png_labels(valuation, limit, len(rows), fantasy)
    if not _any_share_rank(rows):
        rank_note = ""
    metric = "Value" if fantasy else "Grade"
    values = [row.value if fantasy else row.scout_grade for row in rows]
    numbers = [_scout_share_number(value, fantasy) for value in values]

    def display(size):
        return _graphic_font(size, bold=True, family="display")

    draw.rectangle((0, 0, 1079, 11), fill=c["green"])
    _draw_share_lockup(image, draw, 1024, 56, right=True)
    title_size = _scout_share_font_size(title, 72, 685)
    draw.text((56, 91), title, anchor="ls", font=display(title_size), fill=c["text"])
    caption_shift = _draw_scout_png_caption(draw, caption_parts)
    footer_y = height - 142
    if not rows:
        draw.text((56, 239 + caption_shift), "No prospects found for this filter.", anchor="ls",
                  font=_graphic_font(32), fill=c["muted"])
    elif limit != 10:
        _draw_scout_share_grid(draw, rows, limit, 196 + caption_shift, footer_y, metric, numbers)
    else:
        ranks = [_share_list_rank(row, index) for index, row in enumerate(rows, 1)]
        low, high = 1, 56
        while low < high:
            size = (low + high + 1) // 2
            if max(display(size).getbbox(rank)[2] for rank in ranks) <= 76:
                low = size
            else:
                high = size - 1
        rank_font = display(low)
        name_x = 56 + max(rank_font.getbbox(rank)[2] for rank in ranks) + 16
        heading_font = _graphic_font(16)
        _draw_scout_share_headings(draw, 157 + caption_shift, 56, name_x, 1024, metric, heading_font, heading_font)
        row_top = 168 + caption_shift
        row_step = min(104, (footer_y - row_top) // 10)
        number_font = display(48)
        name_width = 1024 - max(number_font.getlength(label) for label in numbers) - 16 - name_x
        ball_asset = _GRAPHIC_FONT_DIR.parent / "brand" / "grade-ball-22.png"
        with (nullcontext() if fantasy else Image.open(ball_asset)) as ball:
            for index, row in enumerate(rows):
                y = row_top + row_step * index
                draw.rectangle((56, y, 1023, y + 1), fill=c["border"])
                draw.text((56, y + 49), ranks[index], anchor="ls", font=rank_font, fill=c["green"])
                name_font = _graphic_font(40, bold=True)
                while name_font.size > 22 and name_font.getlength(row.name) > name_width:
                    name_font = _graphic_font(name_font.size - 1, bold=True)
                name = _graphic_fit_text(draw, row.name, name_font, name_width)
                draw.text((name_x, y + 39), name, anchor="ls", font=name_font, fill=c["text"])
                meta = _share_facts("/".join(row.positions or ()), row.team, row.level)
                draw.text((name_x, y + 68), meta, anchor="ls", font=_scout_fit_body_font(meta, 24, name_width),
                          fill=c["muted"])
                draw.text((1024, y + 51), numbers[index], anchor="rs", font=number_font, fill=c["text"])
                value = values[index]
                if value is not None:
                    end = name_x + round((1024 - name_x) * value / 100)
                    draw.rounded_rectangle((name_x, y + 82, 1023, y + 91), radius=5, fill=c["track"])
                    if end > name_x:
                        draw.rounded_rectangle((name_x, y + 82, end - 1, y + 91), radius=5, fill=c["green"])
                    if ball is not None:
                        image.paste(ball, (end - 11, y + 76), ball)
    draw.rectangle((56, footer_y, 1023, footer_y + 1), fill=c["border"])
    draw.text((56, footer_y + 58), "valucast.app", anchor="ls", font=_graphic_font(32, bold=True), fill=c["green"])
    if not fantasy and _any_share_rank(rows):
        draw.text((1024, footer_y + 58), scout_org_share.POSITIONING, anchor="rs",
                  font=_graphic_font(26, bold=True), fill=c["green"])
    draw.text((56, footer_y + 97), descriptor, anchor="ls", font=_graphic_font(28),
              fill=c["muted"])
    if rank_note:
        draw.text((56, footer_y + 129), rank_note, anchor="ls", font=_graphic_font(24),
                  fill=c["muted"])
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _prospect_graphic_png(
    rows,
    *,
    limit,
    position=None,
    search=None,
    noun="Prospects",
    hero_kicker=None,
    footer_note=None,
    as_of=None,
    use_chart_history=False,
    valuation=None,
):
    """Render an Ahead of the Curve-style PNG for easy posting/saving.

    noun/hero_kicker/footer_note let other ranked boards (Dynasty, Redraft) reuse
    this renderer with their own labels; defaults keep the prospect output identical.
    """
    from PIL import Image, ImageDraw

    if guide := (valuation or {}).get("org_guide"):
        return guide.png(rows)
    if "scout_release_date" in (valuation or {}):
        return _scout_grade_share_png(rows, valuation, limit)

    # ponytail: reuse the module-level graphic helpers instead of re-defining them here
    font = _graphic_font
    text_width = _graphic_text_width
    fit_text = _graphic_fit_text

    def split_name_lines(draw, name, fnt, max_width):
        if text_width(draw, name, fnt) <= max_width:
            return [name]
        parts = (name or "").split()
        if len(parts) > 1:
            return [
                fit_text(draw, parts[0], fnt, max_width),
                fit_text(draw, " ".join(parts[1:]), fnt, max_width),
            ]
        return [fit_text(draw, name or "Unknown", fnt, max_width)]

    def abbrev_name(name):
        parts = (name or "").split()
        if len(parts) > 1:
            return f"{parts[0][0]}. {' '.join(parts[1:])}"
        return name or "Unknown"

    def level_text(row):
        if getattr(row, "is_draft_slot_only", False):
            return row.level
        return row.level or "MLB"

    def tag(row, *, age=False, compact=False):
        if noun not in {"Dynasty", "Redraft"}:
            return _share_facts("/".join(row.positions or ()), row.team, row.level)
        positions = "/".join(row.positions[:2]) if row.positions else "UT"
        lvl = level_text(row)
        if compact:
            # Position + level only (drop team) for tight dense cells.
            pieces = [positions]
            if lvl:
                pieces.append(str(lvl))
            return " - ".join(pieces)
        pieces = [row.team or "FA", positions]
        if lvl:
            pieces.append(str(lvl))
        if age and row.age is not None:
            pieces.append(f"Age {row.age}")
        return " - ".join(pieces)

    def hero_rank_heading(row):
        label = getattr(row, "share_rank_name", None) or ("position rank" if position else "list rank")
        return f"{label} {_share_list_rank(row, 1)}"

    def value_label(row):
        try:
            value = (valuation["rows"].get(row.id, {}).get("value") if valuation is not None
                     else getattr(row, "prospect_fantasy_value", row.value) if getattr(row, "is_prospect", False) else row.value)
            return f"{float(value):.1f}"
        except (TypeError, ValueError):
            return None

    def overall_label(row):
        rank = valuation["rows"].get(row.id, {}).get("rank") if valuation is not None else getattr(row, "fantasy_prospect_rank", None)
        if rank is not None:
            return f"{prospect_rank_label} ({valuation['label'] if valuation is not None else '5×5'}) #{rank}"
        return None

    def draw_chip(x, y, label, *, fill=None, fg=None, outline=None, fnt=None):
        if not label:
            return x
        fill = fill or _GRAPHIC_PALETTE["card_2"]
        fg = fg or muted
        outline = outline or border
        fnt = fnt or font(15, bold=True)
        pad_x = 13
        chip_w = text_width(draw, label, fnt) + pad_x * 2
        draw.rounded_rectangle((x, y, x + chip_w, y + 31), radius=8, fill=fill, outline=outline, width=1)
        draw.text((x + pad_x, y + 7), label, fill=fg, font=fnt)
        return x + chip_w + 8

    def note_label(row):
        if row.age is not None:
            return f"AGE {row.age}"
        eta = getattr(row, "eta", None)
        if eta:
            return f"ETA {eta}"
        return "BOARD RANK"

    def spark_points(row, x, y, w, h):
        history = chart_value_history(row) if use_chart_history else movement_value_history(row)
        spark = build_spark(history, width=w, height=h)
        if not spark:
            return None
        points = []
        for pair in spark["points"].split():
            px, py = pair.split(",")
            points.append((x + float(px), y + float(py)))
        return points, spark["direction"]

    # 200-deep boards get a taller canvas: 5-col dense grid = 40 rows x 52px.
    prospect_rank_label = (valuation or {}).get("prospect_rank_label", "Dynasty Prospect Rank")
    width, height = 1080, (2400 if limit >= 200 else 1350)
    bg = _GRAPHIC_PALETTE["bg"]
    card = _GRAPHIC_PALETTE["card"]
    card_2 = _GRAPHIC_PALETTE["card_2"]
    border = _GRAPHIC_PALETTE["border"]
    green = _GRAPHIC_PALETTE["green"]
    blue = _GRAPHIC_PALETTE["blue"]
    text = _GRAPHIC_PALETTE["text"]
    muted = _GRAPHIC_PALETTE["muted"]

    img = Image.new("RGB", (width, height), bg)
    _graphic_fill_background(img)
    draw = ImageDraw.Draw(img)

    scope = f"{position.upper()} " if position else ""
    subtitle_date = _editorial_date(as_of if as_of is not None else dd_store.generated_at)
    subtitle = f"Top {limit} {scope}{noun} from the current board"
    if search:
        subtitle = f"{subtitle} | {search}"
    if subtitle_date:
        subtitle = f"{subtitle} - {subtitle_date}"
    _graphic_header(img, draw, headline="AHEAD OF THE CURVE", subtitle=subtitle, tagline=f"Top {noun}")

    def draw_dense_prospect_grid(
        grid_rows,
        *,
        cols,
        cell_w,
        cell_h,
        start_x,
        start_y,
        show_tag=False,
        full_name=False,
        rank_size=14,
        name_size=14,
        tag_size=12,
        score_size=14,
    ):
        row_count = max(1, math.ceil(len(grid_rows) / cols))
        table_w = cols * cell_w
        table_h = row_count * cell_h
        draw.rectangle((start_x, start_y, start_x + table_w, start_y + table_h), fill=bg, outline=border, width=1)

        rank_font = font(rank_size, bold=True)
        name_font = font(name_size, bold=True)
        tag_font = font(tag_size, mono=True)
        score_font = font(score_size, bold=True, mono=True)

        for slot in range(row_count * cols):
            # Column-major: fill the first column top-to-bottom (ranks 1..row_count),
            # then the next column -- so a Top-50 reads 1-25 | 26-50 down each column.
            col, r = slot // row_count, slot % row_count
            x, y = start_x + col * cell_w, start_y + r * cell_h
            fill = card_2 if r % 2 == 0 else bg
            draw.rectangle((x, y, x + cell_w, y + cell_h), fill=fill)
            if col:
                draw.line((x, y, x, y + cell_h), fill=border, width=1)
            if r:
                draw.line((x, y, x + cell_w, y), fill=border, width=1)
            if slot >= len(grid_rows):
                continue

            row = grid_rows[slot]
            row_rank = slot + 1
            rank_text = _share_list_rank(row, row_rank)
            score = value_label(row) or "--"
            # Wider right margin on the 2-col (tagged) layout so the value clears the
            # column divider instead of creeping into the next column.
            score_margin = 16 if show_tag else 10
            score_x = x + cell_w - score_margin - text_width(draw, score, score_font)
            text_y = y + max(8, (cell_h - name_size) // 2 - 1)

            draw.text((x + 10, text_y), rank_text, fill=blue, font=rank_font)
            draw.text((score_x, text_y - 1), score, fill=green, font=score_font)

            name_x = x + (68 if show_tag else 48)
            if show_tag:
                tag_x = x + cell_w - 170
                # Bound the tag so it always stops short of the value (no overlap).
                tag_text = fit_text(draw, tag(row, compact=True), tag_font, max(36, score_x - tag_x - 10))
                draw.text((tag_x, text_y + 2), tag_text, fill=muted, font=tag_font)
                name_max = max(72, tag_x - name_x - 10)
            else:
                name_max = max(54, score_x - name_x - 8)
            draw.text(
                (name_x, text_y),
                fit_text(draw, row.name if full_name else abbrev_name(row.name), name_font, name_max),
                fill=text,
                font=name_font,
            )

    if not rows:
        _graphic_glass_panel(img, draw, (48, 225, 1032, 360), radius=12)
        draw.text((76, 276), "No prospects found for this filter.", fill=text, font=font(30, bold=True))
    elif limit <= 10:
        # Compact variant for position top-10s: same voice, less empty space.
        hero = rows[0]
        leader = hero_kicker or ("POSITION LEADER" if position else "TOP PROSPECT")
        _graphic_glass_panel(img, draw, (48, 226, 1032, 532), radius=12)
        draw.text((70, 252), leader, fill=muted, font=font(20, bold=True))
        draw.text((70, 282), hero_rank_heading(hero).upper(), fill=muted, font=font(16, bold=True))
        hero_name_font = font(43, bold=True, family="display")
        hero_name_lines = split_name_lines(draw, hero.name, hero_name_font, 540)
        for line_idx, line in enumerate(hero_name_lines):
            draw.text((70, 320 + line_idx * 50), line, fill=text, font=hero_name_font)
        draw.text((70, 386 + (len(hero_name_lines) - 1) * 44), fit_text(draw, tag(hero, age=True), font(20, mono=True), 540), fill=muted, font=font(20, mono=True))

        value = value_label(hero)
        draw.rounded_rectangle((650, 320, 990, 462), radius=10, fill=_GRAPHIC_PALETTE["card_2"], outline=_GRAPHIC_PALETTE["border"], width=1)
        draw.text((672, 342), "VALUCAST VALUE", fill=muted, font=font(15, bold=True))
        draw.text((672, 366), value or "--", fill=green, font=font(46, bold=True, mono=True, family="display"))
        draw_chip(70, 469, overall_label(hero), fill=card, fg=muted, outline=border)
        draw_chip(810, 392, "current board", fill=card, fg=muted, outline=border, fnt=font(14, bold=True))
        spark = spark_points(hero, 670, 484, 260, 34)
        if spark:
            _glow_polyline(img, draw, spark[0], green if spark[1] == "up" else muted, body=3, core=1.4, blur=6)
            draw.text((670, 522), "RECENT MOVEMENT", fill=muted, font=font(15, bold=True))

        grid_rows = rows[1:10]
        cols = 3
        cell_w, cell_h = 312, 166
        start_x, start_y = 48, 568
        for idx, row in enumerate(grid_rows):
            col, r = idx % cols, idx // cols
            x, y = start_x + col * (cell_w + 24), start_y + r * (cell_h + 18)
            draw.rounded_rectangle((x, y, x + cell_w, y + cell_h), radius=8, fill=card_2, outline=border, width=1)
            draw.text((x + 18, y + 16), _share_list_rank(row, idx + 2), fill=blue, font=font(21, bold=True))
            # One line, stepping the size down to fit: two wrapped 24pt lines
            # (y+52 and y+79, ~28px tall) collided with the tag at y+98 on long
            # names like "Pete Crow-Armstrong".
            for name_size in (24, 21, 18):
                card_name_font = font(name_size, bold=True)
                if text_width(draw, row.name, card_name_font) <= 274:
                    break
            draw.text((x + 18, y + 52), fit_text(draw, row.name, card_name_font, 274), fill=text, font=card_name_font)
            draw.text((x + 18, y + 90), fit_text(draw, tag(row), font(16), 274), fill=muted, font=font(16))
            draw.text((x + cell_w - 86, y + 20), note_label(row), fill=muted, font=font(14, bold=True))
            draw.line((x + 18, y + 120, x + cell_w - 18, y + 120), fill=border, width=1)
            draw.text((x + 18, y + 132), "VAL", fill=muted, font=font(13, bold=True))
            cell_val = value_label(row) or "--"
            cell_val_font = font(26, bold=True, mono=True)
            draw.text(
                (x + cell_w - 18 - text_width(draw, cell_val, cell_val_font), y + 126),
                cell_val, fill=green, font=cell_val_font,
            )
    elif limit >= 50:
        if limit <= 50:
            draw_dense_prospect_grid(
                rows,
                cols=2,
                cell_w=492,
                cell_h=41,
                start_x=48,
                start_y=226,
                show_tag=True,
                full_name=True,
                rank_size=15,
                name_size=16,
                tag_size=12,
                score_size=16,
            )
        else:
            # 4 wider columns instead of 5 so FULL names fit (7/2 request) —
            # 100 rows = 25x41px fits the 1350 canvas, 200 = 50x41 fits 2400.
            draw_dense_prospect_grid(
                rows,
                cols=4,
                cell_w=246,
                cell_h=41,
                start_x=48,
                start_y=226,
                show_tag=False,
                full_name=True,
                rank_size=12,
                name_size=13,
                score_size=13,
            )
    else:
        hero = rows[0]
        leader = hero_kicker or ("POSITION LEADER" if position else "TOP PROSPECT")
        _graphic_glass_panel(img, draw, (48, 226, 418, 540), radius=12)
        draw.text((70, 252), leader, fill=muted, font=font(20, bold=True))
        draw.text((70, 282), hero_rank_heading(hero).upper(), fill=muted, font=font(15, bold=True))
        hero_name_font = font(31, bold=True, family="display")
        hero_name_lines = split_name_lines(draw, hero.name, hero_name_font, 320)
        for line_idx, line in enumerate(hero_name_lines):
            draw.text((70, 322 + line_idx * 37), line, fill=text, font=hero_name_font)
        draw.text((70, 398 + (len(hero_name_lines) - 1) * 26), fit_text(draw, tag(hero), font(18, mono=True), 320), fill=muted, font=font(18, mono=True))
        hero_value = value_label(hero)
        draw.text((70, 455), f"VAL {hero_value or '--'}", fill=green, font=font(39, bold=True, mono=True, family="display"))
        draw.text((70, 503), "REDRAFT VALUE" if noun == "Redraft" else "DYNASTY VALUE", fill=muted, font=font(16, bold=True))

        supports = rows[1:5]
        for idx, row in enumerate(supports):
            x = 435 + (idx % 2) * 307
            y = 226 + (idx // 2) * 164
            _graphic_glass_panel(img, draw, (x, y, x + 291, y + 149), radius=12)
            draw.text((x + 18, y + 18), _share_list_rank(row, idx + 2), fill=blue, font=font(19, bold=True))
            support_name_font = font(20, bold=True)
            support_name_lines = split_name_lines(draw, row.name, support_name_font, 250)
            for line_idx, line in enumerate(support_name_lines[:2]):
                draw.text((x + 18, y + 44 + line_idx * 23), line, fill=text, font=support_name_font)
            support_tag_y = _graphic_support_tag_y(
                y, len(support_name_lines), one_line_offset=76, wrapped_offset=91
            )
            draw.text((x + 18, support_tag_y), fit_text(draw, tag(row), font(14, mono=True), 250), fill=muted, font=font(14, mono=True))
            draw.line((x + 16, y + 104, x + 275, y + 104), fill=border, width=1)
            draw.text((x + 16, y + 118), note_label(row), fill=muted, font=font(14, bold=True))
            sup_val = value_label(row) or "--"
            sup_val_font = font(22, bold=True, mono=True)
            draw.text((x + 275 - text_width(draw, sup_val, sup_val_font), y + 112), sup_val, fill=green, font=sup_val_font)

        rest = rows[5:20]
        cols = 3
        cell_w, cell_h = 328, 122
        start_x, start_y = 48, 562
        for idx, row in enumerate(rest):
            col, r = idx % cols, idx // cols
            x, y = start_x + col * cell_w, start_y + r * cell_h
            fill = card_2 if r % 2 == 0 else bg
            draw.rectangle((x, y, x + cell_w, y + cell_h), fill=fill)
            if col:
                draw.line((x, y, x, y + cell_h), fill=border, width=1)
            if r:
                draw.line((x, y, x + cell_w, y), fill=border, width=1)
            draw.text((x + 14, y + 14), _share_list_rank(row, idx + 6), fill=blue, font=font(19, bold=True))
            draw.text((x + cell_w - 14, y + 16), note_label(row), fill=muted, font=font(14, bold=True), anchor="ra")
            draw.text((x + 14, y + 50), fit_text(draw, row.name, font(22, bold=True), 290), fill=text, font=font(22, bold=True))
            draw.text((x + 14, y + 84), fit_text(draw, tag(row), font(18), 230), fill=muted, font=font(18))
            rest_val = value_label(row) or "--"
            rest_val_font = font(20, bold=True, mono=True)
            draw.text((x + cell_w - 14 - text_width(draw, rest_val, rest_val_font), y + 82), rest_val, fill=green, font=rest_val_font)

    footer = footer_note or f"VC Scout evaluates MLB potential. {prospect_rank_label} reflects long-term fantasy value."
    if any(getattr(row, "is_draft_slot_only", False) for row in rows):
        footer = "* Draft estimate. " + footer
    _graphic_footer(
        draw, right_note=footer, card_height=height,
        prospects=(noun != "Redraft" and
                   (noun != "Dynasty" or any(getattr(row, "is_prospect", False) for row in rows))),
    )
    output = io.BytesIO()
    img.save(output, format="PNG", optimize=True)
    return output.getvalue()


_GRAPHIC_PALETTE = {
    "bg": (244, 242, 235),
    "card": (251, 250, 246),
    "card_2": (255, 255, 255),
    "border": (226, 223, 211),
    "line_strong": (127, 138, 134),
    "text": (26, 36, 38),
    "muted": (84, 96, 100),
    "brand": (200, 50, 58),
    "green": (30, 107, 74),
    "track": (194, 209, 199),
    "clay": (133, 56, 0),
    "up": (11, 95, 165),
    "amber": (122, 107, 0),
    "hot": (133, 56, 0),
    "cold": (11, 95, 165),
    "mid": (99, 110, 114),
}
# Existing share layouts use these names for emphasis and secondary text.
_GRAPHIC_PALETTE.update({
    key: _GRAPHIC_PALETTE[token] for key, token in (
        ("teal", "green"), ("blue", "muted"), ("slate", "muted"),
    )
})


def _graphic_fill_background(img):
    img.paste(_GRAPHIC_PALETTE["bg"], (0, 0, *img.size))


def _graphic_glass_panel(img, draw, box, *, radius=14, fill=None, border=None):
    """Draw a light card on the Day share canvas."""
    fill = fill or _GRAPHIC_PALETTE["card"]
    border = border or _GRAPHIC_PALETTE["border"]
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=border, width=1)


def _aa_strokes(img, pts, lines, *, node_fill=None, node_r=0, ring=None, ring_r=0, ring_w=0, ss=4):
    """Anti-alias Pillow's hard polyline strokes (ImageDraw has no AA, which made the rolling
    header curves look 8-bit/blocky): draw on an ss-supersampled layer sized to the curve's
    bbox, then downscale LANCZOS and composite. `lines` = [(rgb, width), ...]; optional
    white-hot node + outline ring at the last point. Cheap — supersamples only the bbox."""
    from PIL import Image, ImageDraw
    if not pts or len(pts) < 2:
        return
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    pad = max([w for _, w in lines] + [node_r, ring_r + ring_w, 2]) + 2
    x0 = int(min(xs) - pad)
    y0 = int(min(ys) - pad)
    bw = max(1, int(max(xs) + pad) - x0)
    bh = max(1, int(max(ys) + pad) - y0)
    layer = Image.new("RGBA", (bw * ss, bh * ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    sp = [((x - x0) * ss, (y - y0) * ss) for x, y in pts]
    for rgb, wid in lines:
        d.line(sp, fill=rgb + (255,), width=max(1, int(wid)) * ss, joint="curve")
    nx, ny = sp[-1]
    if ring is not None and ring_r:
        d.ellipse((nx - ring_r * ss, ny - ring_r * ss, nx + ring_r * ss, ny + ring_r * ss),
                  outline=ring + (255,), width=max(1, ring_w) * ss)
    if node_fill is not None and node_r:
        d.ellipse((nx - node_r * ss, ny - node_r * ss, nx + node_r * ss, ny + node_r * ss),
                  fill=node_fill + (255,))
    aa = layer.resize((bw, bh), Image.LANCZOS)
    img.paste(aa, (x0, y0), aa)


def _glow_polyline(img, draw, pts, color, *, body=4, core=1.6, blur=8, node=True):
    """Glossy trend line: wide soft bloom + saturated body + bright near-white core +
    optional hot node. Pure Pillow — shared by every sparkline/trend draw. Crisp strokes
    are anti-aliased (supersampled) so the curve doesn't render 8-bit/blocky."""
    from PIL import Image, ImageDraw, ImageFilter
    if not pts or len(pts) < 2:
        return
    hot = tuple(min(255, int(c + (255 - c) * 0.75)) for c in color)
    glow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(glow).line(pts, fill=color + (150,), width=int(body) * 3, joint="curve")
    glow = glow.filter(ImageFilter.GaussianBlur(blur))
    img.paste(glow, (0, 0), glow)
    _aa_strokes(img, pts, [(color, int(body)), (hot, max(1, round(core)))],
                node_fill=(hot if node else None), node_r=(5 if node else 0))


def _graphic_brand_curve(img, draw, *, value_history=None, x0=560, y0=130, x1=1016, y1=42, power=2.4, color=None):
    """Draw the player's rolling value curve, or the legacy banner's decorative arc."""
    from PIL import Image, ImageDraw, ImageFilter

    color = color or _GRAPHIC_PALETTE["text"]
    pts = None
    spark = build_spark(value_history, width=(x1 - x0), height=(y0 - y1)) if value_history else None
    if spark and spark.get("points"):
        try:
            real = [(x0 + float(px), y1 + float(py)) for px, py in (p.split(",") for p in spark["points"].split())]
        except (ValueError, KeyError):
            real = []
        if len(real) >= 2:
            pts = real
    if pts is None:
        n = 56
        pts = [(x0 + (x1 - x0) * (i / n), y0 - (y0 - y1) * ((i / n) ** power)) for i in range(n + 1)]
    nx, ny = pts[-1]
    hot = tuple(min(255, int(c + (255 - c) * 0.75)) for c in color)   # near-white core / node

    # 1) wide soft bloom (blurred)
    glow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.line(pts, fill=color + (150,), width=16, joint="curve")
    gd.ellipse((nx - 34, ny - 34, nx + 34, ny + 34), fill=color + (120,))
    glow = glow.filter(ImageFilter.GaussianBlur(11))
    img.paste(glow, (0, 0), glow)

    # 2+3) saturated body + bright core + hot node/ring, anti-aliased (supersampled bbox)
    _aa_strokes(img, pts, [(color, 5), (hot, 2)],
                node_fill=hot, node_r=6, ring=color, ring_r=12, ring_w=2)


def _draw_glass_text(img, draw, xy, text, font):
    """Paint the wordmark for share images and the site preview banner."""
    # The legacy banner generator still passes a size-bearing Pillow font.
    size = getattr(font, "size", font)
    draw.text(xy, text, font=_graphic_font(size, bold=True, family="wordmark"), fill=_GRAPHIC_PALETTE["text"])


def _draw_share_lockup(img, draw, x, y, *, right=False):
    font = _graphic_font(44, bold=True, family="display")
    if right:
        x -= 56 + 8 + round(draw.textlength("ValuCast", font=font))
    _paste_brand_mark(img, x, y, size=56)
    draw.text((x + 56 + 8, y + 28), "ValuCast", anchor="lm", font=font, fill=_GRAPHIC_PALETTE["text"])


def _graphic_header(
    img,
    draw,
    *,
    headline,
    subtitle,
    extra_line=None,
    tagline=None,
    value_history=None,
    decorative_curve=False,
):
    text = _GRAPHIC_PALETTE["text"]
    muted = _GRAPHIC_PALETTE["muted"]
    green = _GRAPHIC_PALETTE["green"]

    spark = build_spark(value_history) if value_history else None
    if spark:
        direction = spark["direction"]
        accent = {"up": _GRAPHIC_PALETTE["up"], "down": _GRAPHIC_PALETTE["clay"], "flat": muted}[direction]
        _graphic_brand_curve(img, draw, value_history=value_history, color=accent)
    elif decorative_curve:
        _graphic_brand_curve(img, draw)
    _draw_share_lockup(img, draw, 48, 26)
    if tagline:
        draw.text((112, 86), tagline, fill=muted, font=_graphic_font(18, bold=True))
    if spark:
        if direction != "flat":
            tip, base = (136, 145) if direction == "up" else (145, 136)
            draw.polygon(((560, base), (565, tip), (570, base)), fill=accent)
        sign = {"up": "+", "down": "−", "flat": ""}[direction]
        draw.text((574, 132), f'VALUE  {sign}{abs(spark["delta"]):.1f} over {spark["window_days"]}d',
                  fill=accent, font=_graphic_font(14, bold=True))
    sub_font = _graphic_font(22)
    draw.text((48, 152), _graphic_fit_text(draw, subtitle, sub_font, 940), fill=text, font=sub_font)
    if extra_line:
        draw.text((48, 183), extra_line, fill=green, font=_graphic_font(15, bold=True))


def _graphic_footer(draw, *, right_note=None, card_height=1350, prospects=False):
    card = _GRAPHIC_PALETTE["card"]
    border = _GRAPHIC_PALETTE["border"]
    muted = _GRAPHIC_PALETTE["muted"]

    foot_y = card_height - 68
    draw.rounded_rectangle((48, foot_y, 1032, foot_y + 46), radius=8, fill=card, outline=border, width=1)
    preliminary = prospects and _prospect_publication_status() == "preliminary"
    brand = "valucast.app | Preliminary" if preliminary else "valucast.app"
    brand_font = _graphic_font(22)
    draw.text((60, foot_y + 10), brand, fill=muted, font=brand_font)
    if right_note:
        note_font = _graphic_font(16)
        if preliminary:
            available = 1018 - 60 - _graphic_text_width(draw, brand, brand_font) - 24
            right_note = _graphic_fit_text(draw, right_note, note_font, available)
        draw.text(
            (1032 - 14 - _graphic_text_width(draw, right_note, note_font), foot_y + 14),
            right_note,
            fill=muted,
            font=note_font,
        )


@lru_cache(maxsize=2)
def _graphic_svg_brand_asset(filename):
    return (Path(__file__).parent / "static" / "brand" / filename).read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def _graphic_svg_font():
    """SVGs shared as images cannot load a separately hosted web font."""
    faces = []
    for name, stem, weight, stretch in (
        ("Public Sans", "PublicSans", "100 900", "100%"),
        ("Bricolage Grotesque", "BricolageGrotesque", "200 800", "75% 100%"),
    ):
        data = b64encode((_GRAPHIC_FONT_DIR / f"{stem}.woff2").read_bytes()).decode("ascii")
        faces.append(f'@font-face {{font-family:"{name}";font-weight:{weight};font-stretch:{stretch};'
                     f'src:url(data:font/woff2;base64,{data}) format("woff2")}}')
    return "".join(faces)


_GRAPHIC_FONT_DIR = Path(__file__).parent / "static" / "fonts"
_GRAPHIC_FACES = {
    "body": ("PublicSans-Graphics.ttf", 600),
    "display": ("BricolageGrotesque-Graphics.ttf", 700),
    "wordmark": ("Archivo[wdth,wght].ttf", 800),
}


@lru_cache(maxsize=128)
def _graphic_font(size, *, bold=False, serif=False, mono=False, width=100, family="body"):
    from PIL import ImageFont

    filename, bold_weight = _GRAPHIC_FACES[family]
    try:
        # Match the approved lettering even when Pillow has optional RAQM shaping.
        font = ImageFont.truetype(str(_GRAPHIC_FONT_DIR / filename), size, layout_engine=ImageFont.Layout.BASIC)
        settings = {b"weight": bold_weight if bold else 500, b"width": width, b"optical size": size}
        axes = font.get_variation_axes()
        font.set_variation_by_axes([
            min(axis["maximum"], max(axis["minimum"], settings.get(axis["name"].lower(), axis["default"])))
            for axis in axes
        ])
        return font
    except OSError:
        pass

    candidates = []
    if sys.platform.startswith("win"):
        root = Path(os.environ.get("WINDIR", "C:\\Windows")) / "Fonts"
        if serif:
            candidates += [root / ("georgiab.ttf" if bold else "georgia.ttf")]
        candidates += [root / ("segoeuib.ttf" if bold else "segoeui.ttf")]
        candidates += [root / ("arialbd.ttf" if bold else "arial.ttf")]
    if serif:
        candidates += [
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf"),
        ]
    candidates += [
        Path(
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
            if bold
            else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
        ),
        Path("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"),
    ]
    for candidate in candidates:
        try:
            return ImageFont.truetype(str(candidate), size, layout_engine=ImageFont.Layout.BASIC)
        except OSError:
            continue
    return ImageFont.load_default()


def _graphic_text_width(draw, text, fnt):
    box = draw.textbbox((0, 0), text, font=fnt)
    return box[2] - box[0]


def _graphic_fit_text(draw, text, fnt, max_width):
    text = str(text or "")
    if _graphic_text_width(draw, text, fnt) <= max_width:
        return text
    trimmed = text
    while trimmed and _graphic_text_width(draw, trimmed + "...", fnt) > max_width:
        trimmed = trimmed[:-1]
    return (trimmed.rstrip() + "...") if trimmed else "..."


def _graphic_wrap_text(draw, text, fnt, max_width, max_lines=3):
    words = str(text or "").split()
    lines = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if not current or _graphic_text_width(draw, candidate, fnt) <= max_width:
            current = candidate
            continue
        lines.append(current)
        current = word
        if len(lines) >= max_lines:
            break
    if current and len(lines) < max_lines:
        lines.append(current)
    if len(lines) == max_lines and words:
        lines[-1] = _graphic_fit_text(draw, lines[-1], fnt, max_width)
    return lines


def _graphic_support_tag_y(base_y: int, line_count: int, *, one_line_offset: int, wrapped_offset: int) -> int:
    """Return the tag baseline for compact share-card support cells."""
    return base_y + (wrapped_offset if line_count > 1 else one_line_offset)


_GRAPHIC_DANGLING_READ_WORDS = {
    "a",
    "an",
    "and",
    "at",
    "for",
    "her",
    "his",
    "in",
    "of",
    "or",
    "the",
    "to",
    "with",
}


def _graphic_last_sentence_boundary(text):
    for idx in range(len(text) - 1, -1, -1):
        char = text[idx]
        if char not in ".!?":
            continue
        prev_char = text[idx - 1] if idx else ""
        next_char = text[idx + 1] if idx + 1 < len(text) else ""
        if prev_char.isdigit() and next_char.isdigit():
            continue
        if not next_char or next_char.isspace():
            return idx
    return -1


def _graphic_wrap_read_text(draw, text, fnt, max_width, max_lines=4):
    """Fit player-card prose without hard-clipping mid-thought."""
    max_lines = max(1, int(max_lines or 1))
    text = " ".join(str(text or "").split())
    if not text:
        return []
    full_lines = _graphic_wrap_text(
        draw, text, fnt, max_width, max_lines=max_lines + 1
    )
    if len(full_lines) <= max_lines:
        return full_lines

    best = ""
    words = text.split()
    for idx in range(1, len(words) + 1):
        candidate = " ".join(words[:idx])
        candidate_lines = _graphic_wrap_text(
            draw, candidate, fnt, max_width, max_lines=max_lines + 1
        )
        if len(candidate_lines) > max_lines:
            break
        best = candidate

    if not best:
        return [_graphic_fit_text(draw, "...", fnt, max_width)]

    sentence_boundary = _graphic_last_sentence_boundary(best)
    if sentence_boundary >= 90:
        return _graphic_wrap_text(
            draw, best[: sentence_boundary + 1], fnt, max_width, max_lines=max_lines
        )

    clipped_words = best.rstrip(",;:").split()
    while (
        len(clipped_words) > 1
        and clipped_words[-1].strip(".,;:").lower() in _GRAPHIC_DANGLING_READ_WORDS
    ):
        clipped_words.pop()
    clipped = " ".join(clipped_words).rstrip(",;:")
    lines = _graphic_wrap_text(draw, clipped, fnt, max_width, max_lines=max_lines)
    if not lines:
        return []
    last = lines[-1].rstrip(".")
    while last and _graphic_text_width(draw, last + "...", fnt) > max_width:
        parts = last.split()
        last = " ".join(parts[:-1]) if len(parts) > 1 else last[:-1].rstrip()
    lines[-1] = f"{last.rstrip(',;:')}..." if last else "..."
    return lines[:max_lines]


def _graphic_read_excerpt(text, limit):
    return " ".join(_READ_SENTENCE_SPLIT.split(text or "", limit)[:limit])


def _graphic_stat_value(value, key):
    if not isinstance(value, (int, float)):
        return str(value or "")
    if key in {"avg", "obp", "slg", "ops", "iso"}:
        return f"{value:.3f}"
    if key in {"k_pct", "bb_pct", "k_bb_pct"}:
        return f"{value:.1f}%"
    if key in {"era", "whip", "k_per_9", "bb_per_9"}:
        return f"{value:.2f}"
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.1f}"


def _graphic_prose_stat(value, key):
    if not isinstance(value, (int, float)):
        return None
    text = _graphic_stat_value(value, key)
    if key in {"avg", "obp", "slg", "ops", "iso"} and text.startswith("0."):
        return text[1:]
    return text


def _graphic_ordinal(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return ""
    if 10 <= number % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    return f"{number}{suffix}"


def _graphic_join(parts):
    parts = [part for part in parts if part]
    if len(parts) <= 1:
        return parts[0] if parts else ""
    if len(parts) == 2:
        return f"{parts[0]} and {parts[1]}"
    return f"{', '.join(parts[:-1])}, and {parts[-1]}"


def _graphic_level_phrase(row):
    labels = {
        "A": "Single-A",
        "A+": "High-A",
        "AA": "Double-A",
        "AAA": "Triple-A",
        "MLB": "the majors",
    }
    if getattr(row, "is_prospect", False) and row.level == "MLB":
        if row.age is not None:
            return f"At {row.age}, on the latest MiLB sample"
        return "On the latest MiLB sample"
    level = labels.get(row.level, row.level)
    if row.age is not None and level:
        return f"At {row.age} in {level}"
    if row.age is not None:
        return f"At {row.age}"
    if level:
        return f"In {level}"
    return "In the current sample"


def _graphic_sample_phrase(row, context, line):
    sample = context.get("stat_line_sample")
    unit = context.get("stat_line_sample_unit")
    if not isinstance(sample, (int, float)) or not unit:
        if isinstance(line.get("pa"), (int, float)):
            sample, unit = line["pa"], "PA"
        elif isinstance(line.get("ip"), (int, float)):
            sample, unit = line["ip"], "IP"
    if not isinstance(sample, (int, float)) or not unit:
        return ""
    number = str(int(sample)) if float(sample).is_integer() else f"{float(sample):.1f}"
    return f" over {number} {unit}"


def _graphic_combined_sample_phrase(line):
    """`over N PA/IP` from the combined line's OWN sample, so the read sample matches
    the label/bars line (not the thinner current-level context sample)."""
    pitcher = any(key in line for key in ("era", "whip", "k_per_9", "bb_per_9", "k_bb_pct"))
    sample = line.get("sample")
    if not isinstance(sample, (int, float)):
        sample = line.get("ip") if pitcher else line.get("pa")
    if not isinstance(sample, (int, float)):
        return ""
    unit = line.get("sample_unit") or ("IP" if pitcher else "PA")
    number = str(int(sample)) if float(sample).is_integer() else f"{float(sample):.1f}"
    levels = prospect_percentiles.named_sample_levels(line.get("levels"))
    sample_text = f" over {number} {unit}"
    if not levels:
        return sample_text
    preposition = "across" if len(levels) > 1 else "in"
    return f"{sample_text} {preposition} {_graphic_join(levels)}"


def _graphic_sample_context_label(row, context):
    label = getattr(row, "sample_context_label", None)
    if label:
        return str(label)
    sample = context.get("stat_line_sample")
    unit = context.get("stat_line_sample_unit")
    if not isinstance(sample, (int, float)) or not unit:
        return ""
    number = str(int(sample)) if float(sample).is_integer() else f"{float(sample):.1f}"
    level = context.get("stat_line_level") or getattr(row, "level", None)
    current = f"Current {level}: {number} {unit}" if level else f"Current sample: {number} {unit}"
    return current


def _graphic_context_sample_season(context):
    try:
        return int(float(context.get("stat_line_sample_season")))
    except (TypeError, ValueError):
        return None


def _graphic_updated_year(row):
    candidates = [
        getattr(row, "updated_at", None),
        getattr(row, "metadata", {}).get("updated_at") if isinstance(getattr(row, "metadata", None), dict) else None,
        getattr(row, "metadata", {}).get("last_updated") if isinstance(getattr(row, "metadata", None), dict) else None,
        dd_store.generated_at,
    ]
    for candidate in candidates:
        text = str(candidate or "")[:4]
        if text.isdigit():
            return int(text)
    return None


def _graphic_availability_status(row):
    context = getattr(row, "availability_context", {})
    if isinstance(context, dict):
        for key in ("status", "availability_status"):
            status = _enum_key(context.get(key))
            if _is_unavailable_status(status):
                return "rehab" if any(part.startswith("rehab") for part in status.split("_")) else "injured"
        return _enum_key(context.get("status"))
    return ""


def _graphic_availability_badge(row):
    """Short caution label for genuine availability risks; None otherwise.

    Only injured / rehab / inactive get a share-card badge — thin-sample is a data
    caveat already shown via the sample-context line, not an availability flag.
    """
    return {
        "injured": "INJURED",
        "rehab": "REHAB",
        "stale_or_inactive": "INACTIVE",
    }.get(
        _graphic_availability_status(row)
    )


def _graphic_stale_stat_context(row, context):
    sample_season = _graphic_context_sample_season(context)
    updated_year = _graphic_updated_year(row)
    return (
        context.get("stat_line_source_kind") == "latest_milb_history"
        or (
            sample_season is not None
            and updated_year is not None
            and sample_season < updated_year
        )
    )


def _graphic_read_intro(row, last, core, sample, context, *, combined=False):
    if combined and row.level != "MLB":
        level_phrase = f"At {row.age}" if row.age is not None else "In the combined sample"
    else:
        level_phrase = _graphic_level_phrase(row)
    sample_season = _graphic_context_sample_season(context)
    sample_label = f"{sample_season} MiLB sample" if sample_season else "latest MiLB sample"
    stale = _graphic_stale_stat_context(row, context)
    injured = _graphic_availability_status(row) == "injured"
    rehab = _graphic_availability_status(row) == "rehab"
    if injured and stale:
        return f"{level_phrase}, {last} is currently injured; this read leans on the {sample_label}: {core}{sample}."
    if injured:
        return f"{level_phrase}, {last} is currently injured, so availability is a real risk; he has {core}{sample}."
    if rehab and stale:
        return f"{level_phrase}, {last} is on a rehab assignment; this read leans on the {sample_label}: {core}{sample}."
    if rehab:
        return f"{level_phrase}, {last} is currently rehabbing, so availability remains a risk; he has {core}{sample}."
    if stale:
        return f"{level_phrase}, {last} has no current stat line; this read leans on the {sample_label}: {core}{sample}."
    return f"{level_phrase}, {last} has put up {core}{sample}."


def _graphic_last_name(name):
    parts = str(name or "").split()
    return parts[-1] if parts else "This profile"


def _graphic_hitter_callout(key, line, pct):
    value = _graphic_prose_stat(line.get(key), key)
    if value is None or pct is None:
        return None
    ord_pct = _graphic_ordinal(pct)
    if key == "ops":
        return f"{value} OPS ({ord_pct} percentile)"
    if key == "iso":
        return f"{value} ISO ({ord_pct} percentile)"
    if key == "k_pct":
        return f"{value} K rate ({ord_pct} percentile contact)"
    if key == "bb_pct":
        return f"{value} walk rate ({ord_pct} percentile)"
    if key == "avg":
        return f"{value} AVG ({ord_pct} percentile)"
    if key == "obp":
        return f"{value} OBP ({ord_pct} percentile)"
    if key == "slg":
        return f"{value} SLG ({ord_pct} percentile)"
    return None


def _graphic_pitcher_callout(key, line, pct):
    value = _graphic_prose_stat(line.get(key), key)
    if value is None or pct is None:
        return None
    ord_pct = _graphic_ordinal(pct)
    if key == "k_per_9":
        return f"{value} K/9 ({ord_pct} percentile bat-missing)"
    if key == "bb_per_9":
        return f"{value} BB/9 ({ord_pct} percentile command)"
    if key == "k_bb_pct":
        return f"{value} K-BB% ({ord_pct} percentile)"
    if key == "era":
        return f"{value} ERA ({ord_pct} percentile)"
    if key == "whip":
        return f"{value} WHIP ({ord_pct} percentile)"
    return None


def _graphic_best_single_read(best_line, best_level, stat_percentiles, last):
    """Read off the best single-level 2026 sample when the current level is too thin."""
    role_is_pitcher = any(
        key in best_line for key in ("era", "whip", "k_per_9", "bb_per_9", "k_bb_pct")
    )
    unit = "IP" if role_is_pitcher else "PA"
    sample = best_line.get("sample")
    if role_is_pitcher:
        era = _graphic_prose_stat(best_line.get("era"), "era")
        whip = _graphic_prose_stat(best_line.get("whip"), "whip")
        core = " / ".join(
            part for part in (f"{era} ERA" if era else None, f"{whip} WHIP" if whip else None) if part
        ) or "a steady arm shape"
        keys = ("k_per_9", "bb_per_9", "k_bb_pct", "era", "whip")
        callouts = [
            _graphic_pitcher_callout(key, best_line, stat_percentiles.get(key))
            for key in keys
            if isinstance(stat_percentiles.get(key), int) and stat_percentiles[key] >= 70
        ][:3]
    else:
        avg = _graphic_prose_stat(best_line.get("avg"), "avg")
        obp = _graphic_prose_stat(best_line.get("obp"), "obp")
        slg = _graphic_prose_stat(best_line.get("slg"), "slg")
        if avg and obp and slg:
            core = f"a {avg}/{obp}/{slg} line"
        else:
            ops = _graphic_prose_stat(best_line.get("ops"), "ops")
            core = f"a {ops} OPS" if ops else "a steady bat shape"
        keys = ("ops", "iso", "k_pct", "avg", "obp", "slg", "bb_pct")
        callouts = [
            _graphic_hitter_callout(key, best_line, stat_percentiles.get(key))
            for key in keys
            if isinstance(stat_percentiles.get(key), int) and stat_percentiles[key] >= 70
        ][:3]
    loud = f" He's carrying {_graphic_join(callouts)}." if callouts else ""
    return (
        f"{last}'s current level is a thin sample, so this reads off the best 2026 look: "
        f"{best_level} over {sample} {unit}, where he put up {core}.{loud}"
    )


def _with_note(text, note):
    return f"{text} {note}" if note else text


@lru_cache(maxsize=1)
def _prospect_exposure_history() -> dict:
    """Per-prospect season exposure (games + PA/IP, draft year) for the card honesty
    layer. Out-of-band artifact (scripts/build_prospect_exposure_history.py); absent in
    dev is fine -- the note just omits the lost-development-time mitigation."""
    try:
        payload = json.loads(
            (Path(__file__).parent / "data" / "prospects" / "raw" / "prospect_exposure_history.json")
            .read_text(encoding="utf-8")
        )
    except (OSError, json.JSONDecodeError):
        return {}
    return payload.get("history") or {}


def _prospect_player_card_read(row, stat_percentiles, context, scouting_report=None):
    scouting_text = _scouting_display_report_text(scouting_report)
    if scouting_text:
        return scouting_text
    card_selection = prospect_percentiles.card_line(row)
    card_stat_line, best_level, is_best = card_selection
    line = card_stat_line or row.stat_line or {}
    if not line:
        return prospect_percentiles.identity_line(row, stat_percentiles) or ""

    last = _graphic_last_name(row.name)
    exposure = _prospect_exposure_history().get(str(getattr(row, "mlbam_id", "")))
    note = prospect_percentiles.value_suppressor_note(row, stat_percentiles, exposure=exposure)
    if is_best and card_stat_line:
        return _with_note(
            _graphic_best_single_read(card_stat_line, best_level, stat_percentiles, last),
            note,
        )
    # Value/percentile parity: when card_line selected the combined season line, the
    # callout VALUES and the sample must come from THAT line — the one stat_percentiles
    # were ranked on — not the thin current stat_line. Otherwise a 9-PA .444 OPS value
    # gets paired with the combined line's 99th percentile.
    if card_selection.is_combined and card_stat_line:
        line = card_stat_line
        sample = _graphic_combined_sample_phrase(card_stat_line)
    else:
        sample = _graphic_sample_phrase(row, context, line)
    if any(key in line for key in ("era", "whip", "k_per_9", "bb_per_9", "k_bb_pct")):
        era = _graphic_prose_stat(line.get("era"), "era")
        whip = _graphic_prose_stat(line.get("whip"), "whip")
        k9 = _graphic_prose_stat(line.get("k_per_9"), "k_per_9")
        core = " / ".join(part for part in (f"{era} ERA" if era else None, f"{whip} WHIP" if whip else None) if part)
        if not core and k9:
            core = f"{k9} K/9"
        intro = _graphic_read_intro(
            row,
            last,
            core or "a current arm shape",
            sample,
            context,
            combined=card_selection.is_combined,
        )
        strength_keys = ("k_per_9", "bb_per_9", "k_bb_pct", "era", "whip")
        strengths = [
            _graphic_pitcher_callout(key, line, stat_percentiles.get(key))
            for key in strength_keys
            if isinstance(stat_percentiles.get(key), int) and stat_percentiles[key] >= 70
        ][:3]
        if not stat_percentiles:
            loud = "The sample is too small to read the skill shape yet."
        else:
            loud = f"He's carrying {_graphic_join(strengths)}." if strengths else "The shape is more steady than loud."
        weak_key = min(
            (key for key in strength_keys if isinstance(stat_percentiles.get(key), int)),
            key=lambda key: stat_percentiles[key],
            default=None,
        )
        weak = ""
        if weak_key and stat_percentiles[weak_key] <= 40:
            weak = f" The drag is {_graphic_pitcher_callout(weak_key, line, stat_percentiles[weak_key])}, which still caps the role projection."
        return _with_note(f"{intro} {loud}{weak}", note)

    avg = _graphic_prose_stat(line.get("avg"), "avg")
    obp = _graphic_prose_stat(line.get("obp"), "obp")
    slg = _graphic_prose_stat(line.get("slg"), "slg")
    if avg and obp and slg:
        core = f"a {avg}/{obp}/{slg} line"
    else:
        ops = _graphic_prose_stat(line.get("ops"), "ops")
        core = f"a {ops} OPS" if ops else "a current bat shape"
    intro = _graphic_read_intro(row, last, core, sample, context, combined=card_selection.is_combined)
    strength_keys = ("ops", "iso", "k_pct", "avg", "obp", "slg", "bb_pct")
    strengths = [
        _graphic_hitter_callout(key, line, stat_percentiles.get(key))
        for key in strength_keys
        if isinstance(stat_percentiles.get(key), int) and stat_percentiles[key] >= 70
    ][:3]
    if not stat_percentiles:
        loud = "The sample is too small to read the skill shape yet."
    else:
        loud = f"He's carrying {_graphic_join(strengths)}." if strengths else "The shape is more solid than explosive."
    weak_key = min(
        (key for key in strength_keys if isinstance(stat_percentiles.get(key), int)),
        key=lambda key: stat_percentiles[key],
        default=None,
    )
    weak = ""
    if weak_key and stat_percentiles[weak_key] <= 40:
        weak = f" The check is the {_graphic_hitter_callout(weak_key, line, stat_percentiles[weak_key])}, which keeps this short of a clean everyday read."
    return _with_note(f"{intro} {loud}{weak}", note)


def _share_card_comp_lines(comp):
    """Compact comp strings for the share card, or None when not comped.

    Copy rules mirror the on-site card (7/8 review): tier words describe
    playing time, never a role verdict, and the cohort is counts, not odds.
    """
    if not comp or not comp.get("twins"):
        return None
    if comp.get("role_pool"):
        target = comp.get("target") or {}
        role = str(comp["role_pool"]).upper()
        target_line = (
            f"{role} POOL - translated target K-BB% {target.get('k_bb_pct')} | "
            f"K/9 {target.get('k_per_9')} | BB/9 {target.get('bb_per_9')}"
        )
        twins_line = "   ".join(
            f"{twin['name']} '{twin['season'] % 100:02d} "
            f"(distance {twin['distance']:.3f})"
            for twin in comp["twins"][:3]
        )
        return [target_line, twins_line]
    twins = "   ".join(
        f"{twin['name']} '{twin['season'] % 100:02d} ({twin.get('pos') or '?'})"
        for twin in comp["twins"][:3]
    )
    cohort = comp.get("cohort") or {}
    tiers = cohort.get("tiers") or {}
    if cohort.get("size"):
        short = {
            "impact_regular": "above-avg regular",
            "everyday": "everyday",
            "part_time": "limited time",
            "faded": "faded out",
        }
        parts = ", ".join(
            f"{tiers.get(key, 0)} {label}" for key, label in short.items()
        )
        cohort_line = (
            f"How the {cohort['size']} nearest resolved matches aged: {parts}"
        )
    else:
        cohort_line = "No matches old enough to grade a five-year outcome yet."
    lines = [twins, cohort_line]
    components = comp.get("components") or {}
    if components:
        lines.append("   ".join(
            f"{item['label']}: {item['match']} '{item['season'] % 100:02d}"
            for item in components.values()
        ))
    return lines


# The share-PNG plate-discipline strip shows the five headline metrics per level.
# z_swing_pct / zone_pct stay page-only (the strip is compact by design).
_DISCIPLINE_CARD_METRICS = ("swing_pct", "whiff_pct", "swstr_pct", "chase_pct", "z_contact_pct")


def _prospect_discipline_card_rows(groups):
    """Share-PNG rows for the plate-discipline strip (max 2 levels).

    Pure reshaping of pitch_discipline_store.groups_for output: per level, the
    five headline metrics with label/value/pct/positional/est. pct stays None
    where the reader gave no percentile at all - the renderer draws the value
    with NO chip. positional marks a contextual cohort POSITION (e.g. Swing%)
    that the web card renders neutral - the flag must travel so the PNG never
    grades what the page refuses to. The estimated flag passes through
    untouched so the PNG carries the same "est." honesty marker as the page
    (the PNG travels detached from the page, so the disclosure must travel
    with it).
    """
    rows = []
    for group in (groups or [])[:2]:
        by_key = {
            m.get("key"): m
            for m in group.get("metrics") or ()
            if isinstance(m, dict)
        }
        metrics = []
        for key in _DISCIPLINE_CARD_METRICS:
            metric = by_key.get(key)
            if not isinstance(metric, dict) or not metric.get("display"):
                continue
            pct = metric.get("pct")
            metrics.append({
                "key": key,
                "label": str(metric.get("label") or key),
                "value": str(metric.get("display")),
                "pct": int(pct) if isinstance(pct, (int, float)) else None,
                "positional": bool(metric.get("positional")),
                "est": bool(metric.get("estimated")),
                "sample": metric.get("sample"),
            })
        if not metrics:
            continue
        rows.append({
            "level": str(group.get("level") or ""),
            "pitches": group.get("pitches"),
            "metrics": metrics,
            "any_est": any(m["est"] for m in metrics),
        })
    return rows


def _discipline_chip_color(pct, positional, elite, mid, low, neutral):
    """Chip color for a discipline percentile chip on the share PNG.

    A positional percentile is a cohort POSITION, not a quality grade — the web
    card renders it neutral, and the PNG must not grade what the page refuses
    to (audit F2). Graded percentiles tier elite/mid/low as before.
    """
    if positional:
        return neutral
    return elite if pct >= 75 else mid if pct > 25 else low


def _draft_estimate_card(row, valuation=None):
    if valuation is None:
        valuation = _prospect_valuation({})
    slot = row.prospect_components.get("slot_start") or {}
    headline = (f"{slot['draft_year']} draft, pick {slot['pick']} · {slot['draft_team']}"
                if all(slot.get(key) for key in ("draft_year", "pick", "draft_team")) else "")
    priced = valuation["rows"].get(row.id, {})
    rank = priced.get("rank")
    format_label = valuation["label"]
    sample = row.context.get("observed_sample")
    stats = "No pro stats on record yet."
    if sample and row.stat_line:
        level, = prospect_percentiles.named_sample_levels([sample["level"]])
        stats = f"{sample['pa']} PA at {level}"
        slash = [row.stat_line.get(key) for key in ("avg", "obp", "slg")]
        if all(value is not None for value in slash):
            stats += " · " + "/".join(f"{value:.3f}".lstrip("0") for value in slash)
    return {
        "headline": headline,
        "rank": rank,
        "overall": priced.get("overall"),
        "format_label": format_label,
        "rank_line": (f"#{rank} among {format_label} dynasty prospects" if rank is not None
                      else f"Dynasty Prospect ({format_label}) · Rank unavailable"),
        "bonus": slot.get("signing_bonus"),
        "stats": stats,
    }


def _dynasty_score_explanation(row, preset, score):
    """Only explain a published score with the matching player's and format's inputs."""
    data = getattr(row, "context", None) or {}
    if type(score) not in (float, int) or not math.isfinite(score):
        return None
    if not row.is_prospect:
        chain = (data.get("components") or {}).get("chain")
        if preset == "5x5" and isinstance(chain, dict) and chain:
            return {"source": "mlb_dynasty", "score": score, "chain": chain}
        return None
    curve = data.get("prospect_curve")
    if not preset or not isinstance(curve, dict) or curve.get("method") != "v10_1_prospect_rank_curve":
        return None
    curve_scores = curve.get("curve_value_by_preset")
    if not isinstance(curve_scores, dict) or curve.get("role") not in ("hitter", "pitcher"):
        return None
    curve_score = curve_scores.get(preset)
    if getattr(row, "is_draft_slot_only", False):
        pick = (row.prospect_components.get("slot_start") or {}).get("pick")
        if not pick or not row.draft_estimate_rank or curve_score != score or curve.get("rank") != data.get("draft_slot_rank", row.draft_estimate_rank):
            return None
        source = "draft"
    else:
        source = row.fantasy_rank_source(preset, score)
        if source is None:
            return None
    return {"source": source, "score": score, "curve": curve, "curve_score": curve_score}


def _draft_estimate_png(row, info):
    from PIL import Image, ImageDraw

    palette = _GRAPHIC_PALETTE
    height = 680
    img = Image.new("RGB", (1080, height), palette["bg"])
    draw = ImageDraw.Draw(img)
    _graphic_header(img, draw, headline=row.name, subtitle=info["headline"], decorative_curve=False, tagline="Prospects")

    _graphic_glass_panel(img, draw, (48, 204, 1032, 454), radius=12)
    name_font = _graphic_font(44, bold=True, family="display")
    draw.text((74, 220), _graphic_fit_text(draw, row.name, name_font, 928), font=name_font, fill=palette["text"])
    draw.line((74, 287, 1006, 287), fill=palette["border"])
    label_font = _graphic_font(22, bold=True)
    for x, label, rank, size in (
        (74, f"{info['format_label']} dynasty prospects", info["rank"], 65),
        (595, "Overall dynasty", info["overall"], 47),
    ):
        draw.text((x, 307), label, font=label_font, fill=palette["muted"])
        number = f"#{rank}" if rank is not None else "Unavailable"
        draw.text((x, 340), number, font=_graphic_font(size if rank is not None else 35, bold=True, family="display"), fill=palette["text"])
    draw.text((74, 420), "Based on draft position", font=_graphic_font(19), fill=palette["muted"])

    _graphic_glass_panel(img, draw, (48, 476, 1032, 582), radius=12)
    draw.text((74, 491), "Pro record", font=label_font, fill=palette["muted"])
    body_font = _graphic_font(25)
    stat_width = 555 if info["bonus"] is not None else 928
    draw.text((74, 530), _graphic_fit_text(draw, info["stats"], body_font, stat_width), font=body_font, fill=palette["text"])
    if info["bonus"] is not None:
        draw.text((678, 491), "Signing bonus", font=label_font, fill=palette["muted"])
        draw.text((678, 530), f"${info['bonus']:,}", font=body_font, fill=palette["text"])
    _graphic_footer(draw, card_height=height, prospects=True)
    output = io.BytesIO()
    img.save(output, format="PNG")
    return output.getvalue()


def _discipline_panel_height(rows):
    if not rows:
        return 0
    return 50 + sum(52 + 64 * len(row["metrics"]) for row in rows) + (30 if any(row["any_est"] for row in rows) else 0)


def _draw_prospect_discipline(img, draw, top, bottom, discipline_rows, *, tracked=False):
    muted = _GRAPHIC_PALETTE["muted"]
    _graphic_glass_panel(img, draw, (48, top, 1032, bottom), radius=12)
    draw.text((74, top + 12), "PLATE DISCIPLINE", fill=muted, font=_graphic_font(20, bold=True))
    prov_font = _graphic_font(20 if tracked else 13, bold=True, mono=True)
    prov = "FROM MLB PLAY-BY-PLAY"
    draw.text((1006 - _graphic_text_width(draw, prov, prov_font), top + 18), prov, fill=muted, font=prov_font)
    pd_row_y = top + 60
    for pd_row in discipline_rows:
        heading = f"{pd_row['level']} cohort"
        if pd_row.get("pitches"):
            heading += f" · {pd_row['pitches']} pitches"
        draw.text((74, pd_row_y), heading, anchor="lm", fill=muted, font=_graphic_font(24, bold=True))
        if tracked:
            for x, col in ((831, "Percentile"), (1026, "Rate")):
                draw.text((x, pd_row_y), col, anchor="rm", fill=muted, font=_graphic_font(22, bold=True))
        pd_row_y += 52
        for metric in pd_row["metrics"]:
            value = metric["value"] + (" est." if metric["est"] else "")
            _share_bubble_row(img, pd_row_y, metric["label"], metric["pct"], value,
                              positional=metric["positional"], sample=metric["sample"], tracked=tracked)
            pd_row_y += 64
    if tracked:
        note = "Gray bars show frequency only."
        if any(r["any_est"] for r in discipline_rows):
            note = "Est. uses pitch chart locations · " + note
        draw.text((74, pd_row_y - 16), note, fill=muted, font=_graphic_font(22))
    elif any(r["any_est"] for r in discipline_rows):
        draw.text(
            (74, pd_row_y - 16),
            "zone metrics estimated from pixel calibration - see valucast.app/methodology",
            fill=muted, font=_graphic_font(13),
        )


def _prospect_player_card_png(row, *, valuation=None, card_position_rank=None):
    """Render a single-prospect share card from ValuCast-owned current context."""
    from PIL import Image, ImageDraw

    if getattr(row, "is_draft_slot_only", False):
        return _draft_estimate_png(row, _draft_estimate_card(row, valuation))
    row = _card_rates(row)
    stat_percentiles = _card_percentiles(row)
    profile_bars = prospect_percentiles.profile_bars(row, stat_percentiles)
    skill_grades = prospect_percentiles.skill_grades(row, stat_percentiles)
    pool_label = prospect_percentiles.pool_label(row)
    comps_payload = _load_artifact(PROSPECT_COMPS_PATH) or {}
    comp_key = str(getattr(row, "mlbam_id", "") or "")
    comp_map = (
        comps_payload.get("pitchers")
        if str(getattr(row, "role", "") or "").lower() == "pitcher"
        else comps_payload.get("players")
    ) or {}
    comp = comp_map.get(comp_key)
    comp_lines = _share_card_comp_lines(comp)
    comps_panel_h = 58 + 27 * len(comp_lines) if comp_lines else 0
    discipline_rows = _prospect_discipline_card_rows(
        pitch_discipline_store.groups_for(getattr(row, "mlbam_id", None))
    )
    context = getattr(row, "context", None)
    if not isinstance(context, dict):
        context = row.metadata.get("context") if isinstance(row.metadata, dict) else {}
    if not isinstance(context, dict):
        context = {}
    artifact_context = _artifact_context_for_row(row)
    scouting_report = artifact_context.get("scouting_report")
    identity = _prospect_player_card_read(
        row, stat_percentiles, context, scouting_report=scouting_report
    )

    def _season_number(value):
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            return None
        return numeric if math.isfinite(numeric) else None

    def _season_role_for_card(card_row):
        role = str(getattr(card_row, "role", "") or "").strip().lower()
        if role in {"hitter", "pitcher"}:
            return role
        positions = {str(pos).upper() for pos in (getattr(card_row, "positions", ()) or ())}
        return "pitcher" if positions and positions <= {"P", "SP", "RP"} else "hitter"

    def _season_level_sort(level):
        label = str(level or "").strip().upper()
        return LEVEL_ORDER.get(label, 0)

    def _season_rows_for_card(card_row):
        mlbam_id = getattr(card_row, "mlbam_id", None)
        if mlbam_id in (None, ""):
            return [], _season_role_for_card(card_row)
        raw_rows = [
            stats_row for stats_row in MILB_SEASON_STATS_BY_MLBAM.get(str(mlbam_id), ())
            if isinstance(stats_row, dict)
        ]
        role = _season_role_for_card(card_row)
        role_rows = [
            stats_row for stats_row in raw_rows
            if str(stats_row.get("role") or "").strip().lower() == role
        ]
        season_rows = role_rows or raw_rows
        if season_rows:
            row_role = str(season_rows[0].get("role") or role).strip().lower()
            if row_role in {"hitter", "pitcher"}:
                role = row_role
        season_rows = sorted(
            season_rows,
            key=lambda stats_row: (
                -_season_level_sort(stats_row.get("level")),
                str(stats_row.get("level") or ""),
            ),
        )
        return season_rows, role

    def _combined_total(rows, role):
        # Rate totals and skill bars share the snapshot's combined line. Show rates
        # only when the table covers that role, season, level set and workload.
        if role == "pitcher":
            sample_key, unit = "innings_pitched", "ip"
            rate_keys = ("era", "whip", "k_bb_pct")
            counting_keys = ("strikeouts", "walks")
        else:
            sample_key, unit = "plate_appearances", "pa"
            rate_keys = ("avg", "obp", "slg", "ops", "bb_pct", "k_pct")
            counting_keys = ("home_runs", "stolen_bases")

        line = getattr(row, "combined_season_stat_line", None) or {}
        workload = [_season_number(item.get(sample_key)) for item in rows]
        total_sample = None
        if all(n is not None and n >= 0 for n in workload):
            total_sample = round(sum(workload), 1)
        levels = {str(item.get("level") or "").strip().upper().replace("HIGH-A", "A+")
                  for item, n in zip(rows, workload) if n and n > 0}
        seasons = {str(item.get("season") or "") for item in rows}
        same_sample = (
            line.get("role") == role and line.get("season") is not None
            and seasons == {str(line["season"])}
            and isinstance(line.get("levels"), (list, tuple))
            and levels == set(line["levels"]) and total_sample is not None
            and total_sample == _season_number(line.get(unit, line.get("sample")))
        )
        total = {"level": "Total", sample_key: total_sample}
        for key in rate_keys:
            total[key] = line.get(key) if same_sample else None
        for key in counting_keys:
            counts = [_season_number(item.get(key)) for item in rows]
            total[key] = sum(counts) if all(n is not None for n in counts) else None
        return total

    season_rows, season_role = _season_rows_for_card(row)
    season_levels = {
        str(stats_row.get("level") or "").strip().upper()
        for stats_row in season_rows
        if stats_row.get("level")
    }
    season_table_rows = list(season_rows)
    if len(season_levels) >= 2:
        season_table_rows.append(_combined_total(season_rows, season_role))

    # The scouting read is the in-depth report when present. Uncalibrated Peak
    # Outlook fields stay in the shadow artifact and off public card surfaces.
    _measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    read_font = _graphic_font(22)
    read_lines = _graphic_wrap_read_text(_measure, _graphic_read_excerpt(identity, 3), read_font, 890, max_lines=16)
    read_lines.extend(_graphic_wrap_read_text(_measure, prospect_percentiles.slot_start_note(row), read_font, 890, max_lines=16))

    skill_bottom = 556 + max(0, min(7, len(profile_bars)) - 1) * 64 + 36
    pd_top = skill_bottom + 12
    pd_bottom = pd_top + _discipline_panel_height(discipline_rows)
    stats_top = pd_bottom + 12 if discipline_rows else pd_top
    row_gap = 24 if len(season_table_rows) >= 5 else 27
    stats_bottom = stats_top + 76 + row_gap * len(season_table_rows)
    read_top = stats_bottom + 16 if season_table_rows else stats_top
    tags = [chip["label"] for chip in getattr(row, "why_rank_chips", ())]
    grades_y = read_top + 70 + 31 * len(read_lines) + (36 if tags else 0)
    read_bottom = grades_y + (90 if skill_grades else 14)
    comps_y = read_bottom + 14
    content_height = (comps_y + comps_panel_h if comp_lines else read_bottom) + 24 + 68
    width, height = 1080, content_height
    bg = _GRAPHIC_PALETTE["bg"]
    card = _GRAPHIC_PALETTE["card"]
    card_2 = _GRAPHIC_PALETTE["card_2"]
    border = _GRAPHIC_PALETTE["border"]
    green = _GRAPHIC_PALETTE["green"]
    amber = _GRAPHIC_PALETTE["text"]
    bar_elite = _GRAPHIC_PALETTE["hot"]
    bar_low = _GRAPHIC_PALETTE["cold"]
    text = _GRAPHIC_PALETTE["text"]
    muted = _GRAPHIC_PALETTE["muted"]

    img = Image.new("RGB", (width, height), bg)
    _graphic_fill_background(img)
    draw = ImageDraw.Draw(img)

    subtitle = "Current skills and MiLB production"
    generated = _editorial_date(dd_store.generated_at)
    if generated:
        subtitle = f"{subtitle} - {generated}"
    # The recorded history is a dynasty value. The dated VC Scout rank below is
    # the available series for this scouting card.
    _graphic_header(img, draw, headline="AHEAD OF THE CURVE", subtitle=subtitle, decorative_curve=False)

    # Identity row — flat panel, name leads (no monogram). Value folds into an
    # app-style faint-teal chip (label over number), not a separate boxed module.
    _graphic_glass_panel(img, draw, (48, 218, 1032, 410), radius=12)

    name_font = _graphic_font(48, bold=True, family="display")
    draw.text((74, 250), _graphic_fit_text(draw, row.name, name_font, 600), fill=text, font=name_font)
    meta = " - ".join(
        piece for piece in [
            row.team or "FA",
            "/".join(row.positions[:2]) if row.positions else "UT",
            getattr(row, "card_level_label", None) or row.level or "PRO",
            f"{row.positions[0]}{card_position_rank}" if row.positions and card_position_rank else "",
            f"Age {row.age}" if row.age is not None else "",
            f"ETA {row.eta_display}" if getattr(row, "eta_display", None) else "",
        ]
        if piece
    )
    draw.text((76, 305), _graphic_fit_text(draw, meta, _graphic_font(20, mono=True), 600), fill=muted, font=_graphic_font(20, mono=True))
    draw.text((76, 332), _graphic_fit_text(draw, pool_label, _graphic_font(17, mono=True), 600), fill=muted, font=_graphic_font(17, mono=True))
    fantasy_rank = valuation["rows"].get(row.id, {}).get("rank") if valuation is not None else getattr(row, "fantasy_prospect_rank", None)
    format_label = valuation["label"] if valuation is not None else "5×5"
    if fantasy_rank is not None:
        draw.text((76, 355), f"Dynasty Prospect Rank ({format_label}) #{fantasy_rank}", fill=text, font=_graphic_font(15, bold=True))

    draw.rounded_rectangle((718, 250, 984, 368), radius=8, fill=_GRAPHIC_PALETTE["card_2"], outline=_GRAPHIC_PALETTE["border"], width=1)
    draw.text((736, 266), "VC SCOUT GRADE", fill=muted, font=_graphic_font(13, bold=True))
    prospect_score = getattr(row, "prospect_score", None)
    draw.text((736, 286), f"{prospect_score:.1f}" if prospect_score is not None else "—", fill=green, font=_graphic_font(38, bold=True, mono=True, family="display"))
    scouting_rank = getattr(row, "scouting_rank", None)
    estimate = getattr(row, "draft_estimate_rank", None)
    rank_text = f"VC Scout rank #{scouting_rank}" if scouting_rank is not None else "VC Scout rank n/a"
    if estimate is not None:
        rank_text = f"Draft estimate #{estimate}"
    draw.text((736, 332), rank_text, fill=muted, font=_graphic_font(16, bold=True, mono=True))
    score_range = getattr(row, "prospect_score_range_label", None)
    if score_range:
        draw.text((736, 350), score_range, fill=muted, font=_graphic_font(12))

    consensus_rank, board_count = _card_consensus(row, artifact_context.get("ahead_of_consensus"))
    consensus_value = None
    if consensus_rank is not None:
        consensus_value = f"~#{consensus_rank} ({board_count} boards)"
    elif board_count == 1:
        consensus_value = "1 board"
    receipt_box = (300, 376, 984, 404)
    receipt_font = _graphic_font(15, bold=True)
    trend_text = _graphic_rank_trend_text(
        rank_history_store.trend_for(getattr(row, "mlbam_id", None))
    )
    chips = []
    if consensus_value:
        chips.append(("CONSENSUS  ", consensus_value, text))
    if trend_text:
        chips.append(("RANK  ", trend_text, green))
    if chips:
        span = receipt_box[2] - receipt_box[0]
        gap = 16 if len(chips) == 2 else 0
        slot_w = (span - gap) // len(chips)
        cx = receipt_box[0]
        for label, value, value_fill in chips:
            box = (cx, receipt_box[1], cx + slot_w, receipt_box[3])
            draw.rounded_rectangle(box, radius=7, fill=card_2, outline=_GRAPHIC_PALETTE["border"], width=1)
            draw.text((box[0] + 14, box[1] + 7), label, fill=muted, font=receipt_font)
            lx = box[0] + 14 + draw.textbbox((0, 0), label, font=receipt_font)[2]
            draw.text(
                (lx, box[1] + 7),
                _graphic_fit_text(draw, value, receipt_font, box[2] - lx - 14),
                fill=value_fill,
                font=receipt_font,
            )
            cx = box[2] + gap

    avail_badge = _graphic_availability_badge(row)
    if avail_badge:
        badge_font = _graphic_font(15, bold=True)
        bbox = draw.textbbox((0, 0), avail_badge, font=badge_font)
        draw.rounded_rectangle(
            (76, 378, 76 + (bbox[2] - bbox[0]) + 24, 404),
            radius=6,
            fill=_GRAPHIC_PALETTE["card_2"],
            outline=_GRAPHIC_PALETTE["line_strong"],
            width=1,
        )
        draw.text((88, 382), avail_badge, fill=amber, font=badge_font)

    # Ranks by format — settings-aware prospect ranks (the open-lane differentiator).
    fr = format_ranks_for(getattr(row, "mlbam_id", None))
    if fr:
        fx, fy = 74, 414
        lf = _graphic_font(13, bold=True, mono=True)
        vf = _graphic_font(15, bold=True, mono=True)
        draw.text((fx, fy + 1), "FANTASY RANKS WITHIN ROLE", fill=muted, font=lf)
        fx += draw.textbbox((0, 0), "FANTASY RANKS WITHIN ROLE", font=lf)[2] + 18
        for item in fr:
            draw.text((fx, fy), item["label"], fill=text, font=vf)
            fx += draw.textbbox((0, 0), item["label"], font=vf)[2] + 6
            num = f"#{item['rank']}"
            draw.text((fx, fy), num, fill=green, font=vf)
            fx += draw.textbbox((0, 0), num, font=vf)[2] + 18

    # Skill bars
    _graphic_glass_panel(img, draw, (48, 438, 1032, skill_bottom), radius=12)
    draw.text((74, 468), "CURRENT SKILL PERCENTILES", fill=muted, font=_graphic_font(20, bold=True))
    sample_context = _graphic_sample_context_label(row, context)
    if sample_context:
        draw.text((74, 500), _graphic_fit_text(draw, sample_context, _graphic_font(17, bold=True), 890), fill=muted, font=_graphic_font(17, bold=True))

    y = 556
    if profile_bars:
        for item in profile_bars[:7]:
            pct = int(item["percentile"])
            label = item["label"]
            value = _graphic_stat_value(item["value"], item["key"])
            _share_bubble_row(img, y, label, pct, value)
            y += 64
    else:
        draw.text((74, 560), "Current sample does not meet the percentile-pool threshold.", fill=muted, font=_graphic_font(22))

    if discipline_rows:
        _draw_prospect_discipline(img, draw, pd_top, pd_bottom, discipline_rows)

    # 2026 season production by MiLB level
    if season_table_rows:
        draw.rounded_rectangle(
            (48, stats_top, 1032, stats_bottom),
            radius=10,
            fill=card,
            outline=border,
            width=1,
        )
        draw.rounded_rectangle(
            (48, stats_top, 1032, stats_top + 38),
            radius=10,
            fill=_GRAPHIC_PALETTE["card_2"],
            outline=_GRAPHIC_PALETTE["border"],
            width=1,
        )
        draw.text((74, stats_top + 10), "2026 SEASON", fill=green, font=_graphic_font(20, bold=True))
        draw.text(
            (820, stats_top + 14),
            "MILB PRODUCTION",
            fill=muted,
            font=_graphic_font(13, bold=True, mono=True),
        )

        header_font = _graphic_font(13, bold=True, mono=True)
        value_font = _graphic_font(17, bold=True, mono=True)
        level_font = _graphic_font(16, bold=True)
        header_y = stats_top + 52
        first_row_y = stats_top + 76

        def _season_display(stats_row, key):
            value = stats_row.get(key)
            if value is None:
                value = "---"
            return _graphic_stat_value(value, key)

        def _draw_right_cell(x, y_pos, value, font, fill):
            value = str(value)
            draw.text((x - _graphic_text_width(draw, value, font), y_pos), value, fill=fill, font=font)

        if season_role == "pitcher":
            columns = (
                ("level", "Level", 74, 118, "left"),
                ("innings_pitched", "IP", 248, 0, "right"),
                ("era", "ERA", 404, 0, "right"),
                ("whip", "WHIP", 560, 0, "right"),
                ("strikeouts", "K", 690, 0, "right"),
                ("walks", "BB", 806, 0, "right"),
                ("k_bb_pct", "K-BB%", 966, 0, "right"),
            )
        else:
            columns = (
                ("level", "Level", 74, 112, "left"),
                ("plate_appearances", "PA", 214, 0, "right"),
                ("avg", "AVG", 309, 0, "right"),
                ("obp", "OBP", 404, 0, "right"),
                ("slg", "SLG", 499, 0, "right"),
                ("ops", "OPS", 594, 0, "right"),
                ("home_runs", "HR", 680, 0, "right"),
                ("stolen_bases", "SB", 758, 0, "right"),
                ("bb_pct", "BB%", 860, 0, "right"),
                ("k_pct", "K%", 966, 0, "right"),
            )

        for key, label, x, col_width, align in columns:
            if align == "left":
                draw.text((x, header_y), label, fill=muted, font=header_font)
            else:
                _draw_right_cell(x, header_y, label, header_font, muted)

        for idx, stats_row in enumerate(season_table_rows):
            row_y = first_row_y + idx * row_gap
            is_total = str(stats_row.get("level") or "").lower() == "total"
            row_fill = green if is_total else text
            if is_total:
                draw.line((74, row_y - 6, 1004, row_y - 6), fill=border, width=1)
            elif idx % 2 == 1:
                draw.rounded_rectangle(
                    (64, row_y - 3, 1016, row_y + 20),
                    radius=5,
                    fill=_GRAPHIC_PALETTE["card"],
                )
            for key, _label, x, col_width, align in columns:
                value = _season_display(stats_row, key)
                if align == "left":
                    draw.text(
                        (x, row_y),
                        _graphic_fit_text(draw, value, level_font, col_width),
                        fill=row_fill,
                        font=level_font,
                    )
                else:
                    _draw_right_cell(x, row_y, value, value_font, row_fill)

    _graphic_glass_panel(img, draw, (48, read_top, 1032, read_bottom), radius=12)
    draw.text((74, read_top + 30), "THE VALUCAST READ", fill=muted, font=_graphic_font(20, bold=True))
    for idx, line in enumerate(read_lines):
        draw.text((74, read_top + 70 + idx * 31), line, fill=text, font=read_font)
    if tags:
        draw.text((74, grades_y - 36), " · ".join(tags), fill=text, font=_graphic_font(20, bold=True))
    if skill_grades:
        draw.text((74, grades_y), prospect_percentiles.CURRENT_SKILLS_LABEL,
                  fill=muted, font=_graphic_font(18, bold=True))
    for idx, skill in enumerate(skill_grades[:4]):
        x = 74 + idx * 235
        draw.rounded_rectangle((x, grades_y + 28, x + 205, grades_y + 74), radius=10, fill=card_2, outline=_GRAPHIC_PALETTE["border"], width=1)
        grade = int(skill["grade"])
        color = bar_elite if grade >= 60 else bar_low if grade <= 40 else text
        draw.text((x + 14, grades_y + 38), _graphic_fit_text(draw, skill["label"], _graphic_font(15, bold=True), 120), fill=muted, font=_graphic_font(15, bold=True))
        draw.text((x + 150, grades_y + 35), str(grade), fill=color, font=_graphic_font(25, bold=True))
        draw.text((x + 14, grades_y + 56), _graphic_fit_text(draw, skill["metrics"], _graphic_font(12), 132), fill=muted, font=_graphic_font(12))

    # Measured shape comps sit between the skill shape and the footer.
    if comp_lines:
        _graphic_glass_panel(
            img, draw, (48, comps_y, 1032, comps_y + comps_panel_h), radius=12
        )
        comp_title = (
            "PITCHER SHAPE COMPS - current-usage role pool - descriptive, not a forecast"
            if comp and comp.get("role_pool")
            else "CLOSEST MLB SHAPES - era-adjusted translated-rate matches - descriptive, not a forecast"
        )
        draw.text((74, comps_y + 14),
                  comp_title,
                  fill=muted, font=_graphic_font(14, bold=True))
        for index, line in enumerate(comp_lines):
            line_font = _graphic_font(17, bold=index == 0)
            draw.text(
                (74, comps_y + 42 + index * 27),
                _graphic_fit_text(draw, line, line_font, 934),
                fill=text if index == 0 else muted,
                font=line_font,
            )

    source = "Current skill grades use ValuCast-owned MiLB stats on a 20-80 scale."
    _graphic_footer(draw, right_note=source, card_height=content_height, prospects=True)

    output = io.BytesIO()
    img.save(output, format="PNG", optimize=True)
    return output.getvalue()


def _dynasty_statcast_card_items(context):
    groups = context.get("statcast_groups") or []
    group_count = len(groups)
    items = []
    for group in groups:
        group_label = str(group.get("label") or "").strip()
        for metric in group.get("metrics") or ():
            pct = metric.get("pct")
            if not isinstance(pct, (int, float)):
                continue
            label = str(metric.get("label") or "").strip()
            if group_count > 1 and group_label:
                label = f"{group_label[:3].upper()} {label}"
            items.append({
                "key": label.lower().replace(" ", "_"),
                "label": label,
                "percentile": int(max(0, min(100, pct))),
                "value": metric.get("display") or "",
                "positional": bool(metric.get("positional")),
            })
    return items


def _dynasty_confidence_lines(row, *, include_range=True):
    confidence = getattr(row, "confidence", None)
    if not isinstance(confidence, dict):
        return []
    lines = []
    level = _format_context_label(confidence.get("level"))
    if level:
        lines.append(f"{level} confidence")
    if include_range and not getattr(row, "is_prospect", False):
        value_range = confidence.get("range") or {}
        low = value_range.get("low")
        high = value_range.get("high")
        if isinstance(low, (int, float)) and isinstance(high, (int, float)):
            lines.append(f"Range {low:.0f}-{high:.0f}")
    return lines


_ARTICLE_AN_TOKENS = {"SS", "SP", "RP", "RF", "LF", "CF", "IP", "OF", "IF", "MI", "CI"}
_ARTICLE_AN_STARTS = set("AEIOUFHLMNRSX")


def _indefinite_article(text):
    token = str(text or "").strip().split(" ", 1)[0].strip("\"'([{")
    token = token.rstrip(".,;:)]}")
    if not token:
        return "a"
    upper = token.upper()
    if upper in _ARTICLE_AN_TOKENS or upper[0] in _ARTICLE_AN_STARTS:
        return "an"
    return "a"


def _capitalize_first(text):
    text = str(text or "")
    return text[:1].upper() + text[1:] if text else text


def _statcast_profile_phrase(statcast_items):
    """One-sentence read of an MLB Statcast percentile profile (deterministic)."""
    statcast_items = [item for item in statcast_items if not item.get("positional")]
    if not statcast_items:
        return None

    def ordinal(n):
        n = int(n)
        suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
        return f"{n}{suffix}"

    def grade(pct):
        if pct >= 80:
            return "elite"
        if pct >= 65:
            return "above-average"
        if pct >= 45:
            return "average"
        if pct >= 25:
            return "below-average"
        return "soft"

    def metric_phrase(item):
        return f"{grade(item['percentile'])} {item['label']} ({ordinal(item['percentile'])} pct)"

    def drag_phrase(item):
        return f"{item['label'].lower()} at the {ordinal(item['percentile'])} pct"

    ranked = sorted(statcast_items, key=lambda it: it["percentile"], reverse=True)
    top, bottom = ranked[0], ranked[-1]
    if top["percentile"] >= 60 and bottom["percentile"] <= 40 and top["key"] != bottom["key"]:
        framings = (
            "Statcast points first to {top}, with {bottom} the clearest drag.",
            "{top} gives the Statcast card its shape, but {bottom} pulls it back.",
        )
        index = (top["percentile"] + len(top["label"])) % len(framings)
        return framings[index].format(top=metric_phrase(top), bottom=drag_phrase(bottom))
    if top["percentile"] >= 65:
        framings = (
            "Statcast points to {top} as the separator.",
            "The loudest Statcast mark is {top}.",
        )
        index = (top["percentile"] + len(top["label"])) % len(framings)
        return framings[index].format(top=metric_phrase(top))
    if top["percentile"] <= 40:
        framings = (
            "The Statcast card is light across the board; {top} is still the best mark.",
            "There is not a carrying Statcast mark here; {top} leads the card.",
        )
        index = (top["percentile"] + len(top["label"])) % len(framings)
        return framings[index].format(top=metric_phrase(top))
    return f"The Statcast card is balanced, led by {metric_phrase(top)}."


_PROJECTED_ROLE_PHRASES = {
    "everyday_regular": "an everyday role",
    "regular": "a regular role",
    "part_time_or_strong_side": "a strong-side role",
    "rotation_workhorse": "a rotation workhorse role",
    "rotation_starter": "a rotation starter role",
    "leverage_reliever": "a high-leverage relief role",
    "middle_relief": "a middle-relief role",
    "swingman_or_bulk": "a swingman/bulk role",
    "depth_arm": "a depth-arm role",
    "bench_or_depth": "a depth role",
}

_AVAILABILITY_STATUS_SENTENCES = {
    "active_mlb_roster": "He is on an active MLB roster.",
    "injured_list": "He is on the injured list.",
    "minors": "He is in the minors for now.",
}


def _enum_key(value):
    return str(value or "").strip().lower().replace("-", "_").replace(" ", "_")


def _projected_role_phrase(role_profile):
    if role_profile.get("role_context_status") == "blocked":
        return None
    raw_key = _enum_key(role_profile.get("projected_role"))
    if raw_key in _PROJECTED_ROLE_PHRASES:
        return _PROJECTED_ROLE_PHRASES[raw_key]
    label_key = _enum_key(role_profile.get("projected_role_label"))
    if label_key in _PROJECTED_ROLE_PHRASES:
        return _PROJECTED_ROLE_PHRASES[label_key]
    label = str(role_profile.get("projected_role_label") or role_profile.get("projected_role") or "").strip()
    if not label:
        return None
    label = label.replace("_", " ").lower()
    noun = label if label.endswith(" role") else f"{label} role"
    return f"{_indefinite_article(noun)} {noun}"


def _availability_status_sentence(role_profile):
    raw_key = _enum_key(role_profile.get("availability_status"))
    if raw_key in _AVAILABILITY_STATUS_SENTENCES:
        return _AVAILABILITY_STATUS_SENTENCES[raw_key]
    label = str(role_profile.get("availability_status_label") or role_profile.get("availability_status") or "").strip()
    return f"Status: {label}." if label else None


def _dynasty_card_read(row, context):
    dna = str(getattr(row, "dna", "") or "").strip()
    dna = supported_scouting_sentences(dna, getattr(row, "player_type", None))
    if dna:
        return dna
    scouting = _scouting_display_report_text(context.get("scouting_report"))
    if scouting:
        return scouting

    sentences = []
    rank = context.get("headline_rank", getattr(row, "dynasty_rank", None))
    value = context.get("headline_value", getattr(row, "dynasty_value", None))
    role_profile = context.get("role_profile")
    if not isinstance(role_profile, dict):
        role_profile = {}

    pos = "/".join(row.positions[:2]) if getattr(row, "positions", None) else None
    role_bits = []
    for workload in role_profile.get("workloads", [role_profile]):
        phrase = _projected_role_phrase(workload)
        volume = workload.get("projected_volume")
        unit = workload.get("projected_volume_unit")
        if phrase:
            phrase = f"projected for {phrase}"
        if volume is not None and unit:
            precision = 1 if unit == "IP" and role_profile.get("workloads") else 0
            amount = f"{float(volume):.{precision}f} {unit}"
            phrase = f"{phrase} ({amount})" if phrase else f"projected for {amount}"
        if phrase:
            role_bits.append(phrase)

    lead = []
    if pos and not role_bits:
        lead.append(pos)
    if rank is not None and isinstance(value, (int, float)):
        lead.append(f"#{rank} on the dynasty board at {value:.1f}")
    elif isinstance(value, (int, float)):
        lead.append(f"{value:.1f} dynasty value")

    if lead:
        sentences.append(f"{row.name}: " + ", ".join(lead) + ".")
        if role_bits:
            if pos:
                sentences.append(
                    f"{_indefinite_article(pos).capitalize()} {pos} {' '.join(role_bits)}."
                )
            else:
                sentences.append(f"{_capitalize_first(' '.join(role_bits))}.")
    elif role_bits:
        if pos:
            sentences.append(
                f"{row.name} is {_indefinite_article(pos)} {pos} {' '.join(role_bits)}."
            )
        else:
            sentences.append(f"{row.name} is {' '.join(role_bits)}.")

    # Read the SAME metrics the card draws as bars (now the full set), so copy matches visuals.
    profile = _statcast_profile_phrase(_dynasty_statcast_card_items(context)[:12])
    if profile:
        sentences.append(profile)

    status = _availability_status_sentence(role_profile)
    if not role_bits and not profile and not status:
        projection = _dynasty_projection_stat_read(row)
        if projection:
            sentences.append(projection)
    if status:
        sentences.append(status)
    if role_bits and role_profile.get("season_note"):
        sentences.insert(0, role_profile["season_note"])

    read = re.sub(r"\bMlb\b", "MLB", " ".join(s for s in sentences if s).strip())
    if read:
        return read
    if rank is not None and isinstance(value, (int, float)):
        return (
            f"{row.name} sits #{rank} on the ValuCast dynasty board with a "
            f"{value:.1f} long-term value, framed against current MLB role and skills."
        )
    return f"{row.name} is evaluated through ValuCast's dynasty lens against current MLB context."


def _dynasty_projection_stat_read(row):
    stats = stat_line_stats(getattr(row, "stat_line", None))
    if not stats:
        return None
    role = str(getattr(row, "role", "") or "").strip().lower()
    if role not in {"hitter", "pitcher"}:
        positions = set(getattr(row, "positions", ()) or ())
        role = "pitcher" if positions and positions <= {"P", "SP", "RP"} else "hitter"
    return build_mlb_scouting_read(SimpleNamespace(role=role), None, stats)


@app.template_global("category_applies")
def _category_applies(result, categories):
    """Keep sample-floor hiding; count ratios can contribute without a raw ratio."""
    pools = result.player.metadata.get("merged_pools") or (result.player.pool,)
    return any(
        category.applies_to(pool)
        and (result.raw_values.get(category.id) is not None
             or (category.numerator_stats and category.denominator_stats and category.min_denominator == 0))
        for category in categories for pool in pools
    )


app.add_template_global(strikeout_walk_ratio)


def _dynasty_category_card_items(context):
    dyn_result = context.get("dyn_result")
    dyn_categories = context.get("dyn_categories") or []
    if not dyn_result or not dyn_categories:
        return []
    raw_values = getattr(dyn_result, "raw_values", {}) or {}
    z_scores = getattr(dyn_result, "z_scores", {}) or {}
    category_values = getattr(dyn_result, "category_values", {}) or {}
    items = []
    for category in dyn_categories:
        raw = raw_values.get(category.id)
        if not _category_applies(dyn_result, (category,)):
            continue
        z = z_scores.get(category.id, 0)
        value = category_values.get(category.id, 0)
        if not isinstance(z, (int, float)):
            z = 0
        if not isinstance(value, (int, float)):
            value = 0
        items.append({
            "label": category.label,
            "raw": raw,
            "z": z,
            "value": value,
        })
    items.sort(key=lambda item: abs(item["z"]), reverse=True)
    return items


def _redraft_card_read(row, context):
    role = "pitcher" if row.pool in _PITCHER_POOLS else "hitter"
    shim = SimpleNamespace(role=role)
    read = build_mlb_scouting_read(
        shim,
        context.get("statcast_groups"),
        row.stats,
    )
    status = _snapshot_availability_status_sentence(context.get("redraft_dynasty_row"))
    if status:
        return f"{read} {status}"
    return read


def _snapshot_availability_status_sentence(row):
    if row is None:
        return None
    availability = getattr(row, "availability_context", {}) or {}
    if not isinstance(availability, dict):
        availability = {}
    return _availability_status_sentence({
        "availability_status": availability.get("status"),
        "availability_status_label": getattr(row, "availability_status_label", None),
    })


def _card_value_fields(mode, row, context):
    """Mode-switched values for the shared player card renderer."""
    if mode == "dynasty":
        subtitle = "Dynasty value"
        generated = _editorial_date(dd_store.generated_at, short=True)
        if generated:
            subtitle = f"{subtitle} · {generated}"
        meta = " - ".join(
            piece for piece in [
                row.team or "FA",
                "/".join(row.positions[:2]) if row.positions else "UT",
                row.level or "MLB",
                f"Age {row.age}" if row.age is not None else "",
            ]
            if piece
        )
        preset = context.get("active_preset")
        value_notes = _dynasty_confidence_lines(row, include_range=preset in (None, "5x5"))
        momentum_label = _value_momentum_label(row, for_chart=True, preset=preset)
        return {
            "headline": "DYNASTY VALUE CARD",
            "subtitle": subtitle,
            "meta": meta,
            "value": context.get("headline_value", getattr(row, "dynasty_value", None)),
            "rank": context.get("headline_rank", getattr(row, "dynasty_rank", None)),
            "momentum_label": momentum_label,
            "value_notes": value_notes,
            "read_label": "THE DYNASTY READ",
            "read_text": _dynasty_card_read(row, context),
            "category_summary": None,
            "footer_note": "Dynasty value context. Statcast bars are vs MLB league percentiles.",
        }
    if mode == "redraft":
        subtitle = "redraft value + MLB Statcast context"
        generated = _editorial_date(context.get("as_of"))
        if generated:
            subtitle = f"{subtitle} - {generated}"
        role = "Pitcher" if row.pool in _PITCHER_POOLS else "Hitter"
        dynasty_row = context.get("redraft_dynasty_row")
        position_rank = (context.get("listed_position_ranks") or {}).get(row.id)
        meta = " - ".join(
            piece for piece in [
                (row.metadata or {}).get("team") or "FA",
                f"{row.positions[0]}{position_rank}" if position_rank else "/".join(row.positions[:2]) or "UT",
                role,
                f"Age {dynasty_row.age}" if dynasty_row is not None and dynasty_row.age is not None else "",
            ]
            if piece
        )
        result = context.get("dyn_result")
        ranks = context.get("overall_ranks") or {}
        raw_value = getattr(result, "total_value", None)
        value_notes = _dynasty_confidence_lines(dynasty_row, include_range=False)
        momentum_label = _value_momentum_label(dynasty_row) if dynasty_row is not None else ""
        return {
            "headline": "REDRAFT VALUE CARD",
            "subtitle": subtitle,
            "meta": meta,
            "value": _redraft_scaled_value(raw_value, context.get("redraft_value_scale")),
            "raw_value": raw_value,
            "rank": ranks.get(row.id),
            "momentum_label": momentum_label,
            "value_notes": value_notes,
            "read_label": "THE REDRAFT READ",
            "read_text": _redraft_card_read(row, context),
            "category_summary": context.get("dyn_category_summary"),
            "footer_note": "Redraft value context. Statcast bars are vs MLB league percentiles.",
        }
    raise ValueError(f"Unknown player value card mode: {mode}")


def _share_forecast_rows(pair, feed):
    """Use the same role-specific inputs as the HTML card, including missing lines."""
    if not pair:
        return []
    rows = []
    feeds = {"steamer": "Steamer", "valucast": "H+P"}
    selected = {"hp": "valucast", "steamer": "steamer"}.get(feed)
    for side, keys in (("hitting", ("PA", "HR", "R", "RBI", "SB", "AVG", "OPS")),
                       ("pitching", ("IP", "W", "K", "QS", "SV", "ERA", "WHIP"))):
        if not any(lines.get(side) for lines in pair.values()):
            continue
        for key, label in feeds.items():
            if selected and key != selected:
                continue
            stats = pair[key].get(side)
            cells = []
            if stats:
                for cat in keys:
                    value = stats.get(cat)
                    text = f"{value:.1f}" if cat == "PA" and value is not None else format_stat(value, cat)
                    cells.append((cat, text))
            rows.append((label, side, cells))
    return rows


def _draw_share_forecasts(draw, rows, top):
    colors = _GRAPHIC_PALETTE
    for index, (label, side, cells) in enumerate(rows):
        y = top + index * 90
        draw.rounded_rectangle((54, y, 1026, y + 80), radius=8, fill=colors["card_2"])
        draw.text((70, y + 13), f"2027 {side}", fill=colors["muted"], font=_graphic_font(19))
        draw.text((70, y + 37), label, fill=colors["text"], font=_graphic_font(26, bold=True))
        if not cells:
            draw.text((270, y + 40), "Projection unavailable", anchor="lm",
                      fill=colors["muted"], font=_graphic_font(24))
        for i, (cat, value) in enumerate(cells):
            x = 283 + 112 * i
            draw.text((x, y + 22), cat, anchor="mm", fill=colors["muted"], font=_graphic_font(18, bold=True))
            draw.text((x, y + 54), value, anchor="mm", fill=colors["text"], font=_graphic_font(28, bold=True))


def _player_value_card_png(row, context, mode):
    """Render a single player value card from a dynasty or redraft context."""
    from PIL import Image, ImageDraw

    if mode == "dynasty":
        if getattr(row, "is_draft_slot_only", False):
            return _draft_estimate_png(row, context["draft_estimate"])
        return _dynasty_player_card_png(row, context)

    category_items = _dynasty_category_card_items(context)
    fields = _card_value_fields(mode, row, context)
    feed = _card_forecast_choice(request.args) if has_request_context() else "steamer"
    forecast_rows = _share_forecast_rows(context.get("share_forecasts"), feed)
    if forecast_rows:
        fields["read_label"] = "STEAMER PROJECTION" if feed == "steamer" else "REDRAFT VALUE"
        if feed != "steamer":
            fields["read_text"] = "Steamer sets the Redraft score, ranking and category values. Switching projections changes only the stats below."
    items = _dynasty_statcast_card_items(context)[:12]
    stat_rows = len(items) if len(items) <= 6 else (len(items) + 1) // 2
    stat_bottom = 542 + max(0, stat_rows - 1) * 43 + 42
    read_y0 = stat_bottom + 28 if items else 438
    read_font = _graphic_font(24 if not category_items else 22)
    measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    read_lines = _graphic_wrap_read_text(measure, fields["read_text"], read_font, 890, max_lines=5)
    read_y1 = read_y0 + 86 + len(read_lines) * 32
    forecast_bottom = read_y1 + 90 * len(forecast_rows)
    category_y0 = forecast_bottom + 26
    category_y1 = category_y0 + 46 + ((len(category_items) + 3) // 4) * 54
    width, height = 1080, (category_y1 if category_items else forecast_bottom) + 24 + 68
    bg = _GRAPHIC_PALETTE["bg"]
    card = _GRAPHIC_PALETTE["card"]
    card_2 = _GRAPHIC_PALETTE["card_2"]
    border = _GRAPHIC_PALETTE["border"]
    green = _GRAPHIC_PALETTE["green"]
    bar_elite = _GRAPHIC_PALETTE["hot"]
    bar_mid = _GRAPHIC_PALETTE["mid"]
    bar_low = _GRAPHIC_PALETTE["cold"]
    text = _GRAPHIC_PALETTE["text"]
    muted = _GRAPHIC_PALETTE["muted"]

    img = Image.new("RGB", (width, height), bg)
    _graphic_fill_background(img)
    draw = ImageDraw.Draw(img)

    history = movement_value_history(row)
    _graphic_header(
        img,
        draw,
        headline=fields["headline"],
        subtitle=fields["subtitle"],
        value_history=history,
    )

    _graphic_glass_panel(img, draw, (48, 218, 1032, 410), radius=12)
    name_font = _graphic_font(48, bold=True, family="display")
    name_width = _graphic_text_width(draw, row.name, name_font)
    if name_width > 480:
        name_font = _graphic_font(max(20, int(48 * 480 / name_width)), bold=True, family="display")
    draw.text((74, 250), _graphic_fit_text(draw, row.name, name_font, 480), fill=text, font=name_font)
    meta = fields["meta"]
    draw.text((76, 314), _graphic_fit_text(draw, meta, _graphic_font(22, mono=True), 480), fill=muted, font=_graphic_font(22, mono=True))
    rank = fields["rank"]
    rank_line = f"#{rank} overall" if rank is not None else ""
    if items:
        rank_line = " · ".join(filter(None, (rank_line, "vs MLB Statcast")))
    draw.text((76, 350), rank_line, fill=muted, font=_graphic_font(20, bold=True))

    draw.rounded_rectangle((570, 244, 1002, 402), radius=8, fill=card_2, outline=border, width=1)
    value = fields["value"]
    raw_value = fields["raw_value"]
    score_text = f"{value:.1f}/100" if value is not None else "—"
    raw_text = f"{raw_value:.2f}" if raw_value is not None else "—"
    draw.text((590, 254), f"Redraft score · {score_text}", fill=green, font=_graphic_font(31, bold=True, family="display"))
    draw.text((590, 298), f"Raw season value · {raw_text}", fill=text, font=_graphic_font(28))
    momentum_label = fields.get("momentum_label") or ""
    if momentum_label:
        chip_font = _graphic_font(13, bold=True, mono=True)
        chip_text = _graphic_fit_text(draw, momentum_label, chip_font, 176)
        chip_w = min(198, _graphic_text_width(draw, chip_text, chip_font) + 22)
        accent = bar_low if momentum_label.startswith("DOWN") else green if momentum_label.startswith("UP") else muted
        draw.rounded_rectangle((590, 348, 590 + chip_w, 372), radius=7, fill=card_2, outline=border, width=1)
        draw.text((601, 353), chip_text, fill=accent, font=chip_font)
    for note in fields["value_notes"]:
        draw.text((796, 350), _graphic_fit_text(draw, note, _graphic_font(17), 188), fill=muted, font=_graphic_font(17))

    y = 542
    if items:
        _graphic_glass_panel(img, draw, (48, 438, 1032, stat_bottom), radius=12)
        heading = "MLB STATCAST PERCENTILES"
        asof = context.get("statcast_asof")
        if asof:
            heading = f"{heading} - {asof}"
        draw.text((74, 468), _graphic_fit_text(draw, heading, _graphic_font(20, bold=True), 900), fill=muted, font=_graphic_font(20, bold=True))
        legend = "MLB percentiles. Spin shows rotation speed." if any(item.get("positional") for item in items) else "100 = best against MLB league percentile baselines."
        draw.text((74, 500), legend, fill=muted, font=_graphic_font(17, bold=True))
        def _draw_statcast_bar(item, lx, lw, x0, x1, vx, vw, ry, lf, vf):
            pct = int(item["percentile"])
            draw.text((lx, ry + 6), _graphic_fit_text(draw, item["label"], lf, lw), fill=muted, font=lf)
            y0b, y1b = ry + 9, ry + 23
            draw.rounded_rectangle((x0, y0b, x1, y1b), radius=4, fill=_GRAPHIC_PALETTE["card_2"])
            fill = _discipline_chip_color(pct, item.get("positional"), bar_elite, bar_mid, bar_low, muted)
            draw.rounded_rectangle((x0, y0b, x0 + int((x1 - x0) * pct / 100), y1b), radius=4, fill=fill)
            knob_x = max(x0 + 14, min(x1 - 14, x0 + int((x1 - x0) * pct / 100)))
            draw.rounded_rectangle((knob_x - 18, y0b - 3, knob_x + 18, y1b + 3), radius=4, fill=_GRAPHIC_PALETTE["bg"])
            draw.text((knob_x - 10, y0b - 2), str(pct), fill=text, font=_graphic_font(14, bold=True))
            draw.text((vx, ry + 2), _graphic_fit_text(draw, item["value"] or "-", vf, vw), fill=text, font=vf)
        # All available percentiles. <=6 (thin samples): one full-width column. More
        # (a full hitter is 12, pitcher 11): two columns so they all fit the same box.
        if len(items) <= 6:
            lf, vf = _graphic_font(18, bold=True), _graphic_font(20, bold=True, mono=True)
            for idx, item in enumerate(items):
                _draw_statcast_bar(item, 82, 138, 238, 790, 820, 158, y + idx * 43, lf, vf)
        else:
            per_col = (len(items) + 1) // 2
            lf, vf = _graphic_font(16, bold=True), _graphic_font(16, bold=True, mono=True)
            for idx, item in enumerate(items):
                if idx < per_col:
                    _draw_statcast_bar(item, 76, 116, 198, 440, 450, 84, y + idx * 43, lf, vf)
                else:
                    _draw_statcast_bar(item, 558, 116, 680, 922, 932, 92, y + (idx - per_col) * 43, lf, vf)

    _graphic_glass_panel(img, draw, (48, read_y0, 1032, read_y1), radius=12)
    draw.text((74, read_y0 + 30), fields["read_label"], fill=muted, font=_graphic_font(20, bold=True))
    for idx, line in enumerate(read_lines):
        draw.text((74, read_y0 + 72 + idx * 32), line, fill=text, font=read_font)

    _draw_share_forecasts(draw, forecast_rows, read_y1 + 16)
    if category_items:
        _graphic_glass_panel(img, draw, (48, category_y0, 1032, category_y1), radius=12)
        summary = fields["category_summary"]
        title = ("STEAMER · " if forecast_rows else "") + "CATEGORY BREAKDOWN (z-SCORE)"
        if summary:
            title = f"{title} - {summary}"
        draw.text((74, category_y0 + 16), _graphic_fit_text(draw, title, _graphic_font(16, bold=True), 890), fill=muted, font=_graphic_font(16, bold=True))
        for idx, item in enumerate(category_items):
            col, row_num = idx % 4, idx // 4
            x = 74 + col * 235
            box_y0 = category_y0 + 40 + row_num * 54
            z = float(item["z"] or 0)
            z_color = green if z > 0 else bar_low if z < 0 else text
            draw.rounded_rectangle((x, box_y0, x + 205, box_y0 + 46), radius=8, fill=card_2, outline=_GRAPHIC_PALETTE["border"], width=1)
            draw.text((x + 14, box_y0 + 5), _graphic_fit_text(draw, item["label"], _graphic_font(12, bold=True), 176), fill=muted, font=_graphic_font(12, bold=True))
            draw.text((x + 14, box_y0 + 22), f"{z:+.1f}", fill=z_color, font=_graphic_font(18, bold=True, mono=True))

    _graphic_footer(
        draw, right_note=fields["footer_note"], card_height=height,
        prospects=getattr(row, "is_prospect", False),
    )

    output = io.BytesIO()
    img.save(output, format="PNG", optimize=True)
    return output.getvalue()


@lru_cache(maxsize=1)
def _share_percentile_ball():
    from PIL import Image

    with Image.open(_GRAPHIC_FONT_DIR.parent / "brand/grade-ball-32.png") as ball:
        return ball.convert("RGBA")


def _share_bubble_row(image, y, label, pct, value, *, positional=False, sample=None, tracked=False):
    from PIL import ImageDraw
    from web.statcast_store import percentile_color

    draw = ImageDraw.Draw(image)
    colors = _GRAPHIC_PALETTE
    label_font = _graphic_font(28)
    draw.text((54, y - (10 if sample else 0)), _graphic_fit_text(draw, label, label_font, 248),
              anchor="lm", fill=colors["text"], font=label_font)
    if sample:
        sample_font = _graphic_font(_scout_share_font_size(sample, 22, 260, "body") if tracked else 16)
        draw.text((54, y + (18 if tracked else 17)), sample, anchor="lm", fill=colors["muted"], font=sample_font)
    if pct is None:
        draw.text((337, y), "Not ranked", anchor="lm", fill=colors["muted"], font=_graphic_font(23))
    else:
        scale = (colors["cold"], colors["mid"], colors["hot"])
        tone = colors["mid"] if positional else percentile_color(pct, scale)
        start, end = (335, 713) if tracked else (335, 745)
        center = start + round((end - start) * pct / 100)
        draw.line((start, y, end, y), fill=colors["track"], width=6)
        if center > start:
            draw.line((start, y, center, y), fill=tone, width=6)
        ball = _share_percentile_ball()
        image.paste(ball, (center - ball.width // 2, y - ball.height // 2), ball)
        draw.text((831 if tracked else 847, y), str(pct), anchor="rm", fill=colors["text"], font=_graphic_font(24, bold=True))
    raw_value = value or "—"
    raw_font = _graphic_font(_scout_share_font_size(raw_value, 28, 168, family="body"))
    draw.text((1026, y), raw_value, anchor="rm", fill=colors["muted"], font=raw_font)


def _dynasty_player_card_png(row, context):
    """Draw the card's read, cohort measurements and projections at their natural height."""
    from PIL import Image, ImageDraw

    colors = _GRAPHIC_PALETTE
    ink, muted = colors["text"], colors["muted"]
    fields = _card_value_fields("dynasty", row, context)
    result = context.get("dyn_result")
    pool = PlayerPool.HITTER if has_hitter_position(row) else PlayerPool.PITCHER
    role = _watch_role_for_pool(pool)
    preferred = BOARD_HITTER_CATS if role == "hitter" else BOARD_PITCHER_CATS
    feed = _card_forecast_choice(request.args) if has_request_context() else "steamer"
    vc_season = context.get("vc_forecast_season") if feed == "hp" else None
    comparison = _share_forecast_rows({
        "steamer": context.get("mlb_stats_split") or {},
        "valucast": context.get("vc_forecast_split") or {},
    }, feed) if feed == "both" else []
    stats, tints, _ = _dynasty_display_projection(
        row, role, vc_season, result.raw_values if result else {}, result.z_scores if result else {},
    )
    chosen = []
    if vc_season and stats:
        chosen = (context.get("projection_format") or {}).get("cats" if role == "hitter" else "pcats", preferred)
    elif not vc_season and result is not None:
        chosen = [cat.id for cat in context["dyn_categories"] if cat.applies_to(pool)]
    ids = [cat for cat in dict.fromkeys((*preferred, *chosen)) if cat in chosen][:7]

    mlb = _dynasty_statcast_card_items(context)[:8]
    groups = [("", mlb)] if mlb else []
    prospect_detail = row.is_prospect and (not mlb or not ids)
    prospect_meta, tags = [], []
    read = fields["read_text"]
    if vc_season:
        # The saved editorial read can quote the valuation source's projections.
        read = f"{vc_season} H+P projections" if stats else f"No {vc_season} H+P projection"
    if prospect_detail:
        level = getattr(row, "card_level_label", None) or row.level
        if level:
            prospect_meta.append(level)
        if getattr(row, "eta_display", None):
            prospect_meta.append(f"ETA {row.eta_display}")
        rank = (context.get("profile_stat_context") or {}).get("prospect_model_rank", getattr(row, "prospect_rank", None))
        if rank is not None:
            prospect_meta.append(f"Scouting rank #{rank}")
        score = getattr(row, "prospect_score", row.dynasty_value)
        if isinstance(score, (int, float)):
            prospect_meta.append(f"Scouting score {score:.1f}")
        tags = [chip["label"] for chip in getattr(row, "why_rank_chips", ())]
        read = _scouting_display_report_text(context.get("scouting_report")) or context.get("identity") or read
        for group in context.get("plate_discipline") or ():
            heading = f"Plate discipline · {group['level']} cohort"
            if group.get("pitches"):
                heading += f" · {group['pitches']} pitches"
            groups.append((heading, [
                dict(label=m["label"], percentile=m["pct"], positional=m.get("positional"),
                     value=m["display"] + (" est." if m.get("estimated") else ""), sample=m.get("sample"))
                for m in group["metrics"]
            ]))
        if not context.get("plate_discipline") and context.get("profile_bars"):
            groups.append(("Skills · " + (context.get("profile_pool_label") or "ValuCast prospect pool"), [
                dict(label=m["label"], percentile=m["percentile"], value=_graphic_stat_value(m["value"], m["key"]))
                for m in context["profile_bars"]
            ]))

    if comparison:
        read = "Switching projections leaves Dynasty ranks and prices unchanged."
        ids = []
    measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    meta_font = _graphic_font(27)
    prospect_lines = _graphic_wrap_text(measure, " · ".join(prospect_meta), meta_font, 972)
    y = 480 + 40 * len(prospect_lines) + (54 if tags else 0)
    read_start = y + sum((52 if heading else 0) + 64 * len(rows) for heading, rows in groups)
    sentence_limit = 3 if prospect_detail else 1
    read = _graphic_read_excerpt(read, sentence_limit)
    read_font = _graphic_font(31)
    lines = _graphic_wrap_read_text(measure, read, read_font, 972, max_lines=12 if prospect_detail else 4)
    note_lines = _graphic_wrap_text(measure, context.get("slot_start_note"), meta_font, 972, max_lines=10)
    read_bottom = read_start + 40 * len(lines) + 38 * len(note_lines)
    category_top = read_bottom + 40
    content_bottom = category_top + 84 if ids else read_bottom
    if comparison:
        content_bottom = category_top + 90 * len(comparison)
    # Keep the 4:5 design where content fits, and keep the footer close on sparse cards.
    footer_y = max(content_bottom + 32, min(1266, content_bottom + (112 if ids else 88)))
    image = Image.new("RGB", (1080, footer_y + 84), colors["bg"])
    draw = ImageDraw.Draw(image)
    team = team_info(row.team)
    draw.rectangle((0, 0, 1079, 16), fill=team["color"])
    _draw_share_lockup(image, draw, 54, 46)
    subtitle = fields["subtitle"]
    if ids and context.get("vc_forecast_season"):
        subtitle = ("2027 H+P" if vc_season else "2027 Steamer") + " · " + subtitle
    draw.text((1026, 74), subtitle, anchor="rm", fill=muted, font=_graphic_font(26))

    name_lines = row.name.upper().split(maxsplit=1) or ["—"]
    name_font = _graphic_font(112, bold=True, width=66, family="display")
    longest = max(_graphic_text_width(draw, line, name_font) for line in name_lines)
    if longest > 682:
        name_font = _graphic_font(max(20, int(112 * 682 / longest)), bold=True, width=66, family="display")
    for index, line in enumerate(name_lines):
        draw.text((54, 154 + index * 102), line, anchor="lt", fill=ink, font=name_font)
    value = fields["value"]
    value_text = f"{value:.1f}" if isinstance(value, (int, float)) else "—"
    draw.text((1026, 185), "VALUE", anchor="rt", fill=muted, font=_graphic_font(24, bold=True))
    draw.text((1026, 229), value_text, anchor="rt", fill=ink, font=_graphic_font(125, bold=True, width=75, family="display"))
    meta = ["/".join(row.positions[:2]), team["name"]]
    if row.age is not None:
        meta.append(f"Age {row.age}")
    if fields["rank"] is not None:
        meta.append(f'Dynasty #{fields["rank"]}')
    if context.get("card_position_rank") and row.positions:
        meta.append(f'{row.positions[0]}{context["card_position_rank"]}')
    draw.text((54, 390), " · ".join(filter(None, meta)), anchor="lm", fill=muted, font=meta_font)
    next_y = 432
    for line in prospect_lines:
        draw.text((54, next_y), line, anchor="lm", fill=ink, font=meta_font)
        next_y += 40
    if tags:
        x = 54
        font = _graphic_font(24, bold=True)
        for tag in tags:
            w = _graphic_text_width(draw, tag, font) + 30
            draw.rounded_rectangle((x, next_y - 17, x + w, next_y + 23), radius=10, fill=colors["card_2"])
            draw.text((x + 15, next_y + 3), tag, anchor="lm", fill=ink, font=font)
            x += w + 12

    for heading, rows in groups:
        if heading:
            draw.text((54, y), heading, anchor="lm", fill=muted, font=_graphic_font(26, bold=True))
            y += 52
        for metric in rows:
            _share_bubble_row(image, y, metric["label"], metric["percentile"], metric["value"],
                              positional=metric.get("positional"), sample=metric.get("sample"))
            y += 64
    for line in lines:
        draw.text((54, y), line, anchor="lt", fill=ink, font=read_font)
        y += 40
    for line in note_lines:
        draw.text((54, y + 13), line, anchor="lt", fill=muted, font=meta_font)
        y += 38

    _draw_share_forecasts(draw, comparison, category_top)
    for index, cat in enumerate(ids):
        left = 54 + index * 140
        z = tints.get(cat, 0)
        end = colors["cold"] if z < 0 else colors["hot"]
        amount = min(abs(z), 3.5) / 3.5 * .42
        tint = colors["card_2"] if vc_season else tuple(round(a + (b - a) * amount) for a, b in zip(colors["bg"], end))
        draw.rounded_rectangle((left, category_top, left + 131, category_top + 84), radius=8, fill=tint)
        draw.text((left + 66, category_top + 24), _CAT_DISPLAY_LABELS.get(cat, cat), anchor="mm", fill=ink, font=_graphic_font(21, bold=True))
        draw.text((left + 66, category_top + 58), format_stat(stats.get(cat), cat), anchor="mm", fill=ink, font=_graphic_font(34, bold=True, family="display"))

    preliminary = row.is_prospect and _prospect_publication_status() == "preliminary"
    draw.line((54, footer_y, 1026, footer_y), fill=colors["border"], width=2)
    draw.text((54, footer_y + 34), "valucast.app · Preliminary" if preliminary else "valucast.app",
              anchor="lm", fill=muted, font=_graphic_font(24))
    if mlb:
        draw.text((1026, footer_y + 34), "Statcast bubbles are MLB percentiles", anchor="rm", fill=muted, font=_graphic_font(24))
    output = io.BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()


def _dynasty_filtered_rows(args, universe):
    return dd_store.filter(player_type=universe or None, pool=args.get("pool") or None,
                           position=args.get("position") or None, search=args.get("search") or None)


def _build_dynasty_context(args, *, full_export=False):
    """Build template context for DD Dynasty mode."""
    mode = args.get("mode", "dd_dynasty")
    if mode == "dd_dynasty":
        args = _dynasty_board_args(args)
    universe = args.get("universe", "") if mode == "dd_dynasty" else ""
    pool = args.get("pool", "")
    position = args.get("position", "")
    search = args.get("search", "")
    settings = parse_league_settings(args)
    cats, pcats, custom_cats_active = _dynasty_category_state(args)
    rank_by = args.get("rank_by", "dynasty")
    if rank_by not in ("dynasty", "now") or not custom_cats_active:
        rank_by = "dynasty"
    preset_value_enabled = os.environ.get("VALUCAST_DYNASTY_PRESET_VALUE", "1") == "1"
    active_preset = _active_value_preset(args)
    rows = _dynasty_filtered_rows(args, universe)
    preset_rank_by_id = _preset_rank_by_id(active_preset)
    now_dollars = (
        _custom_dynasty_values(tuple(cats), tuple(pcats), settings.teams, settings.budget)
        if custom_cats_active else {}
    )
    if active_preset:
        rows = sorted(
            rows,
            key=lambda row: preset_rank_by_id[row.id],
        )
    elif rank_by == "now":
        rows = sorted(
            rows,
            key=lambda row: (
                row.id not in now_dollars,
                -now_dollars.get(row.id, 0.0),
                row.dynasty_rank,
            ),
        )
    total_rows = len(rows)
    row_limit = None if full_export or args.get("limit") == "all" else 200
    rows = rows[:row_limit]
    untuned_value_ids = {
        row.id for row in rows
        if hasattr(row, "value_is_league_tuned") and not row.value_is_league_tuned(active_preset)
        and row.value_for(active_preset) is not None
    } if active_preset and active_preset != "5x5" else set()
    dynasty_dollars, tiers = _dynasty_metadata(settings, preset=active_preset)
    scoring_label = "Standard 5×5" if active_preset in (None, "5x5") else _TRADE_PRESET_LABELS[active_preset].replace("x", "×")
    summary = f"{settings.summary()} · {scoring_label}"
    if custom_cats_active:
        summary += f" · {_dynasty_category_summary(cats, pcats)} season categories"
    return {
        "mode": "dd_dynasty",
        "player_link_query": urlencode({"mode": "dd_dynasty", **_board_link_params(args),
                                        "pool": pool, "universe": universe}, doseq=True),
        "universe": universe,
        "dynasty_value_preset_labels": _TRADE_PRESET_LABELS,
        "dynasty_scoring_label": scoring_label,
        "untuned_value_ids": untuned_value_ids,
        "pool": pool,
        "position": position,
        "search": search,
        "dd_rows": rows,
        "listed_position_ranks": _dynasty_position_ranks(preset_rank_by_id),
        "total_rows": total_rows,
        "row_limit": row_limit,
        "dyn_z_map": {} if args.get("mode") == "prospects" else _dynasty_z_map(),
        "dyn_stats_map": {} if args.get("mode") == "prospects" else _dynasty_stats_map(),
        "forecast": _forecast_choice(args),
        "board_vc_season": _dynasty_vc_season() if mode != "prospects" and _forecast_choice(args) == "hp" else None,
        # Stat columns follow the active category selection (7/2: they were
        # pinned to the classic 10, so preset swaps never changed the board).
        "dyn_stat_cats": tuple(cats) + tuple(pcats),
        "dyn_stat_labels": _CAT_DISPLAY_LABELS,
        "dynasty_dollars": dynasty_dollars,
        "now_dollars": now_dollars,
        "custom_cats_active": custom_cats_active,
        "rank_by": rank_by,
        "cats": cats,
        "pcats": pcats,
        "hitting_categories": HITTING_CATEGORIES,
        "pitching_categories": PITCHING_CATEGORIES,
        "category_presets": _DYNASTY_CATEGORY_BUTTONS,
        "active_preset": active_preset,
        "preset_rank_by_id": preset_rank_by_id,
        "preset_value_enabled": preset_value_enabled,
        "dynasty_value_presets": list(DYNASTY_VALUE_PRESETS),
        "tiers": tiers,
        "dd_available": dd_store.is_available,
        "dd_generated_at": dd_store.generated_at,
        "dd_schema_version": dd_store.schema_version,
        "as_of": dd_store.generated_at or store.as_of,
        "horizon": "dynasty",
        "league_settings": settings,
        "config_summary": summary,
        "cutoff_rank": settings.roster_cutoff,
    }


def _merge_two_way_players(results: list[ValuationResult]) -> list[ValuationResult]:
    """Merge results for two-way players (e.g. Ohtani as hitter + pitcher).

    Combines total_value, category_values, raw_values, and z_scores into one entry.
    Uses the hitter entry as the base (positions, metadata) and adds pitcher contributions.
    """
    by_id: dict[str, list[ValuationResult]] = {}
    for r in results:
        # Use base_id (from metadata) to group two-way player entries
        base_id = r.player.metadata.get("base_id", r.player.id)
        by_id.setdefault(base_id, []).append(r)

    merged = []
    for player_id, group in by_id.items():
        if len(group) == 1:
            merged.append(group[0])
            continue

        # Multiple entries for same ID — merge them
        # Use hitter as base (or first entry if no hitter)
        base = next((r for r in group if r.player.pool == PlayerPool.HITTER), group[0])
        others = [r for r in group if r is not base]

        # Extra contributions omit the pool-floor offset already included in the base.
        total_value = base.total_value + sum(
            max(0.0, VolumeMultiplier()._multiplier(r) * sum(r.category_values.values()))
            * (REDRAFT_PITCHER_ANCHOR if r.player.pool in _PITCHER_POOLS else 1.0)
            for r in others
        )
        raw_values = dict(base.raw_values)
        z_scores = dict(base.z_scores)
        category_values = dict(base.category_values)

        for other in others:
            for k, v in other.raw_values.items():
                if raw_values.get(k) is None:
                    raw_values[k] = v
            for k, v in other.z_scores.items():
                if z_scores.get(k, 0) == 0 and v != 0:
                    z_scores[k] = v
            for k, v in other.category_values.items():
                if category_values.get(k, 0) == 0 and v != 0:
                    category_values[k] = v

        # Combine positions
        all_positions = list(base.player.positions)
        for other in others:
            for pos in other.player.positions:
                if pos not in all_positions:
                    all_positions.append(pos)

        merged_player = dc_replace(
            base.player, positions=tuple(all_positions),
            metadata={**base.player.metadata, "two_way_merged": True,
                      "merged_pools": tuple(dict.fromkeys(r.player.pool.value for r in group))},
        )
        merged_result = ValuationResult(
            player=merged_player,
            total_value=total_value,
            raw_values=raw_values,
            z_scores=z_scores,
            category_values=category_values,
            points=base.points,
        )
        merged.append(merged_result)

    return sorted(merged, key=lambda r: r.total_value, reverse=True)


def _apply_redraft_pitcher_anchor(results: list[ValuationResult]) -> list[ValuationResult]:
    return [
        dc_replace(result, total_value=result.total_value * REDRAFT_PITCHER_ANCHOR)
        if result.player.pool in _PITCHER_POOLS and result.total_value > 0
        and not result.player.metadata.get("two_way_merged")
        else result
        for result in results
    ]


def _redraft_value_players(players, config) -> list[ValuationResult]:
    return _apply_redraft_pitcher_anchor(
        _merge_two_way_players(engine.value_players(players, config))
    )


def _redraft_value_scale(results: list[ValuationResult]) -> tuple[float, float]:
    values = [
        float(result.total_value)
        for result in results
        if isinstance(result.total_value, (int, float)) and math.isfinite(result.total_value)
    ]
    if not values:
        return 0.0, 0.0
    return _percentile(values, 0.05), max(values)


def _redraft_scaled_value(value, scale: tuple[float, float] | None):
    if not isinstance(value, (int, float)):
        return None
    floor, ceiling = scale or (0.0, 0.0)
    return _scale_value(float(value), floor, ceiling)


def _compute_position_ranks(results: list[ValuationResult]) -> dict[str, str]:
    """Compute rank within position group for each player. Returns player_id -> 'SP12' etc."""
    pos_counters: dict[str, int] = {}
    position_ranks: dict[str, str] = {}
    for r in results:
        positions = r.player.positions
        pool = r.player.pool
        # Determine position key for ranking
        if pool == PlayerPool.STARTER or (pool == PlayerPool.PITCHER and "SP" in positions):
            pos_key = "SP"
        elif pool == PlayerPool.RELIEVER or "RP" in positions:
            pos_key = "RP"
        elif positions:
            # Use primary position; treat two-way hitter-side as their fielding position
            pos_key = positions[0]
        else:
            pos_key = "DH"
        pos_counters[pos_key] = pos_counters.get(pos_key, 0) + 1
        position_ranks[r.player.id] = f"{pos_key}{pos_counters[pos_key]}"
    return position_ranks


def _compute_replacement_dollars(
    results: list[ValuationResult], settings: RedraftSettings,
) -> dict[str, float]:
    """Fund rostered hitters and pitchers above each pool's replacement value."""
    pools = {"H": [], "P": []}
    for result in results:
        if math.isfinite(result.total_value):
            pools["P" if result.player.pool in _PITCHER_POOLS else "H"].append(result)
    slots = {"H": settings.teams * settings.hit_slots,
             "P": settings.teams * settings.pit_slots}
    surplus = {}
    for key, pool in pools.items():
        n = slots[key]
        if not pool or n <= 0:
            continue
        pool.sort(key=lambda result: result.total_value, reverse=True)
        replacement = pool[min(n, len(pool) - 1)].total_value
        for result in pool[:n]:
            surplus[result.player.id] = max(0.0, result.total_value - replacement)
    total_surplus = sum(surplus.values())
    spendable = settings.total_budget - len(surplus)
    rate = spendable / total_surplus if total_surplus > 0 else 0.0
    dollars = {result.player.id: 0.0 for result in results}
    for player_id, value in surplus.items():
        dollars[player_id] = round(1.0 + rate * value, 1)
    return dollars


def _compute_tiers(results: list[ValuationResult], num_tiers: int = 8) -> dict[str, int]:
    """Assign tier numbers (1 = best) based on value gaps between consecutive players.

    Finds the largest gaps in the value sequence and uses them as tier boundaries.
    Enforces invariant: no tier has fewer than 3 players (unless total < 3).
    """
    if len(results) < 2:
        return {r.player.id: 1 for r in results}

    break_indices = set(_tier_breaks([r.total_value for r in results], num_tiers))
    tiers = {}
    current_tier = 1
    for i, r in enumerate(results):
        tiers[r.player.id] = current_tier
        if i in break_indices:
            current_tier += 1
    return tiers


def _config_summary(
    mode: str, cats: list[str], pcats: list[str], split_rp: bool,
    redraft_settings: RedraftSettings = DEFAULT_REDRAFT_SETTINGS,
) -> str:
    """Build a human-readable summary of the active config."""
    from web.category_registry import CATEGORY_PRESETS
    league = f"{redraft_settings.teams} teams \u00b7 ${redraft_settings.budget} budget"
    if mode == "points":
        return f"Points League \u00b7 {league}"
    for name, preset in CATEGORY_PRESETS.items():
        if set(cats) == set(preset["cats"]) and set(pcats) == set(preset["pcats"]):
            label = _CATEGORY_BUTTON_LABELS.get(name, name)
            suffix = " \u00b7 SP/RP split" if split_rp else ""
            return f"{label} \u00b7 {league}{suffix}"
    cat_count = len(cats) + len(pcats)
    suffix = " \u00b7 SP/RP split" if split_rp else ""
    return f"Custom {cat_count} categories \u00b7 {league}{suffix}"


def _horizon_of(mode: str) -> str:
    """Map a mode to its horizon tab: redraft (categories/roto/points), dynasty, prospects."""
    if mode == "dd_dynasty":
        return "dynasty"
    if mode == "prospects":
        return "prospects"
    return "redraft"


_REDRAFT_BUNDLE_CACHE: OrderedDict[tuple, dict] = OrderedDict()
# weights/pt params are raw user input -> unbounded key space; bound the LRU so a
# fuzzed query stream can't grow this without limit on the 512MB worker.
_REDRAFT_BUNDLE_MAX = 16


def _redraft_board_bundle(active, config, source_name, generation,
                          mode, cats_t, pcats_t, rules_str, pt_t, split_rp, weights_t,
                          *, redraft_settings=DEFAULT_REDRAFT_SETTINGS):
    """Value the canonical universe and its display metadata once per
    (source, config, settings) generation. Everything here depends ONLY on the active
    store, config and settings - never on pool/position/search filter args - so it's
    safe to memoize across every filtered view of the same board. The key
    includes the store's generation (`active.as_of`), so a daily refresh (new
    `as_of`) misses and recomputes; nothing can go stale within a process.
    Cached objects are treated as immutable by callers (filtering rebinds new
    lists; it never mutates `all_results`/`metadata_pool`/the metadata dicts)."""
    key = (source_name, generation, mode, cats_t, pcats_t, rules_str, pt_t,
           split_rp, weights_t, redraft_settings.teams, redraft_settings.budget,
           redraft_settings.hit_slots, redraft_settings.pit_slots)
    hit = _REDRAFT_BUNDLE_CACHE.get(key)
    if hit is not None:
        return hit
    all_results = _redraft_value_players(_valuation_players(active_store=active), config)
    all_results.sort(key=lambda r: r.total_value, reverse=True)
    redraft_value_scale = _redraft_value_scale(all_results)
    metadata_pool = all_results[:200]
    position_ranks = _compute_position_ranks(metadata_pool)
    dollar_values = _compute_replacement_dollars(all_results, redraft_settings)
    tiers = _compute_tiers(metadata_pool)
    overall_ranks = {r.player.id: i for i, r in enumerate(all_results, 1)}
    canonical_ids = {r.player.id for r in all_results}
    bundle = {
        "all_results": all_results,
        "redraft_value_scale": redraft_value_scale,
        "metadata_pool": metadata_pool,
        "position_ranks": position_ranks,
        "listed_position_ranks": _listed_position_ranks(r.player for r in all_results),
        "dollar_values": dollar_values,
        "tiers": tiers,
        "overall_ranks": overall_ranks,
        "canonical_ids": canonical_ids,
    }
    _REDRAFT_BUNDLE_CACHE[key] = bundle  # single-reference assign, fully built above
    while len(_REDRAFT_BUNDLE_CACHE) > _REDRAFT_BUNDLE_MAX:
        try:
            _REDRAFT_BUNDLE_CACHE.popitem(last=False)
        except KeyError:
            break
    return bundle


def _build_context(args, *, full_export=False):
    """Parse request args and build template context."""
    mode = args.get("mode", "categories")
    redraft_settings = parse_redraft_settings(args)
    from web.category_registry import _ALL_CATEGORIES, canonicalize_cats
    cats = canonicalize_cats(parse_list(args.getlist("cats"))) or list(DEFAULT_CATS)
    pcats = canonicalize_cats(parse_list(args.getlist("pcats"))) or list(DEFAULT_PCATS)
    pool = args.get("pool", "")
    position = args.get("position", "")
    search = args.get("search", "")
    rules_str = args.get("rules", "")
    split_rp = args.get("split_rp", "") == "on"
    display = args.get("display", "projections")
    if display not in ("projections", "values"):
        display = "projections"

    # Resolve the projection source (default Steamer). Unknown/unavailable -> SourceError
    # (caught by the errorhandler -> 400) before any valuation runs. While the in-house
    # source is paused, valucast resolves to the default: everything below (cache key,
    # context, labels) uses this effective source, never the requested one.
    requested_source = args.get("source", "")
    source = _effective_source(requested_source)
    active = _active_store(source)

    # Collect pt_* params for points mode. Same guard as the w_* weights below:
    # raw query params, so `pt_HR=abc` must not 500 and `pt_HR=inf` must not
    # poison the valuation with non-finite point values (7/2 audit).
    # Suffixes outside _POINT_STAT_IDS are DROPPED: any param that affects
    # rendering must be in the PNG cache-key vocabulary, and the cache collapses
    # unknown pt_ suffixes to the canonical key. A real-but-unlisted stat like
    # pt_AB would render a different card under the canonical key — a poisoned
    # PNG served to every legit request. Dropping it here makes unknown pt_
    # params render-inert, so the key collapse is sound.
    pt_params = {}
    for key in args:
        if key.startswith("pt_"):
            stat = key[3:]
            if stat not in _POINT_STAT_IDS:
                continue
            try:
                pts = float(args[key])
            except ValueError:
                continue
            if math.isfinite(pts):
                pt_params[stat] = max(-POINT_ABS_MAX, min(POINT_ABS_MAX, pts))

    # Collect w_* params for category weights
    weights: dict[str, float] = {}
    for key in args:
        if key.startswith("w_") and key[2:] in _ALL_CATEGORIES:
            try:
                w = float(args[key])
            except ValueError:
                continue
            if math.isfinite(w):  # inf/nan parse as floats and would poison the board
                w = clamp_weight(w)
                if w != 1.0:
                    weights[key[2:]] = w

    # Build config and run engine
    config = build_config(
        mode=mode, cats=cats, pcats=pcats,
        rules_str=rules_str, pt_params=pt_params if pt_params else None,
        split_rp=split_rp, weights=weights if weights else None,
    )
    # Value the canonical universe (search/filter-independent) so display metadata is
    # stable. A search may surface sub-threshold players for DISPLAY only; it must not
    # change the pool the metadata is computed on. The whole bundle (results, scale,
    # metadata_pool, $/ranks/tiers, overall ranks) depends only on (source, config, settings)
    # generation, so it is memoized per that key — filtering below rebinds new lists
    # and never mutates the cached objects.
    bundle = _redraft_board_bundle(
        active, config,
        source or "steamer", active.as_of,
        mode, tuple(cats), tuple(pcats), rules_str,
        tuple(sorted(pt_params.items())), split_rp,
        tuple(sorted(weights.items())),
        redraft_settings=redraft_settings,
    )
    all_results = bundle["all_results"]
    redraft_value_scale = bundle["redraft_value_scale"]
    # Tiers and the legacy export position labels use the top 200.
    metadata_pool = bundle["metadata_pool"]

    # Display set: filter the full universe, then surface sub-threshold search matches.
    results = all_results
    if pool:
        if pool == "pitcher":
            results = [
                r for r in results
                if r.player.pool in (PlayerPool.PITCHER, PlayerPool.STARTER, PlayerPool.RELIEVER)
            ]
        else:
            try:
                pool_value = PlayerPool(pool)
            except ValueError:
                pool_value = None
            if pool_value is not None:
                results = [r for r in results if r.player.pool == pool_value]
    if position:
        results = [r for r in results if position in r.player.positions]
    if search:
        query = fold_search(search)
        results = [r for r in results if query in fold_search(r.player.name)]
        if not results:
            # Sub-threshold name match: value it on demand for display (no metadata).
            search_keep = {p.id for p in active.get_all() if query in fold_search(p.name)}
            if search_keep:
                extra = _redraft_value_players(
                    _valuation_players(search_keep, active_store=active), config
                )
                results = [r for r in extra if query in fold_search(r.player.name)]

    # Keep the display cap while exporting every matching player's allocation.
    total_rows = len(results)
    if not full_export:
        results = results[:200]

    # Active categories for column headers
    active_categories = list(config.categories) if hasattr(config, "categories") else []

    # Build display columns — collapse SP/RP pairs into single columns
    if split_rp and mode != "points":
        display_columns = []
        seen_base = set()
        for cat in active_categories:
            if cat.id.startswith("SP_"):
                base_id = cat.id[3:]
                if base_id not in seen_base:
                    seen_base.add(base_id)
                    from web.category_registry import _ALL_CATEGORIES
                    orig = _ALL_CATEGORIES.get(base_id)
                    label = orig.label if orig else base_id
                    display_columns.append({
                        "id": base_id, "label": label,
                        "sp_id": f"SP_{base_id}", "rp_id": f"RP_{base_id}",
                        "split": True,
                        "categories": tuple(c for c in active_categories if c.id in (f"SP_{base_id}", f"RP_{base_id}")),
                    })
            elif cat.id.startswith("RP_"):
                pass  # Handled by SP_ entry
            else:
                display_columns.append({
                    "id": cat.id, "label": cat.label, "split": False, "categories": (cat,),
                })
    else:
        display_columns = [
            {"id": cat.id, "label": cat.label, "split": False, "categories": (cat,)}
            for cat in active_categories
        ]

    # Position ranks, auction dollar values, and tier visualization (from the bundle).
    position_ranks = bundle["position_ranks"]
    dollar_values = bundle["dollar_values"]
    tiers = bundle["tiers"]

    # Overall rank from the canonical universe (filter-independent). Players not in the
    # canonical universe (sub-threshold search matches) are below the valuation floor:
    # they show a projection but no rank/value/$/tier.
    overall_ranks = bundle["overall_ranks"]
    canonical_ids = bundle["canonical_ids"]

    return {
        "mode": mode,
        "cats": cats,
        "pcats": pcats,
        "pool": pool,
        "position": position,
        "search": search,
        "rules_str": rules_str,
        "pt_params": pt_params,
        "split_rp": split_rp,
        "weights": weights,
        "results": results,
        "total_rows": total_rows,
        "canonical_results": all_results,
        "listed_position_ranks": bundle["listed_position_ranks"],
        "player_link_query": urlencode({"mode": mode, **_board_link_params(args)}, doseq=True),
        "active_categories": active_categories,
        "display_columns": display_columns,
        "hitting_categories": HITTING_CATEGORIES,
        "pitching_categories": PITCHING_CATEGORIES,
        "category_presets": CATEGORY_PRESETS,
        "points_presets": POINTS_PRESETS,
        "player_count": active.player_count,
        "config": config,
        "position_ranks": position_ranks,
        "dollar_values": dollar_values,
        "tiers": tiers,
        "overall_ranks": overall_ranks,
        "canonical_ids": canonical_ids,
        "redraft_value_scale": redraft_value_scale,
        "redraft_settings": redraft_settings,
        "config_summary": _config_summary(mode, cats, pcats, split_rp, redraft_settings),
        "as_of": active.as_of,
        "source": source or "steamer",
        "forecast": _forecast_choice(args),
        "source_paused": source != requested_source,  # asked for the paused in-house source
        "display": display,
        "horizon": _horizon_of(mode),
        "active_store": active,
    }


_WATCH_DISPLAY_FILTERS = frozenset({"pool", "universe", "position", "search", "callups", "display"})


def _watch_role_for_pool(pool) -> str:
    return "pitcher" if pool in _PITCHER_POOLS else "hitter"


def _watch_identity_for_player(player) -> str | None:
    key = _identity_key(_mlbam_id(player), _watch_role_for_pool(player.pool))
    return key if key and _WATCH_KEY_RE.fullmatch(key) else None


def _watch_identity_for_row(row) -> str | None:
    role = str(getattr(row, "role", "") or "").lower()
    # The combined two-way row uses its hitter identity on the Redraft board too.
    if role == "two_way":
        role = "hitter"
    if role not in {"hitter", "pitcher"}:
        return None
    key = _identity_key(getattr(row, "mlbam_id", None), role)
    return key if key and _WATCH_KEY_RE.fullmatch(key) else None


app.jinja_env.globals.update(
    league_bounds=_BOUNDS,
    offseason_hold_note=_offseason_hold_note,
    watch_identity_for_player=_watch_identity_for_player,
    watch_identity_for_row=_watch_identity_for_row,
)


def _watch_context_args(args):
    """Keep valuation/league settings while removing board-only narrowing."""
    from werkzeug.datastructures import MultiDict

    return MultiDict(
        (key, value)
        for key in args.keys()
        if key not in _WATCH_DISPLAY_FILTERS and key != "watch"
        for value in args.getlist(key)
    )


def _my_players_fallbacks(active_store) -> dict[str, dict]:
    fallbacks: dict[str, dict] = {}
    for row in dd_store.get_all():
        key = _watch_identity_for_row(row)
        if not key:
            continue
        mode = "prospects" if row.is_prospect else "dd_dynasty"
        fallbacks.setdefault(key, {
            "name": row.name,
            "is_prospect": row.is_prospect,
            "alternate_url": "/?" + urlencode({"mode": mode, "search": row.name}),
        })
    for player in active_store.get_all():
        key = _identity_key(_mlbam_id(player), _watch_role_for_pool(player.pool))
        if not key:
            continue
        fallbacks.setdefault(key, {
            "name": player.name,
            "alternate_url": "/?" + urlencode({"search": player.name}),
        })
    return fallbacks


def _my_players_context(args, watch_keys) -> dict:
    clean_args = _watch_context_args(args)
    mode = clean_args.get("mode", "categories")
    display_rows: dict[str, tuple[int, dict]] = {}
    wanted = set(watch_keys)

    if _show_release_scout(mode):
        from web.scout_list_actions import watched
        display_rows = watched(watch_keys)
        active_store = store
    elif mode in ("dd_dynasty", "prospects") and dd_store.is_available:
        ctx = _build_dynasty_context(clean_args, full_export=True)
        if mode == "prospects":
            _apply_prospect_board_context(ctx, clean_args)
        active_store = store
        active_preset = ctx.get("active_preset")
        for index, row in enumerate(ctx.get("dd_rows") or [], 1):
            key = _watch_identity_for_row(row)
            if not key or key not in wanted:
                continue
            # A saved player keeps the rank from the selected board.
            if mode == "prospects":
                published = ctx["prospect_valuation"]["rows"].get(row.id, {})
                rank = (published.get("rank") if ctx.get("prospect_rank_by") == "fantasy"
                        else getattr(row, "scouting_rank", None))
                value = published.get("value")
            else:
                rank = ctx.get("preset_rank_by_id", {}).get(row.id) or row.dynasty_rank
                value = row.value_for(active_preset) if active_preset else row.dynasty_value
            display_rows[key] = (index, {
                "key": key,
                "resolved": True,
                "name": row.name,
                "is_prospect": row.is_prospect,
                "rank_label": f"#{rank}" if rank is not None else None,
                "value_label": f"{value:.1f}" if value is not None else None,
                "team": row.team or "FA",
                "positions": ", ".join(row.positions) if row.positions else "—",
                "status_label": row.availability_status_label or _format_context_label(row.status),
                "movement_label": _value_momentum_label(row) or None,
                "detail_url": f"/player/{quote(str(row.id), safe='')}?" + urlencode({"mode": mode, **_board_link_params(clean_args)}, doseq=True),
                "alternate_url": None,
            })
    else:
        ctx = _build_context(clean_args)
        active_store = ctx["active_store"]
        for index, result in enumerate(ctx.get("canonical_results") or [], 1):
            player = result.player
            key = _identity_key(_mlbam_id(player), _watch_role_for_pool(player.pool))
            if not key or key not in wanted:
                continue
            rank = ctx.get("overall_ranks", {}).get(player.id)
            display_rows[key] = (index, {
                "key": key,
                "resolved": True,
                "name": player.name,
                "rank_label": f"#{rank}" if rank is not None else None,
                "value_label": f"{result.total_value:.2f}",
                "team": (player.metadata or {}).get("team") or "FA",
                "positions": ", ".join(player.positions) if player.positions else "—",
                "status_label": None,
                "movement_label": None,
                "detail_url": f"/player/{quote(str(player.id), safe='')}?mode={mode}",
                "alternate_url": None,
            })

    missing = wanted - display_rows.keys()
    fallbacks = _my_players_fallbacks(active_store) if missing else {}
    if missing and SCOUT_MANIFEST and mode != "prospects" and has_request_context():
        from web.scout_list_actions import watched
        for key, (_, item) in watched(missing - fallbacks.keys()).items():
            fallbacks[key] = dict(name=item["name"], is_prospect=True, alternate_url=item["detail_url"])
    rows = []
    for stored_index, key in enumerate(watch_keys):
        if key in display_rows:
            order, row = display_rows[key]
            rows.append((0, order, stored_index, row))
            continue
        fallback = fallbacks.get(key)
        rows.append((1, stored_index, stored_index, {
            "key": key,
            "resolved": False,
            "name": fallback.get("name") if fallback else None,
            "is_prospect": fallback.get("is_prospect", False) if fallback else False,
            "rank_label": None,
            "value_label": None,
            "team": None,
            "positions": None,
            "status_label": "Not available on this board" if fallback else "Player no longer available",
            "movement_label": None,
            "detail_url": None,
            "alternate_url": fallback.get("alternate_url") if fallback else None,
        }))
    rows.sort(key=lambda item: item[:3])
    return {"watch_rows": [item[3] for item in rows]}


def _front_door_onramp():
    """"Where we differ from the field" — a 3-name on-ramp for a casual visitor,
    built from the AOTC scorecard's tracked calls. Selection: calls with a real
    consensus rank, tracked >= 7 days, diverging >= 20 spots from the field;
    sorted by consensus rank ascending (most field-prominent first) so a visitor
    is likeliest to recognize the names. Aggregate consensus median ONLY — never a
    per-source board rank. Fail-soft to [] so the strip simply hides."""
    scorecard = _load_scorecard_payload() or {}
    picks = []
    for c in scorecard.get("calls") or []:
        if not isinstance(c, dict):
            continue
        consensus = c.get("consensus_now")
        valucast = c.get("valucast_now")
        days = c.get("days_tracked")
        if consensus is None or valucast is None or not c.get("name"):
            continue
        if not isinstance(days, int) or days < 7:
            continue
        if abs(consensus - valucast) < 20:
            continue
        picks.append(
            {
                "name": c.get("name"),
                "valucast_now": valucast,
                "consensus_now": consensus,
            }
        )
    picks.sort(key=lambda p: p["consensus_now"])
    return picks[:3]


@app.route("/redraft")
@app.route("/prospects")
@app.route("/dynasty")
@app.route("/")
def index():
    args = request.args.copy()
    if request.path == "/redraft":
        mode = args.get("mode") if args.get("mode") in ("points", "roto") else "categories"
    elif request.path == "/":
        mode = _home_board_mode(args)
    else:
        mode = "prospects" if request.path == "/prospects" else "dd_dynasty"
    args["mode"] = mode
    if mode in ("dd_dynasty", "prospects"):
        if not dd_store.is_available:
            abort(503, description="The requested rankings are unavailable. Please try again later.")
        if _show_release_scout(mode):
            return scout_release.scout_page("scout_list")
        ctx = _build_dynasty_context(args)
        if mode == "prospects":
            _apply_prospect_board_context(ctx, args)
    else:
        ctx = _build_context(args)
        ctx["dd_available"] = dd_store.is_available
    return render_template("index.html", **ctx)


def _edition_stamp(value):
    if not isinstance(value, str):
        return None
    try:
        if len(value) == 10:
            return date.fromisoformat(value).isoformat()
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return instant.astimezone(timezone.utc).isoformat() if instant.tzinfo else None
    except (ValueError, OverflowError):
        return None


@app.template_global()
def rankings_edition(board):
    if board == "redraft":
        try:
            return _edition_stamp(_active_store("").as_of)
        except ServiceUnavailable:
            return None
    if board == "prospects" and SCOUT_MANIFEST is not None:
        return _edition_stamp(SCOUT_MANIFEST.get("release_date"))
    if board in ("dynasty", "prospects"):
        return _edition_stamp(dd_store.generated_at)
    return None


@app.get("/boards")
def rankings_hub():
    scout = app.extensions.get("public_scout")
    pricing_date = _edition_stamp(scout.prices.get("snapshot_generated_at")) if scout else None
    return render_template("rankings_hub.html", clean_scout=SCOUT_MANIFEST is not None,
                           pricing_date=pricing_date, grading_season=scout.board.get("grading_season") if scout else None)


@app.route("/rankings")
def rankings():
    mode = request.args.get("mode", "categories")
    if _browser_direct_partial_request():
        return redirect(_board_url(mode, request.args))
    if mode in ("dd_dynasty", "prospects"):
        if not dd_store.is_available:
            abort(503, description="The requested rankings are unavailable. Please try again later.")
        elif _show_release_scout(mode):
            return scout_release.scout_page("scout_list")
        else:
            ctx = _build_dynasty_context(request.args)
            if mode == "prospects":
                _apply_prospect_board_context(ctx, request.args)
        html = render_template("partials/rankings_response.html", **ctx)
        response = make_response(html)
        response.headers["HX-Replace-Url"] = _board_url(mode, request.args)
        return response
    ctx = _build_context(request.args)
    ctx["dd_available"] = dd_store.is_available
    html = render_template("partials/rankings_response.html", **ctx)
    response = make_response(html)
    url_params = build_url_params(
        mode=ctx["mode"], cats=ctx["cats"], pcats=ctx["pcats"],
        pool=ctx["pool"], position=ctx["position"], search=ctx["search"],
        rules_str=ctx["rules_str"], split_rp=ctx["split_rp"],
        weights=ctx["weights"] if ctx["weights"] else None,
        pt_params=ctx["pt_params"] if ctx["pt_params"] else None,
    )
    extra = []
    for name in ("teams", "budget", "hit_slots", "pit_slots"):
        value = getattr(ctx["redraft_settings"], name)
        if value != getattr(DEFAULT_REDRAFT_SETTINGS, name):
            extra.append(f"{name}={value}")
    if ctx.get("forecast") == "hp":
        extra.append("forecast=hp")
    if ctx.get("source") and ctx["source"] != "steamer":
        extra.append(f"source={ctx['source']}")
    if ctx.get("display") and ctx["display"] != "projections":
        extra.append(f"display={ctx['display']}")
    all_params = "&".join([p for p in [url_params] + extra if p])
    push_url = f"/redraft?{all_params}" if all_params else "/redraft"
    response.headers["HX-Replace-Url"] = push_url
    return response


@app.route("/my-players")
def my_players():
    if _browser_direct_partial_request():
        return redirect("/")
    watch_keys = _parse_watch_keys(request.args.getlist("watch"))
    response = make_response(render_template(
        "partials/my_players.html",
        **_my_players_context(request.args, watch_keys),
    ))
    response.headers["Cache-Control"] = "private, no-store"
    return response


# /league-import holds a worker for an outbound fetch (up to ~5s) and we run
# only 2 gunicorn workers — a cheap per-IP throttle keeps one client from
# pinning the deploy. In-memory per worker, so the effective ceiling is 2x.
_IMPORT_HITS: dict[str, list[float]] = {}
_IMPORT_RATE_MAX = 5
_IMPORT_RATE_WINDOW = 60.0


def _import_rate_limited(ip: str) -> bool:
    now = time.monotonic()
    if len(_IMPORT_HITS) > 1000:
        stale = [k for k, v in _IMPORT_HITS.items()
                 if not v or now - v[-1] > _IMPORT_RATE_WINDOW]
        for k in stale:
            _IMPORT_HITS.pop(k, None)
    hits = [t for t in _IMPORT_HITS.get(ip, []) if now - t < _IMPORT_RATE_WINDOW]
    limited = len(hits) >= _IMPORT_RATE_MAX
    if not limited:
        hits.append(now)
    _IMPORT_HITS[ip] = hits
    return limited


@app.route("/league-import")
def league_import():
    """Fill the dynasty setup knobs from a league URL. Self-contained seam —
    a future paid gate wraps exactly this route. Always returns the panel
    fragment (200): failures become an inline notice, knobs untouched."""
    if _browser_direct_partial_request():
        args = request.args
        if args.get("mode", "dd_dynasty") == "dd_dynasty":
            args = _dynasty_board_args(args)
        args = args.to_dict(flat=False)
        args.setdefault("mode", ["dd_dynasty"])
        return _redirect_home(args)
    current = parse_league_settings(request.args)
    cats, pcats, _ = _dynasty_category_state(request.args)
    setup_context = {
        "cats": cats,
        "pcats": pcats,
        "hitting_categories": HITTING_CATEGORIES,
        "pitching_categories": PITCHING_CATEGORIES,
        "category_presets": _DYNASTY_CATEGORY_BUTTONS,
    }
    # Rightmost XFF hop is the one Render's proxy appended; the leftmost is
    # client-supplied and made the rate limit trivially spoofable.
    forwarded = request.headers.get("X-Forwarded-For", "")
    ip = (forwarded.split(",")[-1].strip() if forwarded
          else (request.remote_addr or "?"))
    if not app.config.get("TESTING") and _import_rate_limited(ip):
        return render_template(
            "partials/setup_dynasty.html",
            league_settings=current, import_refresh=False,
            import_notice="Too many import attempts — wait a minute and try again.",
            **setup_context,
        )
    url = (request.args.get("league_url") or "").strip()
    try:
        partial, notice = import_league(url)
        # An imported budget can make the roster submitted with the form affordable.
        settings = parse_league_settings({**request.args.to_dict(), **partial})
        refresh = True
    except ImportError_ as exc:
        settings, notice, refresh = current, str(exc), False
    return render_template(
        "partials/setup_dynasty.html",
        league_settings=settings, import_notice=notice, import_refresh=refresh,
        **setup_context,
    )


GLOSSARY_PATH = (
    Path(__file__).parent / "data" / "manual" / "valucast_glossary.json"
)


@app.get("/scout/accuracy")
def scout_accuracy():
    """Show the historical six-season check, independent of the live board."""
    path = Path(__file__).parent / "web" / "scout_accuracy.json"
    return render_template(
        "scout_accuracy.html", methodology_page=True, evidence=json.loads(path.read_bytes())
    )


@app.get("/track-record")
def track_record():
    from web.track_record import record_page
    return record_page(_prospect_publication_status() == "qualified", bool(app.extensions.get("public_scout")))


@app.route("/methodology")
def methodology():
    """Render public explanations and published comparisons without passing model parameters."""
    import json as _json
    # A bad daily refresh must never 500 the site (7/2 audit): every sibling
    # route degrades on a missing/corrupt artifact -- this one did not.
    try:
        scorecard = _json.loads(
            (Path(__file__).parent / "data" / "validation" / "methodology_scorecard.json")
            .read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        scorecard = None
    try:
        sensitivity = _json.loads(
            (Path(__file__).parent / "data" / "validation" / "sensitivity_scorecard.json")
            .read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        sensitivity = None
    try:
        forward_gate = _json.loads(
            (Path(__file__).parent / "data" / "models" / "valucast_mlb_projection_source_comparison.json")
            .read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        forward_gate = None
    glossary_registry = _load_artifact(GLOSSARY_PATH) or {}
    scout_edition = app.extensions.get("public_scout")
    return render_template(
        "methodology.html", methodology_page=True, scorecard=scorecard,
        scout_pricing_date=app.config.get("SCOUT_PRICING_DATE"),
        scout_forecast_window=scout_edition.board["forecast_window"] if scout_edition is not None else None,
        sensitivity=sensitivity, forward_gate=forward_gate,
        methodology_changelog=glossary_registry.get("changelog") or [],
        pct=lambda r: round((1 - r) * 100, 1),
    )


_ARTIFACT_CACHE: dict[Path, tuple[int, dict | None]] = {}


def _load_artifact(path: Path) -> dict | None:
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        return None
    cached = _ARTIFACT_CACHE.get(path)
    if cached and cached[0] == stamp:
        return cached[1]
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        _ARTIFACT_CACHE[path] = (stamp, None)
        return None
    payload = payload if isinstance(payload, dict) else None
    _ARTIFACT_CACHE[path] = (stamp, payload)
    return payload


def _index_milb_season_stats(payload: dict | None) -> dict[str, list[dict]]:
    indexed: dict[str, list[dict]] = {}
    if not isinstance(payload, dict):
        return indexed
    for bucket in ("hitters", "pitchers"):
        for row in payload.get(bucket) or ():
            if not isinstance(row, dict):
                continue
            mlbam_id = row.get("mlbam_id")
            if mlbam_id in (None, ""):
                continue
            if "season" not in row and payload.get("season") is not None:
                row = {**row, "season": payload["season"]}
            indexed.setdefault(str(mlbam_id), []).append(row)
    return indexed


MILB_SEASON_STATS_BY_MLBAM = _index_milb_season_stats(
    _load_artifact(
        Path(__file__).parent / "data" / "prospects" / "raw" / "milb_season_stats.json"
    )
)


def _configure_display_rates(supplemental=None):
    global prospect_pool, display_prospect_pool
    raw = _load_artifact(Path(__file__).parent / "data" / "prospects" / "raw" / "milb_season_stats.json")
    app.config["PROSPECT_DISPLAY_COUNTS"] = _rate_index(raw, supplemental)
    # Match the nightly report writer exactly. Rounding is only for the visual layer.
    prospect_pool = prospect_percentiles.build_pool(dd_store.get_all()) if dd_store.is_available else {}
    display_prospect_pool = prospect_percentiles.build_pool(
        _card_rates(row) for row in dd_store.get_all()
    ) if dd_store.is_available else {}


_configure_display_rates(configure_development(app))


def _pitcher_strike_pct(card_row) -> str | None:
    """DISPLAY-ONLY raw MiLB Strike% (strikes / total pitches) for pitcher cards.

    Computed at render time from the season stat feed rows the card already
    loads (MILB_SEASON_STATS_BY_MLBAM) — never a model/score/rank input, never
    written to a gated artifact. RAW OBSERVED MiLB rate: it is not translated,
    so it must never sit inside an MLB-equivalent stat line (scale honesty).
    None-safe omission: hitters, missing/zero counts, and corrupt counts
    (strikes > pitches) all return None and the card renders no line at all.
    """
    role = str(getattr(card_row, "role", "") or "").strip().lower()
    if role not in {"hitter", "pitcher"}:
        positions = {str(pos).upper() for pos in (getattr(card_row, "positions", ()) or ())}
        role = "pitcher" if positions and positions <= {"P", "SP", "RP"} else "hitter"
    if role != "pitcher":
        return None
    mlbam_id = getattr(card_row, "mlbam_id", None)
    if mlbam_id in (None, ""):
        return None
    pitches_total = 0.0
    strikes_total = 0.0
    for stats_row in MILB_SEASON_STATS_BY_MLBAM.get(str(mlbam_id), ()):
        if not isinstance(stats_row, dict):
            continue
        if str(stats_row.get("role") or "").strip().lower() != "pitcher":
            continue
        pitches = stats_row.get("pitches")
        strikes = stats_row.get("strikes")
        if isinstance(pitches, bool) or isinstance(strikes, bool):
            continue
        if not isinstance(pitches, (int, float)) or not isinstance(strikes, (int, float)):
            continue
        if pitches <= 0 or strikes <= 0:
            continue
        if strikes > pitches:
            return None  # corrupt feed counts: omit the stat entirely
        pitches_total += pitches
        strikes_total += strikes
    if pitches_total <= 0:
        return None
    return f"{100.0 * strikes_total / pitches_total:.1f}"


def _row_identity_key(row) -> str | None:
    return _identity_key(getattr(row, "mlbam_id", None), getattr(row, "role", None))


def _ahead_of_consensus_for_key(key) -> dict | None:
    if not key:
        return None
    payload = _load_artifact(
        Path(__file__).parent / "data" / "models" / "valucast_ahead_of_consensus.json"
    )
    if not isinstance(payload, dict):
        return None

    key = str(key)
    receipt = {}
    divergence = payload.get("divergence_by_identity") or {}
    if isinstance(divergence, dict) and isinstance(divergence.get(key), dict):
        receipt.update(divergence[key])

    for row in payload.get("ahead_of_consensus") or []:
        if isinstance(row, dict) and str(row.get("identity_key") or "") == key:
            receipt.update(row)
            break

    if not receipt:
        return None
    return {
        "valucast_rank": receipt.get("valucast_rank"),
        "consensus_rank": receipt.get("consensus_rank"),
        "divergence": receipt.get("divergence"),
        "board_count": receipt.get("board_count"),
        "days_ahead": receipt.get("days_ahead"),
        "ahead_since": receipt.get("ahead_since"),
        "ahead_since_is_archive_start": receipt.get("ahead_since_is_archive_start"),
    }


def _consensus_gap_for_key(key) -> dict | None:
    """This player's row in the AUTHORED consensus-gap artifact — the SAME file
    /gaps renders (full higher_all/lower_all populations, not just the featured
    15 a side). DISPLAY-ONLY: it backs the card's rank/consensus/divergence copy
    so the card and /gaps can never disagree. None (player absent, artifact
    absent, or malformed row) -> the caller keeps today's rendering exactly —
    a divergence is never fabricated."""
    if not key:
        return None
    payload = _load_artifact(CONSENSUS_GAP_PATH)
    if not isinstance(payload, dict):
        return None
    key = str(key)
    for featured_key, all_key in (("higher", "higher_all"), ("lower", "lower_all")):
        rows = payload.get(all_key) or payload.get(featured_key) or []
        for gap_row in rows:
            if not isinstance(gap_row, dict):
                continue
            if str(gap_row.get("identity_key") or "") != key:
                continue
            fields = {}
            for field in ("valucast_rank", "consensus_rank", "divergence", "board_count"):
                value = gap_row.get(field)
                if not isinstance(value, int) or isinstance(value, bool):
                    return None
                fields[field] = value
            return fields
    return None


def _card_consensus(row, receipt) -> tuple[int | None, int]:
    """Keep each field median bound to its own eligible board count."""
    if isinstance(receipt, dict) and not getattr(row, "active_mlb_callup", False):
        rank = receipt.get("consensus_rank")
        count = receipt.get("board_count")
        if type(rank) is int and rank > 0 and type(count) is int and count >= 2:
            return rank, count

    # public_source_ranks already excludes internal signals and out-of-pool ranks.
    ranks = [rank for rank in (getattr(row, "public_source_ranks", None) or {}).values()
             if type(rank) in (int, float) and rank > 0 and math.isfinite(rank)]
    return (round(median(ranks)) if len(ranks) >= 2 else None), len(ranks)


def _graphic_rank_trend_text(trend) -> str | None:
    """Dated rank receipt for the share graphic, from the rank-history store's
    caption ("Best #1 (Jun 18) - now #7"). Display-only, same source as the card
    page's trend section so the two surfaces can never disagree."""
    if not isinstance(trend, dict):
        return None
    caption = str(trend.get("caption") or "").strip()
    return caption or None


def _format_context_label(value) -> str | None:
    if value in (None, ""):
        return None
    return str(value).replace("_", " ").title()


def _valid_scouting_llm_text(report: dict | None) -> str | None:
    if not isinstance(report, dict):
        return None
    llm = report.get("report_llm")
    if not isinstance(llm, dict) or llm.get("valid") is not True:
        return None
    text = str(llm.get("text") or "").strip()
    return supported_scouting_sentences(text, report.get("player_type")) or None


def _public_scouting_text_allowed(report: dict, text: str) -> bool:
    return not (
        report.get("player_type") == "prospect"
        and uncalibrated_projection_claims(text)
    )


def _public_deterministic_scouting_text(report: dict) -> str:
    text = str(report.get("report") or "").strip()
    text = text.replace(
        "The likely outcome is an everyday run-producing bat",
        "The current-performance ceiling scenario is an everyday run-producing bat",
    ).replace(
        "The likely outcome is a low-end everyday regular",
        "The current-performance ceiling scenario is a low-end everyday regular",
    ).replace(
        "This profiles as a mid-rotation starter",
        "Current-performance ceiling scenario: mid-rotation starter",
    ).replace(
        "Table-setter ceiling; the present floor is a light-hitting reserve",
        "Contact-first table-setter shape, with present damage that still looks reserve-level",
    ).replace(
        "The current damage limits the offensive ceiling.",
        "The current damage limits the profile's impact.",
    )
    text = supported_scouting_sentences(text, report.get("player_type"))
    return text if _public_scouting_text_allowed(report, text) else ""


def _scouting_display_report_text(report: dict | None) -> str:
    """Public scouting text, with valid LLM reports promoted and deterministic fallback."""
    if not isinstance(report, dict):
        return ""
    published = supported_scouting_sentences(
        str(report.get("published_report") or "").strip(), report.get("player_type")
    )
    deterministic_prospect = (
        report.get("player_type") == "prospect"
        and report.get("published_report_source") == "deterministic"
    )
    if (
        published
        and not deterministic_prospect
        and _public_scouting_text_allowed(report, published)
    ):
        return published
    llm_text = _valid_scouting_llm_text(report)
    if llm_text and _public_scouting_text_allowed(report, llm_text):
        return llm_text
    return _public_deterministic_scouting_text(report)


def _projection_reads(role, steamer, hp, *, row=None, report=None, groups=None, paired=True, status=None):
    """Build summaries only for available lines, with separate source and date labels."""
    reads = {}
    sides = (("hitter", "hitting"), ("pitcher", "pitching"))
    for feed, lines in (("steamer", steamer), ("valucast", hp)):
        parts = []
        for kind, side in sides:
            if role not in (kind, "two_way") or not (stats := (lines or {}).get(side)):
                continue
            summary = projection_summary(kind, stats, decimal_pa=paired)
            if summary:
                parts.append(summary)
        if not parts:
            continue
        text = None
        limited = False
        if feed == "steamer" and row is not None and not getattr(row, "is_prospect", False) and role != "two_way":
            stats = lines.get("pitching" if role == "pitcher" else "hitting")
            for candidate in (reviewed_entry(row), report):
                text = current_mlb_writeup(candidate, row, groups, stats)
                if text:
                    limited = round(stats.get("IP" if role == "pitcher" else "PA") or 0, 1) == 1
                    break
        # The date describes the write-up. H+P can be an earlier preseason estimate.
        stamp = candidate["report_llm"]["written_at"] if text else datetime.now(timezone.utc).isoformat()
        if feed == "steamer" and not text:
            # Retain the measured context and availability from Redraft's existing read.
            parts = [part for part in (statcast_sentence(groups), *parts, status) if part]
        reads[feed] = {
            "text": text or " ".join(parts),
            "source": "llm" if text else "deterministic",
            "date": _editorial_date(stamp, short=True),
            "statcast": bool(feed == "steamer" and groups),
            "limited": limited,
        }
    return reads


def _scouting_display_report(report: dict | None) -> dict | None:
    if not isinstance(report, dict):
        return None
    item = dict(report)
    item.pop("peak_summary", None)
    if item.get("player_type") == "mlb" and item.get("report"):
        # Older templates can fall back to the public copy's raw deterministic field.
        item["report"] = supported_scouting_sentences(str(item["report"]), "mlb")
    item["display_report"] = _scouting_display_report_text(item)
    published = supported_scouting_sentences(
        str(item.get("published_report") or "").strip(), item.get("player_type")
    )
    published_source = str(item.get("published_report_source") or "").strip()
    llm_text = _valid_scouting_llm_text(item)
    if published and _public_scouting_text_allowed(item, published):
        item["display_report_source"] = published_source or (
            "llm" if llm_text == published else "deterministic"
        )
    elif llm_text and _public_scouting_text_allowed(item, llm_text):
        item["display_report_source"] = "llm"
    else:
        item["display_report_source"] = "deterministic"
    return item


def _indexed_artifact_rows(payload: dict | None, rows_key: str) -> dict[str, dict]:
    rows = (payload or {}).get(rows_key) or []
    indexed = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = row.get("identity_key") or _identity_key(row.get("mlbam_id"), row.get("role"))
        if key and key not in indexed:
            indexed[str(key)] = row
    return indexed


def _role_tracker_profile_for_row(indexed: dict[str, dict], row) -> dict | None:
    mlbam_id = getattr(row, "mlbam_id", None)
    role = str(getattr(row, "role", "") or "").strip().lower()
    if role == "pitcher":
        roles = ("pitcher", "starter", "reliever")
    elif role == "two_way":
        roles = ("hitter", "pitcher")
    else:
        roles = (role,)
    for profile_role in roles:
        profile = indexed.get(_identity_key(mlbam_id, profile_role))
        if profile:
            return profile
    return None


def _card_opportunity(row, matches, tracker, *, target, full_season, source="Steamer"):
    """Show role and workload for the season the card actually projects."""
    if getattr(row, "is_prospect", False) and not tracker:
        return None
    tracker = tracker or {}
    if not full_season and target and tracker.get("in_house_season") == target:
        return {**tracker, "season_note": f"Remaining {target} season, from the in-house projection."}

    # Roster status is current. The tracker's role and volume belong to its own season.
    profile = {key: tracker[key] for key in ("availability_status", "availability_status_label") if key in tracker}
    workloads = []
    if full_season and target and row.mlbam_id:
        from mlb.playing_time_role import _role_profile

        for side, pools, unit in (("hitter", (PlayerPool.HITTER,), "PA"), ("pitcher", _PITCHER_POOLS, "IP")):
            if getattr(row, "role", None) not in (side, "two_way"):
                continue
            candidates = [
                p for p in matches
                if p.pool in pools and str(p.metadata.get("mlbam_id")) == str(row.mlbam_id)
            ]
            if len(candidates) != 1:
                continue
            projection = candidates[0]
            stats = projection.stats
            volume = stats.get(unit)
            if type(volume) not in (int, float) or not 0 < volume < math.inf:
                continue

            role = None
            pitching_evidence = all(stats.get(key, 0) >= 0 for key in ("GS", "SV", "HLD", "SV_HLD")) and (
                projection.pool == PlayerPool.STARTER or
                ("GS" in stats and ("SV_HLD" in stats or ("SV" in stats and "HLD" in stats)))
            )
            if side == "hitter" or pitching_evidence:
                role, _, _, _ = _role_profile({"pool": projection.pool.value, "stats": stats})
            workloads.append({
                "side": side, "projected_role": role, "projected_role_label": _format_context_label(role),
                "projected_volume": volume, "projected_volume_unit": unit,
            })

    if not tracker and not workloads:
        return None
    profile["workloads"] = workloads
    if any(line["projected_role"] for line in workloads):
        profile["season_note"] = f"Role inferred from the {target} {source} full-season workload."
    elif workloads:
        profile["season_note"] = f"{target} {source} full-season workload. Projected role unavailable."
    else:
        profile["season_note"] = f"No comparable role projection for {target}." if target else "Projection season unavailable."
    return profile


def _scouting_entry(row):
    path = Path(__file__).parent / "data" / "models" / "valucast_scouting_reports.json"
    payload = _load_artifact(path)
    if not payload:
        return None
    return _indexed_artifact_rows(payload, "reports").get(
        _identity_key(getattr(row, "mlbam_id", None), getattr(row, "role", None))
    )


def _artifact_context_for_row(row) -> dict:
    key = _row_identity_key(row)
    if not key:
        return {}
    root = Path(__file__).parent / "data" / "models"
    ahead_of_consensus = _ahead_of_consensus_for_key(key)
    # Consensus-gap unification: when this player has a row in the authored gap
    # artifact (the same file /gaps renders), its rank/consensus/divergence/board
    # numbers override the AOTC receipt's copy of those fields, so the card, the
    # share PNG, and /gaps all render ONE set of numbers. The gap artifact reuses
    # the AOTC consensus math verbatim (its method note), so on a normal build
    # this is a no-op; on artifact drift the authored /gaps source wins. It also
    # gives gap-only players (notably the LOWER side, which the AOTC artifact
    # never carries) a first-class divergence — the template's existing negative
    # branch renders "spots behind the field" as plainly as ahead. No gap row ->
    # today's rendering, unchanged.
    consensus_gap = _consensus_gap_for_key(key)
    if consensus_gap:
        receipt = dict(ahead_of_consensus or {})
        receipt.update(consensus_gap)
        ahead_of_consensus = receipt
    scouting = _scouting_display_report(_scouting_entry(row))
    recent_signal = _indexed_artifact_rows(
        _load_artifact(root / "valucast_recent_signal_report.json"), "signals"
    ).get(key)
    recent_form = (
        (_load_artifact(root / "valucast_recent_form_signal.json") or {}).get("by_identity") or {}
    ).get(key)
    call_up = (
        (_load_artifact(root / "valucast_call_up_pulse.json") or {}).get("by_identity") or {}
    ).get(key)
    card_data_status = _indexed_artifact_rows(
        _load_artifact(root / "valucast_prospect_card_data_audit.json"), "cards"
    ).get(key)
    tracker = _load_artifact(root / "valucast_playing_time_role_tracker.json") or {}
    role_profiles = _indexed_artifact_rows(tracker, "profiles")
    role_profile = _role_tracker_profile_for_row(role_profiles, row)
    if role_profile:
        role_profile = {**role_profile, **in_house_season_context()}
        if tracker.get("in_house_season"):
            role_profile["in_house_season"] = tracker["in_house_season"]
        if role_profile.get("role_context_status") == "blocked":
            role_profile["projected_role_label"] = "Not rated"
            role_profile["projected_volume"] = None
            if "remaining_opportunity_clamped" in (
                role_profile.get("role_context_blockers") or []
            ):
                role_profile["role_basis"] = (
                    "ROS opportunity unavailable because current playing time "
                    "exceeded the projection baseline"
                )
            else:
                role_profile["role_basis"] = (
                    "Opportunity not rated because source data failed validation"
                )
        else:
            role_profile["projected_role_label"] = _format_context_label(
                role_profile.get("projected_role")
            )
        role_profile["availability_status_label"] = _format_context_label(
            role_profile.get("availability_status")
        )
    return {
        "scouting_report": scouting,
        "recent_signal": recent_signal,
        "recent_form": recent_form,
        "call_up": call_up,
        "card_data_status": card_data_status,
        "role_profile": role_profile,
        "ahead_of_consensus": ahead_of_consensus,
    }


_TEAM_BOARD_EXCLUDED_ORGS = {"FA"}
_TEAM_BOARD_FANTRAX_FILES = (
    Path(__file__).parent / "data" / "prospects" / "raw" / "fantrax" / "Fantrax-Players-Diamond Dynasties-OwnedHitters.csv",
    Path(__file__).parent / "data" / "prospects" / "raw" / "fantrax" / "Fantrax-Players-Diamond Dynasties-OwnedPitchers.csv",
)


def _team_board_normalized_name(name):
    text = str(name or "").strip()
    if not text:
        return ""
    text = text.replace(".", "").replace("'", "").replace("\u2019", "").replace("-", " ")
    return " ".join(text.split()).casefold()


def _canonical_team_board_org(value):
    """Return the MLB org key used for Backfields team boards."""
    if value in (None, ""):
        return None
    org = str(value).strip().upper()
    if not org:
        return None
    org = _TEAM_BOARD_ORG_ALIASES.get(org, org)
    if org in _TEAM_BOARD_EXCLUDED_ORGS:
        return None
    return org


def _team_board_org_name(org):
    return _TEAM_BOARD_ORG_NAMES.get(str(org or "").upper(), str(org or "").upper())


@lru_cache(maxsize=1)
def _team_board_current_roster_org_lookup():
    by_name = {}
    for path in _TEAM_BOARD_FANTRAX_FILES:
        if not path.exists():
            continue
        with path.open(newline="", encoding="utf-8-sig") as handle:
            for row in csv.DictReader(handle):
                name = _team_board_normalized_name(row.get("Player"))
                org = _canonical_team_board_org(row.get("Team"))
                if name and org:
                    by_name.setdefault(name, set()).add(org)
    return {
        name: next(iter(orgs))
        for name, orgs in by_name.items()
        if len(orgs) == 1
    }


def _team_board_current_roster_org(row):
    return _team_board_current_roster_org_lookup().get(
        _team_board_normalized_name(getattr(row, "name", None))
    )


def _team_board_affiliate_context_is_current(context):
    season = None
    for key in ("stat_line_sample_season", "stat_line_season", "season"):
        try:
            season = int(float(context.get(key)))
            break
        except (TypeError, ValueError):
            continue
    return season is None or season >= context_season()


def _team_board_context_for(row):
    context = getattr(row, "context", None)
    if isinstance(context, dict):
        return context
    metadata = getattr(row, "metadata", None)
    if isinstance(metadata, dict) and isinstance(metadata.get("context"), dict):
        return metadata["context"]
    return {}


def _team_board_org_for(row):
    """Resolve the current MLB org for a Backfields row.

    The public snapshot is built cache-first from MLB's nightly currentTeam
    data. Fantrax and stat_line_team can each lag a trade, so they are fallbacks.
    """
    context = _team_board_context_for(row)
    for key in ("mlb_team", "current_org", "org", "parent_org"):
        org = _canonical_team_board_org(context.get(key))
        if org:
            return org
    for attr in ("team", "mlb_team"):
        org = _canonical_team_board_org(getattr(row, attr, None))
        if org:
            return org
    affiliate = str(context.get("stat_line_team") or "").strip()
    if affiliate and _team_board_affiliate_context_is_current(context):
        org = _canonical_team_board_org(MINOR_TEAM_MLB_AFFILIATES.get(affiliate))
        if org:
            return org
    return _team_board_current_roster_org(row)


def _team_board_as_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _team_board_rank_value(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 10_000_000
    return number if number > 0 else 10_000_000


def _team_board_value(row):
    for attr in ("dynasty_value", "value", "score"):
        number = _team_board_as_float(getattr(row, attr, None))
        if number is not None:
            return number
    return None


def _team_board_fmt_value(value):
    number = _team_board_as_float(value)
    return "-" if number is None else f"{number:.1f}"


def _team_board_role(row):
    context = _team_board_context_for(row)
    role = getattr(row, "role", None) or context.get("role")
    if role:
        return str(role).lower()
    positions = set(getattr(row, "positions", ()) or ())
    return "pitcher" if positions and positions <= {"P", "SP", "RP"} else "hitter"


def _team_board_identity_keys(row):
    keys = []
    identity = _identity_key(getattr(row, "mlbam_id", None), _team_board_role(row))
    if identity:
        keys.append(str(identity))
    mlbam = getattr(row, "mlbam_id", None)
    if mlbam not in (None, ""):
        keys.append(f"mlbam:{mlbam}")
    org = _team_board_org_for(row)
    name = str(getattr(row, "name", "") or "").strip().casefold()
    if name and org:
        keys.append(f"name:{name}|team:{org}")
    return keys


def _team_board_prospect_sort_key(row):
    prospect_rank = _team_board_rank_value(getattr(row, "prospect_rank", None))
    dynasty_rank = _team_board_rank_value(getattr(row, "dynasty_rank", None))
    value = _team_board_value(row)
    name = str(getattr(row, "name", "") or "").casefold()
    return (
        0 if prospect_rank < 10_000_000 else 1,
        prospect_rank,
        dynasty_rank,
        -(value or 0.0),
        name,
    )


def _team_board_prospect_rows(rows=None):
    """Full prospect pool for org boards; intentionally not the public top-200 slice.

    Deduped by player identity (7/6): a two-way player has separate hitter/pitcher
    store rows sharing one mlbam_id (e.g. Sean Barnett, SDP). Undeduped, every count
    downstream (org pool size, the picker pill, the top-N slice) double-counts them,
    and a two-way player ranked inside an org's top-N would render as two identical
    rows. Kept the best-ranked (first, since rows are sorted below) role per player.
    """
    if rows is None:
        if not dd_store.is_available:
            return []
        rows = dd_store.filter(pool="prospect")
    rows = [
        row for row in rows
        if _team_board_org_for(row) is not None
    ]
    rows = sorted(rows, key=_team_board_prospect_sort_key)
    return _unique_prospect_rows(rows)


def _team_board_movements():
    payload = _load_artifact(Path(__file__).parent / "data" / "models" / "valucast_recent_signal_report.json")
    signals = []
    for key in ("signals", "top_movers"):
        signals.extend(row for row in (payload or {}).get(key) or [] if isinstance(row, dict))
    by_key = {}
    for row in signals:
        if row.get("identity_key"):
            by_key[str(row["identity_key"])] = row
        if row.get("mlbam_id") not in (None, ""):
            by_key[f"mlbam:{row['mlbam_id']}"] = row
        org = _canonical_team_board_org(row.get("team"))
        name = str(row.get("name") or "").strip().casefold()
        if name and org:
            by_key[f"name:{name}|team:{org}"] = row
    return by_key


# Keep the public window label tied to the delta field it describes.
_TEAM_BOARD_MOVE_FIELD = "rank_delta_7d"


def _team_board_move_window_days(field=_TEAM_BOARD_MOVE_FIELD):
    match = re.search(r"(\d+)d\b", field)
    return int(match.group(1)) if match else None


def _team_board_move_window_label():
    days = _team_board_move_window_days()
    return f"{days} days" if days else "recent snapshot"


def _team_board_move_from_signal(signal):
    signal = signal or {}
    delta = _team_board_as_float(signal.get(_TEAM_BOARD_MOVE_FIELD))
    window_label = _team_board_move_window_label()
    if delta is None:
        delta = _team_board_as_float(signal.get("rank_delta"))
        days = _team_board_as_float(signal.get("window_days"))
        window_label = f"{int(days)} days" if days and days > 0 else "recent snapshot"
    if delta is None or delta == 0:
        return {"direction": "flat", "label": "-", "sort": 0.0, "window_label": window_label}
    label = str(int(abs(delta))) if float(delta).is_integer() else f"{abs(delta):.1f}"
    return {
        "direction": "up" if delta > 0 else "down",
        "label": label,
        "sort": float(delta),
        "window_label": window_label,
    }


def _team_board_signal_for(row, movements):
    for key in _team_board_identity_keys(row):
        if key in movements:
            return movements[key]
    return None


def _team_board_position(row):
    positions = [str(pos) for pos in (getattr(row, "positions", ()) or ()) if pos]
    return "/".join(positions) if positions else (str(getattr(row, "position", "") or "") or "-")


def _team_board_level(row):
    context = _team_board_context_for(row)
    level = context.get("stat_line_level") or getattr(row, "level", None)
    return str(level or "").strip().upper() or "-"


def _team_board_affiliate(row):
    context = _team_board_context_for(row)
    return str(context.get("stat_line_team") or "").strip()


def _team_board_eta(row):
    label = getattr(row, "eta_display", None)
    if label:
        return f"ETA {label}"
    eta = getattr(row, "eta", None)
    if eta not in (None, ""):
        return f"ETA {eta}"
    label = eta_window_label(_team_board_eta_window(row))
    return f"ETA {label}" if label else ""


def _team_board_eta_window(row):
    metadata = getattr(row, "metadata", None)
    if isinstance(metadata, dict) and metadata.get("eta_window"):
        return metadata["eta_window"]
    peak = getattr(row, "peak_projection_context", None)
    if isinstance(peak, dict) and peak.get("eta_window"):
        return peak["eta_window"]
    return prospect_eta_window({"eta": getattr(row, "eta", None), "level": _team_board_level(row)})


def _team_board_player_url(row):
    player_id = getattr(row, "id", None)
    if player_id not in (None, ""):
        return f"/player/{quote(str(player_id), safe='')}?mode=prospects"
    name = str(getattr(row, "name", "") or "").strip()
    return "/?mode=prospects" if not name else "/?" + urlencode({"mode": "prospects", "search": name})


def _team_board_report_url(name):
    clean = " ".join(str(name or "").split())
    return "/scouting" if not clean else "/scouting?" + urlencode({"q": clean})


def _team_board_row(row, org_rank, movements, reports_by_key):
    signal = _team_board_signal_for(row, movements)
    move = _team_board_move_from_signal(signal)
    org = _team_board_org_for(row)
    player_url = _team_board_player_url(row)
    value = _team_board_value(row)
    has_report = any(key in reports_by_key for key in _team_board_identity_keys(row))
    name = getattr(row, "name", None) or "Unknown"
    level = _team_board_level(row)
    affiliate = _team_board_affiliate(row)
    return {
        "org_rank": org_rank,
        "name": name,
        "id": str(getattr(row, "id", "") or ""),
        "team": org,
        "team_name": _team_board_org_name(org),
        "position": _team_board_position(row),
        "level": level,
        "level_sort": LEVEL_ORDER.get(level, 0),
        "affiliate": affiliate,
        "eta": _team_board_eta(row),
        "meta": " / ".join(part for part in (_team_board_position(row), affiliate, _team_board_eta(row)) if part),
        "url": player_url,
        "detail_url": player_url,
        "report_url": _team_board_report_url(name),
        "has_report": has_report,
        "move": move,
        "move_sort": move["sort"],
        "value": _team_board_fmt_value(value),
        "value_sort": value or 0.0,
        "prospect_rank": getattr(row, "prospect_rank", None),
    }


_TEAM_BOARD_CALLUP_LEVELS = {"AAA", "AA"}
_TEAM_BOARD_LEVEL_POINTS = {"AAA": 36.0, "AA": 12.0}
_TEAM_BOARD_ETA_POINTS = {"This year": 28.0, "Next year": 12.0, "Monitor": 4.0, "Later": 0.0}


def _team_board_year_bucket(row):
    label = getattr(row, "graduation_context_label", None)
    if label:
        return str(label)
    graduation = getattr(row, "graduation_context", {}) or {}
    if graduation.get("label"):
        return str(graduation["label"])
    eta = getattr(row, "eta", None)
    try:
        eta_year = int(eta)
    except (TypeError, ValueError):
        window = _team_board_eta_window(row)
        try:
            eta_year = int(window)
        except (TypeError, ValueError):
            if window in {"now", "near_term"}:
                return "This year"
            if window == "one_to_two_years":
                return "Next year"
            if window in {"two_to_three_years", "long_range"}:
                return "Later"
            return "Monitor"
    current_year = date.today().year
    if eta_year <= current_year:
        return "This year"
    if eta_year == current_year + 1:
        return "Next year"
    return "Later"


def _team_board_callup_score(row, movements):
    move = _team_board_move_from_signal(_team_board_signal_for(row, movements))
    return (
        _TEAM_BOARD_LEVEL_POINTS.get(_team_board_level(row), 0.0)
        + _TEAM_BOARD_ETA_POINTS.get(_team_board_year_bucket(row), 0.0)
        + (_team_board_value(row) or 0.0)
        + max(move["sort"], 0.0) * 1.5
    )


def _team_board_callup_status(row):
    level = _team_board_level(row)
    bucket = _team_board_year_bucket(row)
    if level == "AAA" and bucket == "This year":
        return "On the doorstep"
    if level == "AAA" or bucket in {"This year", "Next year"}:
        return "Near-term watch"
    return "Monitor"


def _team_board_callups(org_rows, movements, debuted_ids, pulse_keys, *, limit=5):
    candidates = [
        row for row in org_rows
        if _team_board_level(row) in _TEAM_BOARD_CALLUP_LEVELS
        and not _prospect_has_roster_signal(row, pulse_keys)
        and not _prospect_has_debuted(row, debuted_ids, pulse_keys)
    ]
    candidates.sort(key=lambda row: _team_board_callup_score(row, movements), reverse=True)
    callups = []
    for row in candidates[:limit]:
        move = _team_board_move_from_signal(_team_board_signal_for(row, movements))
        callups.append({
            "name": getattr(row, "name", None) or "Unknown",
            "url": _team_board_player_url(row),
            "level": _team_board_level(row),
            "affiliate": _team_board_affiliate(row),
            "eta": _team_board_year_bucket(row),
            "status": _team_board_callup_status(row),
            "move": move,
            "value": _team_board_fmt_value(_team_board_value(row)),
        })
    return callups


def _team_board_reports(org_rows, reports_by_key, repository, *, limit=5):
    reports = []
    seen = set()
    for row in org_rows:
        report = next((reports_by_key[key] for key in _team_board_identity_keys(row) if key in reports_by_key), None)
        if report is None or id(report) in seen:
            continue
        seen.add(id(report))
        name = report.get("name") or getattr(row, "name", None) or "Unknown"
        positions = "/".join(str(pos) for pos in report.get("positions") or () if pos)
        line = " ".join(str(_scouting_display_report_text(report) or "").split())
        if len(line) > 230:
            line = line[:227].rstrip() + "..."
        reports.append({
            "tag": _format_context_label(report.get("report_status")) or "Report",
            "date": report.get("published_at") or report.get("updated_at") or report.get("generated_at") or (repository or {}).get("generated_at"),
            "name": name,
            "url": _team_board_player_url(row),
            "report_url": _team_board_report_url(name),
            "meta": " / ".join(str(part) for part in (positions, report.get("level"), report.get("team")) if part),
            "line": line,
        })
        if len(reports) >= limit:
            break
    return reports


def _team_board_system_summary(org_rows, movements):
    top20 = list(org_rows[:20])
    top20_value = sum((_team_board_value(row) or 0.0) for row in top20)
    top5_value = sum((_team_board_value(row) or 0.0) for row in top20[:5])
    level_counts = {}
    for row in top20:
        level = _team_board_level(row)
        level_counts[level] = level_counts.get(level, 0) + 1

    riser_rows = []
    for row in org_rows:
        move = _team_board_move_from_signal(_team_board_signal_for(row, movements))
        if move["sort"] > 0:
            riser_rows.append((move["sort"], row))
    riser_rows.sort(key=lambda item: (-item[0], _team_board_prospect_sort_key(item[1])))

    return {
        "top20_value": round(top20_value, 1),
        "top5_concentration_pct": round((top5_value / top20_value * 100.0), 1) if top20_value else 0.0,
        "top20_hitters": sum(_team_board_role(row) != "pitcher" for row in top20),
        "top20_pitchers": sum(_team_board_role(row) == "pitcher" for row in top20),
        "levels": [
            {"level": level, "count": count}
            for level, count in sorted(
                level_counts.items(),
                key=lambda item: (-LEVEL_ORDER.get(item[0], 0), item[0]),
            )
        ],
        "risers": [
            _team_board_row(row, org_rows.index(row) + 1, movements, {})
            for _, row in riser_rows[:3]
        ],
        "top_prospects": [
            {
                "name": getattr(row, "name", None) or "Unknown",
                "url": _team_board_player_url(row),
                "value": _team_board_fmt_value(_team_board_value(row)),
            }
            for row in top20[:3]
        ],
    }


def _team_board_buys(org, *, payload=None, limit=3):
    if AHEAD_OF_THE_CURVE_HOLD:
        return []
    if payload is None:
        payload = _load_artifact(VALUCAST_BUYS_PATH) or {}
    rows = [
        row for row in (payload or {}).get("board") or []
        if isinstance(row, dict) and _canonical_team_board_org(row.get("team")) == org
    ]
    rows.sort(key=lambda row: _team_board_rank_value(row.get("rank")))
    buys = []
    for row in rows[:limit]:
        player_id = str(row.get("player_id") or row.get("id") or "").strip()
        name = str(row.get("name") or "Unknown")
        buys.append({
            "rank": row.get("rank"),
            "name": name,
            "url": (
                f"/player/{quote(player_id, safe='')}?mode=prospects"
                if player_id else "/?" + urlencode({"mode": "prospects", "search": name})
            ),
            "score": _team_board_fmt_value(row.get("score")),
            "reason": str(row.get("reason") or "ValuCast buy signal"),
            "availability": str(row.get("availability_status") or "unknown").replace("_", " ").title(),
        })
    return buys


def _build_team_board_context(org=None, limit=20):
    rows = _team_board_prospect_rows()
    grouped = {}
    for row in rows:
        canonical = _team_board_org_for(row)
        if canonical is None:
            continue
        grouped.setdefault(canonical, []).append(row)
    teams = [
        {
            "org": key,
            "name": _team_board_org_name(key),
            "count": len(value),
            "url": f"/backfields/team/{quote(key, safe='')}",
        }
        for key, value in grouped.items()
    ]
    teams.sort(key=lambda row: row["name"])
    context = {
        "teams": teams,
        "selected": None,
        "rows": [],
        "callups": [],
        "reports": [],
        "summary": None,
        "buys": [],
        "aotc_hold": AHEAD_OF_THE_CURVE_HOLD,
        "limit": limit,
    }
    if org is None:
        return context
    canonical = _canonical_team_board_org(org)
    if canonical is None or canonical not in grouped:
        raise KeyError(org)
    org_rows = grouped[canonical]
    selected_rows = org_rows[:limit]
    scouting_repository = _load_artifact(Path(__file__).parent / "data" / "models" / "valucast_scouting_reports.json")
    reports_by_key = _indexed_artifact_rows(scouting_repository, "reports")
    movements = _team_board_movements()
    debuted_ids = _debuted_prospect_ids()
    pulse_keys = _call_up_pulse_keys()
    context.update({
        "selected": {
            "org": canonical,
            "name": _team_board_org_name(canonical),
            "count": len(org_rows),
            "url": f"/backfields/team/{quote(canonical, safe='')}",
        },
        "rows": [
            _team_board_row(row, idx, movements, reports_by_key)
            for idx, row in enumerate(selected_rows, 1)
        ],
        "callups": _team_board_callups(org_rows, movements, debuted_ids, pulse_keys),
        "reports": _team_board_reports(org_rows, reports_by_key, scouting_repository),
        "summary": _team_board_system_summary(org_rows, movements),
        "buys": _team_board_buys(canonical),
    })
    return context


def _build_farm_rankings_context():
    grouped = {}
    for row in _team_board_prospect_rows():
        org = _team_board_org_for(row)
        if org:
            grouped.setdefault(org, []).append(row)

    systems = []
    for org, rows in grouped.items():
        ranks = [
            _team_board_rank_value(getattr(row, "prospect_rank", None))
            for row in rows
        ]
        systems.append({
            "org": org,
            "name": _team_board_org_name(org),
            "url": f"/backfields/team/{quote(org, safe='')}",
            "top20_value": sum(
                (_team_board_value(row) or 0.0) for row in rows[:20]
            ),
            "top100_count": sum(rank <= 100 for rank in ranks),
            "pool_count": len(rows),
            "best_rank": min(ranks, default=10_000_000),
            "top_prospects": [
                {
                    "name": getattr(row, "name", None) or "Unknown",
                    "url": _team_board_player_url(row),
                }
                for row in rows[:3]
            ],
        })

    systems.sort(key=lambda system: (
        -system["top20_value"],
        -system["top100_count"],
        system["best_rank"],
        system["name"],
    ))
    for rank, system in enumerate(systems, 1):
        system["rank"] = rank
        system["top20_value"] = round(system["top20_value"], 1)
    return {"available": bool(systems), "systems": systems}


def _build_backfields_page_context():
    root = Path(__file__).parent
    models = root / "data" / "models"
    recent_signal = _load_artifact(models / "valucast_recent_signal_report.json")
    ahead_of_consensus_artifact = _load_artifact(models / "valucast_ahead_of_consensus.json")
    aotc_scorecard = _load_artifact(models / "valucast_ahead_of_consensus_scorecard.json") or {}
    scouting_repository = _load_artifact(models / "valucast_scouting_reports.json")
    stat_payload = _load_artifact(root / "data" / "prospects" / "raw" / "milb_season_stats.json")
    tiers = _prospect_tiers() if dd_store.is_available else {}
    all_prospects = _prospect_rows() if dd_store.is_available else []
    debuted_ids = _debuted_prospect_ids()
    pulse_keys = _call_up_pulse_keys()
    # The debut/level filter pills are client-side only (no server round trip), so a
    # naive top-100-of-everyone slice starves a filtered view: if 30 of the top 100
    # have a debut recorded, "No debut recorded" only has 70 rows to show, even
    # when qualifying prospects are ranked 101+. Walk the
    # full ranked pool (true rank preserved per row, NOT re-enumerated) until both the
    # debuted and undebuted subsets independently reach 100 -- same "repopulate to
    # full depth" fix the main board already applies via row_filter-before-slice
    # (_apply_prospect_board_context).
    ranked_prospect_rows = []
    if dd_store.is_available:
        seen_debuted = 0
        seen_undebuted = 0
        for true_rank, row in enumerate(all_prospects, 1):
            if _prospect_has_debuted(row, debuted_ids, pulse_keys):
                if seen_debuted >= 100:
                    continue
                seen_debuted += 1
            else:
                if seen_undebuted >= 100:
                    continue
                seen_undebuted += 1
            ranked_prospect_rows.append((true_rank, row))
            if seen_debuted >= 100 and seen_undebuted >= 100:
                break

    def as_float(value):
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def fmt_value(value, digits=1):
        number = as_float(value)
        return "-" if number is None else f"{number:.{digits}f}"

    def fmt_rate(value, digits=3):
        number = as_float(value)
        if number is None:
            return "-"
        text = f"{number:.{digits}f}"
        return text.replace("0.", ".", 1)

    def context_for(row):
        context = getattr(row, "context", None)
        if isinstance(context, dict):
            return context
        metadata = getattr(row, "metadata", None)
        if isinstance(metadata, dict) and isinstance(metadata.get("context"), dict):
            return metadata["context"]
        return {}

    def role_for(row):
        role = getattr(row, "role", None) or context_for(row).get("role")
        if role:
            return str(role).lower()
        positions = set(getattr(row, "positions", ()) or ())
        return "pitcher" if positions and positions <= {"P", "SP", "RP"} else "hitter"

    def identity_for(row):
        return _identity_key(getattr(row, "mlbam_id", None), role_for(row))

    def level_for(row):
        level = getattr(row, "level", None) or context_for(row).get("stat_line_level")
        return str(level or "").strip().upper()

    def affiliate_for(row):
        context = context_for(row)
        return (
            context.get("stat_line_team")
            or getattr(row, "team", None)
            or ""
        )

    def position_for(row):
        positions = [str(pos) for pos in (getattr(row, "positions", ()) or ()) if pos]
        return "/".join(positions) if positions else "-"

    def eta_for(row):
        return _team_board_eta(row)

    def tier_for(row):
        try:
            tier = int(tiers.get(row.id, 5))
        except (TypeError, ValueError):
            tier = 5
        return max(1, min(tier, 5))

    def move_from_signal(signal):
        delta = as_float((signal or {}).get("rank_delta_7d"))
        if delta is None or delta == 0:
            return {"direction": "flat", "label": "-"}
        return {
            "direction": "up" if delta > 0 else "down",
            "label": str(int(abs(delta))) if delta.is_integer() else f"{abs(delta):.1f}",
        }

    def current_year_bucket(row):
        return _team_board_year_bucket(row)

    def short_text(text, limit=230):
        clean = " ".join(str(text or "").split())
        if len(clean) <= limit:
            return clean
        return clean[: limit - 3].rstrip() + "..."

    def player_search_url(name):
        clean = " ".join(str(name or "").split())
        if not clean:
            return "/?mode=prospects"
        return "/?" + urlencode({"mode": "prospects", "search": clean})

    def player_detail_url(player_id, name=None):
        if player_id not in (None, ""):
            return f"/player/{quote(str(player_id), safe='')}?mode=prospects"
        return player_search_url(name)

    def player_link_fields(name, player_id):
        url = player_detail_url(player_id, name)
        return {
            "id": str(player_id or ""),
            "url": url,
            "detail_url": url,
        }

    def report_url(name):
        clean = " ".join(str(name or "").split())
        if not clean:
            return "/scouting"
        return "/scouting?" + urlencode({"q": clean})

    signals = []
    for key in ("signals", "top_movers"):
        signals.extend(row for row in (recent_signal or {}).get(key) or [] if isinstance(row, dict))
    signal_by_key = {
        str(row.get("identity_key")): row
        for row in signals
        if row.get("identity_key")
    }
    signal_by_mlbam = {
        str(row.get("mlbam_id")): row
        for row in signals
        if row.get("mlbam_id") not in (None, "")
    }
    reports_by_key = _indexed_artifact_rows(scouting_repository, "reports")
    row_by_key = {identity_for(row): row for row in all_prospects if identity_for(row)}
    row_by_mlbam = {
        str(getattr(row, "mlbam_id")): row
        for row in all_prospects
        if getattr(row, "mlbam_id", None) not in (None, "")
    }
    rows_by_name = {}
    duplicate_names = set()
    for row in all_prospects:
        clean_name = str(getattr(row, "name", "") or "").strip().casefold()
        if not clean_name:
            continue
        if clean_name in rows_by_name:
            duplicate_names.add(clean_name)
        else:
            rows_by_name[clean_name] = row
    for name in duplicate_names:
        rows_by_name.pop(name, None)

    def row_for_raw_stat(raw_row):
        mlbam = raw_row.get("mlbam_id")
        if mlbam not in (None, ""):
            row = row_by_mlbam.get(str(mlbam))
            if row is not None:
                return row
        clean_name = str(raw_row.get("name") or "").strip().casefold()
        return rows_by_name.get(clean_name)

    rankings = []
    for rank, row in ranked_prospect_rows:
        key = identity_for(row)
        signal = signal_by_key.get(key) or signal_by_mlbam.get(str(getattr(row, "mlbam_id", "")))
        link_fields = player_link_fields(row.name, row.id)
        level = level_for(row)
        rankings.append({
            "debuted": _prospect_has_debuted(row, debuted_ids, pulse_keys),
            "rank": rank,
            "name": row.name,
            **link_fields,
            "report_url": report_url(row.name),
            "position": position_for(row),
            "affiliate": affiliate_for(row),
            "eta": eta_for(row),
            "level": level or "-",
            "level_sort": LEVEL_ORDER.get(level, 0),
            "tier": tier_for(row),
            "move": move_from_signal(signal),
            "move_sort": as_float((signal or {}).get("rank_delta_7d")) or 0.0,
            "value": fmt_value(getattr(row, "dynasty_value", None)),
            "value_sort": as_float(getattr(row, "dynasty_value", None)) or 0.0,
            "has_report": bool(key and key in reports_by_key),
        })

    risers = []
    buys_context = _build_buys_page_context(buy_score.BOARD_SIZE)
    for item in (buys_context.get("graphic_rows") or [])[:5]:
        row = (
            dd_store.get_by_id(str(item.get("id")))
            if item.get("id") not in (None, "")
            else None
        )
        player_id = item.get("id") or (row.id if row else None)
        spark = item.get("spark") or build_spark(item.get("value_history"), width=120, height=30)
        spark_label = item.get("spark_label") or _buy_spark_label(spark)
        direction = str((spark or {}).get("direction") or "flat")
        move_label = str(spark_label or "-")
        for prefix in ("UP ", "DOWN "):
            if move_label.startswith(prefix):
                move_label = move_label[len(prefix):]
        name = item.get("name") or (row.name if row else "Unknown")
        risers.append({
            "name": name,
            **player_link_fields(name, player_id),
            "source": buys_context.get("buy_data_source"),
            "meta": " / ".join(str(part) for part in (item.get("level"), item.get("pos")) if part),
            "move": {
                "direction": direction if direction in {"up", "down"} else "flat",
                "label": move_label,
            },
            "value": fmt_value(item.get("score")),
            "spark": spark,
        })

    callups = []
    callup_rows = [
        row for row in all_prospects
        if level_for(row) in {"AAA", "AA"}
        and not _prospect_has_roster_signal(row, pulse_keys)
        and not _prospect_has_debuted(row, debuted_ids, pulse_keys)
    ]
    eta_points = {
        "This year": 28.0,
        "Next year": 12.0,
        "Monitor": 4.0,
        "Later": 0.0,
    }
    level_points = {"AAA": 36.0, "AA": 12.0}

    def callup_sort_score(row):
        signal = signal_by_key.get(identity_for(row)) or signal_by_mlbam.get(str(getattr(row, "mlbam_id", "")))
        move = as_float((signal or {}).get("rank_delta_7d")) or 0.0
        bucket = current_year_bucket(row)
        return (
            level_points.get(level_for(row), 0.0)
            + eta_points.get(bucket, 0.0)
            + (as_float(getattr(row, "dynasty_value", None)) or 0.0)
            + max(move, 0.0) * 1.5
        )

    def callup_status(row):
        level = level_for(row)
        bucket = current_year_bucket(row)
        if level == "AAA" and bucket == "This year":
            return "On the doorstep"
        if level == "AAA" or bucket in {"This year", "Next year"}:
            return "Near-term watch"
        return "Monitor"

    for row in sorted(callup_rows, key=callup_sort_score, reverse=True)[:14]:
        signal = signal_by_key.get(identity_for(row)) or signal_by_mlbam.get(str(getattr(row, "mlbam_id", "")))
        move = move_from_signal(signal)
        value = fmt_value(getattr(row, "dynasty_value", None))
        why_parts = [level_for(row), current_year_bucket(row), f"Val {value}"]
        if move["direction"] == "up":
            why_parts.append(f"up {move['label']}")
        elif move["direction"] == "down":
            why_parts.append(f"down {move['label']}")
        callups.append({
            "name": row.name,
            **player_link_fields(row.name, row.id),
            "flag": " / ".join(part for part in (level_for(row), affiliate_for(row)) if part),
            "eta": current_year_bucket(row),
            "status": callup_status(row),
            "sort_score": round(callup_sort_score(row), 2),
            "why": " - ".join(part for part in why_parts if part),
            "value": value,
        })

    # Combine current appearance evidence with the cached roster listings at render time.
    roster_listed_all = []
    roster_display = _qualified_roster_display()
    appearances = _appearance_ids()
    for r in _active_mlb_roster_rows():
        positions = r.get("positions") or []
        pos = "/".join(str(p) for p in positions[:2] if p) or "-"
        team = r.get("mlb_team") or "-"
        val = fmt_value(r.get("score"))
        roster_listed_all.append({
            "name": r.get("name") or "Unknown",
            "flag": f"{team} · {pos}",
            "why": f"Val {val} · rookie-eligible",
            "roster_badges": roster_event_badges(
                roster_listed=True,
                debut_recorded=str(r.get("mlbam_id", "")) in appearances,
                **roster_display.get(str(r.get("mlbam_id", "")), {}),
            ),
            "value": val,
        })

    def leaders(rows, stat_key, label, *, high=True, value_format=fmt_value, limit=2):
        qualified = [
            row for row in rows
            if as_float(row.get(stat_key)) is not None and row_for_raw_stat(row) is not None
        ]
        if not qualified:
            return []
        winners = sorted(
            qualified,
            key=lambda row: as_float(row.get(stat_key)) or 0.0,
            reverse=high,
        )[:limit]
        rows_out = []
        for winner in winners:
            app_row = row_for_raw_stat(winner)
            if app_row is None:
                continue
            name = winner.get("name") or app_row.name or "Unknown"
            rows_out.append({
                "stat": label,
                "name": name,
                **player_link_fields(name, app_row.id),
                "level": winner.get("level") or "",
                "team": winner.get("team") or "",
                "value": value_format(winner.get(stat_key)),
            })
        return rows_out

    hitters = [
        row for row in (stat_payload or {}).get("hitters") or []
        if isinstance(row, dict) and (as_float(row.get("plate_appearances")) or 0) >= 50
    ]
    pitchers = [
        row for row in (stat_payload or {}).get("pitchers") or []
        if isinstance(row, dict) and (as_float(row.get("innings_pitched")) or 0) >= 20
    ]
    hitting_stats = []
    for stat_key, label, kwargs in (
        ("ops", "OPS", {"value_format": lambda value: fmt_rate(value, 3)}),
        ("iso", "ISO", {"value_format": lambda value: fmt_rate(value, 3)}),
        ("home_runs", "HR", {"value_format": lambda value: fmt_value(value, 0)}),
        ("stolen_bases", "SB", {"value_format": lambda value: fmt_value(value, 0)}),
        ("avg", "AVG", {"value_format": lambda value: fmt_rate(value, 3)}),
        ("obp", "OBP", {"value_format": lambda value: fmt_rate(value, 3)}),
    ):
        hitting_stats.extend(leaders(hitters, stat_key, label, **kwargs))
    pitching_stats = []
    for stat_key, label, kwargs in (
        ("k_per_9", "K9", {"value_format": lambda value: fmt_value(value, 1)}),
        ("k_bb_pct", "K-BB%", {"value_format": lambda value: f"{fmt_value(value, 1)}%"}),
        ("era", "ERA", {"high": False, "value_format": lambda value: fmt_value(value, 2)}),
        ("whip", "WHIP", {"high": False, "value_format": lambda value: fmt_value(value, 2)}),
        ("bb_per_9", "BB9", {"high": False, "value_format": lambda value: fmt_value(value, 1)}),
        ("innings_pitched", "IP", {"value_format": lambda value: fmt_value(value, 1)}),
    ):
        pitching_stats.extend(leaders(pitchers, stat_key, label, **kwargs))

    def report_date(row):
        return (
            row.get("published_at")
            or row.get("updated_at")
            or row.get("generated_at")
            or (scouting_repository or {}).get("generated_at")
        )

    report_items = [
        dict(row) for row in (scouting_repository or {}).get("reports") or []
        if isinstance(row, dict)
    ]
    report_items.sort(key=lambda row: int(row.get("prospect_rank") or 999999))
    report_items.sort(key=lambda row: str(report_date(row) or ""), reverse=True)
    scouting_reports = []
    for row in report_items[:6]:
        linked_row = (
            row_by_key.get(str(row.get("identity_key")))
            or row_by_mlbam.get(str(row.get("mlbam_id")))
            or rows_by_name.get(str(row.get("name") or "").strip().casefold())
        )
        positions = "/".join(str(pos) for pos in row.get("positions") or () if pos)
        meta_parts = [positions, row.get("level"), row.get("team")]
        name = row.get("name") or "Unknown"
        scouting_reports.append({
            "tag": _format_context_label(row.get("report_status")) or "Report",
            "date": report_date(row),
            "name": name,
            **player_link_fields(name, getattr(linked_row, "id", None)),
            "meta": " / ".join(str(part) for part in meta_parts if part),
            "line": short_text(_scouting_display_report_text(row)),
        })

    # The artifact carries only mlbam+role; the player-detail route resolves the
    # row's real id (e.g. vc_prospect_<mlbam>_<role>), so map it from the store
    # rather than passing the raw mlbam (which 404s -> "could not load card").
    prospect_id_by_key = {}
    try:
        for store_row in dd_store.get_all():
            mid = getattr(store_row, "mlbam_id", None)
            rl = getattr(store_row, "role", None)
            rid = getattr(store_row, "id", None)
            if mid and rl and rid:
                prospect_id_by_key[(str(mid), str(rl))] = rid
    except Exception:  # noqa: BLE001
        prospect_id_by_key = {}

    def _shape_aotc(raw_rows):
        shaped = []
        for row in raw_rows or []:
            if not isinstance(row, dict):
                continue
            valucast_rank = as_float(row.get("valucast_rank"))
            if valucast_rank is None or as_float(row.get("consensus_rank")) is None or as_float(row.get("divergence")) is None:
                continue
            public = public_field_comparison(row)
            board_count = row.get("board_count")
            name = row.get("name") or "Unknown"
            resolved_id = prospect_id_by_key.get(
                (str(row.get("mlbam_id")), str(row.get("role")))
            )
            shaped.append({
                "name": name,
                **player_link_fields(name, resolved_id or row.get("mlbam_id")),
                "valucast_rank": int(valucast_rank),
                "consensus_rank": public["consensus_rank"],
                "divergence": public["divergence"],
                "board_count": board_count if type(board_count) is int and board_count >= 0 else None,
                "ahead_since": row.get("ahead_since"),
                "ahead_since_is_archive_start": bool(row.get("ahead_since_is_archive_start")),
                "days_ahead": int(row.get("days_ahead") or 0),
            })
        return shaped

    _aotc_artifact = ahead_of_consensus_artifact or {}
    ahead_of_consensus = _shape_aotc(_aotc_artifact.get("ahead_of_consensus"))
    ahead_of_consensus_thin = _shape_aotc(_aotc_artifact.get("ahead_of_consensus_thin"))

    return {
        "backfields_page": True,
        "mode": "prospects",
        "as_of": dd_store.generated_at,
        "dd_available": dd_store.is_available,
        "rankings": rankings,
        "risers": risers,
        "callups": callups,
        "recently_called_up": roster_listed_all[:8],
        "recently_called_up_more": roster_listed_all[8:],
        "recently_called_up_total": len(roster_listed_all),
        "stats": {
            "hitting": hitting_stats,
            "pitching": pitching_stats,
        },
        "team_boards": _build_team_board_context(),
        "scouting_reports": scouting_reports,
        "ahead_of_consensus": ahead_of_consensus,
        "ahead_of_consensus_thin": ahead_of_consensus_thin,
        "aotc_scorecard": aotc_scorecard,
        "move_window_days": _team_board_move_window_days(),
        "move_window_label": _team_board_move_window_label(),
    }


_ACTIVE_ROSTER_ROWS = None
_ACTIVE_ROSTER_PULSE_PATH = Path(__file__).parent / "data" / "models" / "valucast_call_up_pulse.json"


def _qualified_roster_display():
    pulse = _load_artifact(_ACTIVE_ROSTER_PULSE_PATH)
    evidence = pulse.get("roster_display_evidence") if isinstance(pulse, dict) else None
    return qualified_roster_display(evidence)


def _appearance_ids():
    pulse = _load_artifact(_ACTIVE_ROSTER_PULSE_PATH)
    evidence = pulse.get("appearance_display_evidence") if isinstance(pulse, dict) else None
    return qualified_appearance_display(evidence)


def _active_mlb_roster_rows():
    """Roster listings from retained snapshot rows and the intraday pulse.

    The pulse timestamp keeps the listings fresh between snapshot builds.
    """
    global _ACTIVE_ROSTER_ROWS
    try:
        pulse_stamp = _ACTIVE_ROSTER_PULSE_PATH.stat().st_mtime_ns
    except OSError:
        pulse_stamp = None
    if _ACTIVE_ROSTER_ROWS is not None and _ACTIVE_ROSTER_ROWS[0] == pulse_stamp:
        return _ACTIVE_ROSTER_ROWS[1]
    rows = []
    seen = set()
    if dd_store.is_available:
        for r in dd_store.get_all():
            if getattr(r, "is_prospect", False) and getattr(r, "active_mlb_callup", False):
                seen.add(_row_identity_key(r) or "")
                rows.append({
                    "name": getattr(r, "name", None),
                    "mlbam_id": getattr(r, "mlbam_id", None),
                    "positions": list(getattr(r, "positions", None) or []),
                    "mlb_team": getattr(r, "mlb_team", None) or getattr(r, "team", None),
                    "score": getattr(r, "value", None),
                })
        # The pulse can add listings after the morning build. Enrich them from
        # the matching snapshot row when available.
        row_by_key = {_row_identity_key(r): r for r in dd_store.get_all()}
        pulse = _load_artifact(_ACTIVE_ROSTER_PULSE_PATH) or {}
        for key, entry in (pulse.get("by_identity") or {}).items():
            if not isinstance(entry, dict) or key in seen:
                continue
            r = row_by_key.get(key)
            rows.append({
                "name": entry.get("name") or (getattr(r, "name", None) if r else None) or "Unknown",
                "mlbam_id": (getattr(r, "mlbam_id", None) if r else None) or entry.get("mlbam_id"),
                "positions": (list(getattr(r, "positions", None) or []) if r else [])
                             or ([entry.get("position")] if entry.get("position") else []),
                "mlb_team": entry.get("mlb_team")
                            or (getattr(r, "mlb_team", None) or getattr(r, "team", None) if r else None),
                "score": getattr(r, "value", None) if r else None,
            })
    result = sorted(rows, key=lambda r: r.get("score") or 0, reverse=True)
    _ACTIVE_ROSTER_ROWS = (pulse_stamp, result)
    return result


_DEBUTED_PROSPECT_IDS = None
_DEBUTED_PROSPECT_IDS_PATH = Path(__file__).parent / "data" / "prospects" / "prospect_model_inputs.json"


def _debuted_prospect_ids():
    """{mlbam(str): taste} for rookie-eligible prospects who have logged MLB service
    (graduated=False) — taste is the MLB sample so far, e.g. '2 PA' or '27 IP'.
    Sourced offline from the model inputs for display badges and debut filters.

    Keyed on this file's mtime (7/6) — same cache-freshness fix as
    _active_mlb_roster_rows, so a rebuilt prospect_model_inputs.json is picked up by
    a long-lived worker instead of frozen from its first-ever read."""
    global _DEBUTED_PROSPECT_IDS
    try:
        stamp = _DEBUTED_PROSPECT_IDS_PATH.stat().st_mtime_ns
    except OSError:
        stamp = None
    if _DEBUTED_PROSPECT_IDS is not None and _DEBUTED_PROSPECT_IDS[0] == stamp:
        return _DEBUTED_PROSPECT_IDS[1]
    try:
        payload = json.loads(_DEBUTED_PROSPECT_IDS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        payload = None
    svc = payload.get("mlb_service") if isinstance(payload, dict) else None
    if not isinstance(svc, list):
        svc = []
    out = {}
    for s in svc:
        if not isinstance(s, dict) or s.get("mlbam_id") is None or s.get("graduated"):
            continue
        pa, ip = s.get("pa"), s.get("ip")
        if type(pa) in (int, float) and 0 < pa < math.inf:
            out[str(s["mlbam_id"])] = f"{int(pa)} PA"
        elif type(ip) in (int, float) and 0 < ip < math.inf:
            innings = f"{ip:g}" if type(ip) is float else ip
            out[str(s["mlbam_id"])] = f"{innings} IP"
    _DEBUTED_PROSPECT_IDS = (stamp, out)
    return out


def _call_up_pulse_keys() -> frozenset:
    """Identity keys listed by the intraday roster pulse."""
    pulse = _load_artifact(
        Path(__file__).parent / "data" / "models" / "valucast_call_up_pulse.json"
    ) or {}
    return frozenset(pulse.get("by_identity") or ())


def _prospect_has_roster_signal(row, pulse_keys) -> bool:
    """Preserve the roster-based exclusions used by both Call-Up Desks."""
    return bool(
        getattr(row, "active_mlb_callup", False)
        or (_row_identity_key(row) or "") in pulse_keys
    )


def _prospect_has_debuted(row, debuted_ids, pulse_keys) -> bool:
    """Classify a recorded appearance using the positive MLB PA/IP map."""
    return str(getattr(row, "mlbam_id", "")) in debuted_ids


# Positional share cards: (label, role, position codes). Hitter groups match on
# eligibility (a 1B/OF shows on both). Prospect pitchers carry no SP/RP split in
# the feed (all tagged "P"), so there is one combined Pitcher group.
_POSITION_SHARE_GROUPS = {
    "c": ("Catcher", "hitter", ("C",)),
    "1b": ("First Base", "hitter", ("1B",)),
    "2b": ("Second Base", "hitter", ("2B",)),
    "3b": ("Third Base", "hitter", ("3B",)),
    "ss": ("Shortstop", "hitter", ("SS",)),
    "of": ("Outfield", "hitter", ("OF", "LF", "CF", "RF")),
    "p": ("Pitching", "pitcher", ("P", "SP", "RP")),
}


def _positional_prospect_rows(position, limit):
    """Rank eligible players by the prospect board currently served."""
    _, role, codes = _POSITION_SHARE_GROUPS[position]
    rows = dd_store.filter(pool="prospect")
    if SCOUT_MANIFEST:
        rows = sorted((r for r in rows if r.scouting_rank is not None), key=lambda r: r.scouting_rank)
    else:
        rows = sorted(rows, key=lambda r: (r.prospect_rank is None, r.prospect_rank or r.dynasty_rank or 99999))
    out = []
    for row in rows:
        if getattr(row, "role", None) != role:
            continue
        # Hitters filter by position eligibility; pitchers are a single pool.
        if role == "hitter" and not any(code in (row.positions or ()) for code in codes):
            continue
        out.append(row)
        if len(out) >= limit:
            break
    return out


def _positional_share_card_png(rows, *, position, limit):
    from PIL import Image, ImageDraw

    palette = _GRAPHIC_PALETTE
    label, _role, _codes = _POSITION_SHARE_GROUPS[position]
    img = Image.new("RGB", (1080, 1350), palette["bg"])
    _graphic_fill_background(img)
    draw = ImageDraw.Draw(img)
    date_label = _editorial_date(dd_store.generated_at)
    _graphic_header(
        img,
        draw,
        headline="ValuCast",
        subtitle="Prospect rankings" + (f" · {date_label}" if date_label else ""),
    )

    title_font = _graphic_font(46, bold=True, family="display")
    label_font = _graphic_font(15, bold=True, mono=True)
    name_font = _graphic_font(24, bold=True)
    meta_font = _graphic_font(16, mono=True)
    value_font = _graphic_font(30, bold=True, mono=True, family="display")
    small_font = _graphic_font(15, bold=True, mono=True)

    text, muted, teal, slate = (
        palette["text"], palette["muted"], palette["teal"], palette["slate"],
    )
    amber = _GRAPHIC_PALETTE["text"]
    warm_card, warm_card_2 = _GRAPHIC_PALETTE["card"], _GRAPHIC_PALETTE["card_2"]
    warm_border, warm_rule = _GRAPHIC_PALETTE["line_strong"], _GRAPHIC_PALETTE["border"]

    draw.text((48, 226), f"TOP {len(rows)} {label.upper()}", fill=amber, font=label_font)
    draw.text((48, 256), f"{label} Prospects", fill=text, font=title_font)
    deck = "VC Scout" if SCOUT_MANIFEST else "ValuCast board"
    if date_label:
        deck += f" · {date_label}"
    if not SCOUT_MANIFEST:
        deck += " · + = places ahead of consensus"
    draw.text((48, 314), _graphic_fit_text(draw, deck, meta_font, 900), fill=muted, font=meta_font)

    # Divergence map (mlbam_role -> +N) so the brand marker rides on the card.
    divergence = {} if SCOUT_MANIFEST else (
        _load_artifact(Path(__file__).parent / "data" / "models" / "valucast_ahead_of_consensus.json")
        or {}
    ).get("divergence_by_identity") or {}

    header_y, y, row_h = 360, 392, 44
    table_x1, table_x2 = 48, 1032
    table_bottom = y + row_h * max(1, len(rows))
    draw.rounded_rectangle(
        (table_x1, header_y - 10, table_x2, table_bottom + 8),
        radius=10, fill=warm_card, outline=warm_border, width=1,
    )
    draw.text((64, header_y), "#", fill=slate, font=label_font)
    draw.text((118, header_y), "PLAYER", fill=slate, font=label_font)
    draw.text((648, header_y), "VC SCOUT" if SCOUT_MANIFEST else "OVERALL", fill=slate, font=label_font)
    if not SCOUT_MANIFEST:
        draw.text((772, header_y), "AHEAD", fill=slate, font=label_font)
    draw.text((906, header_y), "VALUE", fill=slate, font=label_font)
    draw.line((table_x1, header_y + 28, table_x2, header_y + 28), fill=warm_border, width=1)

    for idx, row in enumerate(rows, 1):
        fill = warm_card if idx % 2 else warm_card_2
        draw.rectangle((table_x1 + 1, y, table_x2 - 1, y + row_h), fill=fill)
        draw.line((table_x1, y + row_h, table_x2, y + row_h), fill=warm_rule, width=1)
        draw.rectangle((table_x1, y, table_x1 + 4, y + row_h), fill=slate)
        key = _identity_key(getattr(row, "mlbam_id", None), getattr(row, "role", None))
        ahead = divergence.get(key) if key else None
        name_color = teal if ahead else text
        draw.text((68, y + 14), str(idx), fill=muted, font=meta_font)
        name_meta = " · ".join(p for p in (row.team, str(row.age) if row.age else None) if p)
        draw.text((118, y + 6), _graphic_fit_text(draw, row.name, name_font, 500), fill=name_color, font=name_font)
        if name_meta:
            draw.text((118, y + 26), name_meta, fill=muted, font=_graphic_font(13, mono=True))
        rank = row.scouting_rank if SCOUT_MANIFEST else row.prospect_rank
        overall = f"#{rank:,}" if rank else "-"
        draw.text((648, y + 15), overall, fill=muted, font=meta_font)
        if not SCOUT_MANIFEST:
            ahead_text = f"+{ahead['divergence']}" if ahead else "-"
            draw.text((772, y + 15), ahead_text, fill=teal if ahead else muted, font=small_font)
        val = f"{row.dynasty_value:.1f}" if row.dynasty_value is not None else "-"
        draw.text((table_x2 - 20 - _graphic_text_width(draw, val, value_font), y + 8), val, fill=teal, font=value_font)
        y += row_h

    _graphic_footer(draw, right_note=f"Top {len(rows)} {label} · ValuCast order", prospects=True)
    output = io.BytesIO()
    img.save(output, format="PNG", optimize=True)
    return output.getvalue()


@app.route("/share/prospects/<position>.png")
def positional_share_card_png(position):
    position = (position or "").lower()
    if position not in _POSITION_SHARE_GROUPS or not dd_store.is_available:
        abort(404)
    try:
        try:
            limit = max(5, min(25, int(request.args.get("n", 20))))
        except (TypeError, ValueError):
            limit = 20  # `n=abc` is a bad link, not a 500
    except (TypeError, ValueError):
        limit = 20
    rows = _positional_prospect_rows(position, limit)
    if not rows:
        abort(404)
    response = make_response(_positional_share_card_png(rows, position=position, limit=limit))
    response.headers["Content-Type"] = "image/png"
    response.headers["Content-Disposition"] = (
        f'inline; filename="valucast-top-{len(rows)}-{position}-prospects.png"'
    )
    return response


_VALUE_MAP_CACHE = (None, None)  # (generation_key, players) — swapped atomically


def _value_map_payload():
    """Memoized value-map payload, keyed on the DD feed generation. The map's
    three consumers (/map, /api/value-map-players, the share card) all read this
    ~2,700-row list built from the full dd_store; it changes only on a daily
    refresh (new `generated_at`). Consumers treat the list as read-only."""
    global _VALUE_MAP_CACHE
    key = dd_store.generated_at
    cached_key, cached_players = _VALUE_MAP_CACHE  # one read of the tuple ref
    if cached_key == key and cached_players is not None:
        return cached_players
    players = _value_map_players(dd_store.get_all()) if dd_store.is_available else []
    # Build the (key, players) pair fully, then swap the tuple in one assignment
    # (no key-before-payload window under --threads 4; worst case = duplicate build).
    _VALUE_MAP_CACHE = (key, players)
    return players


def _value_map_players(rows):
    """Slim, committed-feed-only payload for the value map."""
    payload = []
    pitcher_positions = {"SP", "RP", "P"}
    for row in rows:
        if row.age is None or row.dynasty_value is None:
            continue
        positions = list(row.positions or ())
        primary = positions[0] if positions else "DH"
        if row.is_prospect:
            group = "prospect"
        elif "SP" in positions:
            group = "sp"
        elif positions and set(positions) <= pitcher_positions:
            group = "rp"
        else:
            group = "hitter"
        payload.append({
            "id": row.id,
            "name": row.name,
            "age": row.age,
            "value": row.dynasty_value,
            "display_value": _trade_display_value(row.dynasty_value),
            "position": primary,
            "group": group,
            "player_type": row.player_type,
            "prospect_rank": row.prospect_rank,
        })
    return payload


# ---------------------------------------------------------------------------
# Trade Analyzer: value supported MLB trades in discounted dollars. Keep board
# scores on player cards and as an explicitly labeled fallback for other trades.
# ---------------------------------------------------------------------------
_TRADE_NOISE_PER_PLAYER = 9.0  # display points, translated per asset for dollar verdicts.
# MLB rows carry no per-row error bar (only prospect rows have uncertainty.lower/upper), so a uniform
# heuristic band is the honest choice over a false per-row band. See plan 022 4a.
_TRADE_SCOPE_NOTE = (
    "Player-only verdict: draft picks, FAAB, roster spots, and league context "
    "are not included."
)
_TRADE_LEAGUE_SCOPE_NOTE = (
    "Player-only verdict: draft picks, FAAB, and unlisted roster effects "
    "are not included."
)
_TRADE_WINDOW_LABELS = {
    "balanced": "Balanced",
    "contend": "Contending",
    "rebuild": "Rebuilding",
}
_TRADE_PRESET_LABELS = {
    "5x5": "5x5",
    "obp": "OBP",
    "6x6": "6x6",
    "sv_hld": "SV+HLD",
    "7x7": "7x7",
    "7x7_ops": "7x7 OPS",
    "points": "Points",
}
_TRADE_MAX_PER_SIDE = 6         # guard: cap each side (matches the URL param cap)

_TRADE_MOMENTUM_CACHE = (None, None)  # (generation_key, form_by_key) swapped atomically


def _trade_money(value, *, signed=False):
    amount = round(value, 1)
    sign = "-" if amount < 0 else ("+" if signed else "")
    return f"{sign}${abs(amount):.1f}"


def _trade_verdict(give_rows, get_rows, value_of=None, *, dollars=None):
    """Build the same verdict for the page and share image."""
    if dollars is None:
        value_of = value_of or (lambda r: float(getattr(r, "dynasty_value", 0.0) or 0.0))
        give_vals = [float(value_of(r) or 0.0) for r in give_rows]
        get_vals = [float(value_of(r) or 0.0) for r in get_rows]

        def _side_noise(values):
            return sum(min(_TRADE_NOISE_PER_PLAYER, max(value, 0.0)) for value in values)

        if not all(math.isfinite(value) for value in give_vals + get_vals):
            return None
        give_total, get_total = sum(give_vals), sum(get_vals)
        noise = max(_TRADE_NOISE_PER_PLAYER, _side_noise(give_vals), _side_noise(get_vals))
    else:
        give_total, get_total, noise = dollars
    margin = get_total - give_total
    if not all(math.isfinite(value) for value in (give_total, get_total, noise, margin)):
        return None
    inside_noise = abs(margin) <= noise
    all_rows = list(give_rows) + list(get_rows)
    crosses_universes = (
        any(r.is_prospect for r in all_rows)
        and any(not r.is_prospect for r in all_rows)
    )
    count_mismatch = len(give_rows) != len(get_rows)
    if inside_noise:
        headline = "Inside the noise band - call it even"
    elif margin > 0:
        headline = "You come out ahead"
    else:
        headline = "You give up more than you get"

    def label(value, signed=False):
        if dollars is None:
            return f"{value:+.1f}" if signed else f"{value:.1f}"
        return _trade_money(value, signed=signed)

    return {
        "give_total": round(give_total, 1),
        "get_total": round(get_total, 1),
        "margin": round(margin, 1),
        "abs_margin": round(abs(margin), 1),
        "noise": round(noise, 1),
        "give_total_label": label(give_total),
        "get_total_label": label(get_total),
        "margin_label": label(margin, signed=True),
        "noise_label": label(noise),
        "in_dollars": dollars is not None,
        "inside_noise": inside_noise,
        "crosses_universes": crosses_universes,
        "count_mismatch": count_mismatch,
        "headline": headline,
        "favored_side": None if inside_noise else ("get" if margin > 0 else "give"),
    }


def _trade_momentum_map():
    """Memoized recent-form momentum map, keyed on the DD generation.

    Mirrors the board's load-and-key pattern (_apply_prospect_board_context) so
    /trade momentum chips match the board exactly. Only the top-25 heating/cooling
    movers appear, so most rows have no entry -- that is correct and honest.
    """
    global _TRADE_MOMENTUM_CACHE
    key = dd_store.generated_at
    cached_key, cached_map = _TRADE_MOMENTUM_CACHE
    if cached_key == key and cached_map is not None:
        return cached_map
    recent_form = _load_artifact(
        Path(__file__).parent / "data" / "models" / "valucast_recent_form_signal.json"
    ) or {}
    form_by_key = {}
    for entry in (recent_form.get("heating_up") or []) + (recent_form.get("cooling_off") or []):
        fk = _identity_key(entry.get("mlbam_id"), entry.get("role"))
        if fk:
            form_by_key[fk] = entry
    _TRADE_MOMENTUM_CACHE = (key, form_by_key)
    return form_by_key


def _trade_momentum_label(row):
    """Recent-form momentum label ("Heating Up"/"Steady"/"Cooling Off") when the
    row is a prominent mover, else None. Display-only; never touches score."""
    key = _row_identity_key(row)
    if not key:
        return None
    entry = _trade_momentum_map().get(key)
    return entry.get("momentum_label") if entry else None


def _trade_display_value(value):
    """Use the same server rounding for trade search and selected pieces."""
    return round(float(value), 1)


def _trade_piece(row, value=None):
    """Read an existing PublicSnapshotRow into a template-friendly dict.
    No computation -- just display fields the verdict page needs."""
    is_prospect = row.is_prospect
    rank_label = (
        f"P#{row.prospect_rank}" if is_prospect and row.prospect_rank
        else (f"#{row.dynasty_rank}" if row.dynasty_rank else None)
    )
    pos = "/".join(row.positions or ()) or (row.role or "")
    # confidence is coerced to {"level": "<word>"} in the served data (verified);
    # read ["level"]. Handle a bare string / None defensively.
    confidence = (
        row.confidence.get("level") if isinstance(row.confidence, dict)
        else row.confidence if isinstance(row.confidence, str) else None
    )
    value = row.dynasty_value if value is None else value
    return {
        "id": row.id,
        "name": row.name,
        "team": row.team,
        "pos": pos,
        "level": row.level if is_prospect else None,
        "is_prospect": is_prospect,
        "value": _trade_display_value(value) if math.isfinite(float(value)) else "-",
        "rank_label": rank_label,
        "confidence": confidence,
        "momentum": _trade_momentum_label(row),   # None when not a prominent mover
    }


def _parse_trade_ids(raw):
    ids = [s for s in (raw or "").split(",") if s.strip()]
    seen, out = set(), []
    for pid in ids:
        pid = pid.strip()
        if pid and pid not in seen:      # dedupe, preserve order (URL is canonical)
            seen.add(pid)
            out.append(pid)
        if len(out) >= _TRADE_MAX_PER_SIDE:
            break
    return out


def _trade_cancel_cross_side_dupes(give_rows, get_rows):
    """The same player on both sides is a wash: cancel him from both. Leaving
    him in inflates the per-player noise band and can flip the verdict (give A /
    get A+B reads 'call it even' when the real trade is just 'get B')."""
    dupes = {r.id for r in give_rows} & {r.id for r in get_rows}
    if not dupes:
        return give_rows, get_rows
    return (
        [r for r in give_rows if r.id not in dupes],
        [r for r in get_rows if r.id not in dupes],
    )


def _trade_league_context(args, trade_rows):
    """Return canonical V2 state and its value getter without mutating rows."""
    enabled = args.get("league") == "1"
    settings = parse_league_settings(args)
    raw_preset = (args.get("preset") or "").strip()
    preset = raw_preset if enabled and raw_preset in DYNASTY_VALUE_PRESETS else None
    raw_window = (args.get("window") or "").strip()
    window = raw_window if enabled and raw_window in _TRADE_WINDOW_LABELS else "balanced"
    preset_applied = bool(
        enabled and preset and trade_rows
        and all(preset in getattr(row, "value_by_preset", {}) for row in trade_rows)
    )
    preset_fell_back = bool(enabled and preset and trade_rows and not preset_applied)

    def selected_value(row):
        value = row.value_for(preset) if preset_applied else row.dynasty_value
        return float(value or 0.0)

    replacement = None
    if enabled:
        ordered = sorted(dd_store.get_all(), key=selected_value, reverse=True)
        cutoff = min(settings.roster_cutoff, len(ordered))
        replacement = selected_value(ordered[cutoff - 1]) if cutoff else 0.0

    def value_of(row):
        value = selected_value(row)
        if enabled:
            value -= replacement
        return max(0.0, value) if enabled and math.isfinite(value) else value

    scoring_label = _TRADE_PRESET_LABELS.get(preset, "Base dynasty values")
    disclosures = []
    if enabled:
        if preset_applied:
            disclosures.append("Scoring preset applied to every player.")
        elif preset_fell_back:
            disclosures.append(
                "Scoring preset not applied: one or more players have no value "
                "for this preset. Base dynasty values were used for every player."
            )
        disclosures.extend([
            "Prospect slots are roster-depth context only and do not change the totals.",
            "Competitive window is context only and does not change the totals.",
        ])
    params = []
    if enabled:
        params = [
            ("league", "1"),
            ("teams", str(settings.teams)),
            ("roster", str(settings.roster)),
            ("pslots", str(settings.pslots)),
            ("preset", preset or ""),
            ("window", window),
        ]
        if args.get("budget") is not None:
            params.append(("budget", str(settings.budget)))
    context = {
        "enabled": enabled,
        "teams": settings.teams,
        "roster": settings.roster,
        "roster_cutoff": settings.roster_cutoff,
        "pslots": settings.pslots,
        "preset": preset,
        "preset_label": scoring_label,
        "preset_applied": preset_applied,
        "preset_fell_back": preset_fell_back,
        "window": window,
        "window_label": _TRADE_WINDOW_LABELS[window],
        "replacement_value": round(replacement, 1) if replacement is not None else None,
        "summary": (
            f"{settings.teams} teams · {settings.roster} roster spots · "
            f"{settings.pslots} prospect slots · {scoring_label} · "
            f"{_TRADE_WINDOW_LABELS[window]}"
        ),
        "disclosures": disclosures,
        "params": params,
        "scope_note": _TRADE_LEAGUE_SCOPE_NOTE if enabled else _TRADE_SCOPE_NOTE,
    }
    return context, value_of


def _trade_dollar_input(row, preset):
    if row.is_prospect or getattr(row, "role", None) == "two_way":
        return None
    if preset not in (getattr(row, "value_by_preset", None) or {}):
        return None
    context = getattr(row, "context", None) or {}
    values, orders = context.get("ten_year_value_by_preset"), context.get("order_by_preset")
    if isinstance(values, dict) and isinstance(orders, dict):
        value, order = values.get(preset), orders.get(preset)
        if all(type(number) in (float, int) and math.isfinite(number) for number in (value, order)):
            return value, order
    return None


def _trade_context_and_verdict(args, give_rows, get_rows):
    league, value_of = _trade_league_context(args, give_rows + get_rows)
    if not (give_rows and get_rows):
        return league, value_of, None

    preset = league["preset"] or "5x5"
    give = [_trade_dollar_input(row, preset) for row in give_rows]
    get = [_trade_dollar_input(row, preset) for row in get_rows]
    replacement = None
    have_dollars = None not in give + get
    if have_dollars and league["enabled"]:
        cutoff = league["roster_cutoff"]
        pool = sorted(
            (pair for row in dd_store.get_all() if (pair := _trade_dollar_input(row, preset)) is not None),
            reverse=True,
        )
        have_dollars = 0 < cutoff <= len(pool)
        if have_dollars:
            replacement = pool[cutoff - 1]

    if have_dollars:
        try:
            knots = cached_value_table()["display_knots"][preset]
            dollars = dollar_trade_totals(give, get, knots, replacement=replacement, points=_TRADE_NOISE_PER_PLAYER)
        except (OSError, KeyError, ValueError, OverflowError):
            dollars = None
        if dollars is not None:
            verdict = _trade_verdict(give_rows, get_rows, dollars=dollars)
            if verdict is not None:
                verdict["player_dollars"] = {}
                verdict["rounding_notes"] = {}
                for side, rows, inputs in (("give", give_rows, give), ("get", get_rows, get)):
                    displayed = [round(player_contribution(amount, replacement), 1) for amount, _ in inputs]
                    verdict["player_dollars"].update(
                        (row.id, _trade_money(amount)) for row, amount in zip(rows, displayed, strict=True)
                    )
                    difference = round(verdict[f"{side}_total"] - math.fsum(displayed), 1)
                    if difference:
                        verdict["rounding_notes"][side] = f"Rounding {_trade_money(difference, signed=True)}"
                if replacement is not None:
                    league["replacement_value"] = round(replacement[0], 1)
                    league["disclosures"].append(
                        f"Replacement is ${replacement[0]:.1f} at your roster cutoff, using MLB players "
                        "with dollar values in this format. Totals are value above that cutoff."
                    )
                    if replacement[0] < 0:
                        league["disclosures"].append(
                            f"In this league, a $0 player is ${-replacement[0]:.1f} above replacement."
                        )
                if verdict["count_mismatch"]:
                    verdict["count_note"] = (
                        "The sides have different player counts. League replacement cost is already included."
                        if replacement is not None else
                        "The sides have different player counts. Actual roster adds and cuts can change the margin."
                    )
                return league, lambda row: row.value_for(preset), verdict

    verdict = _trade_verdict(give_rows, get_rows, value_of=value_of)
    if verdict is not None:
        if any(getattr(row, "role", None) == "two_way" for row in give_rows + get_rows):
            verdict["basis_note"] = "This verdict uses board scores because merged two-way players do not have dollar values yet."
        elif verdict["crosses_universes"] or any(row.is_prospect for row in give_rows + get_rows):
            verdict["basis_note"] = "This verdict uses board scores. Dollar verdicts currently cover MLB players."
        else:
            verdict["basis_note"] = "This verdict uses board scores because this format lacks the dollar inputs it needs."
    return league, value_of, verdict


def _build_trade_page_context(args):
    give_ids = _parse_trade_ids(args.get("give"))
    get_ids = _parse_trade_ids(args.get("get"))
    give_rows = [row for pid in give_ids if (row := dd_store.get_by_id(pid))]
    get_rows = [row for pid in get_ids if (row := dd_store.get_by_id(pid))]
    give_rows, get_rows = _trade_cancel_cross_side_dupes(give_rows, get_rows)
    league_context, value_of, verdict = _trade_context_and_verdict(args, give_rows, get_rows)
    # Canonical, resolved id lists (unknown ids dropped) so the shareable URL and
    # the share card key describe the exact trade that rendered.
    give_resolved = [r.id for r in give_rows]
    get_resolved = [r.id for r in get_rows]
    query_pairs = list(league_context["params"])
    if give_resolved:
        query_pairs.append(("give", ",".join(give_resolved)))
    if get_resolved:
        query_pairs.append(("get", ",".join(get_resolved)))
    legacy_pairs = []
    if give_resolved:
        legacy_pairs.append(("give", ",".join(give_resolved)))
    if get_resolved:
        legacy_pairs.append(("get", ",".join(get_resolved)))
    return {
        "mode": "dd_dynasty",                 # so footer/context branches match the board
        "give_pieces": [_trade_piece(r, value_of(r)) for r in give_rows],
        "get_pieces": [_trade_piece(r, value_of(r)) for r in get_rows],
        "give_ids": give_resolved,
        "get_ids": get_resolved,
        "give_param": ",".join(give_resolved),
        "get_param": ",".join(get_resolved),
        "verdict": verdict,
        "league_context": league_context,
        "trade_scope_note": league_context["scope_note"],
        "trade_query_pairs": query_pairs,
        "trade_query_params": dict(query_pairs),
        "legacy_trade_url": (
            f"/trade?{urlencode(legacy_pairs)}" if legacy_pairs else "/trade"
        ),
        "trade_preset_options": list(_TRADE_PRESET_LABELS.items()),
        "trade_window_options": list(_TRADE_WINDOW_LABELS.items()),
        "map_data_url": "/api/value-map-players",   # the search payload the JS loads
        "as_of": dd_store.generated_at if dd_store.is_available else None,
        "dd_generated_at": dd_store.generated_at,
        "dd_available": dd_store.is_available,
        "trade_page": True,
    }


def _trade_share_card_png(
    give_ids, get_ids, *, generated_at=None, league_args=None
):
    """Deterministic two-sided Trade Analyzer graphic (GIVE vs GET).

    Models the receipts two-panel layout. Resolves ids via dd_store.get_by_id and
    reuses _trade_verdict -- no new math. ALL strings ASCII (the Pillow brand font
    + Windows PS5.1 tooling choke on em-dashes; use ' - ', no middot/smart quotes).
    """
    import io as _io
    from PIL import Image, ImageDraw

    width = 1080
    palette = _GRAPHIC_PALETTE
    bg = palette["bg"]
    card = palette["card"]
    card_2 = palette["card_2"]
    border = palette["border"]
    green = palette["green"]
    clay = palette["clay"]
    blue = palette["blue"]
    text = palette["text"]
    muted = palette["muted"]

    give_rows = [row for pid in (give_ids or [])[:_TRADE_MAX_PER_SIDE] if (row := dd_store.get_by_id(pid))]
    get_rows = [row for pid in (get_ids or [])[:_TRADE_MAX_PER_SIDE] if (row := dd_store.get_by_id(pid))]
    give_rows, get_rows = _trade_cancel_cross_side_dupes(give_rows, get_rows)
    if not (give_rows and get_rows):
        return None   # one-sided "trade": no verdict, no graphic (route 404s)
    league_context, value_of, verdict = _trade_context_and_verdict(league_args or {}, give_rows, get_rows)
    if verdict is None:
        return None

    f_note = _graphic_font(17)
    row_h = 58
    x, w = 48, 984

    # Every applicable honesty note travels with the image (page parity), not just
    # the single most salient one - the PNG is the og:image a re-sharer never links.
    notes = []
    if league_context["enabled"]:
        notes.append((green, league_context["summary"].replace(" · ", " - ")))
        notes.extend((green, note) for note in league_context["disclosures"])
    notes.append((muted, league_context["scope_note"]))
    if verdict.get("basis_note"):
        notes.append((blue, verdict["basis_note"]))
    if verdict["in_dollars"]:
        notes.append((muted, f"Ten-year value. Even range: +/-{verdict['noise_label']} using the display curve."))
    elif verdict["inside_noise"]:
        notes.append((muted, "Totals are within the value band (up to +/-9 per player, capped at each player's value; minimum band +/-9). That is a coin-flip on these numbers - call it even, not a win."))
    if verdict["count_mismatch"]:
        notes.append((clay, verdict.get("count_note") or "The sides have different player counts. Fewer, better players usually win dynasty trades - depth sums to a big number but you still start one lineup."))
    if verdict["crosses_universes"]:
        notes.append((blue, "Mixes prospects and big-leaguers - their 0-100 values come from two separate normalizations aligned at the top. Comparable in ballpark, not to the decimal."))
    if len(notes) == 1:
        notes.append((muted, "Verdict is the value margin - dynasty context (age, window, roster fit) is yours to weigh."))

    # Content-fit canvas (min square): panels + headline + notes decide the height,
    # so a 2-for-1 doesn't ship a fixed-1350 void and a 6-for-6 doesn't clip.
    meas = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    note_pad, note_line_h = 14, 24
    wrapped_notes = []
    for accent, note_text in notes:
        lines = _graphic_wrap_text(meas, note_text, f_note, w - 50, max_lines=4)
        wrapped_notes.append((accent, lines, note_pad * 2 + len(lines) * note_line_h))

    rounding_notes = verdict.get("rounding_notes", {})

    def panel_height(rows, side):
        return 50 + max(1, len(rows)) * row_h + 8 + (28 if side in rounding_notes else 0)

    panels_bottom = 242 + panel_height(give_rows, "give") + 16 + panel_height(get_rows, "get")
    notes_top = panels_bottom + 26 + 48
    notes_height = sum(h for _, _, h in wrapped_notes) + 12 * (len(wrapped_notes) - 1)
    height = max(1080, notes_top + notes_height + 96)

    img = Image.new("RGB", (width, height), bg)
    _graphic_fill_background(img)
    draw = ImageDraw.Draw(img)
    date_label = _editorial_date(generated_at)
    subtitle = f"You give {verdict['give_total_label']} - You get {verdict['get_total_label']} - Margin {verdict['margin_label']}"
    if date_label:
        subtitle = f"{subtitle} - {date_label}"
    if verdict["in_dollars"]:
        trade_label = "Ten-year dollars above replacement" if league_context["enabled"] else "Discounted ten-year dollars"
    else:
        trade_label = "League-adjusted board scores" if league_context["enabled"] else "ValuCast 0-100 board scores"
    _graphic_header(
        img,
        draw,
        headline="TRADE ANALYZER",
        subtitle=subtitle,
        extra_line=trade_label,
        tagline="The Second Opinion",
    )

    f_section = _graphic_font(25, bold=True)
    f_name = _graphic_font(23, bold=True)
    f_meta = _graphic_font(14)
    f_val = _graphic_font(24, bold=True, mono=True)

    def draw_section(side, rows, top_y, accent):
        title = "YOU " + side.upper()
        total_text = verdict[f"{side}_total_label"]
        panel_h = panel_height(rows, side)
        draw.rounded_rectangle((x, top_y, x + w, top_y + panel_h), radius=10, fill=card, outline=border, width=1)
        draw.text((x + 20, top_y + 14), title, fill=accent, font=f_section)
        draw.text((x + w - 22 - _graphic_text_width(draw, total_text, f_section), top_y + 14), total_text, fill=accent, font=f_section)
        if not rows:
            draw.text((x + 20, top_y + 62), "No players on this side.", fill=muted, font=f_name)
        for idx, row in enumerate(rows):
            top = top_y + 48 + idx * row_h
            fill = card_2 if idx % 2 == 0 else card
            draw.rectangle((x + 1, top, x + w - 1, top + row_h), fill=fill)
            if idx:
                draw.line((x + 16, top, x + w - 16, top), fill=border, width=1)
            piece = _trade_piece(row, value_of(row))
            name = _graphic_fit_text(draw, piece["name"], f_name, 560)
            draw.text((x + 20, top + 7), name, fill=text, font=f_name)
            meta_parts = [piece["rank_label"], piece["team"], piece["pos"]]
            meta = " - ".join(str(part) for part in meta_parts if part)
            draw.text((x + 20, top + 34), _graphic_fit_text(draw, meta, f_meta, 560), fill=muted, font=f_meta)
            if verdict["in_dollars"]:
                draw.text((x + w - 22, top + 5), verdict["player_dollars"][row.id], anchor="rt", fill=blue, font=f_val)
                draw.text((x + w - 22, top + 34), f"Score {piece['value']}", anchor="rt", fill=muted, font=f_meta)
            else:
                draw.text((x + w - 22, top + 16), str(piece["value"]), anchor="rt", fill=blue, font=f_val)
        if side in rounding_notes:
            draw.text((x + w - 22, top_y + panel_h - 24), rounding_notes[side], anchor="rt", fill=muted, font=f_note)
        return top_y + panel_h

    give_accent = clay if verdict["favored_side"] == "get" else green
    get_accent = green if verdict["favored_side"] == "get" else clay
    if verdict["inside_noise"]:
        give_accent = get_accent = muted
    y = 242
    y = draw_section("give", give_rows, y, give_accent)
    y = draw_section("get", get_rows, y + 16, get_accent)

    headline_font = _graphic_font(30, bold=True, family="display")
    verdict_color = (
        muted if verdict["inside_noise"]
        else green if verdict["favored_side"] == "get"
        else clay
    )
    draw.text((48, y + 26), _graphic_fit_text(draw, verdict["headline"], headline_font, 984), fill=verdict_color, font=headline_font)

    ny = y + 26 + 48
    for accent, lines, block_h in wrapped_notes:
        draw.rounded_rectangle((x, ny, x + w, ny + block_h), radius=10, fill=card, outline=border, width=1)
        draw.rectangle((x + 1, ny + 8, x + 5, ny + block_h - 8), fill=accent)
        for i, line in enumerate(lines):
            draw.text((x + 26, ny + note_pad + i * note_line_h), line, fill=muted, font=f_note)
        ny += block_h + 12

    _graphic_footer(
        draw, right_note="valucast.app/trade", card_height=height,
        prospects=any(row.is_prospect for row in give_rows + get_rows),
    )

    out = _io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return out.getvalue()


def _load_receipts_payload(path=VALUCAST_RECEIPTS_PATH):
    payload = _load_artifact(Path(path))
    return payload if isinstance(payload, dict) else {}


def _receipts_marquee(receipts):
    """The single most-provable win to lead the hero: the receipt with the largest
    flagged_days_early that ALSO has a consensus rank (so the "#N here vs #M field"
    comparison is real, not a "field had no read" placeholder). Fail-soft to None
    when nothing qualifies — the hero then falls back to the summary line."""
    qualifying = [
        r
        for r in (receipts or [])
        if isinstance(r, dict)
        and r.get("consensus_rank") is not None
        and public_field_comparison(r)["consensus_rank"] is not None
        and isinstance(r.get("flagged_days_early"), int)
        and r.get("flagged_days_early") > 0
        and r.get("valucast_rank") is not None
        and r.get("name")
    ]
    if not qualifying:
        return None
    return max(qualifying, key=lambda r: r["flagged_days_early"])


def _build_receipts_page_context():
    payload = _load_receipts_payload()
    summary = payload.get("summary")
    maturation = summary.get("maturation") if isinstance(summary, dict) else None
    receipts_available = (
        not RECEIPTS_HOLD
        and all(isinstance(payload.get(key), list) for key in ("receipts", "misses", "no_claim_rows"))
        and isinstance(summary, dict)
        and isinstance(summary.get("no_claim_call_up_count"), int)
        and isinstance(maturation, dict)
        and all(type(maturation.get(key)) is int for key in ("pending", "confirmed", "decayed"))
    )
    receipts = public_comparison_rows(payload["receipts"]) if receipts_available else []
    misses = public_comparison_rows(payload["misses"]) if receipts_available else []
    no_claim_rows = public_comparison_rows(payload["no_claim_rows"]) if receipts_available else []
    generated_at = payload.get("generated_at")
    no_claim_count = summary["no_claim_call_up_count"] if receipts_available else 0
    maturation = maturation if receipts_available else {"pending": 0, "confirmed": 0, "decayed": 0}
    return {
        "receipts": receipts,
        "receipt_count": len(receipts),
        "misses": misses,
        "miss_count": len(misses),
        "no_claim_rows": no_claim_rows,
        "no_claim_call_up_count": no_claim_count,
        "maturation": maturation,
        "receipts_marquee": _receipts_marquee(receipts),
        "receipts_available": receipts_available,
        "receipts_generated_at": generated_at,
        "as_of": generated_at or store.as_of,
    }


_LEDGER_SCORECARD_PATH = (
    Path(__file__).parent / "data" / "models" / "valucast_ahead_of_consensus_scorecard.json"
)


def _load_scorecard_payload():
    sc = _load_artifact(_LEDGER_SCORECARD_PATH)
    return sc if isinstance(sc, dict) else None


def _track_record_scorecard(sc):
    """Return only a scorecard shape the Track Record page can render safely."""
    if not isinstance(sc, dict):
        return None
    gate = sc.get("gate")
    summary = sc.get("summary")
    targets = sc.get("targets")
    funnel = sc.get("funnel")
    calls = sc.get("calls")
    if not all(isinstance(block, dict) for block in (gate, summary, targets, funnel)):
        return None
    if not isinstance(calls, list) or not all(isinstance(call, dict) for call in calls):
        return None
    if not isinstance(gate.get("publishable"), bool) or type(gate.get("min_publish_horizon_days")) is not int:
        return None
    if not isinstance(summary.get("first_call_date"), str):
        return None
    if not all(
        type(summary.get(key)) is int
        for key in ("ever_flagged", "wins", "decided_count", "horizon_days", "immature_decided")
    ):
        return None
    rate = summary.get("decided_rate")
    if rate is not None and type(rate) not in (int, float):
        return None
    if gate["publishable"] and rate is None:
        return None
    if not all(type(targets.get(key)) in (int, float) for key in ("decided_rate", "control_lift")):
        return None
    required_funnel = (
        "open_toward",
        "open_away",
        "open_flat",
        "closed_caught_up",
        "retired_we_backed_off",
        "resolved_called_up_or_graduated",
        "left_universe",
    )
    if not all(type(funnel.get(key)) is int for key in required_funnel):
        return None
    for key in ("matured_open_rates", "control_matured_rates"):
        bucket = summary.get(key)
        if bucket is not None and (
            not isinstance(bucket, dict)
            or not all(type(bucket.get(field)) is int for field in ("toward", "n"))
            or type(bucket.get("toward_rate")) not in (int, float)
        ):
            return None
    control_lift = summary.get("control_lift")
    if control_lift is not None and type(control_lift) not in (int, float):
        return None
    if control_lift and any(summary.get(key) is None for key in ("matured_open_rates", "control_matured_rates")):
        return None
    stabilized = summary.get("stabilized")
    if stabilized is not None and not isinstance(stabilized, dict):
        return None
    if stabilized:
        if not isinstance(stabilized.get("publishable"), bool):
            return None
        if stabilized["publishable"] and stabilized.get("control_lift"):
            if type(stabilized.get("window_days")) is not int:
                return None
            for key in ("decided_rate", "control_lift"):
                aggregate = stabilized.get(key)
                if not isinstance(aggregate, dict) or not all(
                    type(aggregate.get(field)) in (int, float)
                    for field in ("mean", "min", "max")
                ):
                    return None
    return sc


# Forward-ledger scoreboard artifact (plan 030 S2 build target). Path + schema are
# owned by scripts/build_forward_scoreboard.py / prospects.forward_scoreboard (frozen);
# every number on /scoreboard renders from this artifact at request time.
_FORWARD_SCOREBOARD_PATH = (
    Path(__file__).parent / "data" / "models" / "valucast_forward_scoreboard.json"
)
# Earliest date an adverse-at-expiry claim can enter the loss pool (60-day expiry
# window off the first registered claim); stated on the page while provisional so the
# absence of expiry losses reads as "the window isn't open yet", not "we hide losses".
_SCOREBOARD_EXPIRY_WINDOW_OPENS = "2026-08-23"
# Registration date of the standings protocol (hero honesty line, plan 030 A1).
_SCOREBOARD_REGISTERED_DATE = "2026-07-16"


def _load_forward_scoreboard_payload():
    sc = _load_artifact(_FORWARD_SCOREBOARD_PATH)
    return sc if isinstance(sc, dict) else None


def _track_record_context():
    context = {
        "sc": _track_record_scorecard(_load_scorecard_payload()),
        **_build_receipts_page_context(),
        "forward_sc": None,
        "call_roster_badges": [],
    }
    if context["sc"]:
        appearances = _appearance_ids()
        roster_display = _qualified_roster_display()
        for call in context["sc"]["calls"]:
            key = call.get("identity_key")
            person_id, _, role = key.partition("_") if isinstance(key, str) else ("", "", "")
            identity_valid = person_id.isascii() and person_id.isdecimal() and role in {"hitter", "pitcher"}
            context["call_roster_badges"].append(roster_event_badges(
                roster_listed=call.get("in_mlb"),
                debut_recorded=identity_valid and person_id in appearances,
                **(roster_display.get(person_id, {}) if identity_valid else {}),
            ))
    if not SCOREBOARD_HOLD:
        payload = _load_forward_scoreboard_payload()
        view = _scoreboard_view(payload) if payload else None
        required = ("wins", "losses", "pool_size", "win_rate_pct", "clean_retractions", "open")
        if (
            view
            and all(type(view.get(key)) is int for key in required)
            and view["pool_size"] > 0
            and view["pool_size"] == view["wins"] + view["losses"]
        ):
            context["forward_sc"] = view
    return context


def _load_gaps_ledger():
    """Fail-soft loader for the gaps claim lifecycle ledger (plan 017). Returns {}
    when the artifact is absent so the /gaps strip simply doesn't render."""
    ledger = _load_artifact(GAPS_CLAIM_LEDGER_PATH)
    return ledger if isinstance(ledger, dict) else {}


def _neg_date(value) -> str:
    """Sort key that puts the NEWEST date first under an ascending sort (invert each
    character so a later ISO date compares 'smaller')."""
    text = str(value or "")
    return "".join(chr(255 - ord(ch)) for ch in text)


# Display copy for the per-player Forward Ledger claim badge reuses the /gaps
# claim-ledger lexicon verbatim (legend + resolved strip) — no invented outcome
# copy. An unmapped outcome renders nothing rather than guessed words.
_FORWARD_CLAIM_OUTCOME_COPY = {
    "open": "open",
    "resolved_by_callup": "called up",
    "resolved_by_consensus_move": "field moved toward us",
    "retracted_by_model_move": "retracted (we backed off)",
    "expired_unresolved": "expired unresolved",
}


def _forward_ledger_badge(mlbam_id):
    """Per-player Forward Ledger claim chips for the prospect card (display-only).

    Reads the committed gaps claim ledger — the same artifact /gaps renders and the
    frozen scoreboard roll-up consumes — and reshapes THIS player's claims into a
    compact chip row. Honesty rules mirrored from the /scoreboard anti-trophy-case
    checklist:
      - HOLD GATE: returns None while SCOREBOARD_HOLD holds /scoreboard dark, so
        the badge ships dark and lights up with the same env flip;
      - an open claim reads neutrally ("open"), never as a win; resolved claims
        state the outcome plainly on both sides, retractions included;
      - claim_date always renders (the registration / no-backdating proof);
      - the join is strictly by mlbam id (twin-safe; names never join); a player
        with no claim returns None so the card renders byte-identically to today;
      - per-player status ONLY — never an aggregate or role-split readout (the
        one-look quarantine lives on the standings surface, not here).
    """
    if SCOREBOARD_HOLD:
        return None
    key = str(mlbam_id or "").strip()
    if not key:
        return None
    claims = [
        c for c in (_load_gaps_ledger().get("claims") or [])
        if isinstance(c, dict) and str(c.get("mlbam_id") or "").strip() == key
    ]
    if not claims:
        return None
    claims.sort(key=lambda c: (_neg_date(c.get("claim_date")), str(c.get("outcome") or "")))
    chips = []
    has_open = False
    for claim in claims:
        outcome = claim.get("outcome")
        outcome_copy = _FORWARD_CLAIM_OUTCOME_COPY.get(outcome)
        claim_date = str(claim.get("claim_date") or "")[:10]
        # Omit-never-fabricate: no mapped copy or no registration date -> no chip.
        if outcome_copy is None or not claim_date:
            continue
        side = claim.get("side")
        head = f"{side} claim" if side in ("higher", "lower") else "claim"
        parts = [f"{head} — {outcome_copy}"]
        lead = claim.get("lead_time_days")
        if outcome == "resolved_by_callup" and isinstance(lead, (int, float)):
            lead = int(lead)
            parts.append(f"{lead} day{'s' if lead != 1 else ''} early")
        parts.append(f"claimed {claim_date}")
        resolved_date = str(claim.get("resolved_date") or "")[:10]
        if outcome != "open" and resolved_date:
            parts.append(f"resolved {resolved_date}")
        if outcome == "open":
            has_open = True
        vc_rank = claim.get("claim_valucast_rank")
        field_rank = claim.get("claim_consensus_rank")
        title = f"Registered {claim_date}"
        if isinstance(vc_rank, int) and isinstance(field_rank, int):
            title += f" — Scouting rank #{vc_rank} vs field consensus #{field_rank}"
        chips.append({"label": " · ".join(parts), "title": title})
    if not chips:
        return None
    # Provisional context on open claims mirrors the /scoreboard loss-tile note
    # verbatim; it renders only while the scoreboard artifact itself says the
    # score is provisional (never asserted app-side).
    provisional_note = None
    if has_open:
        sc = _load_forward_scoreboard_payload() or {}
        if (sc.get("anticipation_score") or {}).get("provisional"):
            provisional_note = f"expiry lane opens {_SCOREBOARD_EXPIRY_WINDOW_OPENS}"
    return {"claims": chips, "provisional_note": provisional_note}


def _receipts_share_card_png(receipts, misses=None, *, generated_at=None, no_claim_count=None):
    """Deterministic two-sided Call-Up Receipts graphic (ahead of the field + behind it)."""
    import io as _io
    from PIL import Image, ImageDraw

    width, height = 1080, 1350
    palette = _GRAPHIC_PALETTE
    bg = palette["bg"]
    card = palette["card"]
    card_2 = palette["card_2"]
    border = palette["border"]
    green = palette["green"]
    clay = palette["clay"]
    blue = palette["blue"]
    text = palette["text"]
    muted = palette["muted"]

    receipts = public_comparison_rows(receipts)
    misses = public_comparison_rows(misses)

    img = Image.new("RGB", (width, height), bg)
    _graphic_fill_background(img)
    draw = ImageDraw.Draw(img)
    date_label = _editorial_date(generated_at)
    subtitle = f"{len(receipts)} ahead of the field - {len(misses)} behind"
    if date_label:
        subtitle = f"{subtitle} - {date_label}"
    _graphic_header(
        img,
        draw,
        headline="CALL-UP RECEIPTS",
        subtitle=subtitle,
        extra_line="Every prospect call-up vs the public-board consensus, both directions",
        tagline="Call-Up Receipts",
    )

    # Travel the arrival-not-outcome caveat WITH the image, not just on the page:
    # the PNG is the og:image + Download target, detached from a page a re-sharer
    # never links to (7/9 claims-register gap b). This must stay in sync with the
    # arrival-caveat line in templates/receipts.html — the page is the source of
    # truth; two renderings of the same load-bearing claim. ASCII hyphen only
    # (the Pillow brand font + Windows PS5.1 tooling choke on em-dashes).
    _receipts_caveat = "Scores arrival vs the field, not career outcome - outcome calls live on the ledger"
    draw.text(
        (48, 210),
        _graphic_fit_text(draw, _receipts_caveat, _graphic_font(14), 984),
        fill=_GRAPHIC_PALETTE["muted"],
        font=_graphic_font(14),
    )

    f_section = _graphic_font(25, bold=True)
    f_date = _graphic_font(15, bold=True, mono=True)
    f_name = _graphic_font(23, bold=True)
    f_meta = _graphic_font(14)
    f_rank = _graphic_font(15, bold=True, mono=True)
    f_gap = _graphic_font(24, bold=True, mono=True)
    row_h = 60
    x, w = 48, 984

    def draw_section(title, rows, top_y, accent, is_miss):
        n = max(1, len(rows))
        panel_h = 50 + n * row_h + 8
        draw.rounded_rectangle((x, top_y, x + w, top_y + panel_h), radius=10, fill=card, outline=border, width=1)
        draw.text((x + 20, top_y + 14), title, fill=accent, font=f_section)
        if not rows:
            draw.text((x + 20, top_y + 62), "None logged yet.", fill=muted, font=f_name)
        for idx, row in enumerate(rows):
            top = top_y + 48 + idx * row_h
            fill = card_2 if idx % 2 == 0 else card
            draw.rectangle((x + 1, top, x + w - 1, top + row_h), fill=fill)
            if idx:
                draw.line((x + 16, top, x + w - 16, top), fill=border, width=1)
            # Prefer the transaction-confirmed date; call_up_date is the archive
            # detection date and can lag the real call-up by days (Hughes: 7/04 vs 7/01).
            call_date = str(row.get("actual_call_up_date") or row.get("call_up_date") or "")[:10]
            draw.text((x + 18, top + 11), call_date, fill=blue, font=f_date)
            name = _graphic_fit_text(draw, row.get("name"), f_name, 350)
            draw.text((x + 150, top + 7), name, fill=text, font=f_name)
            meta_parts = [row.get("team"), row.get("pos"), row.get("level")]
            if row.get("flagged_days_early"):
                meta_parts.append(f"{row['flagged_days_early']}d pre-call-up rank streak")
            meta = " - ".join(str(part) for part in meta_parts if part)
            draw.text((x + 150, top + 35), _graphic_fit_text(draw, meta, f_meta, 350), fill=muted, font=f_meta)
            consensus_rank = row.get("consensus_rank")
            if consensus_rank not in (None, ""):
                ranks = f"VC #{row.get('valucast_rank')} vs field #{consensus_rank}"
            else:
                ranks = f"VC #{row.get('valucast_rank')} - {row.get('field_label') or 'field outside top 100'}"
            draw.text((x + 560, top + 21), _graphic_fit_text(draw, ranks, f_rank, 330), fill=muted, font=f_rank)
            div = row.get("divergence")
            if isinstance(div, int):
                label = str(div) if is_miss else f"+{div}"
                color = clay if is_miss else green
                draw.text((x + w - 22 - _graphic_text_width(draw, label, f_gap), top + 16), label, fill=color, font=f_gap)
            else:
                # Null-divergence rows: the ahead lane (field-unranked) renders "AHEAD";
                # its behind mirror (field_unranked_behind) renders "BEHIND" in clay.
                label = "BEHIND" if is_miss else "AHEAD"
                chip_color = clay if is_miss else green
                draw.text((x + w - 22 - _graphic_text_width(draw, label, f_rank), top + 22), label, fill=chip_color, font=f_rank)
        return top_y + panel_h

    y = 242
    y = draw_section("AHEAD OF THE FIELD", receipts[:8], y, green, False)
    if misses:
        draw_section("BEHIND THE FIELD", misses[:6], y + 16, clay, True)

    # The denominator travels with the claim: "8 ahead - 0 behind" without the
    # no-claim count invites the cherry-picking question the counter exists to
    # answer. Mirrors the page's no-claim fineprint (the page is source of truth).
    if no_claim_count:
        no_claim_line = f"{no_claim_count} post-launch call-ups had no scoreable ranking gap"
        draw.text(
            (48, 1350 - 96),
            _graphic_fit_text(draw, no_claim_line, _graphic_font(14), 984),
            fill=_GRAPHIC_PALETTE["muted"],
            font=_graphic_font(14),
        )

    _graphic_footer(draw, right_note="ValuCast vs the public-board consensus on every call-up", prospects=True)

    out = _io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return out.getvalue()


# --- Forward-ledger scoreboard (plan 030 S4) --------------------------------------

def _scoreboard_ci_label(headline: dict) -> str:
    """The exact CI-band verdict the anti-trophy-case checklist mandates. When the
    bootstrap 95% CI straddles zero the headline is NOT allowed to claim significance
    — the label is verbatim 'leading, not yet significant'. A provisional score (no
    claim has reached expiry) is disclosed as provisional; a band clear of zero is
    'clear of zero'. All three are derived from the artifact's own CI, never asserted."""
    lo, hi = headline.get("ci_low"), headline.get("ci_high")
    if lo is None or hi is None:
        return "collecting - no resolved claims in the pool yet"
    if headline.get("provisional"):
        return "provisional - no claim has reached its 60-day expiry"
    # Post-7/21 artifacts gate the verdict on the exact binomial sign test; the
    # page mirrors that gate so the two surfaces can never disagree. Older
    # artifacts (no sign_test block) keep the CI-band reading until the next
    # nightly rebuild replaces them.
    sign_test = headline.get("sign_test")
    if isinstance(sign_test, dict) and sign_test.get("p_value") is not None:
        label = scoreboard_verdict_label(sign_test, headline.get("median_lead_days"))
        if label == "significant":
            return "significant - sign test clear of coin-flip"
        return label
    if lo <= 0 <= hi:
        return "leading, not yet significant"
    return "clear of zero"


def _scoreboard_view(sc: dict) -> dict:
    """Derive the render context (page + PNG share one source) from the frozen
    artifact. This reshapes the artifact, derives a display-only win percentage from
    its reconciled wins and losses, and attaches the CI-band verdict plus
    provisional-window copy."""
    headline = sc.get("anticipation_score") or {}
    funnel = sc.get("funnel") or {}
    buckets = funnel.get("buckets") or {}
    wins = funnel.get("wins")
    losses = funnel.get("losses")
    pool_size = headline.get("pool_size")
    scored = wins + losses if type(wins) is int and type(losses) is int else None
    win_rate_pct = round(wins / scored * 100) if isinstance(scored, int) and scored > 0 else None
    retraction = funnel.get("self_retraction_rate") or {}
    cohorts = sc.get("cohorts") or {}
    cohort_count = cohorts.get("cohort_count") or 0
    retract_rate = retraction.get("rate")
    return {
        "generated_at": sc.get("generated_at"),
        "protocol_version": sc.get("protocol_version"),
        "registered_date": _SCOREBOARD_REGISTERED_DATE,
        "expiry_window_opens": _SCOREBOARD_EXPIRY_WINDOW_OPENS,
        "median_lead_days": headline.get("median_lead_days"),
        "ci_low": headline.get("ci_low"),
        "ci_high": headline.get("ci_high"),
        "pool_size": pool_size,
        "provisional": bool(headline.get("provisional")),
        "ci_label": _scoreboard_ci_label(headline),
        "wins": wins,
        "win_rate_pct": win_rate_pct,
        "clean_retractions": buckets.get("clean_retraction"),
        "losses": losses,
        "excluded_from_pool": funnel.get("excluded_from_pool"),
        "unscored_or_unclassified": funnel.get("unscored_or_unclassified"),
        "open": funnel.get("open"),
        "total_claims": funnel.get("total_claims"),
        "retracted": retraction.get("retracted"),
        "retraction_rate_pct": (round(retract_rate * 100) if retract_rate is not None else None),
        "cohort_status": cohorts.get("status"),
        "cohort_count": cohort_count,
        "cohort_label": (
            f"{cohort_count} registered cohort{'s' if cohort_count != 1 else ''}"
        ),
        "independence_attestation": sc.get("independence_attestation"),
    }


def _artifact_is_fresh(generated_at, hours=36):
    """FRESH badge honesty: computed from the artifact's own stamp, never assumed."""
    if not generated_at:
        return False
    from datetime import datetime, timezone
    try:
        ts = datetime.fromisoformat(str(generated_at).replace("Z", "+00:00"))
    except ValueError:
        return False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return 0 <= (datetime.now(timezone.utc) - ts).total_seconds() <= hours * 3600


@app.route("/llms.txt")
def llms_txt():
    """LLM-citation discoverability file (llmstxt.org convention)."""
    return app.send_static_file("llms.txt")


# Form-curve window presets. None = the full (epoch-masked) tracked history;
# the spark label renders the actual span, so oversized windows self-clamp.
SPARK_WINDOW_CHOICES = (7, 14, 21, 30)


def _parse_spark_window(raw) -> int | None:
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if value in SPARK_WINDOW_CHOICES else None


def _build_buys_page_context(raw_n=None, spark_window=None):
    """Shared buys context for the page and deterministic share-card PNG.

    spark_window trims the form curves (page list + on-page export share the
    same rows, so the user downloads what they see); the server-rendered
    share-card PNG builds its own context without a window and stays on the
    canonical epoch view."""
    n = buy_score.clamp_n(raw_n if raw_n is not None else buy_score.BOARD_SIZE)
    buy_store, buy_data_source = _select_buy_source(valucast_buy_store)
    if buy_data_source == "valucast_buys" and buy_store.is_available:
        graphic_rows = buy_score.build_valucast_board(
            buy_store.get_all(), window_days=spark_window)
        # n drives the interactive list only; the 2x20 graphic always takes 40
        list_rows = (graphic_rows[:n] if n <= buy_score.BOARD_SIZE
                     else buy_score.build_valucast_board(
                         buy_store.get_all(), n=n, window_days=spark_window))
        data_generated_at = buy_store.generated_at
        data_available = True
        buy_validation = buy_store.validation
    else:
        # No ValuCast buys ready -> explicit unavailable. Never a DD-derived board.
        graphic_rows, list_rows = [], []
        data_generated_at = None
        data_available = False
        buy_validation = {}
    # Why-line: first sentence of the existing deterministic scouting read,
    # joined by identity — never regenerated (Batch 2 trust grammar).
    reads_by_identity = _indexed_artifact_rows(
        _load_artifact(Path(__file__).parent / "data" / "models" / "valucast_scouting_reports.json"),
        "reports",
    )
    for row in list_rows:
        report_row = reads_by_identity.get(
            _identity_key(row.get("mlbam_id"), row.get("role")) or ""
        )
        row["why"] = _first_read_sentence(report_row)
    buy_pool = buy_validation.get("candidate_count")
    buy_qualified = buy_validation.get("row_count")
    buy_source_copy = _buy_source_copy(buy_data_source)
    for row in graphic_rows:
        row["spark"] = build_spark(row["value_history"], window_days=spark_window)
        row["spark_label"] = _buy_spark_label(row["spark"])
    for row in list_rows:
        if "spark" not in row:
            row["spark"] = build_spark(row["value_history"], window_days=spark_window)
        if "spark_label" not in row:
            row["spark_label"] = _buy_spark_label(row["spark"])
    return {
        "list_rows": list_rows,
        "graphic_rows": graphic_rows,
        "n": n,
        "spark_window": spark_window,
        "spark_window_choices": SPARK_WINDOW_CHOICES,
        # Honest fineprint reach: the selected window, or the 14d "All" fallback
        # (clean_tail's reach = window_days or MOMENTUM_WINDOW_DAYS).
        "buy_curve_max_days": spark_window or buy_score.MOMENTUM_WINDOW_DAYS,
        "buy_curve_all_days": buy_score.MOMENTUM_WINDOW_DAYS,
        "dd_available": data_available,
        "dd_generated_at": data_generated_at,
        "buy_data_source": buy_data_source,
        "buy_source_label": buy_source_copy["label"],
        "buy_source_note": buy_source_copy["note"],
        "buy_formula_note": buy_source_copy["formula"],
        # Qualification funnel straight from the artifact's validation block —
        # the transparency header shows the math at point of use.
        "buy_pool_count": buy_pool,
        "buy_qualified_count": buy_qualified,
        "buy_excluded_mlb_count": buy_validation.get("active_mlb_roster_excluded_count"),
        "buy_qualified_pct": (
            round(100 * buy_qualified / buy_pool)
            if buy_qualified and buy_pool else None
        ),
        "aotc_hold": AHEAD_OF_THE_CURVE_HOLD,
        "aotc_hold_message": "Ahead of the Curve returns later this week",
        "as_of": data_generated_at or store.as_of,
    }


# A sentence can start with a lowercase stat name (xSLG). Keep initials,
# team/place abbreviations, and suffixes before verbs inside the sentence.
_READ_SENTENCE_SPLIT = re.compile(
    r"(?<=[.!?])(?<!\b[A-Z]\.)(?<!\bSt\.)(?<!\bNo\.)(?<!\bvs\.)"
    r"(?:(?<!\bJr\.)(?<!\bSr\.)|(?=\s+[A-Z]))\s+"
)


def _first_read_sentence(report_row):
    """One-line 'why' for a buys row: the deterministic read's first sentence."""
    if not isinstance(report_row, dict):
        return ""
    text = supported_scouting_sentences(
        str(report_row.get("report") or "").strip(), report_row.get("player_type")
    )
    if not text:
        return ""
    first = _READ_SENTENCE_SPLIT.split(text, 1)[0].strip()
    if len(first) > 160:
        first = first[:157].rstrip() + "..."
    return first


def _draw_buys_spark(draw, spark, x, y, w, h, *, up_color, down_color, flat_color):
    if not spark:
        return
    points = []
    try:
        for pair in str(spark.get("points", "")).split():
            px, py = pair.split(",", 1)
            points.append((x + float(px) / spark.get("width", w) * w,
                           y + float(py) / spark.get("height", h) * h))
    except (AttributeError, TypeError, ValueError, ZeroDivisionError):
        return
    if len(points) < 2:
        return
    color = up_color if spark.get("direction") == "up" else (
        down_color if spark.get("direction") == "down" else flat_color
    )
    draw.line(points, fill=color, width=3, joint="curve")
    lx, ly = points[-1]
    draw.ellipse((lx - 3, ly - 3, lx + 3, ly + 3), fill=color)


def _buys_share_card_png(
    rows,
    *,
    generated_at=None,
    source_label="ValuCast buy signal",
    formula_note="buy score = model strength + momentum + buy window + runway",
):
    """Deterministic server-side Buys graphic for social crawlers and previews."""
    import io as _io
    from PIL import Image, ImageDraw

    width, height = 1080, 1350
    bg = _GRAPHIC_PALETTE["bg"]
    card = _GRAPHIC_PALETTE["card"]
    card_2 = _GRAPHIC_PALETTE["card_2"]
    border = _GRAPHIC_PALETTE["border"]
    green = _GRAPHIC_PALETTE["green"]
    blue = _GRAPHIC_PALETTE["blue"]
    text = _GRAPHIC_PALETTE["text"]
    muted = _GRAPHIC_PALETTE["muted"]
    red = _GRAPHIC_PALETTE["clay"]

    f_source = _graphic_font(17, bold=True)
    f_rank = _graphic_font(21, bold=True)
    f_hero_score = _graphic_font(62, bold=True, mono=True, family="display")
    f_support_score = _graphic_font(29, bold=True, mono=True)
    f_cell_score = _graphic_font(22, bold=True, mono=True)
    f_name = _graphic_font(28, bold=True)
    f_support_name = _graphic_font(22, bold=True)
    f_cell_name = _graphic_font(19, bold=True)
    f_tag = _graphic_font(16)
    f_small = _graphic_font(14, bold=True)

    img = Image.new("RGB", (width, height), bg)
    _graphic_fill_background(img)
    draw = ImageDraw.Draw(img)
    date_label = _editorial_date(generated_at)
    subtitle = "Top 40 prospect buys by signal, not reputation"
    if date_label:
        subtitle = f"{subtitle} - {date_label}"
    _graphic_header(
        img,
        draw,
        headline="AHEAD OF THE CURVE",
        subtitle=subtitle,
        extra_line=source_label,
        tagline="Ahead of the Curve",
    )

    def split_lines(name, fnt, max_width, max_lines=2):
        return _graphic_wrap_text(draw, name or "Unknown", fnt, max_width, max_lines=max_lines)

    def tag(row):
        pieces = [row.get("team"), row.get("pos"), row.get("level")]
        return " - ".join(str(p) for p in pieces if p)

    def score_text(row):
        # Integers, matching the HTML card's `round | int` — raw decimals
        # ("74.6") overflow the fixed "/100" positions below (7/3, found the
        # first day the PNG faced humans on /cards instead of crawlers).
        value = row.get("score")
        try:
            return str(int(round(float(value))))
        except (TypeError, ValueError):
            return "--"

    hero_rows = list(rows or [])[:5]
    grid_rows = list(rows or [])[5:40]
    if not hero_rows:
        _graphic_glass_panel(img, draw, (48, 226, 1032, 370), radius=12)
        draw.text((76, 278), "No prospect buys are available.", fill=text, font=f_name)
    else:
        hero = hero_rows[0]
        _graphic_glass_panel(img, draw, (48, 226, 418, 540), radius=12)
        draw.text((70, 252), "#1 - TOP BUY", fill=muted, font=f_rank)
        name_lines = split_lines(hero.get("name"), _graphic_font(34, bold=True, family="display"), 320)
        for idx, line in enumerate(name_lines[:2]):
            draw.text((70, 320 + idx * 39), line, fill=text, font=_graphic_font(34, bold=True, family="display"))
        draw.text((70, 403), _graphic_fit_text(draw, tag(hero), _graphic_font(16, mono=True), 320), fill=muted, font=_graphic_font(16, mono=True))
        hero_score = score_text(hero)
        draw.text((70, 455), hero_score, fill=green, font=f_hero_score)
        draw.text((70 + _graphic_text_width(draw, hero_score, f_hero_score) + 8, 498),
                  "/100", fill=muted, font=f_small)
        _draw_buys_spark(
            draw, hero.get("spark"), 226, 432, 130, 42,
            up_color=green, down_color=red, flat_color=muted,
        )
        draw.text((226, 484), hero.get("spark_label") or "30-DAY SIGNAL", fill=muted, font=f_small)
        draw.text((70, 515), _graphic_fit_text(draw, hero.get("reason"), f_source, 250).upper(),
                  fill=blue, font=f_source)

        for idx, row in enumerate(hero_rows[1:5]):
            x = 435 + (idx % 2) * 307
            y = 226 + (idx // 2) * 164
            _graphic_glass_panel(img, draw, (x, y, x + 291, y + 149), radius=12)
            draw.text((x + 18, y + 13), f"#{idx + 2}", fill=blue, font=f_rank)
            support_lines = split_lines(row.get("name"), f_support_name, 250)
            for line_idx, line in enumerate(support_lines[:2]):
                draw.text((x + 18, y + 38 + line_idx * 25), line, fill=text, font=f_support_name)
            tag_y = _graphic_support_tag_y(
                y, len(support_lines), one_line_offset=80, wrapped_offset=92
            )
            draw.text((x + 18, tag_y), _graphic_fit_text(draw, tag(row), f_small, 250),
                      fill=muted, font=f_small)
            draw.line((x + 14, y + 104, x + 275, y + 104), fill=border, width=1)
            support_score = score_text(row)
            draw.text((x + 14, y + 112), support_score, fill=green, font=f_support_score)
            draw.text((x + 14 + _graphic_text_width(draw, support_score, f_support_score) + 6, y + 126),
                      "/100", fill=muted, font=_graphic_font(11))
            _draw_buys_spark(
                draw, row.get("spark"), x + 104, y + 117, 68, 18,
                up_color=green, down_color=red, flat_color=muted,
            )
            # Compact form for the 92px support slot — the full "UP +5.2 OVER 11D"
            # truncated to "UP +5.2 OV..." (7/3).
            label = row.get("spark_label") or (row.get("reason") or "").upper()
            label = label.replace(" OVER ", " - ").removeprefix("UP ").removeprefix("DOWN ")
            draw.text((x + 183, y + 119), _graphic_fit_text(draw, label, f_small, 92),
                      fill=muted, font=f_small)

    cols = 5
    cell_w, cell_h = 196, 100
    start_x, start_y = 48, 562
    for idx, row in enumerate(grid_rows[:35]):
        col, r = idx % cols, idx // cols
        x, y = start_x + col * cell_w, start_y + r * cell_h
        fill = card_2 if r % 2 == 0 else bg
        draw.rectangle((x, y, x + cell_w, y + cell_h), fill=fill)
        if col:
            draw.line((x, y, x, y + cell_h), fill=border, width=1)
        if r:
            draw.line((x, y, x + cell_w, y), fill=border, width=1)
        draw.text((x + 10, y + 12), f"#{idx + 6}", fill=blue, font=_graphic_font(17, bold=True))
        score = score_text(row)
        draw.text((x + cell_w - 10 - _graphic_text_width(draw, score, f_cell_score), y + 10),
                  score, fill=green, font=f_cell_score)
        name = row.get("name") or "Unknown"
        parts = name.split()
        short = f"{parts[0][0]}. {' '.join(parts[1:])}" if len(parts) > 1 else name
        draw.text((x + 10, y + 42), _graphic_fit_text(draw, short, f_cell_name, 150),
                  fill=text, font=f_cell_name)
        draw.text((x + 10, y + 72), _graphic_fit_text(draw, tag(row), f_tag, 145),
                  fill=muted, font=f_tag)

    note = f"{source_label} - {formula_note}"
    _graphic_footer(draw, right_note=note, prospects=True)

    out = _io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return out.getvalue()


def _buys_hold_share_card_png():
    """Branded AOTC placeholder for the public OG image while buys are held."""
    import io as _io
    from PIL import Image, ImageDraw

    width, height = 1080, 1350
    bg = _GRAPHIC_PALETTE["bg"]
    card = _GRAPHIC_PALETTE["card"]
    border = _GRAPHIC_PALETTE["border"]
    green = _GRAPHIC_PALETTE["green"]
    text = _GRAPHIC_PALETTE["text"]
    muted = _GRAPHIC_PALETTE["muted"]

    img = Image.new("RGB", (width, height), bg)
    _graphic_fill_background(img)
    draw = ImageDraw.Draw(img)
    _graphic_header(
        img,
        draw,
        headline="AHEAD OF THE CURVE",
        subtitle="Prospect buy signals return later this week",
        extra_line="ValuCast prospect board",
        tagline="Ahead of the Curve",
    )

    panel = (120, 500, 960, 850)
    draw.rounded_rectangle(panel, radius=18, fill=card, outline=border, width=2)

    title_font = _graphic_font(58, bold=True, family="display")
    sub_font = _graphic_font(28)
    small_font = _graphic_font(18, bold=True)

    def centered(label, y, font, fill):
        draw.text(((width - _graphic_text_width(draw, label, font)) / 2, y), label, fill=fill, font=font)

    centered("AHEAD OF THE CURVE", 585, title_font, text)
    centered("returns later this week", 670, sub_font, green)
    centered("The public buys surface is intentionally held.", 740, small_font, muted)

    _graphic_footer(draw, right_note="Returns later this week")

    out = _io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return out.getvalue()


@app.route("/health/ready")
def health_ready():
    """Readiness probe (Render healthCheckPath). 200 only when the core public
    surfaces are servable (projection stores + dynasty snapshot), else 503 — so a
    deploy missing core data is never promoted over the prior healthy one. Buys
    readiness is reported but does NOT gate health: a governor block on /buys must
    not fail the deploy of Board/Map/Scouting. Also reports the deployed git rev."""
    def _store_ok(source):
        try:
            return CATALOG.store_for(source).player_count > 0
        except Exception:  # noqa: BLE001
            return False

    stores = {
        "steamer": _store_ok("steamer"),
        "valucast": _store_ok("valucast"),
    }
    if os.environ.get("VALUCAST_USE_PUBLIC_SNAPSHOT", "1") == "1":
        # Gate the deploy on the snapshot being SERVABLE (valid + present), not on
        # live-readiness. When the quality governor withholds live consumption
        # (e.g. "risky prospect bucket concentration"), the dynasty/prospect
        # routes fall back to stale-snapshot mode and still return 200 — so the
        # core surfaces (Board, Map, Scouting) and the daily refresh must still
        # deploy rather than freezing the whole site on the prior build. The
        # live-readiness flag stays reported under "public_snapshot" below for
        # observability; it gates what those pages show, never the deploy.
        stores["public_snapshot_available"] = dd_store.is_available
    # Buys readiness is informational only — a governor block on /buys must not
    # fail health and block the deploy. ponytail: reported, never gating.
    buys_live = (
        os.environ.get("VALUCAST_USE_VALUCAST_BUYS", "1") == "1"
        and valucast_buy_store.is_available
        and valucast_buy_store.ready_for_live_consumers
        and dynasty_data_source == "valucast_public_snapshot"
        and not AHEAD_OF_THE_CURVE_HOLD
    )
    ready = all(stores.values())
    body = {
        "ready": ready,
        "scout_active": "clean" if SCOUT_MANIFEST else "legacy",
        "stores": stores,
        "public_snapshot": {
            "available": public_snapshot_store.is_available,
            "generated_at": public_snapshot_store.generated_at,
            "fresh": _artifact_is_fresh(public_snapshot_store.generated_at),
            "surface_readiness": public_snapshot_store.surface_readiness,
            "ready_for_live_consumers": public_snapshot_store.ready_for_live_consumers,
            "active": dynasty_data_source == "valucast_public_snapshot",
        },
        "valucast_buys": {
            "available": valucast_buy_store.is_available,
            "ready_for_live_consumers": valucast_buy_store.ready_for_live_consumers,
            "live": buys_live,
        },
        "dynasty_data_source": dynasty_data_source,
        "commit": os.environ.get("RENDER_GIT_COMMIT", ""),
    }
    return jsonify(body), (200 if ready else 503)


def _prospect_mlb_projection_note(row, matches, args):
    role = getattr(row, "role", None)
    hitter = role == "hitter"
    if not hitter and role != "pitcher":
        return None
    workload = "PA" if hitter else "IP"
    unit = "plate appearances" if hitter else "innings"
    actual = (getattr(row, "mlb_stat_line", None) or {}).get(workload.lower())
    debuted = type(actual) in (int, float) and 0 < actual < math.inf
    pools = (PlayerPool.HITTER,) if hitter else _PITCHER_POOLS
    # The outlook matcher can fall back to a name. Quote projections only for an exact player and role.
    exact = [p for p in matches if row.mlbam_id and str(p.metadata.get("mlbam_id")) == str(row.mlbam_id) and p.pool in pools]
    if len(exact) == 1 and store.projection_phase == "preseason_full_season" and store.target_season:
        stats = exact[0].stats
        opportunities = stats.get(workload)
        if type(opportunities) in (int, float) and 0.5 <= opportunities < math.inf:
            amount = f"{opportunities:.0f} {unit}"
            cats = _prospect_production_cats(args)[0 if hitter else 1]
            choices = (("OPS", "OPS", "OPS"), ("OBP", "OBP", "OBP"), ("HR", "HR", "home runs")) if hitter else (("K", "SO", "strikeouts"),)
            for cat, key, label in choices:
                stat = stats.get(key)
                if cat not in cats or type(stat) not in (int, float) or not 0 <= stat < math.inf:
                    continue
                number = f"{stat:.3f}".removeprefix("0") if key in ("OBP", "OPS") else f"{stat:.0f}"
                amount = f"{number} {label} in {amount}"
                break
            return f"His {store.target_season} projection is {amount}."
    if debuted:
        sample = f"{actual:.0f} MLB plate appearances" if hitter else "time on a major-league mound"
        return f"He has already logged {sample}."
    return None


def _build_dynasty_player_detail_context(player_id, args, *, prospect_score_mode=False):
    """Shared DD player-detail context for dynasty/prospect detail surfaces."""
    dd_row = dd_store.get_by_id(player_id)
    if dd_row is None:
        return None
    if getattr(dd_row, "is_draft_slot_only", False):
        valuation = _prospect_valuation(args)
        estimate = _draft_estimate_card(dd_row, valuation)
        preset = valuation["preset"]
        return {
            "row": dd_row, "draft_estimate": estimate, "card_prospect_format": preset,
            "prospect_valuation": valuation,
            "player_share_query": urlencode({"format": preset or "custom"}) if preset != "5x5" else "",
        }

    mlb_stats = None
    mlb_stats_actual = None
    mlb_stats_ros = None
    mlb_stats_split = None
    mlb_stats_actual_split = None
    mlb_stats_ros_split = None
    extras = {"statcast_groups": [], "statcast_asof": None, "player_links": []}
    match_index = build_outlook_match_index(store.get_all())
    matches = []
    if not dd_row.is_prospect:
        outlook = find_season_outlook(dd_row, match_index)
        if outlook:
            mlb_stats, mlb_stats_actual, mlb_stats_ros = outlook
        split = find_season_outlook_split(dd_row, match_index)
        if split:
            mlb_stats_split, mlb_stats_actual_split, mlb_stats_ros_split = split
        # Identity (mlbam/fangraphs ids) comes from the safely-matched
        # projection row; the feed itself carries no ids today.
        matches = find_outlook_projections(dd_row, match_index)
        if matches:
            extras = _card_extras(dd_row.name, matches[0].pool, matches[0].metadata)

    artifact_context = _artifact_context_for_row(dd_row)
    report_row = dd_row
    dd_row = _card_rates(dd_row)
    prospect_context = {}
    if dd_row.is_prospect:
        # Legacy ranking rows have no verified side for joining MLB evidence.
        read = None
        level_tracking = []
        if getattr(dd_row, "mlbam_id", None) and getattr(dd_row, "role", None) in ("hitter", "pitcher"):
            level_tracking = level_tracking_store.for_card(dd_row.mlbam_id, dd_row.role)
            debut = _scout_debut_note(dd_row.mlbam_id, dd_row.role, context_season())
            read = _scout_player_report(report_row, debut=debut)
        if read:
            artifact_context["scouting_report"] = {
                "player_type": "prospect", "report": read["text"], "display_report": read["text"],
                "display_report_source": "llm" if "AI summary" in read["source"] else "deterministic",
                "source_label": read["source"],
            }
        matches = find_outlook_projections(dd_row, match_index)
        if matches:
            extras = _card_extras(dd_row.name, matches[0].pool, matches[0].metadata)
        stat_percentiles = _card_percentiles(dd_row)
        stat_captions = {
            m: c for m in prospect_percentiles.CAPTION_METRICS
            if (c := prospect_percentiles.caption_for(m, stat_percentiles.get(m))) is not None
        }
        profile_bars = prospect_percentiles.profile_bars(dd_row, stat_percentiles)
        skill_grades = prospect_percentiles.skill_grades(dd_row, stat_percentiles)
        profile_stat_context = getattr(dd_row, "context", None)
        if not isinstance(profile_stat_context, dict):
            profile_stat_context = (
                dd_row.metadata.get("context")
                if isinstance(dd_row.metadata, dict)
                else {}
            )
        if not isinstance(profile_stat_context, dict):
            profile_stat_context = {}
        if profile_stat_context.get("stale_scout_sample_season") or "scout_list_rank" in profile_stat_context:
            profile_stat_context = {**profile_stat_context, "prospect_model_rank": dd_row.scouting_rank}
        identity = _prospect_player_card_read(dd_row, stat_percentiles, profile_stat_context)
        # Measured shape comps (display-only artifact; absent players/artifact
        # simply render no section).
        comps_payload = _load_artifact(PROSPECT_COMPS_PATH) or {}
        comp_map = (
            comps_payload.get("pitchers")
            if str(getattr(dd_row, "role", "") or "").lower() == "pitcher"
            else comps_payload.get("players")
        ) or {}
        shape_comps = comp_map.get(str(getattr(dd_row, "mlbam_id", "") or ""))
        prospect_context = {
            "stat_percentiles": stat_percentiles,
            "stat_captions": stat_captions,
            "identity": identity,
            "slot_start_note": prospect_percentiles.slot_start_note(dd_row),
            "profile_bars": profile_bars,
            "skill_grades": skill_grades,
            "current_skills_label": prospect_percentiles.CURRENT_SKILLS_LABEL,
            "profile_pool_label": prospect_percentiles.pool_label(dd_row),
            "profile_stat_context": profile_stat_context,
            "shape_comps": shape_comps,
            "shape_comp_tier_labels": comps_payload.get("tier_labels") or {},
            # Plate-discipline card bars (observe-only, keyed by mlbam id). Empty
            # list -> the template renders no section. Discipline numbers are card
            # bars ONLY: never a value input, never routed into scouting-read text.
            "plate_discipline": pitch_discipline_store.groups_for(
                getattr(dd_row, "mlbam_id", None)
            ),
            "level_tracking": level_tracking,
            # AAA-Statcast (Baseball Savant): MEASURED pitch shape for pitchers,
            # contact quality for hitters. AAA only, no est. tag. Empty dict ->
            # the template renders no section. Observe-only card context: never a
            # value input, never routed into scouting-read text.
            "aaa_pitch_shape": aaa_statcast_store.pitch_shape_for(
                getattr(dd_row, "mlbam_id", None)
            ),
            "aaa_contact_quality": aaa_statcast_store.contact_quality_for(
                getattr(dd_row, "mlbam_id", None)
            ),
            # ValuCast rank trend (dated rank archive). Inverted-axis sparkline +
            # caption for prospects with >= 2 archived rank points. Empty dict ->
            # the template renders no section. DISPLAY-ONLY: never a value/rank/
            # buy/AOTC input, never routed into scouting-read text.
            "vc_rank_trend": rank_history_store.trend_for(
                getattr(dd_row, "mlbam_id", None)
            ),
            # Raw observed MiLB Strike% (strikes / total pitches from the season
            # stat feed), pitchers only. DISPLAY-ONLY context — never a value/
            # rank/buy input. None (feed lacks counts / hitter / corrupt) ->
            # the template renders no line.
            "pitcher_strike_pct": _pitcher_strike_pct(dd_row),
        }

    # Same-engine category z's as the active dynasty category configuration.
    # The feed's z_scores field has never been produced (DD-producer gap),
    # so the card scores the safely matched projection app-side.
    dyn_result = None
    dyn_categories = []
    active_preset = _active_value_preset(args)
    projection_format = DYNASTY_VALUE_PRESETS[active_preset or "5x5"]
    dyn_cats, dyn_pcats, fit_active = _dynasty_detail_category_state(args)
    if prospect_score_mode and not fit_active:
        dyn_cats, dyn_pcats = _prospect_production_cats(args)
    if fit_active or args.get("cats") or args.get("pcats"):
        projection_format = {"cats": dyn_cats, "pcats": dyn_pcats}
    if matches and (dyn_cats or dyn_pcats):
        # build_config treats an empty side as "use default"; use one
        # harmless category instead, then filter it from the detail table.
        config = build_config(
            mode="categories", cats=dyn_cats or ["R"],
            pcats=dyn_pcats or ["K"], rules_str="",
            pt_params=None, split_rp=False, weights=None,
        )
        detail_results = _redraft_value_players(_valuation_players(active_store=store), config)
        ids = {m.id for m in matches}
        ids |= {m.metadata.get("base_id") or m.id for m in matches}
        dyn_result = next(
            (r for r in detail_results if r.player.id in ids), None)
        dyn_categories = list(getattr(config, "categories", []) or [])
        if fit_active or prospect_score_mode:
            requested = set(dyn_cats + dyn_pcats)
            dyn_categories = [
                category for category in dyn_categories
                if category.id in requested
            ]

    vc_season = _dynasty_vc_season()
    hp_lines = _dynasty_vc_projections(dd_row) if vc_season else []
    if vc_season and dd_row.is_prospect and matches:
        mlb_stats_split, mlb_stats_actual_split, _ = split_outlook(matches)
    artifact_context["role_profile"] = _card_opportunity(
        dd_row, matches, artifact_context.get("role_profile"), target=store.target_season,
        full_season=store.projection_phase == "preseason_full_season",
        source="Steamer",
    )
    prospect_score_mode = prospect_score_mode and dd_row.is_prospect
    has_preset_values = hasattr(dd_row, "value_for")
    tuned = bool(
        not prospect_score_mode and has_preset_values and active_preset
        and dd_row.value_is_league_tuned(active_preset)
    )
    consensus_rank, board_count = _card_consensus(dd_row, artifact_context.get("ahead_of_consensus"))
    share_params = {key: args.getlist(key) for key in ("cats", "pcats", "fit_cats") if args.getlist(key)}
    if not prospect_score_mode and _card_forecast_choice(args) != "steamer":
        share_params["forecast"] = _card_forecast_choice(args)
    if active_preset:
        share_params["preset"] = active_preset
    if not prospect_score_mode and (args.get("pool") or args.get("universe")):
        filters = _dynasty_board_args(args)
        share_params.update(pool=filters["pool"], universe=filters["universe"])
    if prospect_score_mode:
        for key in ("format", "preset", "rank_by", "rules"):
            if args.get(key):
                share_params[key] = args.get(key)
    context = {
        "row": dd_row,
        "prospect_score_mode": prospect_score_mode,
        "active_preset": active_preset,
        "headline_value": (
            getattr(dd_row, "prospect_score", None) if prospect_score_mode
            else dd_row.value_for(active_preset) if has_preset_values else dd_row.dynasty_value
        ),
        "headline_rank": (
            getattr(dd_row, "scouting_rank", None) if prospect_score_mode
            else _preset_rank_by_id(active_preset).get(dd_row.id) if tuned else dd_row.dynasty_rank
        ),
        "preset_label": _TRADE_PRESET_LABELS.get(active_preset) if tuned else None,
        "dyn_result": dyn_result,
        "dyn_categories": dyn_categories,
        "projection_format": projection_format,
        "player_share_query": urlencode(share_params, doseq=True),
        "spark": None if prospect_score_mode else build_spark(chart_value_history(dd_row, active_preset)),
        "mlb_stats": mlb_stats,
        "mlb_stats_actual": mlb_stats_actual,
        "mlb_stats_ros": mlb_stats_ros,
        "mlb_stats_split": mlb_stats_split,
        "mlb_stats_actual_split": mlb_stats_actual_split,
        "mlb_stats_ros_split": mlb_stats_ros_split,
        "vc_forecast_season": vc_season,
        "vc_forecast_split": split_outlook(hp_lines)[0] if hp_lines else None,
        "card_consensus_rank": consensus_rank,
        "card_consensus_count": board_count,
        "format_ranks": (
            format_ranks_for(getattr(dd_row, "mlbam_id", None))
            if prospect_score_mode else []
        ),
    }
    if dd_row.is_prospect:
        valuation = _prospect_valuation(args)
        published = valuation["rows"].get(dd_row.id, {})
        context.update(
            card_prospect_format=valuation["preset"], card_prospect_format_label=valuation["label"],
            card_format_prospect_rank=published.get("rank"), card_format_overall_rank=published.get("overall"),
            card_format_prospect_value=published.get("value"),
        )
        if getattr(dd_row, "fantasy_rank_source", None) and dd_row.fantasy_rank_source(valuation["preset"], published.get("value")) == "mlb":
            context["card_rank_projection_note"] = _prospect_mlb_projection_note(dd_row, matches, args)
        for pool in ("scout", "fantasy", "overall"):
            for field in ("size", "label"):
                key = f"{pool}_pool_{field}"
                context[f"card_{key}"] = valuation[key]
    if not dd_row.is_prospect:
        reads = _projection_reads(
            getattr(dd_row, "role", None), mlb_stats_split, context["vc_forecast_split"],
            row=dd_row, report=artifact_context.get("scouting_report"),
            groups=extras.get("statcast_groups"), paired=bool(vc_season),
        )
        context["projection_reads"] = reads
        # Share graphics also consult this field. Do not let the raw published
        # report bypass the freshness check when a line is absent or outdated.
        selected = reads.get("valucast" if _card_forecast_choice(args) == "hp" else "steamer")
        artifact_context["scouting_report"] = {
            "player_type": "mlb", "report": selected["text"], "display_report": selected["text"],
            "display_report_source": selected["source"],
        } if selected else None
    context.update(prospect_context)
    context.update(artifact_context)
    context.update(extras)
    return context


def _card_board_metadata(board, player_id):
    """Use full-board ranks and dollars, with neighbours from the displayed rows."""
    dynasty = "dd_rows" in board
    rows = board["dd_rows"] if dynasty else board["results"]
    prospect = dynasty and board["mode"] == "prospects"
    if prospect:
        # The card says "Nearest by value" even when the board is in scouting order.
        valuation = board.get("prospect_valuation")
        if valuation is None:
            valuation = _prospect_valuation({})
        priced = valuation["rows"]
        rows = sorted(
            (row for row in rows if priced.get(row.id, {}).get("rank") is not None),
            key=lambda row: priced[row.id]["rank"],
        )
    near = []
    for index, item in enumerate(rows):
        if (item.id if dynasty else item.player.id) != player_id:
            continue
        for offset in range(max(0, index - 2), min(len(rows), index + 3)):
            if offset == index:
                continue
            other = rows[offset]
            if prospect:
                player, value, rank = other, priced[other.id]["value"], priced[other.id]["rank"]
            elif dynasty:
                preset = board.get("active_preset")
                value = other.value_for(preset) if preset else other.dynasty_value
                rank = board.get("preset_rank_by_id", {}).get(other.id) or other.dynasty_rank
                player = other
            else:
                player = other.player
                rank = board["overall_ranks"].get(player.id)
                if rank is None:
                    continue
                value = _redraft_scaled_value(other.total_value, board["redraft_value_scale"])
            near.append(dict(id=player.id, name=player.name, rank=rank or offset + 1, value=value))
        break
    return {
        "card_neighbors": near,
        "card_prospect_rank": (board["prospect_ranks"].get(player_id) if "prospect_ranks" in board
                               else priced.get(player_id, {}).get("rank") if prospect else None),
        "card_position_rank": board.get("listed_position_ranks", {}).get(player_id),
        "card_dollars": board["dynasty_dollars" if dynasty else "dollar_values"].get(player_id),
        "card_tier": board["tiers"].get(player_id),
    }


@app.route("/player/<player_id>")
def player_detail(player_id):
    mode = request.args.get("mode")
    if SCOUT_MANIFEST and mode in (None, "prospects", "dd_dynasty"):
        match = re.fullmatch(r"(?:vc_prospect_)?(\d+)(?:_(hitter|pitcher|scout))?", player_id)
        if match and int(match[1]) in app.extensions["public_scout"].by_id:
            return scout_release.scout_page("card", pid=int(match[1]), view_role=match[2])
    if mode is None:
        mode = ("dd_dynasty" if _home_board_mode(request.args) == "dd_dynasty" and dd_store.is_available
                and dd_store.get_by_id(player_id) else "categories")
    if mode in ("dd_dynasty", "prospects"):
        if not dd_store.is_available:
            abort(503, description="The requested player board is unavailable. Please try again later.")
        context = _build_dynasty_player_detail_context(
            player_id, request.args, prospect_score_mode=mode == "prospects",
        )
        if context is None:
            if mode == "dd_dynasty":
                return _outlook_only_card(player_id)
            abort(404)
        row = context["row"]
        if "draft_estimate" in context:
            valuation = context["prospect_valuation"]
            preset = valuation["preset"]
            score = valuation["rows"].get(player_id, {}).get("value")
            context["score_explanation"] = _dynasty_score_explanation(row, preset, score)
            if context["score_explanation"]:
                settings = parse_league_settings(request.args)
                context["card_league_settings"] = settings
                bids, _ = _dynasty_metadata(settings, preset=None if preset == "5x5" else preset)
                context["card_dollars"] = bids.get(player_id)
            return _render_player_detail("partials/player_detail_slot_only.html", mode, row.name, context)
        board = _build_dynasty_context(request.args, full_export=True)
        if mode == "prospects":
            _apply_prospect_board_context(board, request.args)
        context.update(_card_board_metadata(board, player_id))
        context["card_league_settings"] = board.get("league_settings")
        if row.is_prospect:
            context["score_explanation"] = _dynasty_score_explanation(
                row, context.get("card_prospect_format"), context.get("card_format_prospect_value"),
            )
        else:
            context["score_explanation"] = _dynasty_score_explanation(
                row, context.get("active_preset") or _prospect_value_format(request.args), context.get("headline_value"),
            )
        preset = board["prospect_valuation"]["preset"] if mode == "prospects" else context["active_preset"]
        history = chart_value_history(row, preset) or ()
        value = (board["prospect_valuation"]["rows"].get(player_id, {}).get("value")
                 if mode == "prospects" else context["headline_value"])
        if row.is_prospect:
            # The producer reconstructs historical 5x5 curve values from dated ranks.
            # They cannot describe a price boosted by the MLB layer or another scoring preset.
            curve = (getattr(row, "context", None) or {}).get("prospect_curve") or {}
            standard = (curve.get("curve_value_by_preset") or {}).get("5x5")
            standard_selected = preset == "5x5" if mode == "prospects" else preset in (None, "5x5")
            comparable = (standard_selected and curve.get("method") == "v10_1_prospect_rank_curve"
                          and standard is not None and standard == value
                          and (not history or round(history[-1][1], 1) == round(value, 1)))
            context["prospect_curve_history"] = comparable
            context["spark"] = build_spark(history) if comparable else None
        context["history_is_flat"] = len(history) == 1 and value is not None and round(history[0][1], 1) == round(value, 1)
        context["card_watch_key"] = _watch_identity_for_row(row)
        return _render_player_detail("partials/player_detail_dynasty.html", mode, row.name, context)
    # _build_context resolves + guards the source first (SourceError -> 400), then we
    # look the player up in the ACTIVE store so detail honors ?source=.
    ctx = _build_context(request.args, full_export=True)
    active = ctx["active_store"]
    player_proj = active.get_by_id(player_id)
    if not player_proj:
        abort(404)
    if ctx.get("source_paused") and request.headers.get("HX-Request") != "true":
        # The board explains why this bookmarked source now shows Steamer.
        params = request.args.to_dict(flat=False)
        params["search"] = player_proj.name
        return redirect(_board_url(mode, params))

    # Reuse the canonical universe (no on-demand force-keep) so the detail value matches
    # the board exactly. A below-floor player isn't in the canonical set -> result None,
    # and the template shows the projection without a (non-canonical) value.
    detail_results = ctx["canonical_results"]
    result = next((r for r in detail_results if r.player.id == player_id), None)
    projection_split, actual_split, ros_split, forecasts = _redraft_card_forecasts(ctx, player_proj)
    row = _dynasty_snapshot_row_for(_mlbam_id(player_proj), _watch_role_for_pool(player_proj.pool))
    extras = _card_extras(player_proj.name, player_proj.pool, player_proj.metadata)

    return _render_player_detail("partials/player_detail.html", mode, player_proj.name, {
        "player": player_proj, "result": result, "active_categories": ctx["active_categories"],
        "redraft_value_scale": ctx["redraft_value_scale"],
        "redraft_score": _redraft_scaled_value(result.total_value, ctx["redraft_value_scale"]) if result else None,
        "projection_format": {"cats": ctx["cats"], "pcats": ctx["pcats"]} if mode != "points" else None,
        "redraft_forecasts": forecasts, "source": ctx["source"],
        "projection_reads": _projection_reads(
            "two_way" if len(set(forecasts["steamer"]) | set(forecasts["valucast"])) > 1
            else _watch_role_for_pool(player_proj.pool),
            forecasts["steamer"], forecasts["valucast"], groups=extras.get("statcast_groups"),
            row=row, report=_scouting_entry(row) if row and not row.is_prospect else None,
            status=_snapshot_availability_status_sentence(row),
        ) if forecasts else {},
        "projection_split": projection_split, "actual_split": actual_split, "ros_split": ros_split,
        "card_age": player_proj.metadata.get("age") or getattr(row, "age", None),
        "card_watch_key": _watch_identity_for_player(player_proj),
        "headline_rank": ctx["overall_ranks"].get(player_id), **_card_board_metadata(ctx, player_id),
        "scouting_read": None if forecasts else _redraft_card_read(
            player_proj, {**extras, "redraft_dynasty_row": row}
        ), **extras,
    })


def _render_player_detail(card_template, mode, name, context):
    context.update(mode=mode, board_return_url=_board_url(mode, request.args),
                   card_link_query=urlencode({"mode": mode, **_board_link_params(request.args, mode)}, doseq=True))
    if request.headers.get("HX-Request") == "true":
        return render_template(card_template, inline_card=True, **context)
    context.update(card_template=card_template, mode=mode, horizon=_horizon_of(mode), player_name=name,
                   prospect_surface=mode == "prospects" or getattr(context.get("row"), "is_prospect", False))
    return render_template("player_page.html", **context)


def _prospect_compare_cells(row, cats, pcats):
    from prospects.adapters import project_categories
    profile = _universal_prospect_profiles_cached()[0].get(_prospect_adapter_key(row))
    projected = project_categories(profile) if profile else {}
    stats = {_to_board_category(key): value for key, value in projected.items()}
    return _dynasty_board_cells(cats if has_hitter_position(row) else pcats, stats, {})


def _scout_compare_projections(players, args):
    cats, pcats = _prospect_production_cats(args)
    cells = []
    for player in players:
        identity = player["facts"]["player_id"]
        native = dd_store.get_by_id(identity) if identity else None
        cells.append(_prospect_compare_cells(native, cats, pcats) if native else [])
    return _compare_category_rows(*cells)


@app.route("/compare")
def compare():
    mode = request.args.get("mode", "categories")
    p1_id = request.args.get("p1", "")
    p2_id = request.args.get("p2", "")

    if _show_release_scout(mode):
        from web.scout_list_actions import compare as compare_scout
        return compare_scout((p1_id, p2_id), _scout_compare_projections)

    if mode in ("dd_dynasty", "prospects"):
        # The tray keeps selections when a search or position filter changes.
        ids = (p1_id, p2_id)
        preset = _active_value_preset(request.args) if mode == "dd_dynasty" else None
        preset_ranks = _preset_rank_by_id(preset)
        if mode == "prospects":
            valuation = _prospect_valuation(request.args)
            scouting = not _prospect_uses_fantasy_order(request.args, valuation)
            full_rows = _prospect_rows(limit=None, scouting=scouting, valuation=valuation)
            selected = [row for row in full_rows if row.id in ids]
            position_ranks = _listed_position_ranks(full_rows)
            dynasty_dollars, tiers = {}, {}
            cats, pcats = _prospect_production_cats(request.args)
        else:
            cats, pcats, fit_active = _dynasty_detail_category_state(request.args)
            selected = [dd_store.get_by_id(player_id) for player_id in ids]
            position_ranks = _dynasty_position_ranks(preset_ranks)
            dynasty_dollars, tiers = _dynasty_metadata(parse_league_settings(request.args), preset=preset)
            if not (fit_active or request.args.get("cats") or request.args.get("pcats")):
                fmt = DYNASTY_VALUE_PRESETS[preset or "5x5"]
                cats, pcats = fmt.get("cats", cats), fmt.get("pcats", pcats)
        excluded = _ineligible_mlbam_ids()
        rows = {row.id: row for row in selected if row and str(row.mlbam_id) not in excluded}
        projections = {}
        vc_season = _dynasty_vc_season() if mode == "dd_dynasty" and _forecast_choice(request.args) == "hp" else None
        for row in rows.values():
            if mode == "prospects":
                projections[row.id] = _prospect_compare_cells(row, cats, pcats)
            else:
                role = "hitter" if has_hitter_position(row) else "pitcher"
                categories = cats if role == "hitter" else pcats
                stats = _dynasty_stats_map().get(row.id, {})
                stat_z = _dynasty_z_map().get(row.id) or row.z_scores or {}
                stats, stat_z, _ = _dynasty_display_projection(row, role, vc_season, stats, stat_z)
                projections[row.id] = _dynasty_board_cells(categories, stats, stat_z)
        return render_template(
            "partials/compare_modal_dynasty.html",
            r1=rows.get(p1_id),
            r2=rows.get(p2_id),
            mode=mode,
            prospect_valuation=valuation if mode == "prospects" else None,
            board_vc_season=vc_season,
            active_preset=preset,
            preset_rank_by_id=preset_ranks,
            listed_position_ranks=position_ranks,
            category_rows=_compare_category_rows(projections.get(p1_id, []), projections.get(p2_id, [])),
            dynasty_dollars=dynasty_dollars,
            tiers=tiers,
        )

    ctx = _build_context(request.args)
    # Use canonical results so compare matches the board (not an on-demand mini-pool).
    all_results = ctx["canonical_results"]

    r1 = next((r for r in all_results if r.player.id == p1_id), None)
    r2 = next((r for r in all_results if r.player.id == p2_id), None)
    columns = {col["id"]: col for col in ctx["display_columns"]}
    projections = []
    for result in (r1, r2):
        if result is None:
            projections.append([])
            continue
        use_hp = ctx.get("forecast") == "hp"
        display_player = (_hp_line(_mlbam_id(result.player), _watch_role_for_pool(result.player.pool))
                          if use_hp else result.player)
        stats = display_player.stats if display_player else {}
        if mode == "points":
            role = "Pitching" if result.player.pool in _PITCHER_POOLS else "Batting"
            weights = {}
            for rule in ctx["config"].point_rules:
                if rule.applies_to(result.player.pool):
                    weights[rule.stat] = weights.get(rule.stat, 0) + rule.points
            projections.append([
                dict(id=stat, label=f"{role} {stat}", raw=stats.get(stat), z=None,
                     lower=weight < 0)
                for stat, weight in weights.items() if weight
            ])
            continue
        cats = ctx["pcats"] if result.player.pool in _PITCHER_POOLS else ctx["cats"]
        projections.append(_dynasty_board_cells(cats, stats, {}) if use_hp else
                           _redraft_board_cells(result, cats, columns, "projections"))
    return render_template(
        "partials/compare_modal.html",
        r1=r1,
        r2=r2,
        active_categories=ctx["active_categories"],
        listed_position_ranks=ctx["listed_position_ranks"],
        board_vc_season=_dynasty_vc_season() if ctx.get("forecast") == "hp" else None,
        category_rows=_compare_category_rows(*projections),
    )


def _compare_category_rows(left, right):
    sides = [{cell["label"]: cell for cell in cells} for cells in (left, right)]
    rows = []
    for label in dict.fromkeys([*sides[0], *sides[1]]):
        a, b = (side.get(label) for side in sides)
        cell = a or b
        rows.append((label, a, b, cell.get("lower", cell["id"] in _FIT_STAT_SPACE_FLIP)))
    return rows


def _csv_safe(value):
    """Excel executes cells starting with = + - @ (or tab/CR) as formulas;
    names come from scraped feeds, so prefix rather than trust."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", chr(9), chr(13)):
        return chr(39) + value
    return value

def _hp_export_stat(line, key):
    value = line.stats.get(key) if line else None
    if value is None:
        return ""
    return f"{value:.1f}" if key == "PA" else format_stat(value, key)


def _dynasty_hp_columns(ctx):
    # Keep the two sides of two-way players in a single ranked CSV row.
    for role, field, volume, defaults in (
        ("hitter", "cats", "PA", BOARD_HITTER_CATS),
        ("pitcher", "pcats", "IP", BOARD_PITCHER_CATS),
    ):
        keys = list(dict.fromkeys([volume, *(ctx.get(field) or defaults)]))
        yield role, keys


@app.route("/export")
def export_csv():
    mode = request.args.get("mode", "categories")

    if mode in ("dd_dynasty", "prospects"):
        if not dd_store.is_available:
            abort(503, description="Rankings export is unavailable. Please try again later.")
        if _show_release_scout(mode):
            return scout_release.scout_page("download")
        ctx = _build_dynasty_context(request.args, full_export=True)
        if mode == "prospects":
            _apply_prospect_board_context(ctx, request.args)
        rows = ctx["dd_rows"]
        dynasty_dollars = ctx["dynasty_dollars"]
        active_preset = ctx.get("active_preset")
        publication_status = _prospect_publication_status()
        publication_note = _prospect_gate_notice()
        output = io.StringIO()
        writer = csv.writer(output)
        header = ["Overall Dynasty Rank", "Player", "Type", "Positions", "Team",
                  "Age", "Dynasty Value", "Dynasty $", "Confidence Level",
                  "Prospect Rank", "Level", "ETA",
                  "Board Rank", "MLBAM ID", "Role", "As Of", "Publication Status",
                  "Publication Note", "League Rank", "Valued Age"]
        if mode == "prospects":
            valuation = ctx["prospect_valuation"]
            header += ["Scouting score", "Scouting rank", "VC Scout grade", "VC Scout rank", "Draft estimate rank",
                       f"Dynasty Prospect Rank ({valuation['label']})", "Valuation format"]
        hp_columns = list(_dynasty_hp_columns(ctx)) if mode == "dd_dynasty" and ctx.get("board_vc_season") else []
        for role, keys in hp_columns:
            header.extend(f"H+P {role} {stat}" for stat in keys)
            header.append(f"H+P {role} context")
        writer.writerow(header)
        for board_rank, row in enumerate(rows, 1):
            estimate = getattr(row, "is_draft_slot_only", False)
            confidence = row.confidence or {}
            published = valuation["rows"].get(row.id, {}) if mode == "prospects" else {}
            value = (
                published.get("value") if mode == "prospects"
                else row.value_for(active_preset) if active_preset else row.dynasty_value
            )
            overall = published.get("overall") if mode == "prospects" else ctx["preset_rank_by_id"].get(row.id, row.dynasty_rank)
            if mode == "prospects":
                prospect_rank = published.get("rank") if valuation["preset"] != "5x5" else row.prospect_rank
            else:
                prospect_rank = _dynasty_prospect_rank(row, active_preset)
            csv_row = [
                overall,
                _csv_safe(row.name), row.player_type.upper(),
                ", ".join(row.positions) or "", row.team, row.age or "",
                value,
                dynasty_dollars.get(row.id, 0) if mode != "prospects" or value is not None else None,
                confidence.get("level", ""),
                prospect_rank or "", row.level or "",
                (row.eta_display or "") if row.is_prospect else "",
                board_rank, row.mlbam_id or "", row.role or "", dd_store.generated_at or "",
                "draft_estimate" if estimate else publication_status if row.is_prospect else "",
                _csv_safe(publication_note) if row.is_prospect else "",
                ctx.get("league_adapter_ranks", {}).get(row.id, ""),
                row.valued_age or "",
            ]
            if mode == "prospects":
                score = getattr(row, "prospect_score", None)
                scout_rank = getattr(row, "scouting_rank", None)
                csv_row += [
                    score, scout_rank, score, scout_rank,
                    getattr(row, "draft_estimate_rank", None),
                    published.get("rank"), valuation["label"],
                ]
            for role, keys in hp_columns:
                line = _hp_line(row.mlbam_id, role) if row.role in (role, "two_way") else None
                csv_row.extend(_hp_export_stat(line, key) for key in keys)
                csv_row.append(club_projections.display_note(line)[0] if line else "")
            writer.writerow(csv_row)

        response = make_response(output.getvalue())
        response.headers["Content-Type"] = "text/csv; charset=utf-8"
        board_name = "prospect" if mode == "prospects" else "dynasty"
        response.headers["Content-Disposition"] = f"attachment; filename=valucast-{board_name}-rankings.csv"
        return response

    ctx = _build_context(request.args, full_export=True)
    results = ctx["results"]
    display_columns = ctx["display_columns"]
    position_ranks = ctx["position_ranks"]
    dollar_values = ctx["dollar_values"]
    tiers = ctx["tiers"]
    overall_ranks = ctx["overall_ranks"]
    canonical_ids = ctx["canonical_ids"]
    export_display = ctx.get("display", "projections")

    output = io.StringIO()
    writer = csv.writer(output)

    # Header row — value view labels columns "<Category> value".
    header = ["Rank", "Player", "Positions", "Team", "Position Rank", "Tier", "Auction $", "Value"]
    suffix = " value" if export_display == "values" else ""
    for col in display_columns:
        header.append(col["label"] + suffix)
    export_hp = ctx.get("forecast") == "hp" and export_display != "values"
    # Points has no category columns. Include its displayed production
    # separately from the Steamer-based points and prices.
    hp_points = {}
    if export_hp and mode == "points":
        hp_points = {
            "hitter": (*BOARD_HITTER_CATS, "OBP", "SLG"),
            "pitcher": (*BOARD_PITCHER_CATS, "W"),
        }
        for role, keys in hp_points.items():
            header.extend(f"H+P {role} {key}" for key in keys)
    if export_hp:
        header.extend(["MLBAM ID", "Role", "H+P PA", "H+P IP",
                       "Stats source", "H+P context", "Pricing source"])
    writer.writerow(header)

    # Data rows
    pitcher_pos = {"SP", "RP", "P"}
    for result in results:
        below_floor = result.player.id not in canonical_ids
        # For hitter-pool results, strip pitcher positions from display
        if result.player.pool == PlayerPool.HITTER:
            display_positions = [p for p in result.player.positions if p not in pitcher_pos]
        else:
            display_positions = list(result.player.positions)
        row = [
            overall_ranks.get(result.player.id, ""),
            _csv_safe(result.player.name),
            ", ".join(display_positions) or "DH",
            result.player.metadata.get("team", ""),
            position_ranks.get(result.player.id, ""),
            tiers.get(result.player.id, ""),
            dollar_values.get(result.player.id, 0),
            "" if below_floor else round(result.total_value, 2),
        ]
        if export_hp:
            line = _hp_line(_mlbam_id(result.player), _watch_role_for_pool(result.player.pool))
        for col in display_columns:
            if col.get("split"):
                sp_raw = result.raw_values.get(col["sp_id"])
                rp_raw = result.raw_values.get(col["rp_id"])
                raw = sp_raw if sp_raw is not None else rp_raw
                val = result.category_values.get(col["sp_id"], 0) + result.category_values.get(col["rp_id"], 0)
            else:
                raw = result.raw_values.get(col["id"])
                val = result.category_values.get(col["id"], 0)
            if export_hp:
                raw = line.stats.get(col["id"]) if line else None
            if not _category_applies(result, col["categories"]):
                row.append("")
            elif export_display == "values":
                row.append(round(val, 1))
            elif raw is None:
                row.append("")
            else:
                row.append(format_stat(raw, col["id"]))
        if export_hp:
            role = _watch_role_for_pool(result.player.pool)
            for side, keys in hp_points.items():
                row.extend(_hp_export_stat(line, key) if role == side else "" for key in keys)
            row.extend([_mlbam_id(result.player) or "", role,
                        _hp_export_stat(line, "PA") if role == "hitter" else "",
                        _hp_export_stat(line, "IP") if role == "pitcher" else "",
                        club_projections.stats_source(line),
                        club_projections.display_note(line)[0], "Steamer"])
        writer.writerow(row)

    response = make_response(output.getvalue())
    response.headers["Content-Type"] = "text/csv; charset=utf-8"
    response.headers["Content-Disposition"] = "attachment; filename=valucast-rankings.csv"
    return response


def _prospect_share_limit(args):
    try:
        limit = int(args.get("limit", 10))
    except (TypeError, ValueError):
        return 10
    return limit if limit in {10, 20, 50, 100, 200} else 10


def _prospect_share_debut_view(args):
    """(row_filter, view) for the debut filter on share surfaces — the same
    semantics as the board filter, so a shared graphic matches the board the
    sharer was looking at. view is None / "debuted" / "undebuted"."""
    raw = args.get("callups") or ""
    callups = {"milb": "undebuted"}.get(raw, raw)
    if callups not in ("debuted", "undebuted"):
        return None, None
    debuted_ids = _debuted_prospect_ids()
    pulse_keys = _call_up_pulse_keys()

    if callups == "debuted":
        return (lambda row: _prospect_has_debuted(row, debuted_ids, pulse_keys)), "debuted"
    return (lambda row: not _prospect_has_debuted(row, debuted_ids, pulse_keys)), "undebuted"


_DEBUT_VIEW_NOUN = {
    "debuted": "Prospects With a Debut Recorded",
    "undebuted": "Prospects With No Debut Recorded",
}


def _prospect_share_rows(args, limit, position, search, row_filter):
    if SCOUT_MANIFEST:
        edition = app.extensions["public_scout"]
        fmt = scout_views.selected_format(edition)
        filters = scout_views.list_filters(edition)
        fantasy = filters["rank_by"] == "fantasy"
        label = scout_views.format_label(fmt)
        order = f"Fantasy prospect rank ({label})" if fantasy else "VC Scout rank"
        rows, prices = [], {}
        matches = scout_views.filtered(edition, filters)
        visible = matches[:limit]
        positions = scout_views.filtered_list_positions(edition, filters, matches, fmt)
        for row in visible:
            pid = row["mlbam_id"]
            facts = scout_views.player_facts(edition, row)
            price = scout_views.price_pair(edition, row, fmt).get("repriced") or {}
            prices[pid] = {"rank": price.get("prospect_rank"), "value": price.get("value")}
            rows.append(SimpleNamespace(
                id=pid, name=" ".join(scout_views.display_name(row).split()), positions=facts["positions"] or ("—",),
                level=facts["level"] or "—", age=facts["age"], team=facts["team"] or "—", eta=facts["eta"],
                is_prospect=True, value=price.get("value"), share_rank_name=order,
                scout_grade=row.get("grade") if row["clean_rank"] is not None else None,
                share_rank=positions.get(pid) if positions is not None else
                           price.get("prospect_rank") if fantasy else row["clean_rank"]))
        guide = None
        window = edition.board.get("forecast_window")
        if (window and scout_org_share.eligible(filters, limit, rows)
                and all(r.get(key) is not None for r in visible for key in ("p_established", "p_regular", "p_star"))
                and _prospect_publication_status() != "preliminary"):
            date_label = _editorial_date(SCOUT_MANIFEST["release_date"], short=True)
            guide = scout_org_share.Guide(filters["org"], date_label, window[0], window[-1])
            for item, record in zip(rows, visible):
                native = scout_views.native_row(item.id, scout_views.display_role(edition, record))
                item.guide_position = scout_org_share.position(item, getattr(native, "throws", None))
                pick = scout_views.draft_pick_for_card(record, require_signed=True)
                item.guide_level = scout_org_share.level(item, pick)
                item.guide_odds = tuple(label for label, _ in scout_views.milestone_odds(record))
                item.guide_draft = record.get("forecast_source") == "pick, age and school type"
        return rows, order, {"preset": fmt if scout_views.priced_format(fmt) else None, "label": label, "rows": prices,
                             "org_guide": guide,
                             "prospect_rank_label": "Fantasy prospect rank", "scout_share_filters": filters,
                             "scout_match_count": len(matches),
                             "scout_release_date": SCOUT_MANIFEST["release_date"],
                             "scout_grade_date": None if fantasy else SCOUT_MANIFEST["release_date"]}
    valuation = _prospect_valuation(args)
    if args.get("rank_by") == "league":
        ctx = {"position": position, "search": search, "pool": args.get("pool"), "row_limit": limit}
        _apply_prospect_board_context(ctx, args)
        return ctx["dd_rows"], "League fit" if ctx["custom_cats_active"] else "VC Scout rank", valuation
    scouting = not _prospect_uses_fantasy_order(args, valuation)
    rows = _prospect_rows(position, search, row_filter, limit, scouting=scouting, pool=args.get("pool"), valuation=valuation)
    return rows, "VC Scout rank" if scouting else f"Dynasty Prospect Rank ({valuation['label']})", valuation


_SCOUT_GRADE_FOOTER = "The grade averages the odds of three MLB milestones over six seasons."


def _any_share_rank(rows):
    """A share image says how ranks are counted only when it shows at least one rank."""
    return any(getattr(row, "share_rank", None) is not None for row in rows)


def _scout_share_png_labels(valuation, limit, count, fantasy):
    filters = valuation["scout_share_filters"]
    position = filters["position"]
    subject = "pitcher" if position == "P" else position
    prefix = f"Top {limit}" if count == limit else str(count)
    title = " ".join(filter(None, (prefix, subject, "prospect" if count == 1 else "prospects")))
    if fantasy:
        label = valuation["label"]
        metric = f"Fantasy rank · {label} value out of 100"
        descriptor = f"Fantasy rank among prospects in {label} scoring. It shifts with league settings."
    else:
        metric = "VC Scout grade out of 100"
        descriptor = _SCOUT_GRADE_FOOTER
    if _prospect_publication_status() == "preliminary":
        metric = f"Preliminary · {metric}"
    qualifiers = []
    if filters.get("rank_move"):
        qualifiers.append(scout_views.RANK_MOVES[filters["rank_move"]])
    if filters.get("draft_year"):
        qualifiers.append(f"{filters['draft_year']} MLB Draft")
    if filters["role"]:
        qualifiers.append("Hitters" if filters["role"] == "hitter" else "Pitchers")
    if filters["state"]:
        qualifiers.append(f"listing: {scout_views.STATES[filters['state']]}")
    if filters["callups"]:
        qualifiers.append("Debuted in MLB" if filters["callups"] == "debuted" else "No MLB debut yet")
    rank_note = ""
    for key in (*scout_views.FACT_FILTERS, "availability", *scout_views.RANGES):
        if filters.get(key):
            label = {"org": "Org", "eta": "ETA", "level": "Level", **scout_views.RANGES}.get(key)
            qualifiers.append(f"{label} · {filters[key]}" if label else scout_views.AVAILABILITY[filters[key]])
    if any(filters.get(key) for key in scout_views.EXTRA_LIST_FILTERS) or sum(
            bool(filters.get(key)) for key in scout_views.NARROWING_FILTERS) > 1:
        rank_note = "Ranked within this filtered list."
    elif filters["callups"]:
        rank_note = ("Ranked among players with no MLB debut." if filters["callups"] == "undebuted"
                     else "Ranked among players who have debuted in MLB.")
    elif filters["role"]:
        rank_note = f"Ranked among {'hitters' if filters['role'] == 'hitter' else 'pitchers'}."
    elif position:
        rank_note = f"Ranked among {subject} prospects."
    elif filters["state"] == "ranked" or (filters["search"] and not filters["state"]):
        rank_note = "Ranks are overall ranks."
    if filters["search"]:
        qualifiers.append("search: " + " ".join(filters["search"].split()))
    date = _editorial_date(valuation["scout_release_date"], short=True)
    return title, [metric, *qualifiers, f"Updated {date}"], descriptor, rank_note


def _scout_grade_share_labels(valuation, position, search):
    filters = valuation.get("scout_share_filters", {})
    subject = position or {"hitter": "hitting", "pitcher": "pitching"}.get(filters.get("role"), "")
    title = f"Top 10 {subject} prospects" if subject else "Top 10 prospects"
    caption = ["VC Scout grade out of 100", _editorial_date(valuation["scout_grade_date"], short=True)]
    if _prospect_publication_status() == "preliminary":
        caption.insert(0, "Preliminary")
    if filters.get("callups"):
        caption.append("MLB debut recorded" if filters["callups"] == "debuted" else "No MLB debut recorded")
    if filters.get("state"):
        caption.append(scout_views.STATES[filters["state"]])
    if filters.get("draft_year"):
        caption.append(f"{filters['draft_year']} MLB Draft")
    if filters.get("rank_move"):
        caption.append(scout_views.RANK_MOVES[filters["rank_move"]])
    query = filters.get("search") or search
    if query:
        caption.append(query)
    return title, " · ".join(caption), _SCOUT_GRADE_FOOTER


def _prospect_share_heading(debut_view, order_label, valuation):
    title = f"{_DEBUT_VIEW_NOUN.get(debut_view, 'Prospects')} · {order_label}"
    if valuation["preset"] and not order_label.startswith(valuation.get("prospect_rank_label", "Dynasty Prospect Rank")):
        title += f" · {valuation['label']} value"
    return title


def _prospect_share_position():
    token = request.args.get("position")
    return (scout_views.position_filter(token) if SCOUT_MANIFEST else token) or None


def _prospect_graphic_payload():
    limit = _prospect_share_limit(request.args)
    position = _prospect_share_position()
    search = request.args.get("search") or None
    row_filter, debut_view = _prospect_share_debut_view(request.args)
    rows, order_label, valuation = _prospect_share_rows(request.args, limit, position, search, row_filter)
    noun = _prospect_share_heading(debut_view, order_label, valuation)
    svg = _prospect_graphic_svg(rows, limit=limit, position=position, search=search, noun=noun, valuation=valuation)
    if guide := valuation.get("org_guide"):
        return svg, guide.filename + ".svg", limit, position, search
    scope = (request.args.get("position") or "all").lower()
    view_slug = f"-{debut_view}" if debut_view else ""
    filename = f"valucast-top-{limit}-{scope}{view_slug}-prospects.svg"
    return svg, filename, limit, position, search


def _prospect_share_png_filename(limit, debut_view, order_label, valuation):
    if guide := valuation.get("org_guide"):
        return guide.filename + ".png"
    position = _share_player_slug(request.args.get("position"), fallback="all")
    scope = f"-{position}" if position != "all" or debut_view else ""
    view = f"-{debut_view}" if debut_view else ""
    if order_label == "VC Scout rank":
        order = "scout"
    elif order_label == "League fit":
        order = "league"
    else:
        order = f"fantasy-{valuation['preset']}"
    return f"valucast-top-{limit}{scope}{view}-prospects-{order}.png"


@app.route("/prospects/share-card")
def prospects_share_card():
    if not dd_store.is_available:
        abort(503, description="The prospect share graphic is temporarily unavailable. Try again shortly.")

    limit = _prospect_share_limit(request.args)
    position = _prospect_share_position()
    search = request.args.get("search") or None
    row_filter, debut_view = _prospect_share_debut_view(request.args)
    params = {}
    if request.args.get("position"):
        params["position"] = request.args["position"]
    if search:
        params["search"] = search
    if debut_view:
        params["callups"] = debut_view
    for key in ("rank_by", "format", "preset", "cats", "pcats", "pool", "role", "state", "q", *scout_views.EXTRA_LIST_FILTERS):
        if key in request.args:
            params[key] = request.args.getlist(key)
    query = urlencode({"limit": limit, **params}, doseq=True)
    png_url = "/prospects/share-card.png?" + query
    back_query = urlencode([(key, value) for key, value in request.args.items(multi=True)
                            if key in params and key != "limit"])
    # Check all ten places before using a club title or a club-specific download name.
    preview_limit = 10 if limit == 10 and request.args.get("org") else 3
    rows, order_label, valuation = _prospect_share_rows(request.args, preview_limit, position, search, row_filter)
    if not valuation.get("org_guide"):
        rows = rows[:3]
    filename = _prospect_share_png_filename(limit, debut_view, order_label, valuation)
    if "scout_release_date" in valuation:
        fantasy = valuation["scout_share_filters"]["rank_by"] == "fantasy"
        count = min(limit, valuation["scout_match_count"])
        title, caption_parts, _, _ = _scout_share_png_labels(valuation, limit, count, fantasy)
        if guide := valuation.get("org_guide"):
            title = guide.title
            caption_parts = [scout_org_share.POSITIONING, f"{guide.window} MLB milestone odds",
                             "VC Scout grade out of 100", "Includes players with MLB experience", guide.date]
        caption = " · ".join(caption_parts)
        order = f"fantasy value ({valuation['label']})" if fantasy else "VC Scout grade"
        date = _editorial_date(valuation["scout_release_date"], short=True)
        entries = []
        for row in rows:
            rank = f"{row.share_rank:,}" if row.share_rank is not None else "unranked"
            value = row.value if fantasy else row.scout_grade
            number = _scout_share_number(value, fantasy, missing="no value" if fantasy else "no grade")
            entry = f"{rank} {row.name} {number}"
            if guide:
                part, full, impact = row.guide_odds
                entry += f" (part-time or better {part}, full-time or better {full}, impact {impact})"
                if row.guide_draft:
                    entry += " — draft-year grade"
            entries.append(entry)
        leaders = ", ".join(entries) or "no prospects found for this filter"
        draft_year = valuation["scout_share_filters"].get("draft_year")
        draft = f" from the {draft_year} MLB Draft" if draft_year else ""
        move = scout_views.RANK_MOVES.get(valuation["scout_share_filters"].get("rank_move"))
        subset = f" ({move})" if move else ""
        image_alt = f"{title}{draft}{subset} ranked by {order}, {date}: {leaders}."
        if not fantasy:
            if _any_share_rank(rows):
                image_alt += f" {scout_org_share.POSITIONING}."
            image_alt += " " + (guide.description(rows) if guide else _SCOUT_GRADE_FOOTER)
        page_title = title
    else:
        title = f"ValuCast Prospects Top {limit}"
        noun = _prospect_share_heading(debut_view, order_label, valuation)
        caption = f"Top {limit} {position + ' ' if position else ''}{noun}"
        if search:
            caption += f" | {search}"
        image_alt = caption
        page_title = None
    html = build_share_preview_html(
        title=title,
        page_title=page_title,
        subtitle=caption,
        png_url=png_url,
        filename=filename,
        public_png_url=_public_url(png_url),
        public_page_url=_public_url("/prospects/share-card?" + query),
        description="ValuCast's current prospect board, filtered from the live Prospects tab.",
        image_alt=image_alt,
        back_url="/prospects" + ("?" + back_query if back_query else ""),
        back_label="Back to prospects",
        preliminary=_prospect_publication_status() == "preliminary",
    )
    response = make_response(html)
    response.headers["Content-Type"] = "text/html; charset=utf-8"
    return response


@app.get("/scout/organizations.png")
def scout_organizations_png():
    from PIL import Image, ImageDraw

    edition = app.extensions.get("public_scout")
    if edition is None:
        abort(404)
    clubs = scout_views.top_100_by_organization(edition)
    half = (len(clubs) + 1) // 2
    height = 312 + half * 52
    colors = _GRAPHIC_PALETTE
    image = Image.new("RGB", (1080, height), colors["bg"])
    draw = ImageDraw.Draw(image)
    _draw_share_lockup(image, draw, 48, 30)
    draw.text((1032, 60), f"{scout_org_share.POSITIONING} · {edition.board['grading_season']} season", font=_graphic_font(24),
              anchor="rm", fill=colors["muted"])
    draw.text((48, 115), "Top 100 by organization", fill=colors["text"], font=_graphic_font(54, bold=True, family="display"))
    draw.text((48, 190), "Players in Scout ranks 1–100 for each MLB club", fill=colors["muted"], font=_graphic_font(26))
    name_font = _graphic_font(25)
    count_font = _graphic_font(30, bold=True)
    for index, (_, name, count) in enumerate(clubs):
        column, row = divmod(index, half)
        x, y = 48 + 512 * column, 247 + 52 * row
        draw.line((x, y - 11, x + 470, y - 11), fill=colors["border"], width=2)
        draw.text((x, y), _graphic_fit_text(draw, name, name_font, 407), font=name_font, fill=colors["text"], anchor="lt")
        draw.text((x + 470, y), str(count), font=count_font, fill=colors["green"], anchor="rt")
    _graphic_footer(draw, card_height=height, prospects=True)
    output = io.BytesIO()
    image.save(output, format="PNG")
    response = make_response(output.getvalue())
    response.mimetype = "image/png"
    response.headers["Content-Disposition"] = 'inline; filename="valucast-scout-top-100-by-organization.png"'
    return response


@app.route("/prospects/share-card.png")
def prospects_share_card_png():
    if not dd_store.is_available:
        return "", 503

    limit = _prospect_share_limit(request.args)
    position = _prospect_share_position()
    search = request.args.get("search") or None
    row_filter, debut_view = _prospect_share_debut_view(request.args)
    rows, order_label, valuation = _prospect_share_rows(request.args, limit, position, search, row_filter)
    noun = _prospect_share_heading(debut_view, order_label, valuation)
    png = _prospect_graphic_png(
        rows, limit=limit, position=position, search=search, noun=noun, valuation=valuation,
    )
    filename = _prospect_share_png_filename(limit, debut_view, order_label, valuation)
    response = make_response(png)
    response.headers["Content-Type"] = "image/png"
    response.headers["Content-Disposition"] = f'inline; filename="{filename}"'
    return response


def _scout_share_player(player_id):
    if not SCOUT_MANIFEST:
        return None
    match = re.fullmatch(r"(?:vc_prospect_)?(\d+)(?:_(hitter|pitcher|scout))?", player_id)
    if match:
        row = app.extensions["public_scout"].by_id.get(int(match[1]))
        if row is not None:
            return row, match[2]
    return None


_TRACKING_CAPTION = "These measurements don’t affect the Scout grade."


def _scout_share_style():
    return "detailed" if request.args.get("style") == "detailed" else "standard"


def _scout_share_tracking(pid, role):
    """Freeze one card's display rows for the PNG cache lookup, render and insert."""
    memo = request.environ.setdefault("vc.share_tracking", {})
    detailed = _scout_share_style() == "detailed"
    key = (pid, role, detailed)
    if key in memo:
        return memo[key]
    panels = []
    for s in level_tracking_store.for_card(pid, role):
        if not detailed and not s.get("primary"):
            continue
        n = s["n"]
        if s["level"] == "A-est":
            line = f"Single-A · Estimated chase {s['rate']} · No exit velocity data"
            detail = f"{s['chase']} swings on {s['outside']} pitches estimated outside the zone · {n:,} charted pitches"
            panels.append(dict(estimate=line, detail=detail, height=87, description=f"{line}. {detail}"))
            continue
        pitcher = s["role"] == "pitcher"
        games = s["games"]
        volume = f"{n:,} tracked {'pitch' if n == 1 else 'pitches'} · {games} {'game' if games == 1 else 'games'}"
        rows = {r["key"]: r["value"] for r in s["rows"]}
        cells, missing = [], []
        minimum = s["min_peers"]
        for metric, label, counts in (
            ("chase_pct", "Chase induced" if pitcher else "Chase rate",
             f"{s['chase']:,} swings / {s['outside']:,} outside"),
            ("hardhit_pct", "Hard-hit allowed" if pitcher else "Hard-hit rate",
             f"{s['hard']:,} of {s['ev_n']:,} at 95+ mph"),
            ("avg_ev", "Avg EV allowed" if pitcher else "Avg exit velocity",
             f"{s['ev_n']:,} of {s['bip']:,} tracked"),
        ):
            peer = s["peers"].get(metric)
            value = rows.get(metric, "—")
            reason = ""
            if metric not in rows:
                # Keep the rate floor meaningful on a detached image.
                counts = (f"{s['outside']} outside · need 25" if metric == "chase_pct"
                          else f"{s['ev_n']} tracked · need 25")
                reason = "Small sample"
            elif not peer and n >= s["floor"]:
                count = s["peer_counts"][metric]
                reason = f"Only {count} qualify" if count < minimum else "All rates tied"
            cells.append((label, value, counts, peer["pct"] if peer else None))
            missing.append(reason)
        splits = [(p["name"], p["rate"], p["count"], p["total"]) for p in s["splits"]] if pitcher and detailed else []
        bars = any(pct is not None for *_, pct in cells)
        group = s["role"] + "s"
        if bars:
            note = f"Higher percentiles are better · Compared with {minimum}+ {group} at this level"
        elif n < s["floor"]:
            note = f"Percentiles require {s['floor']} tracked pitches for {group}."
        else:
            chase = s["peer_counts"].get("chase_pct", 0)
            contact = s["peer_counts"].get("avg_ev", 0)
            if max(chase, contact) < minimum:
                note = f"Percentiles need {minimum} {group} · {chase} qualify for chase and {contact} for contact."
            else:
                note = f"Percentiles need {minimum} qualifying {group} and a spread of rates per stat."
        height = 235 + 46 * bars + 98 * ((len(splits) + 4) // 5)
        title = f"{s['name']} · {s['season']}"
        info = [title, volume]
        for (key_name, value, counts, pct), reason in zip(cells, missing):
            context = f"percentile {pct}" if pct is not None else (reason.lower() if bars else "")
            info.append(f"{key_name} {value} ({counts})" + (f", {context}" if context else ""))
        info.append(note.rstrip("."))
        if splits:
            info.append("Chase by pitch " + ", ".join(
                f"{name} {rate} ({count} of {total} outside)" for name, rate, count, total in splits))
        panels.append(dict(title=title, volume=volume, cells=cells, splits=splits,
                           missing=missing, note=note, bars=bars, height=height,
                           description=". ".join(info)))
    token = hashlib.sha256(json.dumps(panels, sort_keys=True).encode()).hexdigest()[:16] if panels else ""
    memo[key] = panels, token
    return memo[key]


def _draw_share_tracking(image, draw, top, panels):
    """Keep separate levels and chart estimates visibly distinct on a detached image."""
    if not panels:
        return
    colors = _GRAPHIC_PALETTE

    def label(x, y, value, size, space, color="text", bold=False, anchor="mm"):
        font = _graphic_font(size, bold=bold)
        if font.getlength(value) > space:
            font = _graphic_font(int(size * space / font.getlength(value)), bold=bold)
        draw.text((x, y), value, font=font, fill=colors[color], anchor=anchor)

    draw.line((54, top, 1026, top), fill=colors["border"], width=2)
    label(54, top + 38, "Pitch tracking", 31, 295, bold=True, anchor="lm")
    label(1026, top + 38, _TRACKING_CAPTION, 25, 670, "muted", anchor="rm")
    top += 62
    for i, panel in enumerate(panels):
        if i:
            draw.line((54, top, 1026, top), fill=colors["border"], width=2)
        if "estimate" in panel:
            label(54, top + 26, panel["estimate"], 26, 972, bold=True, anchor="lm")
            label(54, top + 58, panel["detail"], 24, 972, "muted", anchor="lm")
            top += panel["height"]
            continue
        label(54, top + 29, panel["title"], 28, 559, "green", True, "lm")
        label(1026, top + 29, panel["volume"], 24, 403, "muted", anchor="rm")
        y = top + 57
        block = 120 + (46 if panel["bars"] else 0)
        draw.rounded_rectangle((54, y, 1026, y + block), radius=10, fill=colors["card"])
        for index, (key, value, sample, pct) in enumerate(panel["cells"]):
            x = 216 + index * 324
            if index:
                draw.line((x-162, y+13, x-162, y+block-13), fill=colors["border"], width=2)
            label(x, y + 26, key, 25, 301, bold=True)
            label(x, y + 64, value, 37, 300, "green" if value != "—" else "muted", True)
            label(x, y + 99, sample, 25, 302, "muted")
            if pct is not None:
                start = x - 137
                marker = start + round(146 * pct / 100)
                draw.line((start, y+138, start+146, y+138), width=5, fill=colors["track"])
                draw.line((start, y+138, marker, y+138), width=5, fill=colors["green"])
                ball = _share_percentile_ball().resize((24, 24))
                image.paste(ball, (marker-12, y+126), ball)
                suffix = "th" if 10 < pct % 100 < 14 else {1:"st", 2:"nd", 3:"rd"}.get(pct % 10, "th")
                label(x+142, y+138, f"{pct}{suffix} pct.", 23, 114, "muted", anchor="rm")
            elif panel["bars"]:
                label(x, y+138, "— " + panel["missing"][index], 23, 300, "muted")
        y += block
        label(54, y+28, panel["note"], 24, 972, "muted", anchor="lm")
        y += 47
        for offset in range(0, len(panel["splits"]), 5):
            group = panel["splits"][offset:offset+5]
            if not offset:
                label(54, y+31, "Chase by pitch", 24, 179, bold=True, anchor="lm")
                label(54, y+60, "Swings / outside", 22, 179, "muted", anchor="lm")
            for index, (name, rate, count, total) in enumerate(group):
                x = 315 + 158 * index
                label(x, y+18, name, 23, 151, "muted")
                label(x, y+49, rate, 27, 151, bold=True)
                label(x, y+79, f"{count} / {total}", 23, 151, "muted")
            y += 98
        top += panel["height"]


def _scout_share_summary(player_id):
    player = _scout_share_player(player_id)
    if player is None:
        return None
    edition = app.extensions["public_scout"]
    row, requested_role = player
    role = scout_views.display_role(edition, row)
    selected = role if requested_role in (None, "scout") else requested_role
    fmt = scout_views.selected_format(edition)
    prices = scout_views.prices_for_card(edition, row, role, fmt)
    entry = next((item for item in prices if item["role"] == selected), None)
    if entry is None:
        abort(404)
    price = entry["price"]
    name = scout_views.display_name(row)
    facts = scout_views.player_facts(edition, row, selected)
    rank = row["clean_rank"]
    grade = row["grade"]
    rank_label = f"VC Scout rank #{rank:,}" if rank is not None else "Unranked"
    two_way = len(prices) > 1
    if two_way and role:
        rank_label += f" as a {role}"
    state = scout_views.STATES[row["listing_state"]]
    position = " / ".join(pos for pos in facts["positions"] if (selected, pos) != ("pitcher", "P"))
    team = team_info(facts["team"])
    meta = [position or (selected.title() if selected else ""), team["name"] if facts["team"] else "", facts["level"]]
    if facts["age"] is not None:
        meta.append(f"Age {facts['age']}" + (" (listed)" if facts["age_listed"] else ""))
    meta_text = " · ".join(filter(None, meta))
    status = [facts["call_up_label"]]
    if row.get("injury_status"):
        status.append(" · ".join(filter(None, (row["injury_status"].capitalize(), row.get("injury_status_date")))))
    status_text = " / ".join(filter(None, status))

    years = "–".join(map(str, edition.board["forecast_window"]))
    outcomes = ()
    if grade is not None:
        labels = ("Impact season", "Full-time, no impact", "Part-time only", "No part-time season")
        probabilities = scout_views.outcome_percentages(row["p_established"], row["p_regular"], row["p_star"])
        outcomes = tuple(zip(labels, probabilities))
        outcome_text = scout_views.outcome_labels(row["p_established"], row["p_regular"], row["p_star"])
    notes = []
    if two_way and role:
        notes.append(f"VC Scout grades him as a {role}." if grade is not None
                     else f"VC Scout lists him as an unranked {role}.")
    if row.get("forecast_source") == "clean":
        counted = scout_views.record_summary(scout_views.stint_records(row.get("counted_stints")))
        if counted and not counted.startswith("See the playing record"):
            notes.append(f"Graded on: {counted}")
    elif row.get("forecast_source"):
        notes.append("Graded on: draft pick, age and school type")
        if row.get("draft_picks"):
            notes.append(f"Draft record · {scout_views.draft_record(row['draft_picks'])}")
    if row.get("games_since_draft"):
        notes.append(scout_views.draft_progress(row["games_since_draft"]))

    fmt_label = scout_views.format_label(fmt)
    price_title = f"{fmt_label} fantasy value" + (f" · {selected}" if two_way and selected else "")
    values = []
    price_notes = []
    if price:
        for label, key in (("Dynasty value", "value"), ("Fantasy prospect rank", "prospect_rank"),
                           ("Overall dynasty rank", "dynasty_rank")):
            value = price.get(key)
            printed = "—" if value is None else f"{value:.2f}" if key == "value" else f"#{value:,}"
            values.append((label, printed))
        price_notes.append(f"Why this price: {entry['source']}")
        if entry["carried"]:
            date_label = app.config.get("SCOUT_PRICING_DATE")
            when = f" at its {date_label} value" if date_label else ""
            price_notes.append(f"Price held{when} until he gets a VC Scout grade for this role.")
    tracking, tracking_key = _scout_share_tracking(row["mlbam_id"], selected)
    grade_label = f"VC Scout grade {grade:.2f}/100" if grade is not None else state
    description = ". ".join(part.rstrip(".") for part in (
        name, meta_text, status_text, rank_label, grade_label,
        f"Best MLB season within six years ({years} forecast)" if outcomes else "",
        *(f"{label} {outcome_text[i]}" for i, (label, _) in enumerate(outcomes)), *notes,
        "Pitch tracking. " + _TRACKING_CAPTION if tracking else "",
        *(panel["description"] for panel in tracking),
        "Chase rates can differ across tracked and play-by-play samples" if tracking and selected == "hitter" and _scout_share_style() == "detailed" else "",
        price_title,
        *(f"{label} {number}" for label, number in values), "No published price" if not price else "", *price_notes,
    ) if part) + "."
    return SimpleNamespace(pid=row["mlbam_id"], name=name, role=selected, fmt=fmt, year=edition.board["grading_season"],
                           rank_label=rank_label, grade=grade, state=state, team_color=team["color"] if facts["team"] else None,
                           meta=meta_text, status=status_text, years=years, outcomes=outcomes, outcome_text=outcome_text if outcomes else (), notes=notes,
                           tracking=tracking, tracking_key=tracking_key, style=_scout_share_style(),
                           price_title=price_title, values=values, price_notes=price_notes, description=description)


def _scout_summary_png(card):
    from PIL import Image, ImageDraw

    colors = _GRAPHIC_PALETTE
    measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    note_font = _graphic_font(25)

    def wrapped(lines):
        return [line for note in lines for line in _graphic_wrap_text(
            measure, note.replace("\u2011", "-"), note_font, 972, max_lines=10)]

    notes = wrapped(card.notes)
    price_notes = wrapped(card.price_notes)
    forecast_top = 441 + (40 if card.status else 0)
    notes_top = forecast_top + (313 if card.outcomes else 34)
    tracking_top = notes_top + len(notes) * 33 + 25
    price_top = tracking_top + (62 if card.tracking else 0) + sum(panel["height"] for panel in card.tracking)
    panel_top = price_top + (170 if card.values else 82) + len(price_notes) * 33 + 16
    discipline = _prospect_discipline_card_rows(pitch_discipline_store.groups_for(card.pid)) if card.role == "hitter" and card.style == "detailed" else ()
    if discipline and card.tracking:
        panel_top += 45
    bottom = panel_top + _discipline_panel_height(discipline)
    if discipline and card.tracking and not any(r["any_est"] for r in discipline):
        bottom += 30
    image = Image.new("RGB", (1080, bottom + 100), colors["bg"])
    draw = ImageDraw.Draw(image)

    def text(x, y, label, font, *, anchor="lt", color="text"):
        draw.text((x, y), label, font=font, fill=colors[color], anchor=anchor)

    def rail(x, y, width, percent, ball, thickness):
        draw.line((x, y, x + width, y), width=thickness, fill=colors["track"])
        end = x + round(width * percent / 100)
        if end > x:
            draw.line((x, y, end, y), width=thickness, fill=colors["green"])
        image.paste(ball, (end - ball.width // 2, y - ball.height // 2), ball)

    draw.rectangle((0, 0, 1079, 16), fill=card.team_color or colors["green"])
    _draw_share_lockup(image, draw, 54, 46)
    text(1026, 74, f"VC Scout · Independent prospect analysis · {card.year} season", _graphic_font(25), color="muted", anchor="rm")
    names = card.name.upper().split(maxsplit=1)
    name_font = _graphic_font(112, width=66, bold=True, family="display")
    longest = max(name_font.getlength(part) for part in names)
    if longest > 682:
        name_font = _graphic_font(max(1, int(112 * 682 / longest)), width=66, bold=True, family="display")
    for index, name in enumerate(names):
        text(54, 154 + index * 102, name, name_font)
    text(1026, 185, "VC SCOUT GRADE / 100", _graphic_font(24, bold=True), color="muted", anchor="rt")
    text(1026, 229, f"{card.grade:.2f}" if card.grade is not None else "—",
         _graphic_font(125, width=75, bold=True, family="display"), anchor="rt")
    if card.grade is not None:
        rail(777, 346, 238, card.grade, _share_percentile_ball(), 8)
    meta_line = " · ".join(filter(None, (card.meta, card.rank_label)))
    text(54, 390, meta_line, _graphic_font(_scout_share_font_size(meta_line, 27, 972, "body")), color="muted", anchor="lm")
    if card.status:
        text(54, 432, card.status, _graphic_font(26), color="muted", anchor="lm")

    if card.outcomes:
        text(54, forecast_top, "Best MLB season within six years", _graphic_font(28, bold=True), anchor="lm")
        text(1026, forecast_top, f"{card.years} forecast", _graphic_font(26), color="muted", anchor="rm")
        with Image.open(_GRAPHIC_FONT_DIR.parent / "brand/grade-ball-22.png") as ball:
            for index, (label, chance) in enumerate(card.outcomes):
                y = forecast_top + 60 + index * 64
                text(54, y, label, _graphic_font(_scout_share_font_size(label, 28, 246, "body")), anchor="lm")
                rail(312, y, 520, chance, ball, 5)
                text(1026, y, card.outcome_text[index], _graphic_font(28), color="muted", anchor="rm")
    else:
        text(54, forecast_top, card.state, _graphic_font(28, bold=True), anchor="lm")

    for index, line in enumerate(notes):
        text(54, notes_top + index * 33, line, note_font, color="muted")
    _draw_share_tracking(image, draw, tracking_top, card.tracking)
    text(54, price_top + 18, card.price_title, _graphic_font(28, bold=True))
    if card.values:
        for x, (label, number) in zip((54, 381, 708), card.values):
            draw.rounded_rectangle((x, price_top+62, x+318, price_top+146), radius=8, fill=colors["border"])
            text(x+159, price_top+86, label, _graphic_font(23, bold=True), anchor="mm")
            text(x+159, price_top+120, number, _graphic_font(34, bold=True, family="display"), anchor="mm")
        for index, line in enumerate(price_notes):
            text(54, price_top + 162 + index * 33, line, note_font, color="muted")
    else:
        text(1026, price_top + 27, "No published price", note_font, color="muted", anchor="rt")
    if discipline:
        if card.tracking:
            text(54, panel_top - 26, "Play-by-play can cover different pitches, so chase rates may differ.",
                 _graphic_font(24), color="muted", anchor="lm")
        _draw_prospect_discipline(image, draw, panel_top, bottom, discipline, tracked=bool(card.tracking))
    draw.line((54, bottom + 16, 1026, bottom + 16), fill=colors["border"], width=2)
    footer = "valucast.app · Preliminary" if _prospect_publication_status() == "preliminary" else "valucast.app"
    text(54, bottom + 50, footer, _graphic_font(24), color="muted", anchor="lm")
    text(1026, bottom + 50, f"Through the {card.year} season", _graphic_font(24), color="muted", anchor="rm")
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


@app.route("/prospects/player-card/<player_id>")
def prospect_player_card_preview(player_id):
    summary = _scout_share_summary(player_id)
    if summary:
        version = f"scout-outcomes-{SCOUT_MANIFEST['release_date']}"
        if summary.tracking_key:
            version += f"-tracking-{summary.tracking_key}"
        png_url = url_for("prospect_player_card_png", player_id=player_id, format=summary.fmt, style=summary.style, v=version)
        return render_template("scout_share_preview.html", card=summary, png_url=png_url,
                               public_png_url=_public_url(png_url), filename=f"valucast-{player_id}-{summary.style}.png",
                               public_page_url=_public_url(url_for("prospect_player_card_preview", player_id=player_id,
                                                                  format=summary.fmt, style=summary.style)),
                               back_url=url_for("player_detail", player_id=player_id, mode="prospects", format=summary.fmt),
                               preliminary=_prospect_publication_status() == "preliminary")
    if not dd_store.is_available:
        return "<!doctype html><title>Player card unavailable</title>", 503
    row = dd_store.get_by_id(player_id)
    if row is None or not row.is_prospect:
        return "<!doctype html><title>Player card not found</title>", 404

    filename_slug = "-".join(
        piece for piece in "".join(
            ch.lower() if ch.isalnum() else "-" for ch in row.name
        ).split("-") if piece
    )
    filename = f"valucast-{filename_slug or 'prospect'}-card.png"
    valuation = _prospect_valuation(request.args)
    card_query = urlencode({"format": valuation["preset"] or "custom"}) if valuation["preset"] != "5x5" else ""
    png_url = f"/prospects/player-card/{escape(player_id)}.png?v={_PROSPECT_CARD_VERSION}" + (f"&{card_query}" if card_query else "")
    estimate = getattr(row, "is_draft_slot_only", False)
    subtitle = f"{row.name} - current skills and MiLB production"
    if estimate:
        info = _draft_estimate_card(row, valuation)
        overall = f" · #{info['overall']} overall dynasty" if info["overall"] is not None else ""
        subtitle = f"{info['rank_line']}{overall} · Based on draft position"
    html = build_share_preview_html(
        title=row.name,
        subtitle=subtitle,
        png_url=png_url,
        filename=filename,
        public_png_url=_public_url(png_url),
        public_page_url=_public_url(f"/prospects/player-card/{player_id}" + (f"?{card_query}" if card_query else "")),
        description=(f"{row.name} · {subtitle}" if estimate else
                     f"{row.name} ValuCast prospect card with current skills and MiLB production."),
        image_alt=f"{row.name} · {subtitle}" if estimate else f"{row.name} ValuCast player card",
        back_url="/?mode=prospects",
        back_label="Back to prospects",
        preliminary=_prospect_publication_status() == "preliminary",
    )
    response = make_response(html)
    response.headers["Content-Type"] = "text/html; charset=utf-8"
    return response


@app.route("/prospects/player-card/<player_id>.png")
def prospect_player_card_png(player_id):
    summary = _scout_share_summary(player_id)
    if summary:
        response = make_response(_scout_summary_png(summary))
        response.headers["Content-Type"] = "image/png"
        response.headers["Content-Disposition"] = f'inline; filename="valucast-{player_id}-{summary.style}.png"'
        return response
    if not dd_store.is_available:
        return "", 503
    row = dd_store.get_by_id(player_id)
    if row is None or not row.is_prospect:
        return "", 404

    valuation = _prospect_valuation(request.args)
    scouting = not _prospect_uses_fantasy_order(request.args, valuation)
    position_ranks = _listed_position_ranks(_prospect_rows(limit=None, scouting=scouting, valuation=valuation))
    png = _prospect_player_card_png(row, valuation=valuation, card_position_rank=position_ranks.get(player_id))
    filename_slug = "-".join(
        piece for piece in "".join(
            ch.lower() if ch.isalnum() else "-" for ch in row.name
        ).split("-") if piece
    )
    response = make_response(png)
    response.headers["Content-Type"] = "image/png"
    response.headers["Content-Disposition"] = (
        f'inline; filename="valucast-{filename_slug or "prospect"}-card.png"'
    )
    return response


def _share_player_slug(name, fallback="player"):
    return "-".join(
        piece for piece in "".join(
            ch.lower() if ch.isalnum() else "-" for ch in str(name or "")
        ).split("-") if piece
    ) or fallback


def _redraft_card_forecasts(ctx, player_proj):
    active = ctx["active_store"]
    base_id = player_proj.metadata.get("base_id") or player_proj.id
    siblings = [
        projection for projection in active.get_all()
        if (projection.metadata.get("base_id") or projection.id) == base_id
    ]
    projection_split, actual_split, ros_split = split_outlook(siblings)
    forecasts = None
    if ctx["source"] == "steamer":
        forecasts = _season_forecasts(
            _mlbam_id(player_proj), {_watch_role_for_pool(p.pool) for p in siblings},
            getattr(active, "target_season", None), active_split=projection_split,
        )
    return projection_split, actual_split, ros_split, forecasts


def _build_redraft_player_card_context(player_id, args):
    ctx = _build_context(args)
    active = ctx["active_store"]
    if getattr(active, "player_count", 0) <= 0:
        return None, 503

    player = active.get_by_id(player_id)
    if player is None:
        return None, 404

    detail_results = ctx["canonical_results"]
    result = next((r for r in detail_results if r.player.id == player_id), None)
    card_ctx = dict(ctx)
    card_ctx.update(_card_extras(player.name, player.pool, player.metadata))
    mlbam_id = (
        (player.metadata or {}).get("mlbam_id")
        if isinstance(player.metadata, dict)
        else None
    )
    role = "pitcher" if player.pool in _PITCHER_POOLS else "hitter"
    dynasty_row = _dynasty_snapshot_row_for(mlbam_id, role)
    card_ctx.update({
        "player": player,
        "dyn_result": result,
        "dyn_categories": ctx["active_categories"],
        "dyn_category_summary": ctx["config_summary"],
        "as_of": active.as_of,
        "redraft_value_scale": ctx["redraft_value_scale"],
        "redraft_dynasty_row": dynasty_row,
        "share_forecasts": _redraft_card_forecasts(ctx, player)[3],
    })
    return card_ctx, 200


@app.route("/redraft/player-card/<player_id>")
def redraft_player_card_preview(player_id):
    context, status = _build_redraft_player_card_context(player_id, request.args)
    if status == 404 and request.args.get("source") == "valucast" and not _inhouse_source_current():
        # An old H+P card link: its player ids are the in-house run's own, so the default
        # board cannot show this card. Say why instead of answering with a blank page.
        # No lookup of the same player on the default board: an honest "not available" page
        # beats the risk of linking to the wrong player.
        season = in_house_season_context()["target_season"]
        return render_template(
            "error.html", code=404,
            message=f"ValuCast H+P is paused on Redraft for {season}, "
                    "so this player card is not available right now."), 404
    if status == 503:
        abort(503, description="The Redraft player card is temporarily unavailable. Try again shortly.")
    if status != 200:
        abort(status)

    player = context["player"]
    slug = _share_player_slug(player.name, "redraft-player")
    filename = f"valucast-{slug}.png"
    query = request.query_string.decode("utf-8")
    suffix = f"?{query}" if query else ""
    png_url = f"/redraft/player-card/{escape(player_id)}.png{suffix}"
    page_url = f"/redraft/player-card/{player_id}{suffix}"
    back_url = f"/?{query}" if query else "/"
    html = build_share_preview_html(
        title=f"{player.name} | Redraft Value Card",
        subtitle=f"{player.name} - redraft value + MLB Statcast context" + _paused_share_note(context),
        png_url=png_url,
        filename=filename,
        public_png_url=_public_url(png_url),
        public_page_url=_public_url(page_url),
        description=f"{player.name} ValuCast redraft card with value, MLB Statcast context, and category fit.",
        image_alt=f"{player.name} ValuCast redraft player card",
        back_url=back_url,
        back_label="Back to redraft",
    )
    response = make_response(html)
    response.headers["Content-Type"] = "text/html; charset=utf-8"
    return response


@app.route("/redraft/player-card/<player_id>.png")
def redraft_player_card_png(player_id):
    context, status = _build_redraft_player_card_context(player_id, request.args)
    if status != 200:
        return "", status

    player = context["player"]
    png = _player_value_card_png(player, context, "redraft")
    slug = _share_player_slug(player.name, "redraft-player")
    response = make_response(png)
    response.headers["Content-Type"] = "image/png"
    response.headers["Content-Disposition"] = (
        f'inline; filename="valucast-{slug}.png"'
    )
    return response


@app.route("/dynasty/player-card/<player_id>")
def dynasty_player_card_preview(player_id):
    if not dd_store.is_available:
        return "", 503
    context = _build_dynasty_player_detail_context(player_id, request.args)
    if context is None:
        return "", 404

    row = context["row"]
    slug = _share_player_slug(row.name, "dynasty-player")
    filename = f"valucast-{slug}.png"
    query = urlencode(_dynasty_board_args(request.args).to_dict(flat=False), doseq=True)
    suffix = f"?{query}" if query else ""
    png_url = f"/dynasty/player-card/{escape(player_id)}.png{suffix}"
    page_url = f"/dynasty/player-card/{player_id}{suffix}"
    if "draft_estimate" in context:
        return redirect(url_for("prospect_player_card_preview", player_id=player_id) + suffix)
    score_label = context.get("preset_label") or "Standard 5×5"
    html = build_share_preview_html(
        title=f"{row.name} | Dynasty Value Card",
        subtitle=f"{row.name} · {score_label} dynasty value",
        png_url=png_url,
        filename=filename,
        public_png_url=_public_url(png_url),
        public_page_url=_public_url(page_url),
        description=f"{row.name}'s dynasty value and rank for {score_label}.",
        image_alt=f"{row.name} dynasty value card for {score_label}",
        back_url=_board_url("dd_dynasty", request.args),
        back_label="Back to dynasty",
        preliminary=row.is_prospect and _prospect_publication_status() == "preliminary",
    )
    response = make_response(html)
    response.headers["Content-Type"] = "text/html; charset=utf-8"
    return response


@app.route("/dynasty/player-card/<player_id>.png")
def dynasty_player_card_png(player_id):
    if not dd_store.is_available:
        return "", 503
    context = _build_dynasty_player_detail_context(player_id, request.args)
    if context is None:
        return "", 404

    row = context["row"]
    preset_ranks = _preset_rank_by_id(context.get("active_preset"))
    context["card_position_rank"] = _dynasty_position_ranks(preset_ranks).get(player_id)
    png = _player_value_card_png(row, context, "dynasty")
    slug = _share_player_slug(row.name, "dynasty-player")
    response = make_response(png)
    response.headers["Content-Type"] = "image/png"
    response.headers["Content-Disposition"] = (
        f'inline; filename="valucast-{slug}.png"'
    )
    return response


@app.route("/prospects/share-card.svg")
@app.route("/prospects/graphic")
def prospects_graphic():
    if not dd_store.is_available:
        return "<svg xmlns='http://www.w3.org/2000/svg'></svg>", 503

    svg, filename, *_ = _prospect_graphic_payload()
    response = make_response(svg)
    response.headers["Content-Type"] = "image/svg+xml; charset=utf-8"
    response.headers["Content-Disposition"] = f'inline; filename="{filename}"'
    return response


# --- Dynasty board share graphics (reuse the prospect renderer with Dynasty labels) ---
DYNASTY_SHARE_FOOTER = "ValuCast Dynasty Rank - value, age, position, role"


def _dynasty_share_rows(args):
    rows = _dynasty_filtered_rows(args, args.get("universe"))
    return sorted(
        rows, key=lambda r: (r.dynasty_rank if r.dynasty_rank is not None else 999999)
    )


@app.route("/dynasty/share-card")
def dynasty_share_card():
    if not dd_store.is_available:
        abort(503, description="The Dynasty share graphic is temporarily unavailable. Try again shortly.")
    limit = _prospect_share_limit(request.args)
    args = _dynasty_board_args(request.args)
    search = args.get("search")
    filters = {key: args[key] for key in ("pool", "universe", "position", "search") if key in args}
    params = {"limit": limit, **filters}
    png_url = "/dynasty/share-card.png?" + urlencode(params)
    scope = " ".join(args[key] for key in ("universe", "pool", "position") if args.get(key))
    title = f"Top {limit} {scope + ' ' if scope else ''}Dynasty"
    if search:
        title = f"{title} | {search}"
    preview_title = f"ValuCast Dynasty Top {limit}"
    if scope:
        preview_title = f"{preview_title} - {scope}"
    if search:
        preview_title = f"{preview_title} | {search}"
    html = build_share_preview_html(
        title=preview_title,
        subtitle=title,
        png_url=png_url,
        filename=f"valucast-dynasty-top-{limit}.png",
        public_png_url=_public_url(png_url),
        public_page_url=_public_url("/dynasty/share-card?" + urlencode(params)),
        description="ValuCast's current dynasty board, from the live Dynasty tab.",
        image_alt=preview_title,
        back_url=_board_url("dd_dynasty", filters),
        back_label="Back to dynasty",
        preliminary=(_prospect_publication_status() == "preliminary" and any(
            row.is_prospect for row in _dynasty_share_rows(args)[:limit]
        )),
    )
    response = make_response(html)
    response.headers["Content-Type"] = "text/html; charset=utf-8"
    return response


@app.route("/dynasty/share-card.png")
def dynasty_share_card_png():
    if not dd_store.is_available:
        return "", 503
    limit = _prospect_share_limit(request.args)
    args = _dynasty_board_args(request.args)
    position = args.get("position") or None
    search = args.get("search") or None
    rows = _dynasty_share_rows(args)[:limit]
    png = _prospect_graphic_png(
        rows,
        limit=limit,
        position=position,
        search=search,
        noun="Dynasty",
        hero_kicker="TOP DYNASTY ASSET",
        footer_note=DYNASTY_SHARE_FOOTER,
        use_chart_history=True,
    )
    response = make_response(png)
    response.headers["Content-Type"] = "image/png"
    response.headers["Content-Disposition"] = (
        f'inline; filename="valucast-dynasty-top-{limit}.png"'
    )
    return response


@app.route("/dynasty/share-card.svg")
def dynasty_share_card_svg():
    if not dd_store.is_available:
        return "<svg xmlns='http://www.w3.org/2000/svg'></svg>", 503
    limit = _prospect_share_limit(request.args)
    args = _dynasty_board_args(request.args)
    position = args.get("position") or None
    search = args.get("search") or None
    rows = _dynasty_share_rows(args)[:limit]
    svg = _prospect_graphic_svg(
        rows, limit=limit, position=position, search=search, noun="Dynasty",
        footer_note=DYNASTY_SHARE_FOOTER,
    )
    response = make_response(svg)
    response.headers["Content-Type"] = "image/svg+xml; charset=utf-8"
    response.headers["Content-Disposition"] = (
        f'inline; filename="valucast-dynasty-top-{limit}.svg"'
    )
    return response


# --- Redraft board share graphics (adapt ValuationResult to the shared renderer) ---
_REDRAFT_PITCHER_POS = {"SP", "RP", "P"}


class _RedraftShareRow:
    """Adapt a ValuationResult to the attributes the share renderer reads."""

    def __init__(self, result, value_scale):
        player = result.player
        meta = player.metadata or {}
        if player.pool == PlayerPool.HITTER:
            positions = [p for p in player.positions if p not in _REDRAFT_PITCHER_POS]
        else:
            positions = list(player.positions)
        self.name = player.name
        self.positions = positions or ["DH"]
        self.team = meta.get("team") or "FA"
        self.age = meta.get("age")
        scaled_value = _redraft_scaled_value(result.total_value, value_scale)
        self.value = round(scaled_value, 1) if scaled_value is not None else None
        self.value_history = []   # redraft has no daily history -> no sparkline
        self.level = "MLB"
        self.status = "mlb"
        self.prospect_rank = None
        self.eta = None
        self.confidence = {}


def _redraft_share_labels(ctx, args):
    mode = (ctx.get("mode") or "categories").replace("_", " ").title()
    src = (_effective_source(args.get("source")) or "steamer").title()
    return mode, src


def _paused_share_note(ctx):
    """Subtitle suffix for a share page reached through an old H+P link while paused."""
    return " - ValuCast H+P is paused; showing Steamer" if ctx.get("source_paused") else ""


@app.route("/redraft/share-card.png")
def redraft_share_card_png():
    limit = _prospect_share_limit(request.args)
    ctx = _build_context(request.args)
    rows = [
        _RedraftShareRow(r, ctx.get("redraft_value_scale"))
        for r in (ctx.get("results") or [])[:limit]
    ]
    mode, src = _redraft_share_labels(ctx, request.args)
    png = _prospect_graphic_png(
        rows,
        limit=limit,
        noun="Redraft",
        hero_kicker="TOP REDRAFT VALUE",
        footer_note=f"ValuCast Redraft 0-100 - {mode} ({src})",
        as_of=ctx.get("as_of"),
    )
    response = make_response(png)
    response.headers["Content-Type"] = "image/png"
    response.headers["Content-Disposition"] = (
        f'inline; filename="valucast-redraft-top-{limit}.png"'
    )
    return response


@app.route("/redraft/share-card")
def redraft_share_card():
    limit = _prospect_share_limit(request.args)
    ctx = _build_context(request.args)
    mode, src = _redraft_share_labels(ctx, request.args)
    params = request.args.to_dict(flat=False)
    params["limit"] = limit
    png_url = "/redraft/share-card.png?" + urlencode(params, doseq=True)
    title = f"Top {limit} Redraft - {mode} ({src})" + _paused_share_note(ctx)
    preview_title = f"ValuCast Redraft Top {limit}"
    html = build_share_preview_html(
        title=preview_title,
        subtitle=title,
        png_url=png_url,
        filename=f"valucast-redraft-top-{limit}.png",
        public_png_url=_public_url(png_url),
        public_page_url=_public_url("/redraft/share-card?" + urlencode(params, doseq=True)),
        description="ValuCast redraft values, from the live board.",
        image_alt=preview_title,
        back_url="/redraft",
        back_label="Back to redraft",
    )
    response = make_response(html)
    response.headers["Content-Type"] = "text/html; charset=utf-8"
    return response


@app.route("/redraft/share-card.svg")
def redraft_share_card_svg():
    limit = _prospect_share_limit(request.args)
    ctx = _build_context(request.args)
    rows = [
        _RedraftShareRow(r, ctx.get("redraft_value_scale"))
        for r in (ctx.get("results") or [])[:limit]
    ]
    svg = _prospect_graphic_svg(rows, limit=limit, noun="Redraft")
    response = make_response(svg)
    response.headers["Content-Type"] = "image/svg+xml; charset=utf-8"
    response.headers["Content-Disposition"] = (
        f'inline; filename="valucast-redraft-top-{limit}.svg"'
    )
    return response


if __name__ == "__main__":
    import os
    port = int(os.environ.get("PORT", 5001))
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1", host="0.0.0.0", port=port)
