"""Server-rendered sparkline geometry for dynasty value history.

Pure function: feed pairs in, SVG polyline geometry out. Rendering lives in
partials/_value_spark.html — no JS, so it works inside htmx-swapped card
partials and in non-JS contexts.
"""
from __future__ import annotations

W, H, PAD = 280, 56, 4


def chart_value_history(row, preset=None):
    # The snapshot archives the standard dynasty value. A current score for a
    # different preset contains no evidence of how that score moved over time.
    if preset not in (None, "5x5"):
        return ()
    history = getattr(row, "chart_value_history", None)
    return history if history is not None else getattr(row, "value_history", None)


def movement_value_history(row):
    """Use the chart method mask for MLB signals; keep prospect history unchanged."""
    if getattr(row, "is_prospect", True):
        return getattr(row, "value_history", None)
    return chart_value_history(row)


def price_histories(editions):
    """Comparable published values by dynasty role ID and scoring format."""
    histories = {}
    previous_day = ""
    previous_method = None
    for day, pricing_rank_method, side, rows in editions:
        if day < previous_day:
            raise ValueError("Price editions must be in publication order")
        current = {}
        for row in rows:
            comparable = row["player_type"] == "mlb" or pricing_rank_method == previous_method
            for fmt, pair in row["prices"].items():
                price = pair[side]
                if price is None:
                    continue
                key = row["id"], fmt
                if key in current:
                    raise ValueError(f"Duplicate published price for {key} on {day}")
                past = histories.get(key, []) if comparable else []
                if past and past[-1][0] == day:
                    past.pop()
                past.append((day, price["value"]))
                current[key] = past
        histories = current
        previous_method, previous_day = pricing_rank_method, day
    return histories


def build_spark(value_history, width: int = W, height: int = H, window_days: int | None = None, *, precision=1):
    """value_history: ((date, value), ...) chronological. None when < 2 pts.

    window_days trims to the last N calendar days of the (already epoch-masked)
    history. The label always renders the ACTUAL span, so a 30d request against
    13d of records honestly reads "over 13d" instead of faking a month."""
    pts = [(d, float(v)) for d, v in (value_history or ()) if d]
    if window_days and pts:
        last = pts[-1][0]
        pts = [p for p in pts if _calendar_days(p[0], last) <= window_days]
    if len(pts) < 2:
        return None
    # Match the displayed price precision so a rounded-away move cannot draw a breakout.
    values = [round(v, precision) for _, v in pts]
    lo, hi = min(values), max(values)
    span = max(hi - lo, 1.0)
    visual_lo = (lo + hi - span) / 2
    step = (width - 2 * PAD) / (len(pts) - 1)
    coords = [
        (round(PAD + i * step, 1),
         round(height - PAD - ((v - visual_lo) / span) * (height - 2 * PAD), 1))
        for i, v in enumerate(values)
    ]
    delta = round(values[-1] - values[0], precision)
    baseline = round(height - PAD, 1)
    # Closed path under the line -> gradient area fill for the Form Curve panel.
    area = (
        f"M{coords[0][0]},{coords[0][1]} "
        + " ".join(f"L{x},{y}" for x, y in coords[1:])
        + f" L{coords[-1][0]},{baseline} L{coords[0][0]},{baseline} Z"
    )
    return {
        "observed_days": len({day for day, _ in pts}),
        "points": " ".join(f"{x},{y}" for x, y in coords),
        "area": area,
        "last_x": coords[-1][0], "last_y": coords[-1][1],
        "start_y": coords[0][1],          # "started here" reference line
        "width": width, "height": height,
        "first_date": pts[0][0], "last_date": pts[-1][0],
        "min": lo, "max": hi,
        "last_value": values[-1],
        # Calendar span, not point count — the card renders this as "over Nd" and
        # archive gaps made the two numbers diverge.
        "window_days": _calendar_days(pts[0][0], pts[-1][0]) or len(pts),
        "delta": delta,
        "direction": "up" if delta > 0 else ("down" if delta < 0 else "flat"),
    }

def _calendar_days(first: str, last: str) -> int:
    from datetime import date
    try:
        return max(0, (date.fromisoformat(str(last)) - date.fromisoformat(str(first))).days)
    except (TypeError, ValueError):
        return 0
