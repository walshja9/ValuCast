"""Build a publication-format clean snapshot and run the same checks as the legacy board."""

import json
from copy import deepcopy
from datetime import date
from pathlib import Path
import subprocess
import sys

from mlb.value_table import PRESETS
from prospects import (
    card_data_audit as cards,
    coverage_audit as coverage,
    milb_stat_freshness as freshness,
)
from quality import valucast_governor as governor
from scripts import build_public_dynasty_snapshot as publisher
from scripts.draft_slot_comparisons import draft_comparisons
from scripts.scout_national_comparisons import attach_national_comparison, national_inputs
from web.public_snapshot_store import (
    CLEAN_SIGNED_PICK_SOURCE,
    validate_public_snapshot_payload,
)

ROOT = Path(__file__).resolve().parents[1]


def data_path(path, data_root):
    return data_root / path.relative_to(ROOT / "data")


def signed_player(scout, role, evidence, timestamp):
    fact = evidence["players"].get(str(scout["mlbam_id"]))
    if not fact or role["role"] != "pitcher" or scout["name"] != fact["name"]:
        raise ValueError(f"No signed-pick evidence for {role['id']}")
    pick = fact["pick"]
    if scout["draft_picks"] != f"{pick['draft_year']} #{pick['pick']} {pick['round']}":
        raise ValueError(f"Draft evidence disagrees with Scout record for {role['id']}")
    day = date.fromisoformat(timestamp[:10])
    born = date.fromisoformat(fact["birth_date"])
    context = dict(
        prospect_model_score_source=CLEAN_SIGNED_PICK_SOURCE,
        prospect_model_score=scout["grade"],
    )
    record = {k: role[k] for k in ("id", "mlbam_id", "name", "role", "player_type")}
    record.update(
        updated_at=timestamp,
        age=day.year - born.year - ((day.month, day.day) < (born.month, born.day)),
        positions=["P"],
        score_source=CLEAN_SIGNED_PICK_SOURCE,
        components={"signed_pick": pick},
        context=context,
        confidence=None,
        eta=None,
        stat_line=None,
    )
    if fact["current_org"]:
        context["current_org_evidence"] = dict(
            as_of=evidence["as_of"],
            source="mlb_statsapi_people_currentTeam",
            team=fact["current_org"],
        )
        record.update(team=fact["current_org"], mlb_team=fact["current_org"])
    if observed := fact["observed"]:
        record.update(level=observed["level"], stat_line=observed["stat_line"])
        context.update(
            stat_line_source="valucast_input_contract",
            stat_line_source_kind="current_season",
            stat_line_level=observed["level"],
            stat_line_team=observed["team"],
            stat_line_sample=observed["stat_line"]["bf"],
            stat_line_sample_unit="BF",
            stat_line_sample_season=evidence["grading_season"],
        )
    return record


