"""Private aggregate report. Run python -m web.traffic_report --days 7 on the host."""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3


def _stamp(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def report(path, days=7, now=None):
    """Use complete UTC minutes only. No new database, writes or visitor output."""
    if not 1 <= days <= 90:
        raise ValueError("Expected 1–90 days")
    end = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(second=0, microsecond=0)
    start = end - timedelta(days=days)
    args = dict(start=_stamp(start), end=_stamp(end),
                cohort_start=_stamp(start - timedelta(days=7)),
                cohort_end=_stamp(end - timedelta(days=7)))
    with closing(sqlite3.connect(Path(path).resolve(strict=True).as_uri() + "?mode=ro",
                                 uri=True, timeout=1)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("BEGIN")
        have_monitor = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='traffic_tags'"
        ).fetchone()
        tags = ("SELECT * FROM traffic_tags" if have_monitor else
                "SELECT NULL event_id, NULL signal, NULL over_limit WHERE 0")
        base = f"""
        WITH marks AS ({tags}), records AS (
          SELECT e.ts, e.vid, e.kind, e.metric, m.event_id IS NOT NULL tagged,
                 coalesce(m.signal='unflagged' AND m.over_limit=0,0) clear
          FROM events e LEFT JOIN marks m ON m.event_id=e.id
          WHERE e.vid IS NOT NULL AND e.ts<:end
        ), first_seen AS (
          SELECT vid, min(ts) first_view FROM records WHERE kind='pageview' GROUP BY vid
        )"""
        # The three groups partition IDs. Do not count an ordinary first view
        # as clean when it was followed by an observed burst on the same ID.
        grouped = base + """
        , activity AS (
          SELECT vid, min(tagged) complete, min(clear) unflagged,
                 max(tagged AND NOT clear) flagged, max(kind IN ('click','engagement')) clicked,
                 count(*) FILTER (WHERE kind='pageview') views,
                 count(DISTINCT date(ts)) FILTER (WHERE kind='pageview') dates,
                 max(strftime('%s',ts)) FILTER (WHERE kind='pageview') -
                 min(strftime('%s',ts)) FILTER (WHERE kind='pageview') span
          FROM records WHERE ts>=:start GROUP BY vid
        ), groups AS (
          SELECT *, CASE WHEN flagged THEN 'flagged'
                         WHEN complete AND unflagged THEN 'unflagged'
                         ELSE 'unclassified' END bucket
          FROM activity JOIN first_seen USING(vid) WHERE views>0
        )
        """
        actions = [dict(row) for row in db.execute(grouped + """
        SELECT metric, count(*) events, count(DISTINCT r.vid) ids
        FROM records r JOIN groups g USING(vid)
        WHERE g.bucket='unflagged' AND r.ts>=:start AND r.kind IN ('engagement','click')
        GROUP BY metric ORDER BY ids DESC, metric
        """, args)]
        audience = db.execute(grouped + """
        SELECT bucket, count(*) ids, sum(views) views, sum(views=1) one_view,
               sum(first_view<:start) seen_before_window,
               sum(dates>=2) multiple_utc_dates, sum(span>=86400) span_at_least_24h,
               sum(clicked) with_action, sum(clicked OR span>=60) engaged
        FROM groups GROUP BY bucket
        """, args)
        groups = {}
        for row in audience:
            item = dict(row)
            name = item.pop("bucket")
            groups[name] = item
        total = {k: sum(v[k] for v in groups.values()) for k in
                 ("ids", "views", "one_view", "seen_before_window", "multiple_utc_dates",
                  "span_at_least_24h", "with_action", "engaged")}
        # Fix eligibility at the first visit. Later flags may disqualify a
        # return but never shrink the denominator after seeing the result.
        cohort = dict(db.execute(base + """
        , eligible AS (
          SELECT f.vid, f.first_view, min(r.clear) clear_start
          FROM first_seen f JOIN records r ON r.vid=f.vid AND r.ts=f.first_view
          WHERE f.first_view>=:cohort_start AND f.first_view<:cohort_end
            AND r.kind='pageview' GROUP BY f.vid
        ), followup AS (
          SELECT e.vid, e.clear_start, max(r.clear) clear_return, count(r.vid)>0 came_back
          FROM eligible e LEFT JOIN records r ON r.vid=e.vid AND r.kind='pageview'
            AND r.ts>=strftime('%Y-%m-%dT%H:%M:%SZ',e.first_view,'+1 day')
            AND r.ts<=strftime('%Y-%m-%dT%H:%M:%SZ',e.first_view,'+7 days')
          GROUP BY e.vid
        )
        SELECT count(*) first_seen, coalesce(sum(came_back),0) returned,
               coalesce(sum(clear_start),0) unflagged_first_seen,
               coalesce(sum(clear_start AND clear_return),0) unflagged_returned
        FROM followup""", args).fetchone())
        counts = []
        coverage = {}
        if have_monitor:
            coverage = dict(db.execute("""
                SELECT min(minute) first_minute, max(minute) last_minute,
                       count(DISTINCT minute) active_minutes
                FROM traffic_counts WHERE minute>=? AND minute<?
            """, (args["start"][:16], args["end"][:16])).fetchone())
            counts = [dict(row) for row in db.execute("""
                SELECT surface, signal, sum(hits) requests,
                       sum(over_limit*hits) would_limit
                FROM traffic_counts WHERE minute>=? AND minute<?
                GROUP BY surface,signal ORDER BY surface,signal
            """, (args["start"][:16], args["end"][:16]))]
        sweeps = []
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                      "AND name='card_sweep_counts'").fetchone():
            sweeps = [dict(row) for row in db.execute("""
                SELECT signal, decision, sum(hits) requests, min(minute) first_minute,
                       max(minute) last_minute
                FROM card_sweep_counts WHERE minute>=? AND minute<?
                GROUP BY signal,decision ORDER BY signal,decision
            """, (args["start"][:16], args["end"][:16]))]
        return {**args, "card_sweeps": sweeps, "end_exclusive": True, "audience": total, "breakdown": groups, "unflagged_actions": actions,
                "first_visit_return_24h_to_7d": cohort, "requests": counts,
                "coverage": coverage, "observations_present": bool(counts)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--db", default=os.environ.get("VALUCAST_ANALYTICS_DB"))
    options = parser.parse_args()
    if not options.db:
        parser.error("Specify --db or set VALUCAST_ANALYTICS_DB")
    print(json.dumps(report(options.db, options.days), indent=2))
