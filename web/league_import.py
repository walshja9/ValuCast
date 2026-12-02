"""League settings import from Fantrax / ESPN public leagues.

Self-contained seam by design: this module + the /league-import route are the
ONLY import surface, so a future paid gate wraps one route. Nothing fetched is
stored server-side. Hard 5s timeout per request — Render's 30s ceiling must
never be near.

Parsers are tolerant: any field we can't read is simply omitted from the
returned partial dict and the caller keeps its current/default value.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from contextlib import closing
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

import requests

FETCH_TIMEOUT = 5  # seconds
MAX_RESPONSE_BYTES = 512 * 1024  # sanity cap; settings payloads are a few KB

_FANTRAX_RE = re.compile(r"fantrax\.com/fantasy/league/([A-Za-z0-9]+)")
# Manager-confirmed rule for these leagues. Store a digest so the source contains no league link.
_STANDARD_K_BB_LEAGUES = {"50c224713c1bfd645ad0d39019b0bf311e2069eed4d9ea7c93a2ee634ae6b8a9"}
_FANTRAX_K_BB_LABEL = {
    "id": "0550", "code": "INDIVIDUAL_STRIKE_OUTS_PITCHED_PER_WALK_ALLOWED",
    "shortName": "K/BB", "name": "Strikeouts Pitched Per Walk Plus adjustment",
}
_FANTRAX_API = "https://www.fantrax.com/fxea/general/getLeagueInfo"
_ESPN_API = ("https://lm-api-reads.fantasy.espn.com/apis/v3/games/flb/"
             "seasons/{season}/segments/0/leagues/{league_id}?view=mSettings")

# ESPN baseball IDs are role-specific: 10 and 39 are distinct walk events.
# ID 34 records outs. Its per-out weight is converted to points per inning.
_ESPN_HITTING = {
    0: "AB", 1: "H", 2: "AVG", 3: "2B", 4: "3B", 5: "HR", 7: "1B", 8: "TB",
    9: "SLG", 10: "BB", 12: "HBP", 16: "PA", 17: "OBP", 18: "OPS", 20: "R",
    21: "RBI", 23: "SB", 24: "CS", 25: "NSB", 27: "SO",
}
_ESPN_PITCHING = {
    34: "IP", 37: "H_ALLOWED", 39: "BB", 41: "WHIP", 45: "ER", 47: "ERA",
    48: "K", 49: "K_9", 53: "W", 54: "L", 57: "SV", 60: "HLD", 63: "QS",
    82: "K_BB", 83: "SV_HLD",
}
_FANTRAX_ALIASES = {
    "HITTER": {"K": "SO", "SB-CS": "NSB"},
    "PITCHER": {"H": "H_ALLOWED", "SO": "K", "SVH": "SV_HLD", "SV+HLD": "SV_HLD",
                "K/BB": "K_BB", "K/9": "K_9", "BB/9": "BB_9"},
}


class _AdjustedWalkRatio(ValueError):
    """The provider label alone does not establish the league's walk denominator."""


def _weight(raw):
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        raise ValueError
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError
    return value


def _scoring_payload(mode, weights):
    from web.dynasty_league_setup import from_payload

    if mode == "points":
        payload = {"mode": mode, "points": {f"{role}:{stat}": v for (role, stat), v in weights.items()}}
    else:
        if any(value != 1 for value in weights.values()):
            raise ValueError
        payload = {"mode": mode,
                   "cats": [stat for role, stat in weights if role == "HITTER"],
                   "pcats": [stat for role, stat in weights if role == "PITCHER"]}
    from_payload(payload)  # Same accepted vocabulary and weight range as the manual form.
    return payload