def native_candidate(
    legacy,
    price_board,
    scout_board,
    details,
    evidence,
    table,
    data_root,
    policy,
    previous,
):
    payload = deepcopy(legacy)
    national = national_inputs(data_root, payload["generated_at"][:10])
    if national is not None:
        payload["input_artifacts"]["scout_national_source_sha256"] = national[1]
    draft_ranks, draft_digest = draft_comparisons(data_root, payload["generated_at"])
    if draft_digest:
        payload["input_artifacts"]["scout_draft_comparison_sha256"] = draft_digest
    existing = {r["id"]: r for r in payload["players"]}
    mapped = {
        price_board["players"].get(str(s["mlbam_id"])): s
        for s in scout_board["players"]
    }
    names = details["display_names"]
    players = []
    for role in price_board["dynasty"]:
        key = role["id"]
        pair = role["prices"]
        price = pair["5x5"]["repriced"]
        if price is None:
            continue
        row = existing.get(key)
        scout = mapped.get(key)
        if row is None:
            row = signed_player(scout, role, evidence, payload["generated_at"])
        if key != row["id"] or row["role"] != role["role"]:
            raise ValueError(f"Price and native role mismatch for {key}")
        row["name"] = names.get(str(row["mlbam_id"]), row["name"])
        if row["player_type"] == "prospect":
            rank = scout["clean_rank"] if scout else None
            ctx = row["context"]
            ctx.update(scout_list_rank=rank, clean_scout_rank=rank)
            # Carried fantasy prices still have an outside comparison, even without a new grade.
            attach_national_comparison(row, national)
            if row.get("score_source") == "draft_slot_only" and row["role"] == "hitter":
                matched = draft_ranks.get(str(row["mlbam_id"]))
                if matched is not None:
                    ctx["source_ranks"] = {**(ctx.get("source_ranks") or {}), "hkb": matched}
            if rank is not None:
                ctx["clean_scout_forecast"] = {
                    k: scout[k]
                    for k in (
                        "grade",
                        "p_established",
                        "p_regular",
                        "p_star",
                        "forecast_source",
                    )
                }
                old_curve = ctx.get("prospect_curve") or {}
                floor = {
                    str(row["mlbam_id"]): {
                        "id": old_curve.get("mlb_layer_row_id"),
                        "value_by_preset": old_curve.get("mlb_layer_value_by_preset")
                        or {},
                    }
                }
                scratch = dict(
                    mlbam_id=row["mlbam_id"],
                    prospect_rank=rank,
                    role=row["role"],
                    value=scout["grade"],
                )
                publisher._apply_prospect_rank_curve([scratch], table, floor)
                if any(
                    scratch["value_by_preset"][fmt] != pair[fmt]["repriced"]["value"]
                    for fmt in PRESETS
                ):
                    raise ValueError(f"Curve disagrees with prices for {key}")
                ctx["prospect_curve"] = scratch["context"]["prospect_curve"]
                row["value_source"] = scratch["value_source"]
            elif prior := previous.get(key):
                prev_ctx = prior["context"]
                for field in (
                    "prospect_curve",
                    "prospect_model_rank",
                    "draft_slot_rank",
                ):
                    if field in prev_ctx:
                        ctx[field] = deepcopy(prev_ctx[field])
            row["prospect_rank"] = price["prospect_rank"]
            ctx["fantasy_prospect_rank_by_preset"] = {
                fmt: pair[fmt]["repriced"]["prospect_rank"] for fmt in PRESETS
            }
            for field in ("value_history", "chart_value_history"):
                ctx.pop(field, None)
            for field in ("trend_delta", "trend_direction"):
                row.pop(field, None)
        row.update(
            value=price["value"],
            rank=price["dynasty_rank"],
            value_by_preset={fmt: pair[fmt]["repriced"]["value"] for fmt in PRESETS},
        )
        players.append(row)
    players.sort(key=lambda row: row["rank"])
    payload["players"] = players
    payload["input_artifacts"]["scout_board_sha256"] = price_board["board_sha256"]
    payload["input_artifacts"]["scout_signed_pick_prices"] = policy
    paths = [
        governor.PROSPECT_RANK_PATH,
        governor.MLB_LAYER_PATH,
        governor.BUY_SIGNALS_PATH,
    ]
    rank, mlb, buys = [json.loads(data_path(f, data_root).read_bytes()) for f in paths]
    day = payload["generated_at"][:10]
    if rank["generated_at"][:10] != day or mlb["generated_at"][:10] != day:
        raise ValueError("Native models and snapshot must share a release date")
    report = publisher._cross_universe_calibration_report(
        players, rank, mlb, day, day, day, 0
    )
    for row in players:
        row["value_scale"] = (
            row["context"].get("cross_universe_calibration") or {}
        ).get("raw_value_scale", "0_100_valucast_prospect_score")
    publisher._apply_common_value_scale(players, report)
    shared = (
        "prospects_excluded_by_mlb_identity_count",
        "prospects_excluded_by_mlb_identity_sample",
        "mlb_projection_rows_suppressed_by_prospect_count",
        "mlb_projection_rows_suppressed_by_prospect_sample",
        "graduation_transition_floor_count",
        "active_mlb_callup_bridge_count",
        "active_mlb_callup_bridge_sample",
        "graduated_prospect_ids",
    )
    old = payload["validation"]
    pending = publisher.PENDING_QUALITY_GOVERNOR
    payload["quality_governor"] = pending
    payload["validation"] = publisher._validation(
        payload,
        rank,
        mlb,
        buys,
        pending,
        calibration_report=report,
        **{field: old[field] for field in shared},
    )
    problems = validate_public_snapshot_payload(payload)
    if problems or payload["validation"]["local_blockers"]:
        raise ValueError(
            f"Native candidate rejected: {problems[:6]} {payload['validation']['local_blockers']}"
        )
    return payload


def publication_checks(snapshot, scratch, data_root, timestamp):
    def src(path):
        return data_path(path, data_root)

    rank = src(governor.PROSPECT_RANK_PATH)
    coverage_file, freshness_file, card_file, verdict_file = [
        scratch / name
        for name in ("coverage.json", "freshness.json", "cards.json", "governor.json")
    ]
    coverage.run_prospect_coverage_audit(
        rank, src(coverage.INVESTMENT_EVIDENCE_PATH), coverage_file
    )
    freshness.run_milb_stat_freshness_audit(
        src(freshness.INPUTS_PATH), rank, snapshot, freshness_file
    )
    card = cards.build_prospect_card_data_audit(
        snapshot_path=snapshot,
        freshness_audit_path=freshness_file,
        generated_at=timestamp,
    )
    card_file.write_text(json.dumps(card), encoding="utf-8")
    governor.run_quality_governor(
        public_snapshot_path=snapshot,
        prospect_rank_path=rank,
        prospect_coverage_audit_path=coverage_file,
        mlb_layer_path=src(governor.MLB_LAYER_PATH),
        buy_signals_path=src(governor.BUY_SIGNALS_PATH),
        buy_review_path=src(governor.BUY_REVIEW_PATH),
        movers_path=src(governor.MOVERS_PATH),
        milb_stat_freshness_audit_path=freshness_file,
        prospect_card_data_audit_path=card_file,
        recent_signal_report_path=src(governor.RECENT_SIGNAL_REPORT_PATH),
        prospect_rank_archive_dir=src(governor.PROSPECT_RANK_ARCHIVE_DIR),
        artifact_path=verdict_file,
    )
    verdict = json.loads(verdict_file.read_bytes())
    if verdict["status"] != "candidate_ready" or not all(
        verdict["surface_readiness"].get(s) is True
        for s in ("dynasty", "prospects", "buys", "movers")
    ):
        raise ValueError(
            f"Publication checks blocked: {[c['id'] for c in verdict['checks'] if c['status'] == 'blocked']}"
        )
    publisher.inject_quality_governor(snapshot, verdict_file)
    for name, path in [
        ("prospect_coverage_audit", coverage_file),
        ("milb_stat_freshness_audit", freshness_file),
        ("prospect_card_data_audit", card_file),
        ("valucast_quality_governor", verdict_file),
        ("public_dynasty_snapshot", snapshot),
    ]:
        args = ["--governor-path", str(verdict_file)] if path == snapshot else []
        subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts" / f"validate_{name}.py"),
                "--path",
                str(path),
                *args,
            ],
            cwd=ROOT,
            check=True,
        )
