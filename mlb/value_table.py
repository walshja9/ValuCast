"""V9 history table of expected auction dollars over ten seasons.

Role (H, SP, RP), seasonal age on June 30, and projected season dollars
select yearly values in the fixed dynasty league shape. Season 0 is read
from the table; seasons below replacement or not played count as zero.
Lookups interpolate dollars, clamp ages, and discount yearly values at 0.72.
"""

import bisect
import hashlib
import json
import math
from numbers import Real
from pathlib import Path
from types import MappingProxyType


ROOT = Path(__file__).resolve().parents[1]
VALUE_TABLE_PATH = ROOT / "data" / "models" / "valucast_mlb_value_table_v9.json"
VALUE_TABLE_SHA256 = "a8251ecfbc9190ebaf0c3039f1d321ae71c38379bd8afd7a4e4024f54c40660d"
ROLES = ("H", "SP", "RP")
AGES = tuple(range(20, 43))
KNOTS = (
    -15, -10, -8, -6, -5, -4, -3, -2, -1, 0, 1, 2, 3,
    5, 7, 10, 13, 16, 20, 25, 30, 35, 40, 50, 60,
)
HORIZON_YEARS = 10
PRESETS = ("5x5", "obp", "6x6", "sv_hld", "7x7", "7x7_ops", "points")
LOSSES_SVHLD_PRESET = "7x7_losses_svhld"
PRESET_CURVE_ALIASES = MappingProxyType({
    LOSSES_SVHLD_PRESET: "7x7_ops",
    "5x5_obp_qs": "obp",
    "6x6_ops_qs": "6x6",
    "7x7_hits_ops": "7x7",
})
EXPECTED_LEAGUE = {
    "teams": 15,
    "budget": 260,
    "hitters": 228,
    "pitchers": 147,
    "position_slots": {"C": 15, "1B": 15, "2B": 15, "3B": 15, "SS": 15, "OF": 75},
    "hitter_share": 0.67,
}
EXPECTED_DISCOUNT = 0.72
EXPECTED_ORDER_WEIGHT = 0.1

_CACHE: dict[str, dict] = {}


def table_sha256(artifact: dict) -> str:
    grid = {"ages": artifact["ages"], "knots": artifact["knots"], "values": artifact["values"]}
    return hashlib.sha256(json.dumps(grid).encode("utf-8")).hexdigest()


def check_table(artifact: dict) -> None:
    """Reject malformed grids and nonfinite or out-of-range yearly values."""
    if not isinstance(artifact, dict):
        raise ValueError("Value table must be an object")
    if artifact.get("ages") != list(AGES):
        raise ValueError("Value table ages must be the shared grid 20..42")
    if artifact.get("knots") != list(KNOTS):
        raise ValueError("Value table knots must be the shared dollar grid")
    values = artifact.get("values")
    if not isinstance(values, dict):
        raise ValueError("Value table values must contain every role")
    for role in ROLES:
        by_age = values.get(role)
        if not isinstance(by_age, dict):
            raise ValueError(f"Value table is missing role {role}")
        for age in AGES:
            rows = by_age.get(str(age))
            if not isinstance(rows, list) or len(rows) != len(KNOTS):
                raise ValueError(f"Value table {role}/{age} must have {len(KNOTS)} rows")
            for k, row in enumerate(rows):
                if not isinstance(row, list) or len(row) != HORIZON_YEARS:
                    raise ValueError(
                        f"Value table {role}/{age}/{KNOTS[k]} must have {HORIZON_YEARS} values"
                    )
                for value in row:
                    if (
                        isinstance(value, bool)
                        or not isinstance(value, Real)
                        or not 0 <= value < 200
                        or not math.isfinite(value)
                    ):
                        raise ValueError(
                            f"Value table {role}/{age}/{KNOTS[k]} values must be finite real numbers in [0, 200)"
                        )


def shape_gates(artifact: dict) -> dict:
    """Check dollar monotonicity and one age peak using the reference tolerances."""
    g1, g2 = [], []
    for r in ROLES:
        tot = {a: [total(x) for x in artifact["values"][r][str(a)]] for a in AGES}
        for a in AGES:
            for k in range(len(KNOTS) - 1):
                if tot[a][k + 1] < tot[a][k] - 0.25:
                    g1.append([r, a, KNOTS[k], round(tot[a][k], 2), round(tot[a][k + 1], 2)])
        for k, d in enumerate(KNOTS):
            if d < -5:
                continue
            prof = [tot[a][k] for a in AGES]
            peak = max(range(len(prof)), key=prof.__getitem__)
            tol = max(1.0, 0.03 * prof[peak])
            for i in range(len(prof) - 1):
                step = prof[i + 1] - prof[i]
                if (i < peak and step < -tol) or (i >= peak and step > tol):
                    g2.append([r, d, AGES[i], round(prof[i], 2), round(prof[i + 1], 2)])
    return {
        "g1_rises_with_dollars": not g1,
        "g1_violations": len(g1),
        "g1_examples": g1[:5],
        "g2_one_peak_in_age": not g2,
        "g2_violations": len(g2),
        "g2_examples": g2[:5],
    }