def _fantrax_scoring(system, *, league_id=""):
    modes = {"ROTISSERIE": "categories", "HEAD_TO_HEAD_ROTI_SINGLE_WIN": "categories",
             "HEAD_TO_HEAD_ROTI_MULTI_WIN": "categories", "POINTS_BASED": "points",
             "HEAD_TO_HEAD_POINTS_BASED": "points"}
    mode = modes[system["type"]]
    if set(system) != {"type", "scoringCategorySettings", "scoringCategories"}:
        raise ValueError
    summary = system["scoringCategories"]
    groups = system["scoringCategorySettings"]
    if not isinstance(groups, list) or set(summary) != {"HITTING", "PITCHING"}:
        raise ValueError
    weights, seen_groups = {}, set()
    for group in groups:
        group_name = {"BASEBALL_HITTING": "HITTING", "BASEBALL_PITCHING": "PITCHING"}[group["group"]["code"]]
        if group_name in seen_groups or set(group) != {"group", "configs"}:
            raise ValueError
        seen_groups.add(group_name)
        role = {"HITTING": "HITTER", "PITCHING": "PITCHER"}[group_name]
        compact = summary[group_name]
        seen = set()
        for rule in group["configs"]:
            if set(rule) != {"position", "weight", "scoringCategory"} or rule["position"]["code"] != "DEFAULT":
                raise ValueError
            category = rule["scoringCategory"]
            label = category["shortName"]
            if set(category) - {"shortName", "name", "code", "id"} or not isinstance(label, str):
                raise ValueError
            if "adjustment" in category.get("name", "").casefold():
                if label != "K/BB":
                    raise ValueError
                if not (role == "PITCHER" and mode == "categories" and category == _FANTRAX_K_BB_LABEL
                        and hashlib.sha256(league_id.encode()).hexdigest() in _STANDARD_K_BB_LEAGUES):
                    raise _AdjustedWalkRatio
            short = compact[label]
            value = _weight(rule["weight"])
            if set(short) != {"Default"} or _weight(short["Default"]) != value:
                raise ValueError
            key = (role, _FANTRAX_ALIASES[role].get(label, label))
            if key in weights:
                raise ValueError
            weights[key] = value
            seen.add(label)
        if seen != set(compact):
            raise ValueError
    if seen_groups != set(summary):
        raise ValueError
    return _scoring_payload(mode, weights)


def _espn_scoring(system):
    from web.category_registry import get_categories

    modes = {"ROTO": "categories", "H2H_CATEGORY": "categories", "H2H_MOST_CATEGORIES": "categories",
             "TOTAL_POINTS": "points", "H2H_POINTS": "points"}
    mode = modes[system["scoringType"]]
    if set(system) - {"scoringType", "scoringItems", "allowOutOfPositionScoring", "homeTeamBonus",
                      "matchupTieRule", "matchupTieRuleBy", "playerRankType", "playoffHomeTeamBonus",
                      "playoffMatchupTieRule", "playoffMatchupTieRuleBy"}:
        raise ValueError
    if any(_weight(system.get(key, 0)) != 0 for key in ("homeTeamBonus", "playoffHomeTeamBonus")):
        raise ValueError
    items = system["scoringItems"]
    if not isinstance(items, list):
        raise ValueError
    weights = {}
    for rule in items:
        if set(rule) - {"statId", "points", "isReverseItem", "leagueRanking", "leagueTotal", "pointsOverrides"}:
            raise ValueError
        if rule.get("pointsOverrides", {}) != {}:
            raise ValueError
        if "isReverseItem" in rule and not isinstance(rule["isReverseItem"], bool):
            raise ValueError
        stat_id = rule["statId"]
        if type(stat_id) is not int:
            raise ValueError
        if stat_id in _ESPN_HITTING:
            role, stat = "HITTER", _ESPN_HITTING[stat_id]
        else:
            role, stat = "PITCHER", _ESPN_PITCHING[stat_id]
        value = _weight(rule["points"])
        if mode == "categories":
            specs = get_categories([stat])
            if not specs or rule.get("isReverseItem") is not (specs[0].direction.value == "lower"):
                raise ValueError
        elif stat_id == 34:
            value *= 3
        if (role, stat) in weights:
            raise ValueError
        weights[role, stat] = value
    return _scoring_payload(mode, weights)


def _add_scoring(partial, parse, block, notices):
    try:
        partial["scoring"] = parse(block)
    except _AdjustedWalkRatio:
        partial["scoring_review"] = "adjusted-k-bb"
        if notices is not None:
            notices.append("Review scoring manually. Fantrax labels K/BB as adjusted.")
    except (KeyError, TypeError, ValueError, OverflowError, AttributeError):
        if notices is not None:
            notices.append("Review scoring manually. The provider rules could not all be matched.")


class ImportError_(Exception):
    """User-facing import failure; .args[0] is the inline notice text."""


def detect_platform(url: str) -> tuple[str, str] | None:
    """Return (platform, league_id) or None if the URL isn't recognized."""
    if not url:
        return None
    m = _FANTRAX_RE.search(url)
    if m:
        return ("fantrax", m.group(1))
    parsed = urlparse(url)
    if "espn.com" in parsed.netloc and "/baseball/" in parsed.path:
        league_id = parse_qs(parsed.query).get("leagueId", [None])[0]
        if league_id and league_id.isdigit():
            return ("espn", league_id)
    return None


def parse_fantrax(data: dict, *, scoring_notices=None, league_id="") -> dict:
    """Extract a settings partial from a fxea getLeagueInfo response."""
    partial = {}
    team_info = data.get("teamInfo")
    if isinstance(team_info, dict) and team_info:
        partial["teams"] = len(team_info)
    roster_info = data.get("rosterInfo") or {}
    max_players = roster_info.get("maxTotalPlayers")
    if isinstance(max_players, int) and max_players > 0:
        partial["roster"] = max_players
    _add_scoring(partial, lambda system: _fantrax_scoring(system, league_id=league_id),
                 data.get("scoringSystem"), scoring_notices)
    return partial


