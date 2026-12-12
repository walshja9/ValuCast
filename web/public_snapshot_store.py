"""Load and validate ValuCast-owned public dynasty snapshots."""
from __future__ import annotations

import json
import logging
from dataclasses import replace
from datetime import date, datetime, timezone
from functools import lru_cache
from hashlib import sha256
from math import isfinite
from pathlib import Path

from mlb.value_table import PRESETS
from prospects.slot_start import (
    SLOT_ONLY_SOURCE, SLOT_POOL_CLASS, SLOT_START_HITTER_V1, SLOT_START_VERSION,
    validate_slot_observations,
)

from .board_eligibility import eligible_board_records, read_ineligible_ids
from .mlb_images import TEAM_NAMES, team_info
from .public_snapshot_models import PublicSnapshotRow
from .position_matching import has_hitter_position, has_pitcher_position, matches_position
from .search_fold import fold

logger = logging.getLogger(__name__)

SUPPORTED_SCHEMA_VERSIONS = {"1.1"}
ARTIFACT_NAME = "valucast_public_dynasty_snapshot"
CLEAN_SIGNED_PICK_SOURCE = "scout_clean_signed_pick"
SIGNED_PICK_EVIDENCE_SHA256 = "ac0dcd8651345a14c3819afe76b5f35ca850140e3c3085cc4280f85bbace9eeb"
REQUIRED_RECORD_FIELDS = (
    "id",
    "player_type",
    "name",
    "mlbam_id",
    "role",
    "positions",
    "rank",
    "value",
    "value_scale",
    "value_source",
    "confidence",
    "updated_at",
)
PROSPECT_REQUIRED_RECORD_FIELDS = (
    "prospect_rank",
    "score_source",
    "stat_line",
)
PROSPECT_REQUIRED_CONTEXT_FIELDS = ("stat_line_source",)
PROSPECT_VALUCAST_STAT_CONTEXT_FIELDS = (
    "stat_line_source_kind",
    "stat_line_sample",
    "stat_line_sample_unit",
    "stat_line_sample_season",
)
DRAFT_STAT_CONTEXT_FIELDS = ("stat_line_level", "stat_line_team", *PROSPECT_REQUIRED_CONTEXT_FIELDS,
                            *PROSPECT_VALUCAST_STAT_CONTEXT_FIELDS)
DRAFT_OBSERVATION_FIELDS = ("observed_sample", "current_org_evidence", *DRAFT_STAT_CONTEXT_FIELDS)
PROHIBITED_TRUE_FLAGS = (
    "dd_values_used",
    "dd_ranks_used",
    "external_rankings_used_for_score",
    "market_values_used_for_score",
)
# Tokens that must never appear in a SERVED value_source/score_source. The
# independence flags above are written as literals by the builder; this list lets
# validation DERIVE the truth from the actual rows so a DD/external-derived score
# can't slip through while the literal still claims False. Keep in sync with the
# copy imported by quality/valucast_governor.py.
DD_DERIVED_SOURCE_TOKENS = (
    "dd_", "dd-", "dynasty_value", "external", "consensus",
    "market", "cfr", "hkb", "pipeline",
)


def _is_dd_derived_source(value) -> bool:
    src = str(value or "").lower()
    return any(token in src for token in DD_DERIVED_SOURCE_TOKENS)


def _missing_required(value) -> bool:
    return value in (None, "", [], {})


def _identity_key(record: dict) -> tuple[str, str] | None:
    mlbam_id = record.get("mlbam_id")
    role = record.get("role")
    if mlbam_id in (None, "") or role not in {"hitter", "pitcher", "two_way"}:
        return None
    return str(mlbam_id), role


