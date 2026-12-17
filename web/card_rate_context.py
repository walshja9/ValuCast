"""Descriptive card comparisons only. Never used to build forecasts or rankings."""
from collections import defaultdict
from math import isfinite

from web.prospect_percentiles import MIN_IP, MIN_PA, PITCHER_METRICS, percentile_for

MIN_PEERS = 20
# A high location on a neutral track means more, not necessarily better.
NEUTRAL = {"avg_la", "gb_pct", "zone_pct", "max_ev"}


def _number(v):
    return type(v) in (int, float) and isfinite(v)


def _eligible(row, translated):
    role = getattr(row, "role", None)
    if not row.is_prospect or role not in ("pitcher", "hitter"):
        return None
    if translated:
        tr = row.stat_line_translated or {}
        unit, floor = ("IP", MIN_IP) if role == "pitcher" else ("PA", MIN_PA)
        n = tr.get("sample")
        if (tr.get("role") != role or tr.get("sample_unit") != unit or
                not _number(n) or n < floor or tr.get("low_sample") or not tr.get("season")):
            return None
        return (str(tr["season"]), role, "translated")
    # This section prints the single-level stat_line, even when Scout grades
    # a combined season. Do not attach combined-line percentiles here.
    context, line = row.context or {}, row.stat_line or {}
    year, level = context.get("stat_line_sample_season"), context.get("stat_line_level")
    if role == "pitcher" and year and level and _number(line.get("ip")) and line["ip"] >= MIN_IP:
        return (str(year), role, "raw", level)
    return None


def _rates(row, translated):
    if not translated:
        return {k: row.stat_line.get(k) for k in PITCHER_METRICS}
    return {s["key"]: s.get("mlb") for s in row.stat_line_translated.get("stats") or ()
            if s.get("key") in ("k_per_9", "bb_per_9", "k_bb_pct", "iso", "k_pct", "bb_pct")}


def _sorted_pools(records):
    groups = defaultdict(list)
    for record in records:
        for key, value in record.items():
            if _number(value):
                groups[key].append(value)
    return {k: sorted(v) for k, v in groups.items() if len(v) >= MIN_PEERS and min(v) != max(v)}


def _compare(pool, rates, role):
    result = {}
    for key, value in rates.items():
        if key not in pool or not _number(value):
            continue
        # Use the same tie handling and 1–99 limits as the existing card.
        pct = percentile_for(pool, key, value)
        if role == "hitter" and key in ("whiff_pct", "chase_pct"):
            pct = 100 - pct
        result[key] = {"pct": pct, "n": len(pool[key]), "neutral": key in NEUTRAL}
    return result


class CardRateContext:
    def __init__(self, index):
        samples = defaultdict(list)
        for (_, role), row in index.items():
            if role != getattr(row, "role", None):
                continue
            for translated in (False, True):
                group = _eligible(row, translated)
                if group:
                    samples[group].append(_rates(row, translated))
        self.pools = {group: _sorted_pools(records) for group, records in samples.items()}

    def for_card(self, row, translated):
        group = _eligible(row, translated)
        if group:
            return _compare(self.pools.get(group, {}), _rates(row, translated), row.role)
        return {}


def tracked_pool(records, role):
    """Only players with the specific measurement enter that metric's distribution."""
    if role == "pitcher":
        records = (r.get("overall") for r in records if isinstance(r, dict))
    keys = ("whiff_pct", "csw_pct", "chase_pct", "zone_pct", "gb_pct", "avg_ev",
            "max_ev", "hardhit_pct", "avg_la")
    return _sorted_pools({k: r.get(k) for k in keys} for r in records if isinstance(r, dict))


def tracked_context(pool, record, role):
    return _compare(pool, record or {}, role)
