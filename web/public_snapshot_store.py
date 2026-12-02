"""Load and validate ValuCast-owned public dynasty snapshots."""
from __future__ import annotations

import json
import logging
from pathlib import Path
from sys import float_info

from .board_eligibility import eligible_board_records, read_ineligible_ids
from .category_registry import ADDITIONAL_DYNASTY_PRESET_LABELS
from .public_snapshot_models import PublicSnapshotRow
from .position_matching import has_hitter_position, has_pitcher_position, matches_position
from .search_fold import fold

logger = logging.getLogger(__name__)

SUPPORTED_SCHEMA_VERSIONS = {"1.1"}
ARTIFACT_NAME = "valucast_public_dynasty_snapshot"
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


def required_field_problems(players: list) -> list[str]:
    problems = []
    for index, record in enumerate(players):
        if not isinstance(record, dict):
            problems.append(f"players[{index}] must be an object")
            continue
        for field in REQUIRED_RECORD_FIELDS:
            if _missing_required(record.get(field)):
                problems.append(f"players[{index}].{field} is required")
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


def _additional_preset_problems(validation: dict, players: list) -> list[str]:
    menu = validation.get("dynasty_value_presets", [])
    if "dynasty_value_presets" in validation and (
        not isinstance(menu, list) or not menu
        or not all(isinstance(key, str) and key.strip() for key in menu)
        or len(set(menu)) != len(menu)
    ):
        return ["validation.dynasty_value_presets must be a non-empty list of unique preset IDs"]

    advertised = ADDITIONAL_DYNASTY_PRESET_LABELS.keys() & set(menu)
    for index, record in enumerate(players):
        if not isinstance(record, dict):
            continue  # The structural validator reports malformed records.
        values = record.get("value_by_preset")
        values = values if isinstance(values, dict) else {}
        context = record.get("context")
        orders = context.get("order_by_preset") if isinstance(context, dict) else None
        orders = orders if isinstance(orders, dict) else {}
        for key in ADDITIONAL_DYNASTY_PRESET_LABELS:
            if key not in advertised:
                if key in values or key in orders:
                    return [f"players[{index}] contains {key} absent from validation.dynasty_value_presets"]
                continue
            if record.get("active_mlb_callup_bridge") is True:
                return [f"players[{index}] is a call-up bridge without an MLB projection for {key}"]
            score = values.get(key)
            if type(score) not in (int, float) or not 0 <= score <= 100:
                return [f"players[{index}].value_by_preset.{key} must be a number from 0 to 100"]
            # A pure prospect or a merged two-way row need not have a raw MLB order.
            single_role_mlb = record.get("player_type") == "mlb" and record.get("role") in ("hitter", "pitcher")
            if single_role_mlb or key in orders:
                order = orders.get(key)
                if type(order) not in (int, float) or not -float_info.max <= order <= float_info.max:
                    return [f"players[{index}].context.order_by_preset.{key} must be finite"]
    return []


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
    if not isinstance(validation, dict):
        return problems + ["validation must be an object"]
    problems.extend(_additional_preset_problems(validation, players))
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


class PublicSnapshotStore:
    """Loads the ValuCast public dynasty snapshot.

    `is_available` means the snapshot is structurally valid. `ready_for_live_consumers`
    is stricter and controls whether Dynasty/Prospects routes may consume it
    instead of the DD feed. Buys are gated separately by ValuCastBuyStore.
    """

    def __init__(self, path: str | Path) -> None:
        self._rows: list[PublicSnapshotRow] = []
        self._by_id: dict[str, PublicSnapshotRow] = {}
        self._is_available = False
        self._ready_for_live_consumers = False
        self._generated_at: str | None = None
        self._schema_version: str | None = None
        self._validation: dict = {}
        self.additional_dynasty_presets = frozenset()
        self._load(Path(path))

    def _load(self, path: Path) -> None:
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

        rows = []
        try:
            # A manual exclusion can take effect before the next snapshot is built.
            for record in eligible_board_records(raw["players"], read_ineligible_ids()):
                rows.append(PublicSnapshotRow.from_snapshot(record))
        except Exception as exc:  # noqa: BLE001
            logger.warning("ValuCast public snapshot row parsing failed: %s", exc)
            return

        rows.sort(key=lambda row: row.rank)
        self._rows = rows
        self._by_id = {row.id: row for row in rows}
        self._generated_at = raw.get("generated_at")
        self._schema_version = raw.get("schema_version")
        self._validation = raw.get("validation") or {}
        # The validator checks every native value before an advertised preset can be served.
        if rows:
            self.additional_dynasty_presets = frozenset(ADDITIONAL_DYNASTY_PRESET_LABELS).intersection(
                self._validation.get("dynasty_value_presets", ())
            )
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