def valid_draft_slot_evidence(record: dict) -> bool:
    components = record.get("components")
    if not isinstance(components, dict) or set(components) != {"slot_start"}:
        return False
    slot = components["slot_start"]
    if not isinstance(slot, dict):
        return False
    pick = slot.get("pick")
    if type(pick) is not int or not 1 <= pick <= len(SLOT_START_HITTER_V1):
        return False
    start = SLOT_START_HITTER_V1[pick - 1]
    bonus = slot.get("signing_bonus")
    mlbam_id = str(record.get("mlbam_id", ""))
    return (
        mlbam_id.isascii() and mlbam_id.isdecimal() and int(mlbam_id) > 0
        and record.get("role") == "hitter" and record.get("score_source") == SLOT_ONLY_SOURCE
        and all(record.get(field) is None for field in ("score", "confidence", "peak_projection", "eta", "eta_window"))
        and not record.get("drivers") and not record.get("dynasty_signal")
        and type(record.get("rank")) is int and record["rank"] > 0
        and slot.get("version") == SLOT_START_VERSION and slot.get("slot_only") is True
        and slot.get("source") == "mlb_rule4_draft" and slot.get("signed") is True
        and slot.get("draft_year") == SLOT_POOL_CLASS and slot.get("model_rank") is None
        and type(slot.get("draft_team_id")) is int and slot["draft_team_id"] > 0
        and isinstance(slot.get("draft_team"), str) and bool(slot["draft_team"].strip())
        and (bonus is None or (type(bonus) is int and bonus > 0))
        and type(slot.get("weight")) in (int, float) and slot["weight"] == 1
        and slot.get("start_rank") == start and slot.get("target_rank") == start
        and type(slot.get("final_rank")) is int and slot["final_rank"] > 0
    )


def _valid_draft_card(record: dict) -> bool:
    if not valid_draft_slot_evidence(record):
        return False
    context = record.get("context")
    if (record.get("player_type") != "prospect" or not isinstance(context, dict)
            or record.get("id") != f"vc_prospect_{record['mlbam_id']}_hitter"
            or type(record.get("prospect_rank")) is not int or record["prospect_rank"] < 1
            or context.get("prospect_model_score_source") != SLOT_ONLY_SOURCE
            or context.get("draft_slot_rank") != record["components"]["slot_start"]["final_rank"]
            or any(record.get(key) is not None for key in ("stat_line_translated", "combined_season_stat_line",
                "best_single_level_stat_line", "mlb_stat_line", "z_scores", "dna", "trend_delta", "trend_direction"))
            or any(context.get(key) is not None for key in ("prospect_model_score", "prospect_model_rank", "value_history"))):
        return False
    observed = {k: context[k] for k in ("observed_sample", "current_org_evidence") if k in context}
    if validate_slot_observations(observed, as_of=record.get("updated_at")) != observed:
        return False
    team = observed.get("current_org_evidence", {}).get("team")
    if any((record.get(key) or None) != team for key in ("team", "mlb_team")):
        return False
    line = record.get("stat_line")
    sample = observed.get("observed_sample")
    if not sample:
        return line is None and all(context.get(k) is None for k in DRAFT_STAT_CONTEXT_FIELDS)
    return (isinstance(line, dict) and type(line.get("pa")) in (int, float)
            and all(value is None or (type(value) in (float, int) and isfinite(value)) for value in line.values())
            and 0 < line["pa"] == sample["pa"] < 50
            and context.get("stat_line_source") == "valucast_input_contract"
            and context.get("stat_line_source_kind") == "current_season"
            and context.get("stat_line_sample_unit") == "PA"
            and context.get("stat_line_sample") == sample["pa"]
            and context.get("stat_line_sample_season") == sample["season"]
            and context.get("stat_line_level") == sample["level"]
            and context.get("stat_line_team") == sample.get("team"))


def _number(value):
    return type(value) is int or (type(value) is float and isfinite(value))


def _positive_int(value):
    return type(value) is int and value > 0


def _valid_clean_forecast(context, signed_pick):
    rank, forecast = context["clean_scout_rank"], context.get("clean_scout_forecast")
    if rank is None:
        return not signed_pick and context.get("scout_list_rank") is None and forecast is None
    if not (_positive_int(rank) and rank == context.get("scout_list_rank") and isinstance(forecast, dict)):
        return False
    odds = [forecast.get(key) for key in ("p_established", "p_regular", "p_star")]
    if not all(_number(p) and 0 <= p <= 1 for p in odds):
        return False
    grade, source = forecast.get("grade"), forecast.get("forecast_source")
    # The board stores odds to four decimals and their average grade to two.
    if not (_number(grade) and 0 <= grade <= 100 and abs(grade - 100 * sum(odds) / 3) <= .010000001):
        return False
    if signed_pick:
        return source == "pick, age and school type" and grade == context.get("prospect_model_score")
    return source in ("clean", "pick, age and school type")


