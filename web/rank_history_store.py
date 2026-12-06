"""Prepare dated Scout positions for the card and share graphic, without live data calls."""
from __future__ import annotations

import json
from bisect import bisect_right
from collections.abc import Iterable
from datetime import date
from pathlib import Path

_DEFAULT_PATH = Path(__file__).parent.parent / "data" / "models" / "valucast_prospect_rank_history.json"
_VIEW_W = 240
_VIEW_H = 60
_PAD_Y = 6
_METHOD_NOTES = {
    "current_scout_positions_v1": "Updated eligibility for pitchers with older grades",
    "current_scout_positions_v2": "Updated eligibility for prospects with older grades",
}


def _date_label(iso: str, year: bool = False) -> str:
    d = date.fromisoformat(iso)
    return f"{d:%b} {d.day}" + (f", {d.year}" if year else "")


def _valid_date(value) -> bool:
    try:
        return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


class RankHistoryStore:
    """Read the small rank-only artifact once per process, including legacy snapshots."""

    def __init__(self, path: str | Path = _DEFAULT_PATH, *, withheld_ids: Iterable[int | str] = ()) -> None:
        self._path = Path(path)
        self._withheld_ids = frozenset(map(str, withheld_ids))
        self._loaded = False
        self._players = {}
        self._dates = []
        self._indices = {}
        self._starts = []
        self._methods = {}

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict) or not isinstance(raw.get("players"), dict):
            return
        dates = raw.get("archive_dates", [])
        periods = raw.get("method_periods", [])
        if not isinstance(dates, list) or not isinstance(periods, list):
            return
        if not all(_valid_date(d) for d in dates) or dates != sorted(set(dates)):
            return
        indices = {d: i for i, d in enumerate(dates)}
        for period in periods:
            if not isinstance(period, dict) or not isinstance(period.get("start"), str):
                return
            start = period["start"]
            method = period.get("method")
            if start not in indices or (self._starts and start <= self._starts[-1]):
                return
            if method is not None and not isinstance(method, str):
                return
            self._starts.append(start)
            self._methods[start] = method
        if raw.get("schema_version") == 2 and (not self._starts or self._starts[0] != dates[0]):
            return
        self._dates, self._indices, self._players = dates, indices, raw["players"]

    def trend_for(self, mlbam_id: str | int | None) -> dict:
        self._ensure_loaded()
        key = str(mlbam_id)
        record = self._players.get(key)
        if not isinstance(record, dict) or not isinstance(record.get("series"), list):
            return {}
        points = []
        for item in record["series"]:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                return {}
            day, rank = item
            if not _valid_date(day) or type(rank) is not int or rank < 1:
                return {}
            if (points and day <= points[-1][0]) or (self._indices and day not in self._indices):
                return {}
            points.append((day, rank))
        if not points:
            return {}

        first, latest = points[0][0], points[-1][0]
        newest_archive = self._dates[-1] if self._dates else latest
        start_day = date.fromisoformat(first)
        days_wide = max(1, (date.fromisoformat(newest_archive) - start_day).days)

        def x_pos(day):
            return round(_VIEW_W * (date.fromisoformat(day) - start_day).days / days_wide, 1)

        ranks = [rank for _, rank in points]
        high, low = min(ranks), max(ranks)
        scale = (_VIEW_H - 2 * _PAD_Y) / max(1, low - high)
        segments = []
        previous_period = previous_index = None
        for i, (day, rank) in enumerate(points):
            period = bisect_right(self._starts, day)
            index = self._indices.get(day, i)
            if not segments or previous_period != period or index != previous_index + 1:
                segments.append([])
            x, y = x_pos(day), round(_PAD_Y + (rank - high) * scale, 1)
            segments[-1].append((x, y))
            previous_period, previous_index = period, index
        paths = [
            {"points": " ".join(f"{x:.1f},{y:.1f}" for x, y in group),
             "dot_x": group[-1][0], "dot_y": group[-1][1]}
            for group in segments
        ]
        breaks = [
            {"x": x_pos(d), "date": _date_label(d, True),
             "description": _METHOD_NOTES.get(self._methods[d], "Scouting method changed")}
            for d in self._starts[1:] if first < d <= newest_archive
        ]
        includes_legacy = not self._starts or any(
            self._methods[self._starts[bisect_right(self._starts, day) - 1]] is None
            for day, _ in points
        )

        # An older chart may outlive a withholding decision. Date every rank,
        # including the last snapshot in the file, without calling it today's rank.
        latest_rank = points[-1][1]
        period_start = self._starts[previous_period - 1] if previous_period else first
        best_date, best_rank = min((p for p in points if p[0] >= period_start), key=lambda p: (p[1], p[0]))
        latest_label = _date_label(latest, True)
        if key in self._withheld_ids or latest < newest_archive or len(points) == 1:
            caption = f"Last recorded #{latest_rank} on {latest_label}"
        elif breaks:
            caption = f"Latest method · #{latest_rank} on {latest_label}"
        else:
            best_label = _date_label(best_date, year=best_date[:4] != latest[:4])
            caption = f"Best #{best_rank} ({best_label}) · #{latest_rank} on {latest_label}"
        labels = [f"Last recorded #{latest_rank} on {latest_label}"]
        if len(points) > 1:
            labels.insert(0, f"#{points[0][1]} on {_date_label(first, True)}")
        labels.extend(f"{b['description']} on {b['date']}" for b in breaks)
        return {
            "segments": paths, "breaks": breaks, "includes_legacy": includes_legacy,
            "observations": [{"date": day, "rank": rank} for day, rank in points],
            "view_w": _VIEW_W, "view_h": _VIEW_H,
            "best_rank": best_rank, "best_date": _date_label(best_date),
            "latest_rank": latest_rank, "latest_date": _date_label(latest),
            "caption": caption, "aria_label": ". ".join(labels) + ".", "n_points": len(points),
        }
