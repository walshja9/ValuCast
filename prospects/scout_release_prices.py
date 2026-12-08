"""Price both editions of the dynasty board from one dated native snapshot."""

from mlb.value_table import PRESETS
from scripts.build_public_dynasty_snapshot import (
    PROSPECT_CURVE_METHOD,
    _prospect_curve_scores,
)
from web.public_snapshot_models import (
    PublicSnapshotRow,
    sort_dynasty_preset_rows,
    sort_dynasty_value_ties,
)


def selected_price(curve_value, floor, source, rank):
    use_floor = floor is not None and floor > curve_value
    return {
        "value": floor if use_floor else curve_value,
        "source": "MLB projection floor" if use_floor else source,
        "source_rank": None if use_floor else rank,
        "curve_rank": rank,
        "curve_value": curve_value,
    }


def current_price(row, fmt):
    value = row["value_by_preset"][fmt]
    if row["player_type"] == "mlb":
        return {"value": value, "source": "MLB dynasty projection", "source_rank": None}
    ctx = row["context"]
    trace = ctx.get("prospect_curve") or {}
    rank = ctx.get("prospect_model_rank") or ctx.get("draft_slot_rank")
    curve = (trace.get("curve_value_by_preset") or {}).get(fmt)
    floor = (trace.get("mlb_layer_value_by_preset") or {}).get(fmt)
    if (
        trace.get("method") == PROSPECT_CURVE_METHOD
        and type(rank) is int
        and rank > 0
        and trace.get("rank") == rank
        and trace.get("role") == row["role"]
        and type(curve) in (float, int)
        and (floor is None or type(floor) in (float, int))
    ):
        label = (
            "Legacy Scout pricing rank"
            if ctx.get("prospect_model_rank")
            else "Draft-slot pricing rank"
        )
        verified = selected_price(curve, floor, label, rank)
        if verified["value"] == value:
            return verified
    return {"value": value, "source": "Source unverified", "source_rank": None}


def add_ranks(dynasty, snapshot_rows, models):
    """Order each complete board before deriving any of the matched Scout rows."""
    for fmt in PRESETS:
        current_order = sort_dynasty_preset_rows(models, fmt)
        old_prospect_count = 0
        for i, row in enumerate(current_order, 1):
            price = dynasty[row.id]["prices"][fmt]["current"]
            old_prospect_count += row.is_prospect
            if fmt == "5x5" and i != row.dynasty_rank:
                raise ValueError(f"5x5 current overall rank differs for {row.id}")
            price["dynasty_rank"] = i
            price["prospect_rank"] = (
                row.fantasy_prospect_rank
                if fmt == "5x5"
                else (old_prospect_count if row.is_prospect else None)
            )

        def value(row):
            return row["prices"][fmt]["repriced"]["value"]

        def previous_order(row):
            if fmt != "5x5":
                return row["prices"]["5x5"]["repriced"]["dynasty_rank"]
            old = snapshot_rows.get(row["id"], {})
            if old.get("player_type") == "prospect":
                trace = old["context"].get("prospect_curve") or {}
                return trace.get("rank") or len(dynasty) + 1
            return old.get("rank", len(dynasty) + 1)

        # The publisher prefers MLB rows on base-board ties; preset ties use the new base board order.
        ordered = sorted(
            (r for r in dynasty.values() if r["prices"][fmt]["repriced"] is not None),
            key=lambda r: (
                -value(r),
                fmt == "5x5" and r["player_type"] != "mlb",
                previous_order(r),
                r["name"],
                r["id"],
            ),
        )
        sort_dynasty_value_ties(
            ordered,
            value,
            lambda r: (
                snapshot_rows.get(r["id"], {})
                .get("context", {})
                .get("order_by_preset", {})
                .get(fmt)
            ),
        )
        prospects = [row for row in ordered if row["player_type"] == "prospect"]
        if fmt == "5x5":
            prospects.sort(
                key=lambda r: (
                    -value(r),
                    r["prices"][fmt]["repriced"].get("curve_rank", len(dynasty) + 1),
                    r["id"],
                )
            )
        for i, row in enumerate(ordered, 1):
            row["prices"][fmt]["repriced"].update(dynasty_rank=i, prospect_rank=None)
        for i, row in enumerate(prospects, 1):
            row["prices"][fmt]["repriced"]["prospect_rank"] = i


def build_prices(snapshot, board, table, additional_pitchers, board_sha, snapshot_sha):
    original = {row["id"]: row for row in snapshot["players"]}
    if len(original) != len(snapshot["players"]):
        raise ValueError("Duplicate public price row ID")
    models = [PublicSnapshotRow.from_snapshot(row) for row in original.values()]
    dynasty = {}
    joins = {}
    by_role = {}
    for key, row in original.items():
        p = {k: row[k] for k in ("id", "mlbam_id", "name", "role", "player_type")}
        p["prices"] = {}
        for fmt in PRESETS:
            current = current_price(row, fmt)
            p["prices"][fmt] = {"current": current, "repriced": dict(current)}
        pair = (int(row["mlbam_id"]), row["role"])
        if pair in by_role:
            raise ValueError(f"Duplicate public player/role {pair}")
        by_role[pair] = key
        dynasty[key] = p
    for scout in board["players"]:
        pid = scout["mlbam_id"]
        role = scout["listed_role"] or scout["forecast_role"]
        if role is None and pid in additional_pitchers:
            role = "pitcher"
        key = by_role.get((pid, role))
        rank = scout["clean_rank"]
        if key is None:
            if rank is None:
                continue
            if role not in ("hitter", "pitcher") or not scout["name"]:
                raise ValueError(
                    f"Missing verified pricing role or identity for ranked player {pid}"
                )
            key = f"vc_prospect_{pid}_{role}"
            dynasty[key] = {
                "id": key,
                "mlbam_id": pid,
                "name": scout["name"],
                "role": role,
                "player_type": "prospect",
                "prices": {fmt: {"current": None} for fmt in PRESETS},
            }
        joins[str(pid)] = key
        if rank is None or dynasty[key]["player_type"] == "mlb":
            continue
        curve = _prospect_curve_scores(rank, role, table)
        floors = (
            original.get(key, {})
            .get("context", {})
            .get("prospect_curve", {})
            .get("mlb_layer_value_by_preset", {})
        )
        for fmt in PRESETS:
            dynasty[key]["prices"][fmt]["repriced"] = selected_price(
                curve[fmt], floors.get(fmt), "Clean Scout rank", rank
            )
    add_ranks(dynasty, original, models)
    return {
        "board_sha256": board_sha,
        "snapshot_sha256": snapshot_sha,
        "formats": list(PRESETS),
        "pricing_method": PROSPECT_CURVE_METHOD,
        "value_table_sha256": table["provenance"]["table_sha256"],
        "snapshot_generated_at": snapshot["generated_at"],
        "current_count": len(original),
        "repriced_count": len(dynasty),
        "players": joins,
        "dynasty": list(dynasty.values()),
    }