@lru_cache(maxsize=1)
def _signed_pick_evidence():
    """Use the dated evidence shipped independently of the snapshot being validated."""
    path = Path(__file__).with_name("signed_pick_pitcher_evidence.json")
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return {}
    if sha256(source.encode("utf-8")).hexdigest() != SIGNED_PICK_EVIDENCE_SHA256:
        return {}
    return json.loads(source)


def _valid_pick_display(record, context, year, evidence, evidence_day):
    # The picking club is known even when the current club is unknown.
    org = context.get("current_org_evidence")
    team = None
    if org is not None:
        observation = {"current_org_evidence": org}
        if validate_slot_observations(observation, as_of=evidence_day) != observation:
            return False
        team = org["team"]
    if team != evidence["current_org"] or (org and org["as_of"] != evidence_day):
        return False
    if any((record.get(key) or None) != team for key in ("team", "mlb_team")):
        return False
    line = record.get("stat_line")
    observed = evidence["observed"]
    if observed is None:
        return line is None and record.get("level") is None and all(
            context.get(key) is None for key in DRAFT_STAT_CONTEXT_FIELDS)
    sample = context.get("stat_line_sample")
    return (
        isinstance(line, dict) and line == observed["stat_line"] and _positive_int(sample)
        and record.get("level") == context.get("stat_line_level") == observed["level"]
        and context.get("stat_line_team") == observed["team"]
        and _number(line.get("bf")) and line["bf"] == sample
        and all(value is None or _number(value) for value in line.values())
        and context.get("stat_line_source") == "valucast_input_contract"
        and context.get("stat_line_source_kind") == "current_season"
        and context.get("stat_line_sample_unit") == "BF"
        and context.get("stat_line_sample_season") == year
        and context.get("stat_line_level") in ("A", "A+", "AA", "AAA")
    )


def valid_clean_signed_pick_card(record: dict) -> bool:
    """A clean pick forecast can have a price before it has any playing line."""
    components, context = record.get("components"), record.get("context")
    if not isinstance(components, dict) or set(components) != {"signed_pick"} or not isinstance(context, dict):
        return False
    pick, curve = components["signed_pick"], context.get("prospect_curve")
    if not isinstance(pick, dict) or not isinstance(curve, dict):
        return False
    try:
        update_day = date.fromisoformat(str(record.get("updated_at", ""))[:10])
    except ValueError:
        return False
    player_id, year = pick.get("mlbam_id"), pick.get("draft_year")
    age, bonus = pick.get("age"), pick.get("signing_bonus")
    if not (
        _positive_int(player_id) and str(player_id) == str(record.get("mlbam_id"))
        and record.get("id") == f"vc_prospect_{player_id}_pitcher"
        and record.get("player_type") == "prospect" and record.get("role") == "pitcher"
        and isinstance(record.get("positions"), list) and bool(record["positions"])
        and all(position in ("P", "SP", "RP") for position in record["positions"])
        and pick.get("source") == "mlb_rule4_draft" and _positive_int(year) and year <= update_day.year
        and _positive_int(pick.get("pick")) and pick.get("round") in ("1", "PPI")
        and _number(bonus) and bonus > 0
        and "age" in pick and (age is None or (_number(age) and age > 0))
        and "school_type" in pick and pick["school_type"] in ("college", "high_school", None)
    ):
        return False
    register = _signed_pick_evidence()
    evidence = register.get("players", {}).get(str(player_id))
    if (not evidence or evidence["pick"] != pick or record.get("name") != evidence["name"]
            or year != register["grading_season"] or update_day.isoformat() < register["as_of"]
            or "clean_scout_rank" not in context or not _valid_clean_forecast(context, signed_pick=True)):
        return False
    grade, scout_rank = context.get("prospect_model_score"), context.get("scout_list_rank")
    if not (
        record.get("score_source") == context.get("prospect_model_score_source") == CLEAN_SIGNED_PICK_SOURCE
        and record.get("value_source") == "valucast_prospect_rank_curve_v10_1"
        and _number(grade) and 0 <= grade <= 100 and _positive_int(scout_rank)
        and _positive_int(record.get("rank")) and _positive_int(record.get("prospect_rank"))
        and curve.get("method") == "v10_1_prospect_rank_curve" and curve.get("role") == "pitcher"
        and _positive_int(curve.get("rank")) and curve["rank"] == scout_rank
        and context.get("prospect_model_rank", scout_rank) == scout_rank
        and not curve.get("mlb_layer_floor") and not curve.get("mlb_layer_value_by_preset")
    ):
        return False
    prices = record.get("value_by_preset")
    if not (isinstance(prices, dict) and set(prices) == set(PRESETS)
            and all(_number(value) and 0 <= value <= 100 for value in prices.values())
            and record.get("value") == prices["5x5"] and curve.get("curve_value_by_preset") == prices):
        return False
    if any(record.get(key) is not None for key in (
        "confidence", "eta", "eta_window", "peak_projection", "mlb_stat_line", "z_scores",
        "stat_line_translated", "best_single_level_stat_line", "combined_season_stat_line",
    )):
        return False
    return _valid_pick_display(record, context, year, evidence, register["as_of"])


