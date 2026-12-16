"""Read-only, role- and league-specific tracking for prospect cards."""
from collections import Counter, defaultdict
from threading import RLock
from hashlib import sha256
from pathlib import Path
import json

from web.aaa_statcast_store import AaaStatcastStore, _fmt, _other_usage, _PITCH_TYPE_LABELS
from web.card_rate_context import _sorted_pools, MIN_PEERS, NEUTRAL
from web.prospect_percentiles import percentile_for

_LEVELS = {"AAA": "Triple-A", "AA": "Double-A", "A+": "High-A",
           "A": "Single-A · Florida State League", "CAL": "Single-A · California League",
           "CAR": "Single-A · Carolina League", "DSL": "Dominican Summer League",
           "FCL": "Florida Complex League", "ACL": "Arizona Complex League"}
_LABELS = {"chase_pct": "Chase%", "hardhit_pct": "Hard-hit%", "avg_ev": "Avg EV",
           "max_ev": "Max EV", "avg_la": "Launch angle", "whiff_pct": "Whiff%",
           "csw_pct": "CSW%", "zone_pct": "Zone%", "gb_pct": "GB%"}
_FLOORS = {"pitcher": 200, "hitter": 100}


class LevelTracking:
    def __init__(self, path, season):
        self.path = Path(path) if path else None
        self.season = season
        self._shape_format = AaaStatcastStore()

        self._lock = RLock()
        self._stamp = None
        self._last = ({}, {})

    @property
    def snapshot(self):
        if not self.path:
            return self._last
        with self._lock:
            for path in (self.path, self.path.with_suffix(".previous.json")):
                try:
                    stat = path.stat()
                    stamp = (path, stat.st_ino, stat.st_mtime_ns, stat.st_size)
                    if stamp == self._stamp:
                        return self._last
                    if self._stamp and path != self.path:
                        return self._last
                    data = json.loads(path.read_bytes())
                    if data["season"] != self.season or not (data["pitcher"] or data["hitter"]):
                        continue
                    checksum = data.pop("sha256")
                    payload = json.dumps(data, allow_nan=False, separators=(",", ":")).encode()
                    if sha256(payload).hexdigest() != checksum:
                        continue
                    records = defaultdict(list)
                    for role, floor in _FLOORS.items():
                        for samples in data[role].values():
                            for level, sample in samples.items():
                                if level in _LEVELS and sample["n"] >= floor:
                                    records[role, level].append(sample["values"])
                    # Retain counts even for metrics without enough peers to rank.
                    self._last = data, {
                        key: (_sorted_pools(rows), Counter(k for row in rows for k in row))
                        for key, rows in records.items()
                    }
                    self._stamp = stamp
                    return self._last
                except (OSError, ValueError, TypeError, KeyError, AttributeError):
                    pass

            return self._last

    def for_card(self, pid, role):
        data, pools = self.snapshot
        uid = str(pid)
        if not data:
            return []
        if not role:
            candidates = [r for r in _FLOORS if uid in data[r]]
            if len(candidates) != 1:
                return []
            role = candidates[0]
        if role not in _FLOORS:
            return []
        samples = data[role].get(uid, {})
        result = []
        for level, name in _LEVELS.items():
            if level not in samples:
                continue
            s = samples[level]
            floor = _FLOORS[role]
            pool, counts = pools.get((role, level), ({}, {}))
            if s["n"] < floor:
                pool = {}
            peers, rows = {}, []
            for key, label in _LABELS.items():
                if key not in s["values"]:
                    continue
                value = s["values"][key]
                pct = percentile_for(pool, key, value)
                if pct is not None:
                    if ((role == "hitter" and key in {"chase_pct", "whiff_pct"}) or
                            (role == "pitcher" and key in {"avg_ev", "hardhit_pct"})):
                        pct = 100 - pct
                    peers[key] = {"pct": pct, "n": len(pool[key]), "neutral": key in NEUTRAL}
                row = dict(key=key, label=label, value=_fmt(key, value))
                if key == "chase_pct":
                    row["opportunities"] = f"{s['chase']:,} swings / {s['outside']:,} out-of-zone pitches"
                if key == "hardhit_pct":
                    row["opportunities"] = f"{s['hard']:,} of {s['ev_n']:,} tracked batted balls at 95+ mph"
                rows.append(row)
            shape = self._shape_format._pitch_type_cards(s["shape"]) if s["shape"] else []
            splits = [dict(name=_PITCH_TYPE_LABELS.get(pt, pt), count=c, total=t, rate=f"{100*c/t:.1f}%")
                      for pt, c, t in sorted(s["by_type"], key=lambda line: -line[2])]
            result.append(dict(s, role=role, name=name, level=level, floor=floor, rows=rows,
                               peer_counts=counts, min_peers=MIN_PEERS, peers=peers, season=self.season, checked=data.get("checked_at"), pitch_types=shape, splits=splits,
                               other_usage=_other_usage(s["n"], shape)))
        if "A-est" in samples and "A" not in samples and role == "pitcher":
            s = samples["A-est"]
            result.append(dict(s, level="A-est", season=self.season,
                               rate=f"{100*s['chase']/s['outside']:.1f}%"))
        # Use the same measured sample on the summary card and the Standard PNG.
        # Prefer complete samples, then use the existing highest-level-first order.
        main = max((r for r in result if r["level"] != "A-est"),
                   key=lambda r: sum(m in r["values"] for m in ("chase_pct", "hardhit_pct")),
                   default=None)
        if main and {"chase_pct", "hardhit_pct"}.intersection(main["values"]):
            main["primary"] = True
        return result