def load_value_table(path: Path | str = VALUE_TABLE_PATH) -> dict:
    """Load the sealed V9 table, failing on any format, shape, or identity error."""
    path = Path(path)
    try:
        artifact = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot load value table {path}: {exc}") from exc
    check_table(artifact)
    gates = shape_gates(artifact)
    if not gates["g1_rises_with_dollars"] or not gates["g2_one_peak_in_age"]:
        raise ValueError(
            "Value table shape gates failed: "
            f"g1_violations={gates['g1_violations']}, g2_violations={gates['g2_violations']}"
        )

    display_knots = artifact.get("display_knots")
    if not isinstance(display_knots, dict):
        raise ValueError("Value table display_knots must contain every preset")
    for preset in PRESETS:
        pairs = display_knots.get(preset)
        if not isinstance(pairs, list) or len(pairs) < 2:
            raise ValueError(f"Value table display_knots for {preset} must have at least two pairs")
        previous_x = None
        for pair in pairs:
            if not isinstance(pair, list) or len(pair) != 2:
                raise ValueError(f"Value table display_knots for {preset} must contain [x, y] pairs")
            try:
                finite = all(
                    isinstance(v, Real) and not isinstance(v, bool) and math.isfinite(v)
                    for v in pair
                )
            except OverflowError:
                finite = False
            if not finite:
                raise ValueError(f"Value table display_knots for {preset} must be finite numbers")
            x, y = pair
            if previous_x is not None and x <= previous_x:
                raise ValueError(f"Value table display_knots for {preset} x must be strictly increasing")
            if not 0 <= y <= 100:
                raise ValueError(f"Value table display_knots for {preset} y must be in [0, 100]")
            previous_x = x

    if artifact.get("league") != EXPECTED_LEAGUE:
        raise ValueError("Value table league must equal EXPECTED_LEAGUE")
    if artifact.get("discount") != EXPECTED_DISCOUNT:
        raise ValueError("Value table discount must equal EXPECTED_DISCOUNT")
    if artifact.get("order_weight") != EXPECTED_ORDER_WEIGHT:
        raise ValueError("Value table order_weight must equal EXPECTED_ORDER_WEIGHT")
    if table_sha256(artifact) != VALUE_TABLE_SHA256:
        raise ValueError("Value table hash mismatch")
    return artifact


def predict(artifact, role, age, dollars) -> list[float]:
    """Return expected dollars in each of the next ten seasons."""
    if role not in ROLES:
        raise ValueError(f"Unknown value table role: {role}")
    ages, knots = artifact["ages"], artifact["knots"]
    rows = artifact["values"][role][str(max(ages[0], min(ages[-1], int(age))))]
    if dollars <= knots[0]:
        return rows[0]
    if dollars >= knots[-1]:
        return rows[-1]
    i = bisect.bisect_right(knots, dollars) - 1
    w = (dollars - knots[i]) / (knots[i + 1] - knots[i])
    return [x + w * (y - x) for x, y in zip(rows[i], rows[i + 1])]


def total(yearly, discount=EXPECTED_DISCOUNT) -> float:
    return sum(discount ** j * v for j, v in enumerate(yearly))


def table_value(artifact, role, seasonal_age, dollars) -> float:
    if seasonal_age is None:
        return max(0.0, dollars)
    return total(predict(artifact, role, seasonal_age, dollars), artifact["discount"])


def order_value(T, dollars, weight) -> float:
    return T + weight * min(0.0, dollars)


def curve(knots, x) -> float:
    """Interpolate scores, staying flat left and extending the capped last slope right."""
    if x <= knots[0][0]:
        return knots[0][1]
    for (x0, y0), (x1, y1) in zip(knots, knots[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    (x0, y0), (x1, y1) = knots[-2], knots[-1]
    return max(0.0, min(100.0, y1 + (y1 - y0) / (x1 - x0) * (x - x1)))


def score(artifact, preset_id, order) -> float:
    # Each additional format prices its own seasons and uses its reviewed reference curve.
    preset_id = PRESET_CURVE_ALIASES.get(preset_id, preset_id)
    if preset_id not in PRESETS:
        raise ValueError(f"Unknown value table preset: {preset_id}")
    return round(curve(artifact["display_knots"][preset_id], order), 2)


def cached_value_table(path: Path | str = VALUE_TABLE_PATH) -> dict:
    key = str(Path(path).resolve())
    if key not in _CACHE:
        _CACHE[key] = load_value_table(key)
    return _CACHE[key]
