"""One scoring definition for manual entry, provider imports and board links."""
from dataclasses import dataclass
import math

from league_values.models import LeagueConfig, PlayerPool, PointRule, ScoringMode
from web.category_registry import (
    DYNASTY_VALUE_PRESETS, HITTING_CATEGORIES, PITCHING_CATEGORIES, POINTS_PRESETS,
    POINT_ABS_MAX, canonicalize_cats,
)
from web.config_builder import build_config


DEFAULT_POINTS = {f"{r.pool.name}:{r.stat}": r.points for r in POINTS_PRESETS["default"]}
# Only counting events present in the season projection contract are selectable.
POINT_STATS = {
    "HITTER": ("R", "HR", "RBI", "SB", "H", "1B", "2B", "3B", "BB", "SO", "CS", "TB", "HBP", "AB", "PA"),
    "PITCHER": ("IP", "K", "W", "L", "QS", "SV", "HLD", "SV_HLD", "ER", "BB", "H_ALLOWED"),
}
POINT_KEYS = tuple(f"{role}:{stat}" for role, stats in POINT_STATS.items() for stat in stats)


@dataclass(frozen=True)
class LeagueScoring:
    mode: str
    cats: tuple = ()
    pcats: tuple = ()
    points: tuple = ()

    def config(self):
        if self.mode == "categories":
            return build_config(mode=self.mode, cats=list(self.cats), pcats=list(self.pcats))
        rules = []
        for key, weight in self.points:
            role, stat = key.split(":")
            rules.append(PointRule(stat=stat, points=weight, pool=PlayerPool[role]))
        return LeagueConfig(name="Custom points", scoring_mode=ScoringMode.POINTS, point_rules=tuple(rules))

    def params(self):
        if self.mode == "categories":
            return {"league_scoring": self.mode, "cats": ",".join(self.cats), "pcats": ",".join(self.pcats)}
        return {"league_scoring": self.mode, **{f"pt_{k}": str(v) for k, v in self.points}}


def _side(values, registry):
    if not isinstance(values, (list, tuple)) or not values or len(values) > 64:
        raise ValueError("Choose at least one supported category on each side.")
    if any(not isinstance(v, str) or v not in {c.id for c in registry} for v in values):
        raise ValueError("One or more categories are unsupported for that side.")
    return tuple(canonicalize_cats(values))


def from_payload(payload):
    if not isinstance(payload, dict):
        raise ValueError("Scoring settings are missing.")
    if payload.get("mode") == "categories":
        return LeagueScoring("categories", _side(payload.get("cats"), HITTING_CATEGORIES),
                             _side(payload.get("pcats"), PITCHING_CATEGORIES))
    weights = payload.get("points")
    if payload.get("mode") != "points" or not isinstance(weights, dict):
        raise ValueError("Choose categories or enter your league's points weights.")
    if any(k not in POINT_KEYS for k in weights):
        raise ValueError("This points scoring includes an unsupported event.")
    result = []
    for key in POINT_KEYS:
        raw = weights.get(key)
        if key not in weights or raw == "":
            continue
        try:
            if isinstance(raw, bool):
                raise ValueError
            weight = float(raw)
            if not math.isfinite(weight) or abs(weight) > POINT_ABS_MAX:
                raise ValueError
        except (ValueError, TypeError, OverflowError):
            raise ValueError(f"Enter a finite weight between −100 and 100 for {key}.") from None
        if weight:
            result.append((key, weight))
    if not result:
        raise ValueError("Enter at least one nonzero points weight.")
    return LeagueScoring("points", points=tuple(result))


def from_form(args):
    if len(args.getlist("league_scoring")) != 1:
        raise ValueError("Choose one scoring mode.")
    mode = args.get("league_scoring")
    if mode == "categories":
        return from_payload({
            "mode": mode,
            **{k: [v.strip() for group in args.getlist(k) for v in group.split(",") if v.strip()]
               for k in ("cats", "pcats")},
        })
    weights = {}
    for key in args:
        if key.startswith("pt_"):
            values = args.getlist(key)
            if len(values) != 1:
                raise ValueError("Each points event needs a single weight.")
            weights[key[3:]] = values[0]
    return from_payload({"mode": mode, "points": weights})


def from_preset(key):
    if key not in DYNASTY_VALUE_PRESETS:
        raise ValueError("Choose an available scoring format.")
    payload = DYNASTY_VALUE_PRESETS[key]
    return from_payload({"mode": "points", "points": DEFAULT_POINTS} if key == "points" else payload)


def matching_preset(scoring, available):
    return next((key for key in available if from_preset(key) == scoring), None)


def point_fields(scoring):
    weights = dict(scoring.points) if scoring.mode == "points" else DEFAULT_POINTS
    return [{"key": key, "role": key.split(":")[0], "stat": key.split(":")[1],
             "value": weights.get(key, "")} for key in POINT_KEYS]
