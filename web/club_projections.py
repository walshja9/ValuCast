"""Display-only 2027 club snapshot. Never passed to a valuation engine."""
from __future__ import annotations

import hashlib
import json
import logging
import math
from dataclasses import replace
from copy import deepcopy
from functools import lru_cache
from pathlib import Path

from league_values.models import PlayerPool, PlayerProjection


APPROVED_WORKLOADS = "5e8e3d154fac2127d373035e84940ad2e53ea9c786b2ec7a8c1858dd45b7f96b"


def apply_workloads(lines, source):
    """Build one display index. Never modify the underlying projection or pricing objects."""
    if not source:
        return lines
    log = logging.getLogger(__name__)
    try:
        path = Path(source).resolve()
        if path.is_relative_to(Path(__file__).resolve().parents[1]):
            raise ValueError("Use an external H+P workload file")
        updates = json.loads(path.read_bytes())
        raw = json.dumps(updates, ensure_ascii=False, sort_keys=True, allow_nan=False,
                         separators=(",", ":")).encode()
        if hashlib.sha256(raw).hexdigest() != APPROVED_WORKLOADS:
            raise ValueError("Unapproved H+P workload edition")
    except (OSError, ValueError, TypeError, OverflowError, RecursionError):
        log.warning("Supplemental H+P workloads unavailable. Using standard H+P.", exc_info=True)
        return lines

    result = lines.copy()
    for key, entry in updates.items():
        identity = f"mlbam_{key[1:]}_{key[0].upper()}"
        original = lines.get(identity)
        # A newer club role wins. Never create a player missing from the base feed.
        if original is None or original.metadata.get("chart_source"):
            continue
        try:
            stats = entry["stats"]
            if (original.id != identity or entry["id"] != identity
                    or str(original.metadata.get("mlbam_id")) != key[1:]
                    or (original.pool == PlayerPool.HITTER) != (key[0] == "h")
                    or original.metadata.get("as_of_season") != 2027
                    or original.stats != entry["old"] or stats.keys() != original.stats.keys()
                    or not all(type(v) in (float, int) and math.isfinite(v) for v in stats.values())
                    or stats["PA" if key[0] == "h" else "IP"] <= 0):
                raise ValueError("H+P baseline changed")
            result[identity] = replace(original, stats=stats.copy(), metadata={
                **original.metadata, "chart_source": "history", "chart_conditional": True,
                "hp_workload": entry["work"]["role"], "history_note": entry["reason"],
                "role_split": entry.get("role_split"),
            })
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
            log.warning("Keeping current H+P for %s. Conditional input mismatch.", identity)
    return result


@lru_cache(maxsize=1)
def snapshot():
    """Read the rounded public lines once. Keep the two sides of a two-way player distinct."""
    clubs = json.loads(Path(__file__).with_name("club_projections_2027.json").read_bytes())
    projections = {}
    for code, club in clubs.items():
        for pid, player in club["players"].items():
            for side in ("H", "P"):
                if side not in player:
                    continue
                row = player[side]
                key = f"mlbam_{pid}_{side}"
                if key in projections or (row["pool"] == "hitter") != (side == "H"):
                    raise ValueError(f"Invalid or duplicate projection for {key}")
                projections[key] = PlayerProjection(
                    id=key, name=player["name"], pool=PlayerPool(row["pool"]),
                    positions=tuple(player["positions"]), stats=row["hp"],
                    metadata={"mlbam_id": pid, "team": code, "chart_source": row["source"],
                              "chart_conditional": row["conditional"], "hp_workload": row["role"]},
                )
    return clubs, projections


APPROVED_CALLUPS = "457b18d5bb9affa85378734ec813bcd0753cc9eccaa35a87bdf9f99ed893dda5"


def add_callup_scenarios(lines, source):
    """Optional 2027 display scenarios. Any existing player-role projection takes priority."""
    if not source:
        return lines
    try:
        path = Path(source).resolve()
        if path.is_relative_to(Path(__file__).resolve().parents[1]):
            raise ValueError("Keep conditional scenarios outside the checkout")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != APPROVED_CALLUPS:
            raise ValueError("Unapproved call-up scenario edition")
        result = lines.copy()
        for identity, row in json.loads(raw).items():
            if identity in lines:
                continue
            if not isinstance(row["note"], str) or not row["note"].strip():
                raise ValueError("Missing call-up scenario explanation")
            _, pid, side = identity.split("_")
            pool = PlayerPool(row["pool"])
            if (pool == PlayerPool.HITTER) != (side == "H"):
                raise ValueError("Call-up role mismatch")
            result[identity] = PlayerProjection(
                id=identity, name=row["name"], pool=pool,
                positions=tuple(row["positions"]), stats=row["stats"],
                metadata={"mlbam_id": pid, "as_of_season": 2027, "chart_source": "callup",
                          "chart_conditional": True, "callup_note": row["note"]},
            )
        return result
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        logging.getLogger(__name__).warning("Call-up estimates unavailable", exc_info=True)
        return lines


def stats_source(line):
    if line is None:
        return "Unavailable"
    if line.metadata.get("chart_source") == "callup":
        return "ValuCast H+P · Call-up scenario"
    return "ValuCast H+P"


def display_note(line):
    if line is None:
        return "", ""
    source = line.metadata.get("chart_source")
    if source == "callup":
        return "Call-up scenario", line.metadata["callup_note"]
    if source == "history":
        return "Conditional · Recent usage", line.metadata["history_note"]
    if not source:
        return "Earlier preseason", "Earlier H+P estimate. This player is outside the 30 club depth charts."
    labels = []
    notes = []
    if source == "prior":
        labels.append("Model baseline")
        notes.append("No recent MLB or affiliated minor league sample. H+P uses a baseline for " +
                     ("his age." if line.pool == PlayerPool.HITTER else "his pitching role."))
    elif source == "partial":
        labels.append("MiLB only")
        notes.append("H+P translates his minor league performance to the majors.")
    if line.metadata.get("chart_conditional"):
        labels.append("Conditional")
        notes.append("This workload assumes he is available in the listed role.")
    return " · ".join(labels), " ".join(notes)


def club_view(code, lookup, card_url):
    """Only expose the chosen club and the displayed fields from matching Steamer lines."""
    club = deepcopy(snapshot()[0][code])
    for pid, player in club["players"].items():
        for side, role in (("H", "hitter"), ("P", "pitcher")):
            if side not in player:
                continue
            line = player[side]
            match = lookup(pid, role)
            if match is not None:
                line["href"] = card_url(match.id)
                fields = ("PA R HR RBI SB AVG OBP SLG OPS" if side == "H" else
                          "G GS IP W K BB QS SV HLD ERA WHIP K_9")
                # Use the same rounding as the card, including exact half-inning decimals.
                digits = {"IP": 1, "PA": 1, "AVG": 3, "OBP": 3, "SLG": 3, "OPS": 3,
                          "ERA": 2, "WHIP": 2, "K_9": 2}
                line["steamer"] = {k: round(match.stats[k], digits.get(k, 0)) for k in fields.split()
                                   if match.stats.get(k) is not None}
    return club