def required_field_problems(players: list) -> list[str]:
    problems = []
    for index, record in enumerate(players):
        if not isinstance(record, dict):
            problems.append(f"players[{index}] must be an object")
            continue
        draft_estimate = record.get("score_source") == SLOT_ONLY_SOURCE
        signed_pick = record.get("score_source") == CLEAN_SIGNED_PICK_SOURCE
        components, context = record.get("components"), record.get("context")
        if isinstance(components, dict) and "signed_pick" in components and not signed_pick:
            problems.append(f"players[{index}] has signed-pick evidence with a different score source")
        if isinstance(context, dict) and "clean_scout_rank" in context:
            if record.get("player_type") != "prospect" or not _valid_clean_forecast(context, signed_pick):
                problems.append(f"players[{index}] has an invalid clean Scout rank or forecast")
        if isinstance(context, dict) and "fantasy_prospect_rank_by_preset" in context:
            ranks = context["fantasy_prospect_rank_by_preset"]
            if not (record.get("player_type") == "prospect" and isinstance(ranks, dict)
                    and set(ranks) == set(PRESETS) and all(_positive_int(rank) for rank in ranks.values())
                    and _positive_int(record.get("prospect_rank")) and ranks["5x5"] == record["prospect_rank"]):
                problems.append(f"players[{index}] has invalid fantasy prospect ranks by format")
        for field in REQUIRED_RECORD_FIELDS:
            if (draft_estimate or signed_pick) and field == "confidence":
                continue
            if _missing_required(record.get(field)):
                problems.append(f"players[{index}].{field} is required")
        if draft_estimate:
            if not _valid_draft_card(record):
                problems.append(f"players[{index}] has invalid draft-estimate evidence")
            continue
        if signed_pick:
            if not valid_clean_signed_pick_card(record):
                problems.append(f"players[{index}] has invalid signed-pick pitcher price evidence")
            continue
        if record.get("player_type") == "prospect":
            for field in PROSPECT_REQUIRED_RECORD_FIELDS:
                if _missing_required(record.get(field)):
                    problems.append(f"players[{index}].{field} is required for prospects")
            context = record.get("context")
            if not isinstance(context, dict) or not context:
                problems.append(f"players[{index}].context is required for prospects")
                continue
            for field in PROSPECT_REQUIRED_CONTEXT_FIELDS:
                if _missing_required(context.get(field)):
                    problems.append(
                        f"players[{index}].context.{field} is required for prospects"
                    )
            if context.get("stat_line_source") == "valucast_input_contract":
                for field in PROSPECT_VALUCAST_STAT_CONTEXT_FIELDS:
                    if _missing_required(context.get(field)):
                        problems.append(
                            f"players[{index}].context.{field} is required "
                            "for ValuCast prospect stat context"
                        )
    return problems


