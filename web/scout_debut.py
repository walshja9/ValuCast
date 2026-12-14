"""Shared verified debut and regular-season evidence for Scout cards and reports."""
from datetime import date
from functools import lru_cache
import json
import math
from pathlib import Path

HISTORY = Path(__file__).resolve().parents[1] / "data" / "mlb"


def _number(value):
    return type(value) in (float, int) and math.isfinite(value) and value >= 0


def _index(pairs):
    """Withhold ambiguous season totals rather than choosing a stint or double counting."""
    found = {}
    for key, stats in pairs:
        found[key] = stats if key not in found or stats == found[key] else None
    return found


@lru_cache(maxsize=4)
def _historical(path, stamp, side):
    try:
        payload = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return {}
    if (not isinstance(payload, dict) or payload.get("source") != f"mlb_statsapi_season_{side}"
            or not isinstance(payload.get("rows"), list)):
        return {}
    return _index(
        ((str(r["id"]), r["season"]), {k.upper(): v for k, v in r.items()})
        for r in payload["rows"] if isinstance(r, dict) and r.get("id") and type(r.get("season")) is int
    )


@lru_cache(maxsize=2)
def _season_actuals(store, as_of, year):
    def rows():
        for player in store.get_all():
            meta = player.metadata or {}
            stats = meta.get("stats_actual")
            if not isinstance(stats, dict) or not stats or not meta.get("mlbam_id"):
                continue
            pool = player.pool.value
            role = "hitter" if pool == "hitter" else "pitcher" if pool in ("starter", "reliever", "pitcher") else None
            if role:
                yield (str(meta["mlbam_id"]), role), stats
    return _index(rows())


def stat_line(stats, role):
    if not stats or role not in ("hitter", "pitcher"):
        return []
    hitter = role == "hitter"
    volume = stats.get("PA" if hitter else "IP")
    if not _number(volume):
        return []
    games = stats.get("G")
    played = _number(games) and games > 0 and float(games).is_integer()
    if not volume and not played:
        return []
    parts = [f"{int(games)} G"] if played else []
    if hitter:
        if not float(volume).is_integer():
            return []
        parts.append(f"{int(volume)} PA")
        if not volume:
            return parts
        rates = ("AVG", "OBP", "SLG")
        if all(_number(stats.get(k)) for k in rates):
            parts.append("/".join(f"{stats[k]:.3f}".removeprefix("0") for k in rates))
        elif _number(stats.get("AVG")):
            parts.append(f"{stats['AVG']:.3f} AVG".removeprefix("0"))
        counts = ("HR", "SB")
    else:
        outs = round(3 * volume)
        if abs(outs - 3 * volume) > .001:
            return []
        starts = stats.get("GS")
        if played and _number(starts) and 0 < starts <= games and float(starts).is_integer():
            parts.append(f"{int(starts)} GS")
        parts.append(f"{outs // 3}{('', '⅓', '⅔')[outs % 3]} IP")
        counts = ("K", "BB")
    for k in counts:
        if _number(stats.get(k)) and float(stats[k]).is_integer():
            parts.append(f"{int(stats[k])} {k}")
    if not hitter and volume:
        for k in ("ERA", "WHIP"):
            if _number(stats.get(k)):
                parts.append(f"{stats[k]:.2f} {k}")
    return parts


def debut_note(pid, role, year, appearance, store, current):
    """A debut is a player fact. Each stat line is specific to the displayed role."""
    if not appearance or type(year) is not int or role not in ("hitter", "pitcher"):
        return None
    try:
        debut = date.fromisoformat(appearance["mlb_debut_date"])
    except (KeyError, TypeError, ValueError):
        return None
    if debut.year > year:
        return None
    pid = str(pid)
    lines = []
    if debut.year < current:
        side = "hitting" if role == "hitter" else "pitching"
        path = HISTORY / f"mlb_history_{side}_seasons.json"
        try:
            history = _historical(path, path.stat().st_mtime_ns, side)
        except OSError:
            history = {}
        for season in range(debut.year, min(current, year + 1)):
            parts = stat_line(history.get((pid, season)), role)
            if parts:
                lines.append((season, parts))
    if (current == year and store is not None and
            store.target_season == current + int(store.projection_phase == "preseason_full_season")):
        stats = _season_actuals(store, store.as_of, current).get((pid, role))
        parts = stat_line(stats, role)
        if parts:
            lines.append((year, parts))
    return {"date": debut.isoformat(), "label": f"{debut:%b} {debut.day}, {debut.year}", "lines": lines}