def parse_espn(data: dict, *, scoring_notices=None) -> dict:
    """Extract a settings partial from an ESPN mSettings response."""
    partial = {}
    settings = data.get("settings") or {}
    size = settings.get("size")
    if isinstance(size, int) and size > 0:
        partial["teams"] = size
    slot_counts = (settings.get("rosterSettings") or {}).get("lineupSlotCounts") or {}
    total_slots = sum(
        int(v) for v in slot_counts.values()
        if isinstance(v, (int, float)) and v > 0 and not isinstance(v, bool)
    )
    if total_slots > 0:
        partial["roster"] = total_slots
    budget = (settings.get("draftSettings") or {}).get("auctionBudget")
    if isinstance(budget, (int, float)) and budget > 0 and not isinstance(budget, bool):
        partial["budget"] = int(budget)
    _add_scoring(partial, _espn_scoring, settings.get("scoringSettings"), scoring_notices)
    return partial


def _fetch_json(url: str, params: dict | None = None) -> dict:
    try:
        # allow_redirects=False: the API hosts are hardcoded; following a 30x
        # is never legitimate here and would re-open the fetch to other hosts.
        resp = requests.get(url, params=params, timeout=FETCH_TIMEOUT,
                            allow_redirects=False, stream=True,
                            headers={"User-Agent": "ValuCast/1.0 league-import"})
    except requests.RequestException:
        raise ImportError_("Couldn't reach the league host — try again, or enter settings manually.") from None
    with closing(resp):
        if resp.status_code in (401, 403):
            raise ImportError_("This league is private — enter settings manually.")
        if resp.status_code != 200:
            raise ImportError_(f"League lookup failed (HTTP {resp.status_code}) — enter settings manually.")
        try:
            declared_size = int(resp.headers.get("Content-Length", "0") or 0)
        except (TypeError, ValueError):
            declared_size = 0
        if declared_size > MAX_RESPONSE_BYTES:
            raise ImportError_("Unexpected response from the league host — enter settings manually.")
        try:
            body = bytearray()
            for chunk in resp.iter_content(chunk_size=64 * 1024):
                if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                    raise ImportError_("Unexpected response from the league host — enter settings manually.")
                body.extend(chunk)
            data = json.loads(body)
        except requests.RequestException:
            raise ImportError_("Couldn't reach the league host — try again, or enter settings manually.") from None
        except ValueError:
            raise ImportError_("Unexpected response from the league host — enter settings manually.") from None
        if not isinstance(data, dict):
            raise ImportError_("Unexpected response from the league host — enter settings manually.")
        return data


def _fetch_espn(league_id: str) -> dict:
    # ESPN creates a season's league record only at rollover, so an early-year
    # import can still need last season's. Keep the first error if both fail.
    year = datetime.now(timezone.utc).year
    try:
        return _fetch_json(_ESPN_API.format(season=year, league_id=league_id))
    except ImportError_ as current_error:
        try:
            return _fetch_json(_ESPN_API.format(season=year - 1, league_id=league_id))
        except ImportError_:
            raise current_error from None


def import_league(url: str) -> tuple[dict, str]:
    """Detect + fetch + parse. Returns (settings_partial, notice).

    Raises ImportError_ with a user-facing message on any failure.
    """
    detected = detect_platform(url)
    if detected is None:
        raise ImportError_("Unsupported URL — paste a Fantrax league URL or an "
                           "ESPN baseball league URL (Yahoo isn't supported yet).")
    platform, league_id = detected
    scoring_notices = []
    try:
        if platform == "fantrax":
            data = _fetch_json(_FANTRAX_API, params={"leagueId": league_id, "excludePlayerInfo": "true"})
            partial = parse_fantrax(data, scoring_notices=scoring_notices, league_id=league_id)
        else:
            data = _fetch_espn(league_id)
            partial = parse_espn(data, scoring_notices=scoring_notices)
    except ImportError_:
        raise
    except Exception:
        # Third-party response shapes drift; a surprise shape must degrade to
        # the inline notice, never a 500 (htmx drops 5xx without swapping).
        raise ImportError_("Couldn't read that league's settings — enter them manually.") from None
    if not partial:
        raise ImportError_("Found the league but couldn't read its settings — enter them manually. "
                           + " ".join(scoring_notices))
    imported = ", ".join(sorted(partial.keys() - {"scoring_review"}))
    missing = sorted({"teams", "budget", "roster"} - set(partial))
    notice = f"Imported {imported} from {platform.title()}." if imported else "League found."
    if missing:
        notice += f" Couldn't read {', '.join(missing)} — kept your current values."
    if scoring_notices:
        notice += " " + " ".join(scoring_notices)
    return partial, notice