def validate_public_snapshot_payload(payload: dict) -> list[str]:
    problems: list[str] = []
    if payload.get("schema_version") not in SUPPORTED_SCHEMA_VERSIONS:
        problems.append(f"unsupported schema_version {payload.get('schema_version')}")
    if payload.get("artifact") != ARTIFACT_NAME:
        problems.append(f"artifact must be {ARTIFACT_NAME}")
    if not payload.get("generated_at"):
        problems.append("generated_at is required")

    source_policy = payload.get("source_policy") or {}
    for flag in PROHIBITED_TRUE_FLAGS:
        if source_policy.get(flag) is not False:
            problems.append(f"source_policy.{flag} must be false")

    players = payload.get("players")
    if not isinstance(players, list) or not players:
        problems.append("players must be a non-empty list")
        return problems

    problems.extend(required_field_problems(players))

    if any(isinstance(row, dict) and row.get("score_source") == CLEAN_SIGNED_PICK_SOURCE for row in players):
        inputs = payload.get("input_artifacts")
        approved_board = _signed_pick_evidence().get("scout_board_sha256")
        if not approved_board or not isinstance(inputs, dict) or inputs.get("scout_board_sha256") != approved_board:
            problems.append("signed-pick prices require the registered draft-year Scout board")

    ids = []
    identity_keys = []
    dd_source_offenders = []
    for index, record in enumerate(players):
        if not isinstance(record, dict):
            continue
        if not isinstance(record.get("rank"), int):
            problems.append(f"players[{index}].rank must be an integer")
        if not isinstance(record.get("value"), (int, float)):
            problems.append(f"players[{index}].value must be numeric")
        for field in ("value_source", "score_source"):
            src = record.get(field)
            if src and _is_dd_derived_source(src):
                dd_source_offenders.append((index, field, str(src)))
        ids.append(record.get("id"))
        key = _identity_key(record)
        if key:
            identity_keys.append(key)

    if len(ids) != len(set(ids)):
        problems.append("duplicate row ids")
    if len(identity_keys) != len(set(identity_keys)):
        problems.append("duplicate MLBAM+role identities")

    for index, field, src in dd_source_offenders:
        problems.append(
            f"players[{index}].{field} '{src}' is DD/external-derived; "
            "ValuCast scores must be ValuCast-owned"
        )
    if dd_source_offenders and source_policy.get("dd_values_used") is False:
        problems.append(
            "source_policy.dd_values_used is False but a row score is DD-derived"
        )

    validation = payload.get("validation") or {}
    quality_governor = payload.get("quality_governor") or validation.get(
        "quality_governor"
    )
    if validation.get("ready_for_live_consumers") is True:
        if not isinstance(quality_governor, dict):
            problems.append("ready snapshots must include quality_governor")
        elif quality_governor.get("ready_for_public_snapshot") is not True:
            problems.append("quality_governor has not approved public snapshot")
        if validation.get("quality_governor_ready") is not True:
            problems.append("validation reports quality_governor_ready is not true")
    if validation.get("duplicate_identity_count", 0) != 0:
        problems.append("validation reports duplicate identities")
    if validation.get("required_fields_complete") is False:
        problems.append("validation reports incomplete required fields")
    return problems


