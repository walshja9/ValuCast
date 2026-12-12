"""Display-only 2027 club snapshot. Never passed to a valuation engine."""
from __future__ import annotations

import json
from copy import deepcopy
from functools import lru_cache
from pathlib import Path

from league_values.models import PlayerPool, PlayerProjection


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


def display_note(line):
    if line is None:
        return "", ""
    source = line.metadata.get("chart_source")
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