def _utc_stamp(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("Expected a timestamp with timezone")
    return stamp.astimezone(timezone.utc)


def current_scout_orgs(path, generated_at, *, available_by_capture=False):
    """Read verified Scout assignments for the capture day, optionally as of its exact time."""
    if path is None:
        return {}
    try:
        payload = json.loads(Path(path).read_bytes())
        evidence = payload["scout_orgs"]
        fetched = _utc_stamp(evidence["fetched_at"])
        capture = _utc_stamp(generated_at)
        if fetched.date() != capture.date() or (available_by_capture and fetched > capture):
            return {}
        orgs = evidence["orgs"]
    except (OSError, KeyError, ValueError, TypeError, OverflowError):
        return {}
    if not isinstance(orgs, dict):
        return {}
    result = {}
    for pid, club in orgs.items():
        if pid.isascii() and pid.isdigit() and not pid.startswith("0") and isinstance(club, str):
            code = team_info(club)["code"]
            if code in TEAM_NAMES:
                result[pid] = code
    return result


class PublicSnapshotStore:
    """Loads the ValuCast public dynasty snapshot.

    `is_available` means the snapshot is structurally valid. `ready_for_live_consumers`
    is stricter and controls whether Dynasty/Prospects routes may consume it
    instead of the DD feed. Buys are gated separately by ValuCastBuyStore.
    """

    def __init__(self, path: str | Path, *, prospect_org: str | Path | None = None) -> None:
        self._rows: list[PublicSnapshotRow] = []
        self._by_id: dict[str, PublicSnapshotRow] = {}
        self._is_available = False
        self._ready_for_live_consumers = False
        self._generated_at: str | None = None
        self._schema_version: str | None = None
        self._validation: dict = {}
        self.scout_current_orgs: dict[str, str] = {}
        self._load(Path(path), prospect_org)

    def _load(self, path: Path, prospect_org: str | Path | None) -> None:
        if not path.exists():
            logger.info("ValuCast public snapshot not found at %s", path)
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning("Failed to load ValuCast public snapshot: %s", exc)
            return

        problems = validate_public_snapshot_payload(raw)
        if problems:
            logger.warning("ValuCast public snapshot rejected: %s", "; ".join(problems))
            return

        current_orgs = current_scout_orgs(prospect_org, raw.get("generated_at"))
        rows = []
        try:
            # A manual exclusion can take effect before the next snapshot is built.
            for record in eligible_board_records(raw["players"], read_ineligible_ids()):
                row = PublicSnapshotRow.from_snapshot(record)
                if row.player_type == "prospect" and not row.team and row.mlbam_id in current_orgs:
                    row = replace(row, team=current_orgs[row.mlbam_id])
                rows.append(row)
        except Exception as exc:  # noqa: BLE001
            logger.warning("ValuCast public snapshot row parsing failed: %s", exc)
            return

        rows.sort(key=lambda row: row.rank)
        self._rows = rows
        self.scout_current_orgs = current_orgs
        self._by_id = {row.id: row for row in rows}
        self._generated_at = raw.get("generated_at")
        self._schema_version = raw.get("schema_version")
        self._validation = raw.get("validation") or {}
        self._ready_for_live_consumers = bool(
            self._validation.get("ready_for_live_consumers")
        )
        self._is_available = True

    @property
    def is_available(self) -> bool:
        return self._is_available

    @property
    def ready_for_live_consumers(self) -> bool:
        return self._ready_for_live_consumers

    @property
    def surface_readiness(self) -> dict:
        return dict(self._validation.get("surface_readiness") or {})

    @property
    def surface_blockers(self) -> dict:
        return dict(self._validation.get("surface_blockers") or {})

    @property
    def dynasty_ready(self) -> bool:
        surface_readiness = self._validation.get("surface_readiness") or {}
        if "dynasty" in surface_readiness:
            return bool(surface_readiness.get("dynasty"))
        return self.ready_for_live_consumers

    @property
    def generated_at(self) -> str | None:
        return self._generated_at

    @property
    def schema_version(self) -> str | None:
        return self._schema_version

    @property
    def validation(self) -> dict:
        return dict(self._validation)

    def get_all(self) -> list[PublicSnapshotRow]:
        return list(self._rows)

    def get_by_id(self, row_id: str) -> PublicSnapshotRow | None:
        return self._by_id.get(row_id)

    def filter(
        self,
        player_type: str | None = None,
        position: str | None = None,
        search: str | None = None,
        pool: str | None = None,
    ) -> list[PublicSnapshotRow]:
        results = self._rows
        if player_type:
            results = [row for row in results if row.player_type == player_type]
        if pool:
            if pool == "prospect":
                results = [row for row in results if row.is_prospect]
            elif pool == "mlb":
                results = [row for row in results if not row.is_prospect]
            elif pool == "hitter":
                results = [row for row in results if has_hitter_position(row)]
            elif pool == "pitcher":
                results = [row for row in results if has_pitcher_position(row)]
        if position:
            results = [row for row in results if matches_position(row, position)]
        if search:
            query = fold(search)
            results = [row for row in results if query in fold(row.name)]
        return results
