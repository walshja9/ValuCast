"""Shadow ValuCast MLB dynasty value layer.

This layer turns ValuCast's own MLB projection valuation into a versioned
artifact. It intentionally does not consume DD ranks, DD values, or public
market rankings.
"""
from __future__ import annotations

import json
import math
import os
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from league_values.engine import ValuationEngine
from league_values.models import LeagueConfig, PlayerPool, PlayerProjection, ScoringMode, ValuationResult
from league_values.playing_time import filter_by_playing_time
from mlb import dynasty_recovery
from mlb.availability import (
    ARTIFACT_PATH as MLB_AVAILABILITY_PATH,
    availability_lookup as mlb_availability_lookup,
)
from mlb.value_table import (
    HORIZON_YEARS,
    VALUE_TABLE_PATH,
    cached_value_table,
    order_value,
    score as table_score,
    table_sha256,
    table_value,
)
from quality.finite import NonFiniteValueError, dumps_strict, require_all_finite, require_finite
from scraper import season as season_config
from scraper.season import context_season
from web.config_builder import build_config
from web.category_registry import DYNASTY_VALUE_PRESETS, expected_category_count
from web.projection_store import ProjectionStore

ROOT = Path(__file__).resolve().parents[1]
PROJECTION_PATH = ROOT / "data" / "projections" / "current.json"
ARTIFACT_PATH = ROOT / "data" / "models" / "valucast_mlb_dynasty_layer.json"
TRACK_RECORD_PATH = ROOT / "data" / "models" / "valucast_mlb_track_record.json"
ARCHIVE_DIR = ROOT / "data" / "prediction_archive" / "valucast_mlb_dynasty_layer"
IDENTITY_DATA_DIR = ROOT / "projections" / "data"
MISSING_MLBAM_EXCEPTIONS_PATH = ROOT / "data" / "manual" / "missing_mlbam_exceptions.json"
ESTABLISHED_HISTORY_PATH = ROOT / "data" / "models" / "valucast_mlb_established_history.json"

LAYER_NAME = "ValuCast MLB Dynasty Value Layer"
LAYER_VERSION = "0.7.0"
VALUE_SOURCE = "valucast_mlb_dynasty_horizon_v0_7"
# Chart method ID. Bump the revision by hand only when default (5x5) scoring changes
# broadly; labels, narrow fixes and LAYER_VERSION bumps do not bump it, because a new
# ID restarts every MLB chart line.
VALUE_METHOD_REVISION = 2


def value_method_id(phase: str, projection_source_kind: str) -> str:
    suffix = "-a3" if ESTABLISHED_PLAYERS else ""
    return f"mlb-5x5-r{VALUE_METHOD_REVISION}-{phase}-{projection_source_kind}{suffix}"


MIN_HITTER_PA = dynasty_recovery.MIN_HITTER_PA
MIN_SP_IP = dynasty_recovery.MIN_SP_IP
MIN_RP_IP = dynasty_recovery.MIN_RP_IP
ESTABLISHED_PLAYERS = True

ROS_STABILITY_BASE_WEIGHT = 0.35
ROS_STABILITY_MAX_WEIGHT = 0.70
ROS_STABILITY_UNDERPERFORMANCE_WEIGHT = 0.40
ROS_STABILITY_GAP_TO_MAX = 12.0
MIN_AGE_COVERAGE_RATE = 0.95
TRUE_TALENT_FLOOR_SHARE = 0.85
ESTABLISHED_HITTER_MIN_PA = 250
ESTABLISHED_SP_MIN_IP = 60
MLB_AVAILABILITY_MAX_DISCOUNT = 0.12
MLB_AVAILABILITY_HITTER_IL_DISCOUNT = 0.06
MLB_AVAILABILITY_PITCHER_IL_DISCOUNT = 0.10
MLB_AVAILABILITY_REHAB_DISCOUNT = 0.04
MLB_AVAILABILITY_60_DAY_EXTRA_DISCOUNT = 0.02


def _display_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return path.as_posix()


PITCHER_POOLS = {PlayerPool.PITCHER, PlayerPool.STARTER, PlayerPool.RELIEVER}
KEY_STATS = (
    "PA",
    "R",
    "HR",
    "RBI",
    "SB",
    "AVG",
    "OBP",
    "OPS",
    "IP",
    "W",
    "QS",
    "SV",
    "HLD",
    "K",
    "ERA",
    "WHIP",
)
ROS_RATE_STATS = {
    "AVG",
    "OBP",
    "SLG",
    "OPS",
    "ERA",
    "WHIP",
    "K_BB",
    "K_9",
    "BB_9",
}
TRUE_TALENT_TARGET_VOLUME = {
    PlayerPool.HITTER: 600.0,
    PlayerPool.STARTER: 180.0,
    PlayerPool.PITCHER: 160.0,
    PlayerPool.RELIEVER: 65.0,
}


def _finite_float(value: Any) -> float | None:
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(numeric):
        return None
    return numeric


def _round(value: float | None, digits: int = 2) -> float | None:
    if value is None:
        return None
    return round(value, digits)


def _date_part(value: str | None) -> str | None:
    if not value:
        return None
    text = str(value)
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        return text[:10] if len(text) >= 10 else None


def _season_from_generated_at(value: str | None) -> int:
    date_part = _date_part(value)
    if date_part:
        try:
            return context_season(int(date_part[:4]))
        except ValueError:
            pass
    return context_season()


def _generated_at(store: ProjectionStore, generated_at: str | None = None) -> str:
    if generated_at:
        return generated_at
    if store.as_of:
        return store.as_of
    return datetime.now(timezone.utc).isoformat()


def _role(player: PlayerProjection) -> str:
    return "pitcher" if player.pool in PITCHER_POOLS else "hitter"


def _coerce_age(value: Any) -> int | None:
    try:
        age = int(value)
    except (TypeError, ValueError):
        return None
    if age < 16 or age > 55:
        return None
    return age


def _player_age(
    player: PlayerProjection,
    identities: dict[str, dict],
    season: int,
) -> tuple[int | None, str]:
    metadata_age = _coerce_age(player.metadata.get("age"))
    if metadata_age is not None and not season_config.is_preseason():
        return metadata_age, "projection_metadata"

    mlbam_id = player.metadata.get("mlbam_id")
    if mlbam_id in (None, ""):
        return None, "missing_mlbam_id"
    identity = identities.get(str(mlbam_id)) or {}
    from projections.data.identity import age_for

    identity_age = age_for(identity.get("birth_date"), season)
    if identity_age is not None:
        return identity_age, "valucast_identity_birth_date"
    return None, "missing_identity_birth_date"


def _seasonal_age(birth_date: str | None, season: int) -> int | None:
    """Completed years on June 30 of the season (the history table's age basis), parsed like identity.age_for."""
    if not birth_date:
        return None
    try:
        year, month, day = (int(x) for x in birth_date.split("-"))
    except (ValueError, AttributeError):
        return None
    return season - year - ((6, 30) < (month, day))


def _attach_ages(
    players: Iterable[PlayerProjection],
    identities: dict[str, dict],
    season: int,
) -> list[PlayerProjection]:
    enriched = []
    for player in players:
        age, source = _player_age(player, identities, season)
        mlbam_id = player.metadata.get("mlbam_id")
        identity = (
            identities.get(str(mlbam_id)) or {}
            if mlbam_id not in (None, "") else {}
        )
        birth_date = identity.get("birth_date")
        seasonal_age = _seasonal_age(birth_date, season)
        # In season, a missing or unparsable birth date falls back to the projection row's age.
        if seasonal_age is None and not season_config.is_preseason():
            seasonal_age = _coerce_age(player.metadata.get("age"))
        metadata = dict(player.metadata)
        metadata["age"] = age
        metadata["age_source"] = source
        metadata["seasonal_age"] = seasonal_age
        enriched.append(replace(player, metadata=metadata))
    return enriched


def identity_key(player: PlayerProjection) -> tuple[str, str] | None:
    mlbam_id = player.metadata.get("mlbam_id")
    role = _role(player)
    if mlbam_id in (None, ""):
        return None
    return str(mlbam_id), role


def _track_record_lookup(track_record: dict | None) -> dict[tuple[str, str], dict]:
    lookup = {}
    for row in (track_record or {}).get("profiles") or []:
        key = _track_record_key(row)
        if key:
            lookup[key] = row
    return lookup


def _track_record_key(row: dict) -> tuple[str, str] | None:
    mlbam_id = row.get("mlbam_id")
    role = row.get("role")
    if mlbam_id in (None, "") or role not in {"hitter", "pitcher"}:
        return None
    return str(mlbam_id), role


def _track_record_component(profile: dict | None) -> dict:
    if not profile:
        return {
            "present": False,
        }
    return {
        "present": True,
        "experience_band": profile.get("experience_band"),
        "track_record_certainty": _round(_finite_float(profile.get("track_record_certainty"))),
        "track_record_floor_score": _round(_finite_float(profile.get("track_record_floor_score"))),
        "volume": profile.get("volume") or {},
        "source": profile.get("source"),
    }


def _availability_discount(player: PlayerProjection, profile: dict | None) -> float:
    if not profile:
        return 0.0
    status = str(profile.get("status") or "").lower()
    if status == "rehab":
        discount = MLB_AVAILABILITY_REHAB_DISCOUNT
    elif status == "injured":
        discount = (
            MLB_AVAILABILITY_PITCHER_IL_DISCOUNT
            if _role(player) == "pitcher"
            else MLB_AVAILABILITY_HITTER_IL_DISCOUNT
        )
        if "60-day" in str(profile.get("list_type") or "").lower():
            discount += MLB_AVAILABILITY_60_DAY_EXTRA_DISCOUNT
    else:
        return 0.0
    return round(max(0.0, min(MLB_AVAILABILITY_MAX_DISCOUNT, discount)), 4)


def _availability_risk_level(discount: float) -> str:
    if discount >= 0.08:
        return "high"
    if discount >= 0.04:
        return "medium"
    if discount > 0:
        return "low"
    return "clear"


def _availability_component(profile: dict | None, discount: float, score_before: float) -> dict:
    if not profile:
        return {"present": False}
    component = {
        "present": True,
        "status": profile.get("status"),
        "active_injury_risk": profile.get("active_injury_risk") is True,
        "risk_discount": round(discount, 4),
        "risk_level": _availability_risk_level(discount),
        "list_type": profile.get("list_type"),
        "transaction_id": profile.get("transaction_id"),
        "transaction_date": profile.get("transaction_date"),
        "effective_date": profile.get("effective_date"),
        "note": profile.get("hold_note") or profile.get("description"),
        "source": profile.get("source"),
    }
    if discount > 0:
        component["score_before_availability_adjustment"] = round(score_before, 2)
    return component


def _volume(player: PlayerProjection) -> float:
    if player.pool is PlayerPool.HITTER:
        return player.stats.get("PA", 0.0) or player.stats.get("AB", 0.0)
    return player.stats.get("IP", 0.0)


def _playing_time_reliability(player: PlayerProjection) -> float:
    volume = _volume(player)
    if player.pool is PlayerPool.HITTER:
        regression = 150.0
    elif _is_reliever_only(player):
        regression = 20.0
    else:
        regression = 45.0
    if volume <= 0:
        return 0.0
    return round(100.0 * volume / (volume + regression), 2)


def _confidence(player: PlayerProjection, reliability: float) -> str:
    has_ros = bool(player.metadata.get("has_ros"))
    if reliability >= 80 and has_ros:
        return "high"
    if reliability >= 60:
        return "medium"
    return "low"


def _percentile(values: list[float], percentile: float) -> float:
    if not values:
        return 0.0
    require_all_finite(values, "dynasty percentile input")
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * percentile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[int(position)]
    fraction = position - lower
    return ordered[lower] * (1.0 - fraction) + ordered[upper] * fraction


def _scale_value(value: float, floor: float, ceiling: float) -> float:
    require_finite(value, "dynasty scale value")
    require_finite(floor, "dynasty scale floor")
    require_finite(ceiling, "dynasty scale ceiling")
    if ceiling <= floor:
        return 50.0
    return max(0.0, min(100.0, 100.0 * (value - floor) / (ceiling - floor)))


def _assert_finite_projection_stats(players: Iterable[PlayerProjection]) -> None:
    bad = []
    for player in players:
        bad.extend(f"{player.id}.{key}=dropped" for key in player.dropped_stats)
        bad.extend(
            f"{player.id}.{key}={value}"
            for key, value in player.stats.items()
            if not math.isfinite(value)
        )
    if bad:
        raise NonFiniteValueError(
            f"{len(bad)} non-finite projection stat(s), first 10: {', '.join(bad[:10])}"
        )


def _projection_stats(player: PlayerProjection) -> dict[str, float]:
    return {
        key: round(value, 3)
        for key in KEY_STATS
        if (value := _finite_float(player.stats.get(key))) is not None
    }


def _ros_projection_stats(player: PlayerProjection) -> dict[str, float]:
    return {
        key: value
        for key, raw in (player.metadata.get("stats_ros") or {}).items()
        if (value := _finite_float(raw)) is not None
    }


def _true_talent_target_volume(player: PlayerProjection) -> float:
    target = TRUE_TALENT_TARGET_VOLUME.get(player.pool, TRUE_TALENT_TARGET_VOLUME[PlayerPool.PITCHER])
    return max(target, _volume(player))


def _annualized_ros_projection_stats(player: PlayerProjection) -> tuple[dict[str, float], float]:
    stats = _ros_projection_stats(player)
    if not stats:
        return {}, 1.0
    ros_volume = stats.get("PA") if player.pool is PlayerPool.HITTER else stats.get("IP")
    ros_volume = _finite_float(ros_volume)
    target_volume = _true_talent_target_volume(player)
    if ros_volume is None or ros_volume <= 0 or target_volume <= 0:
        return {}, 1.0
    scale = target_volume / ros_volume
    annualized = {}
    for key, value in stats.items():
        annualized[key] = value if key in ROS_RATE_STATS else value * scale
    return annualized, round(scale, 4)


def _ros_players(players: Iterable[PlayerProjection]) -> list[PlayerProjection]:
    out = []
    for player in players:
        stats, scale = _annualized_ros_projection_stats(player)
        if stats:
            metadata = dict(player.metadata)
            metadata["ros_true_talent_annualization_scale"] = scale
            out.append(replace(player, stats=stats, metadata=metadata))
    return out


def _ros_lookup(
    engine: ValuationEngine,
    players: Iterable[PlayerProjection],
    league: LeagueConfig | None = None,
) -> dict[tuple[str, str], ValuationResult]:
    ros_results = engine.value_players(
        _ros_players(players),
        league or build_config(mode="categories"),
    )
    for result in ros_results:
        require_finite(result.total_value, f"dynasty ROS engine {result.player.id}.total_value")
    return {
        key: result
        for result in ros_results
        if (key := identity_key(result.player))
    }


def _ros_stability_weight(current_value: float, ros_value: float | None) -> float:
    if ros_value is None:
        return 0.0
    gap = current_value - ros_value
    if gap <= 0:
        return ROS_STABILITY_UNDERPERFORMANCE_WEIGHT
    extra = min(1.0, gap / ROS_STABILITY_GAP_TO_MAX)
    return round(
        ROS_STABILITY_BASE_WEIGHT
        + extra * (ROS_STABILITY_MAX_WEIGHT - ROS_STABILITY_BASE_WEIGHT),
        4,
    )


def _stability_adjusted_result(
    result: ValuationResult,
    ros_by_key: dict[tuple[str, str], ValuationResult],
) -> tuple[ValuationResult, dict[str, Any]]:
    key = identity_key(result.player)
    ros_result = ros_by_key.get(key) if key else None
    ros_value = ros_result.total_value if ros_result is not None else None
    current_value = result.total_value
    ros_weight = _ros_stability_weight(current_value, ros_value)
    adjusted_value = (
        current_value
        if ros_value is None
        else current_value * (1.0 - ros_weight) + ros_value * ros_weight
    )
    reliability = _playing_time_reliability(result.player)
    floor_value = _established_true_talent_floor(result.player, ros_value, reliability)
    floor_applied = False
    if floor_value is not None and adjusted_value < floor_value:
        adjusted_value = floor_value
        floor_applied = True
    return (
        replace(result, total_value=adjusted_value),
        {
            "current_season_category_value": round(current_value, 4),
            "ros_category_value": _round(ros_value, 4),
            "ros_value_kind": "annualized_true_talent",
            "ros_true_talent_annualization_scale": (
                (ros_result.player.metadata or {}).get("ros_true_talent_annualization_scale")
                if ros_result is not None
                else None
            ),
            "ros_stability_weight": ros_weight,
            "stability_adjusted_category_value": round(adjusted_value, 4),
            "stability_adjustment": round(adjusted_value - current_value, 4),
            "true_talent_floor_value": _round(floor_value, 4),
            "true_talent_floor_applied": floor_applied,
        },
    )


def _is_reliever_only(player: PlayerProjection) -> bool:
    return player.pool is PlayerPool.RELIEVER or (
        player.pool is PlayerPool.PITCHER
        and "RP" in player.positions and "SP" not in player.positions
    )


def _is_starter(player: PlayerProjection) -> bool:
    return player.pool is PlayerPool.STARTER or (
        player.pool is PlayerPool.PITCHER and "SP" in player.positions
    )


def _established_players(
    players: Iterable[PlayerProjection],
    eligible: Iterable[PlayerProjection],
    history: dict,
    *,
    recovery: tuple[dict, dict] | None = None,
) -> list[PlayerProjection]:
    """Use the existing workload formula after selecting the eligible role."""
    if not isinstance(history, dict) or history.get("schema_version") != 1:
        raise ValueError("Invalid established-player history schema")
    latest = history.get("latest_completed_season")
    if isinstance(latest, bool) or not isinstance(latest, int) or latest != season_config.CONTEXT_SEASON:
        raise ValueError("Established-player history season does not match the completed season")
    coefficients = history.get("coefficients")
    histories = history.get("players")
    if not isinstance(coefficients, dict) or not isinstance(histories, dict):
        raise ValueError("Invalid established-player history payload")
    for role in ("H", "SP", "RP"):
        fitted = coefficients.get(role)
        if not isinstance(fitted, dict) or any(
            isinstance(fitted.get(key), bool) or not isinstance(fitted.get(key), (int, float))
            or not math.isfinite(fitted[key]) for key in ("a", "b1", "b2")
        ):
            raise ValueError(f"Invalid established-player coefficient for {role}")
    years = {str(latest - offset) for offset in range(3)}
    for role_rows in histories.values():
        if not isinstance(role_rows, dict):
            raise ValueError("Invalid established-player history workload")
        for role, seasons in role_rows.items():
            if role not in coefficients or not isinstance(seasons, dict) or not seasons.keys() <= years:
                raise ValueError("Invalid established-player history workload")
            if any(isinstance(value, bool) or not isinstance(value, (int, float))
                   or not math.isfinite(value) or value < 0 for value in seasons.values()):
                raise ValueError("Invalid established-player history workload")

    passing = {id(player) for player in eligible}
    out = []
    for player in players:
        if id(player) in passing:
            out.append(player)
            continue
        mlbam_id = player.metadata.get("mlbam_id")
        if mlbam_id in (None, ""):
            continue
        role = dynasty_recovery.established_role(player)
        if recovery is not None and role != "H":
            previous, roster = recovery
            pid = str(mlbam_id)
            chosen = dynasty_recovery.recovery_role(pid, player.stats, role, previous, history, roster)
            if chosen is None:
                continue
            if not dynasty_recovery.qualifies(previous, pid, role):
                if player.stats.get("IP", 0) <= 0:
                    continue
                if player.metadata.get("seasonal_age") is None:
                    raise ValueError(f"Recovered pitcher missing seasonal age for {pid}")
                player = replace(player, metadata={**player.metadata, "team": roster["clubs"][pid]})
                if chosen != role:
                    player = replace(player, pool=PlayerPool.RELIEVER, positions=("RP",))
                    role = chosen
        seasons = histories.get(str(mlbam_id), {}).get(role, {})
        workloads = [seasons.get(str(latest - offset), 0) for offset in range(3)]
        annual, cumulative = (150, 300) if role == "H" else (30, 60)
        if workloads[0] < annual and sum(workloads) < cumulative:
            continue
        original = player.stats.get("PA" if role == "H" else "IP", 0.0)
        if original <= 0:
            continue  # no projected rates to keep; the player stays off, as before
        fitted = coefficients[role]
        workload = max(0.0, fitted["a"] + fitted["b1"] * workloads[0] + fitted["b2"] * workloads[1])
        scale = workload / original
        stats = {key: value if key in ROS_RATE_STATS else value * scale for key, value in player.stats.items()}
        stats["PA" if role == "H" else "IP"] = workload
        metadata = dict(player.metadata)
        metadata["established_workload"] = {
            "role": role, "latest_completed_season": latest, "history": seasons,
            "original_workload": original, "workload": workload, "scale": scale,
            "coefficients": fitted, "coefficient_sha256": history.get("coefficient_sha256"),
        }
        out.append(replace(player, stats=stats, metadata=metadata))
    _assert_finite_projection_stats(out)
    return out


def _starter_workload_drop(player: PlayerProjection, history: dict) -> dict | None:
    """Display evidence for an ordinary starter meeting the workload-drop study thresholds."""
    if not _is_starter(player) or _is_reliever_only(player):
        return None
    latest = history["latest_completed_season"]
    roles = history["players"].get(str(player.metadata.get("mlbam_id")), {})
    starters = roles.get("SP", {})
    prior_regular = [ip for year, ip in starters.items() if int(year) < latest and ip >= 120]
    if not prior_regular:
        return None
    # There are at most two reference seasons, so their mean is also their median.
    reference = sum(prior_regular) / len(prior_regular)
    last_ip = starters.get(str(latest), 0) + roles.get("RP", {}).get(str(latest), 0)
    projected = player.stats.get("IP", 0)
    if last_ip >= reference / 2 or not MIN_SP_IP <= projected < .75 * reference:
        return None
    return {"role": "SP", "latest_completed_season": latest, "history": starters, "workload": projected}


def _established_true_talent_floor(
    player: PlayerProjection,
    ros_value: float | None,
    reliability: float,
) -> float | None:
    if ros_value is None or ros_value <= 0 or reliability < 70.0:
        return None
    age = _coerce_age(player.metadata.get("age"))
    if age is None:
        return None
    if player.pool is PlayerPool.HITTER:
        if age > 33 or _volume(player) < ESTABLISHED_HITTER_MIN_PA:
            return None
    elif _is_starter(player) and not _is_reliever_only(player):
        if age > 31 or _volume(player) < ESTABLISHED_SP_MIN_IP:
            return None
    else:
        return None
    return ros_value * TRUE_TALENT_FLOOR_SHARE




def _category_drivers(result: ValuationResult) -> list[str]:
    drivers = []
    for category, value in sorted(
        result.category_values.items(),
        key=lambda item: abs(item[1]),
        reverse=True,
    ):
        if abs(value) < 0.05:
            continue
        drivers.append(f"{category} {value:+.2f}")
        if len(drivers) >= 4:
            break
    return drivers


def _dedupe_results(
    results: Iterable[ValuationResult],
) -> tuple[list[ValuationResult], list[PlayerProjection], int]:
    by_key: dict[tuple[str, str], ValuationResult] = {}
    missing_identity_players: list[PlayerProjection] = []
    duplicate_identity_count = 0
    for result in results:
        key = identity_key(result.player)
        if key is None:
            missing_identity_players.append(result.player)
            continue
        previous = by_key.get(key)
        if previous is not None:
            duplicate_identity_count += 1
            if result.total_value <= previous.total_value:
                continue
        by_key[key] = result
    return list(by_key.values()), missing_identity_players, duplicate_identity_count


def _clean_missing_mlbam_exceptions(payload: Any) -> dict[str, dict]:
    """Validate the reviewed list; one bad entry rejects the whole file."""
    if not isinstance(payload, dict):
        raise ValueError("top level is not an object")
    for feed_id, entry in payload.items():
        if not isinstance(entry, dict):
            raise ValueError(f"entry {feed_id!r} is not an object")
        for field in ("name", "reason"):
            if not isinstance(entry.get(field), str) or not entry[field].strip():
                raise ValueError(f"entry {feed_id!r} has no {field}")
        if entry.get("role") not in ("hitter", "pitcher"):
            raise ValueError(f"entry {feed_id!r} has a bad role")
        added = entry.get("added")
        if not isinstance(added, str) or len(added) != 10:
            raise ValueError(f"entry {feed_id!r} has a bad added date")
        datetime.strptime(added, "%Y-%m-%d")
    return payload


def load_missing_mlbam_exceptions(
    path: Path = MISSING_MLBAM_EXCEPTIONS_PATH,
) -> tuple[dict[str, dict], str | None]:
    """Reviewed feed players known to have no MLBAM id yet, keyed by feed id.

    Fail closed: no file means no exceptions; an unusable file means no
    exceptions at all plus an error string, so every id-less row still blocks.
    """
    if not path.exists():
        return {}, None
    try:
        return _clean_missing_mlbam_exceptions(
            json.loads(path.read_text(encoding="utf-8-sig"))
        ), None
    except (OSError, ValueError) as exc:
        return {}, f"{path.name} could not be used: {exc}"


def _missing_mlbam_validation(
    missing_players: list[PlayerProjection],
    exceptions: dict[str, dict],
    exception_error: str | None,
) -> dict[str, Any]:
    excepted = []
    blocking = []
    for player in missing_players:
        entry = exceptions.get(player.id)
        role = _role(player)
        if (
            entry
            and entry["role"] == role
            and entry["name"].strip().casefold() == player.name.strip().casefold()
        ):
            excepted.append(
                {
                    "id": player.id,
                    "name": player.name,
                    "role": role,
                    "reason": entry["reason"],
                    "added": entry["added"],
                }
            )
        else:
            blocking.append({"id": player.id, "name": player.name, "role": role})
    matched_ids = {row["id"] for row in excepted}
    return {
        "missing_mlbam_count": len(missing_players),
        "missing_mlbam_blocking_count": len(blocking),
        "missing_mlbam_excepted": sorted(excepted, key=lambda row: row["id"]),
        "missing_mlbam_blocking": sorted(blocking, key=lambda row: row["id"]),
        "unused_missing_mlbam_exceptions": [
            {"id": feed_id, "name": entry["name"]}
            for feed_id, entry in sorted(exceptions.items())
            if feed_id not in matched_ids
        ],
        "missing_mlbam_exception_error": exception_error,
    }


def _dynasty_preset_league(preset_id: str) -> LeagueConfig:
    preset = DYNASTY_VALUE_PRESETS[preset_id]
    league = build_config(**preset)
    expected_count = expected_category_count(preset_id)
    if expected_count is not None and len(league.categories) != expected_count:
        raise ValueError(
            f"Dynasty preset {preset_id!r} resolved {len(league.categories)} "
            f"categories; expected {expected_count}."
        )
    return league


def _dollar_step(hitter_results, pitcher_results, *, points: bool, league: dict) -> dict:
    """Price deduped raw values without changing result order or inputs."""
    for group in (hitter_results, pitcher_results):
        for result in group:
            require_finite(result.total_value, f"dynasty dollar input {result.player.id}.total_value")
    hitters = sorted(hitter_results, key=lambda result: -result.total_value)
    pitchers = sorted(pitcher_results, key=lambda result: -result.total_value)
    hitter_slots, pitcher_slots = league["hitters"], league["pitchers"]
    n_h = min(hitter_slots, max(0, len(hitters) - 1))
    n_p = min(pitcher_slots, max(0, len(pitchers) - 1))
    hitter_replacement = hitters[n_h].total_value if hitters else None
    pitcher_replacement = pitchers[n_p].total_value if pitchers else None
    position_replacement = {}
    for position, slots in league["position_slots"].items():
        values = [
            result.total_value for result in hitters
            if position in result.player.positions
        ]
        if len(values) > slots:
            position_replacement[position] = values[slots]

    hitter_vars = [
        result.total_value - min(
            [hitter_replacement] + [
                position_replacement[position]
                for position in result.player.positions
                if position in position_replacement
            ]
        )
        for result in hitter_results
    ]
    pitcher_vars = [
        result.total_value - pitcher_replacement for result in pitcher_results
    ]
    positive_h = sum(value for value in hitter_vars if value > 0)
    positive_p = sum(value for value in pitcher_vars if value > 0)
    money = league["teams"] * league["budget"]
    # An empty group pays nothing: its rate is 0.0 (its replacement level stays None).
    rate_h = rate_p = 0.0
    if points:
        positive = positive_h + positive_p
        rate = (
            (money * (n_h + n_p) / (hitter_slots + pitcher_slots) - n_h - n_p)
            / positive
            if positive else 0.0
        )
        rate_h = rate if hitters else 0.0
        rate_p = rate if pitchers else 0.0
    else:
        if positive_h:
            rate_h = (
                league["hitter_share"] * money * n_h / hitter_slots - n_h
            ) / positive_h
        if positive_p:
            rate_p = (
                (1.0 - league["hitter_share"]) * money * n_p / pitcher_slots - n_p
            ) / positive_p

    return {
        "hitter_dollars": [1.0 + value * rate_h for value in hitter_vars],
        "pitcher_dollars": [1.0 + value * rate_p for value in pitcher_vars],
        "hitter_replacement": hitter_replacement,
        "pitcher_replacement": pitcher_replacement,
        "position_replacement": position_replacement,
        "dollars_per_unit": {"hitter": rate_h, "pitcher": rate_p},
    }


def _scores_for_config(
    engine: ValuationEngine,
    eligible: Iterable[PlayerProjection],
    league: LeagueConfig,
    season: int,
    track_record_by_key: dict[tuple[str, str], dict] | None = None,
    availability_by_mlbam: dict[str, dict] | None = None,
    details: dict[str, Any] | None = None,
    *,
    preset_id,
    order_by_key: dict[tuple[str, str], float] | None = None,
    ten_year_by_key: dict[tuple[str, str], float] | None = None,
) -> dict[tuple[str, str], float]:
    players = list(eligible)
    track_record_by_key = track_record_by_key or {}
    availability_by_mlbam = availability_by_mlbam or {}
    table = cached_value_table()

    results = engine.value_players(players, league)
    for result in results:
        require_finite(result.total_value, f"dynasty engine {result.player.id}.total_value")
    ros_by_key = {} if season_config.is_preseason() else _ros_lookup(engine, players, league)
    stability_by_player_id: dict[str, dict[str, Any]] = {}
    adjusted_results = []
    for result in results:
        adjusted, stability = _stability_adjusted_result(result, ros_by_key)
        require_finite(adjusted.total_value, f"dynasty adjusted {adjusted.player.id}.total_value")
        adjusted_results.append(adjusted)
        stability_by_player_id[adjusted.player.id] = stability

    deduped, missing_identity_players, duplicate_identity_count = _dedupe_results(adjusted_results)
    hitters = [result for result in deduped if _role(result.player) == "hitter"]
    pitchers = [result for result in deduped if _role(result.player) == "pitcher"]
    dollars = _dollar_step(
        hitters,
        pitchers,
        points=league.scoring_mode is ScoringMode.POINTS,
        league=table["league"],
    )

    score_by_key: dict[tuple[str, str], float] = {}
    rows = []
    for group, group_dollars in (
        (hitters, dollars["hitter_dollars"]),
        (pitchers, dollars["pitcher_dollars"]),
    ):
        for result, season_dollars in zip(group, group_dollars):
            player = result.player
            key = identity_key(player)
            track_record_profile = track_record_by_key.get(key, {}) if track_record_by_key else None
            table_role = (
                "H" if _role(player) == "hitter"
                else "RP" if _is_reliever_only(player) else "SP"
            )
            seasonal_age = player.metadata.get("seasonal_age")
            if seasonal_age is not None:
                require_finite(seasonal_age, f"dynasty {player.id}.seasonal_age")
            require_finite(season_dollars, f"dynasty {player.id}.dollars")
            value = require_finite(
                table_value(table, table_role, seasonal_age, season_dollars),
                f"dynasty {player.id}.table_value",
            )
            availability_profile = availability_by_mlbam.get(str(player.metadata.get("mlbam_id")))
            discount = _availability_discount(player, availability_profile)
            T = require_finite(value * (1.0 - discount), f"dynasty {player.id}.T")
            order = require_finite(
                order_value(T, season_dollars, table["order_weight"]),
                f"dynasty {player.id}.order",
            )
            score = require_finite(table_score(table, preset_id, order), f"dynasty {player.id}.score")
            score_before = score
            if discount > 0:
                order_before = require_finite(
                    order_value(value, season_dollars, table["order_weight"]),
                    f"dynasty {player.id}.order_before_availability",
                )
                score_before = require_finite(
                    table_score(table, preset_id, order_before),
                    f"dynasty {player.id}.score_before_availability",
                )
            availability_component = _availability_component(
                availability_profile,
                discount,
                score_before,
            )
            chain = {
                "table_role": table_role,
                "seasonal_age": seasonal_age,
                "dollars": season_dollars,
                "table_value": value,
                "availability_discount": discount,
                "T": T,
                "order": order,
            }
            if key:
                score_by_key[key] = score
                if order_by_key is not None:
                    order_by_key[key] = order
                if ten_year_by_key is not None:
                    ten_year_by_key[key] = T
            rows.append({
                "result": result,
                "stability": stability_by_player_id.get(player.id, {}),
                "track_record_profile": track_record_profile,
                "availability_component": availability_component,
                "chain": chain,
                "score": score,
            })

    rows.sort(key=lambda row: (
        -row["chain"]["order"],
        str(row["result"].player.name),
        str(row["result"].player.metadata.get("mlbam_id")),
    ))
    for rank, row in enumerate(rows, 1):
        row["rank"] = rank
    if isinstance(details, dict):
        details.update({
            "rows": rows,
            "replacement": {
                name: dollars[name] for name in (
                    "hitter_replacement", "pitcher_replacement",
                    "position_replacement", "dollars_per_unit",
                )
            },
            "stability_by_player_id": stability_by_player_id,
            "missing_identity_players": missing_identity_players,
            "duplicate_identity_count": duplicate_identity_count,
        })

    return score_by_key


def _row(
    result: ValuationResult,
    score: float,
    chain: dict[str, Any],
    rank: int,
    stability: dict[str, Any] | None = None,
    track_record_profile: dict | None = None,
    availability_component: dict | None = None,
    projection_source_kind: str = "valucast_current_projection",
) -> dict:
    player = result.player
    role = _role(player)
    mlbam_id = str(player.metadata.get("mlbam_id"))
    age = _coerce_age(player.metadata.get("age"))
    reliability = _playing_time_reliability(player)
    drivers = _category_drivers(result)
    drivers.append(f"playing time reliability {reliability:.0f}")
    components = {
        "playing_time_reliability": reliability,
        "season_category_value": round(result.total_value, 4),
        "projection_stability": stability or {},
        "track_record": _track_record_component(track_record_profile),
        "age_source": player.metadata.get("age_source"),
        "chain": {
            name: round(value, 6) if isinstance(value, float) else value
            for name, value in chain.items()
        },
    }
    if "established_workload" in player.metadata:
        components["established_workload"] = player.metadata["established_workload"]
    if availability_component:
        discount = _finite_float(availability_component.get("risk_discount")) or 0.0
        components["availability"] = availability_component
        components["availability_risk_discount"] = round(discount, 4)
        components["availability_adjusted"] = discount > 0
        if availability_component.get("score_before_availability_adjustment") is not None:
            components["score_before_availability_adjustment"] = availability_component[
                "score_before_availability_adjustment"
            ]
    return {
        "id": f"vc_mlb_{mlbam_id}_{role}",
        "player_type": "mlb",
        "name": player.name,
        "mlbam_id": int(mlbam_id) if mlbam_id.isdigit() else mlbam_id,
        "role": role,
        "pool": player.pool.value,
        "positions": list(player.positions),
        "team": player.metadata.get("team") or "",
        "mlb_team": player.metadata.get("team") or "",
        "age": age,
        "rank": rank,
        "score": round(score, 2),
        "value": round(score, 2),
        "value_scale": "0_100_valucast_mlb_shadow_dynasty_score",
        "value_source": VALUE_SOURCE,
        "confidence": _confidence(player, reliability),
        "projection_value": round(result.total_value, 4),
        "components": components,
        "stat_line": {
            "source": projection_source_kind,
            "stats": _projection_stats(player),
            "category_values": {
                category: round(value, 4)
                for category, value in result.category_values.items()
            },
            "raw_values": {
                category: _round(value, 4)
                for category, value in result.raw_values.items()
            },
        },
        "drivers": drivers[:5],
    }


def build_mlb_dynasty_layer(
    players: Iterable[PlayerProjection],
    generated_at: str,
    identities: dict[str, dict] | None = None,
    track_record: dict | None = None,
    availability: dict | None = None,
    projection_source: str = "data/projections/current.json",
    projection_source_kind: str = "valucast_current_projection",
    missing_mlbam_exceptions: dict[str, dict] | None = None,
    missing_mlbam_exception_error: str | None = None,
    established_history: dict | None = None,
    recovery_roster: dict | None = None,
) -> dict:
    preseason = season_config.is_preseason()
    phase = "preseason" if preseason else "in_season"
    season = season_config.TARGET_SEASON if preseason else _season_from_generated_at(generated_at)
    if recovery_roster is not None:
        identities = dict(identities or {})
        for pid, birth_date in recovery_roster["birth_dates"].items():
            record = identities.get(pid) or {}
            if record.get("birth_date") and record["birth_date"] != birth_date:
                raise ValueError(f"Recovered pitcher has inconsistent birth dates for {pid}")
            identities[pid] = {**record, "birth_date": birth_date}
    players = _attach_ages(players, identities or {}, season)
    _assert_finite_projection_stats(players)
    track_record_by_key = _track_record_lookup(track_record)
    availability_by_mlbam = mlb_availability_lookup(availability)
    eligible = dynasty_recovery.volume_qualifiers(players)
    if ESTABLISHED_PLAYERS:
        if established_history is None:
            established_history = json.loads(ESTABLISHED_HISTORY_PATH.read_text(encoding="utf-8"))
        recovery = None
        if recovery_roster is not None:
            if projection_source_kind != "valucast_current_projection":
                raise ValueError("Recovery is limited to current Dynasty projections")
            recovery = (established_history, recovery_roster)
            established_history = dynasty_recovery.split_history(
                established_history, json.loads(dynasty_recovery.SPLITS.read_bytes())
            )
        eligible = _established_players(players, eligible, established_history, recovery=recovery)
    engine = ValuationEngine()
    table = cached_value_table()
    preset_ids = list(DYNASTY_VALUE_PRESETS)
    preset_leagues = {
        preset_id: _dynasty_preset_league(preset_id)
        for preset_id in preset_ids
    }
    preset_scores: dict[str, dict[tuple[str, str], float]] = {}
    preset_orders: dict[str, dict[tuple[str, str], float]] = {}
    preset_ten_year: dict[str, dict[tuple[str, str], float]] = {}
    default_details: dict[str, Any] = {}
    for preset_id in preset_ids:
        orders = preset_orders[preset_id] = {}
        ten_year = preset_ten_year[preset_id] = {}
        preset_scores[preset_id] = _scores_for_config(
            engine,
            eligible,
            preset_leagues[preset_id],
            season,
            track_record_by_key,
            availability_by_mlbam,
            default_details if preset_id == "5x5" else None,
            preset_id=preset_id,
            order_by_key=orders,
            ten_year_by_key=ten_year,
        )

    rows = default_details.get("rows", [])
    missing_identity_players = default_details.get("missing_identity_players", [])
    duplicate_identity_count = default_details.get("duplicate_identity_count", 0)

    board = []
    for scored in rows:
        result = scored["result"]
        row = _row(
            result,
            scored["score"],
            scored["chain"],
            scored["rank"],
            scored["stability"],
            scored["track_record_profile"],
            scored["availability_component"],
            projection_source_kind,
        )
        key = identity_key(result.player)
        value_by_preset = {}
        for preset_id in preset_ids:
            preset_value = preset_scores[preset_id].get(key)
            # BUG 1: omit (hide the chip) when this preset lacks a score for the
            # player instead of silently falling back to the default 5x5 value.
            if preset_value is None:
                continue
            value_by_preset[preset_id] = round(preset_value, 2)
        row["value_by_preset"] = value_by_preset
        row["order_by_preset"] = {
            preset_id: preset_orders[preset_id][key] for preset_id in value_by_preset
        }
        row["ten_year_value_by_preset"] = {
            preset_id: preset_ten_year[preset_id][key] for preset_id in value_by_preset
        }
        if ESTABLISHED_PLAYERS and "established_workload" not in row["components"]:
            workload = _starter_workload_drop(result.player, established_history)
            if workload:
                row["components"]["starter_workload"] = workload
        board.append(row)
    age_coverage_count = sum(1 for row in board if row.get("age") is not None)
    seasonal_age_count = sum(
        1 for row in board if row["components"]["chain"]["seasonal_age"] is not None
    )
    age_coverage_rate = round(age_coverage_count / len(board), 4) if board else 0.0
    availability_adjusted_count = sum(
        1
        for row in board
        if (row.get("components") or {}).get("availability_adjusted") is True
    )
    blockers = []
    if age_coverage_rate < MIN_AGE_COVERAGE_RATE:
        blockers.append(
            "ValuCast MLB age coverage is below the promotion threshold.",
        )
    track_record_validation = (track_record or {}).get("validation") or {}
    track_record_ready = bool(track_record_validation.get("ready_for_mlb_dynasty_layer"))
    if track_record and not track_record_ready:
        blockers.extend(
            track_record_validation.get("blockers")
            or ["ValuCast MLB track-record contract is not ready for dynasty-layer consumption."]
        )
    availability_validation = (availability or {}).get("validation") or {}
    availability_ready = bool(
        availability_validation.get("ready_for_mlb_dynasty_layer")
    )
    if availability and not availability_ready:
        blockers.extend(
            availability_validation.get("blockers")
            or ["ValuCast MLB availability contract is not ready for dynasty-layer consumption."]
        )
    ready_for_live_consumers = not blockers
    return {
        "status": "shadow_only",
        "layer_name": LAYER_NAME,
        "layer_version": LAYER_VERSION,
        "method_id": value_method_id(phase, projection_source_kind),
        "generated_at": generated_at,
        "value_by_preset_menu": preset_ids,
        "source_policy": {
            "kind": "valucast_mlb_projection_value",
            "projection_source": projection_source,
            "projection_source_kind": projection_source_kind,
            "track_record_source": (
                "data/models/valucast_mlb_track_record.json" if track_record else None
            ),
            "availability_source": (
                "data/models/valucast_mlb_availability.json" if availability else None
            ),
            "official_mlb_transactions_used_for_availability": bool(availability),
            "dd_values_used": False,
            "dd_ranks_used": False,
            "external_rankings_used_for_score": False,
            "market_values_used_for_score": False,
        },
        "value_contract": {
            "score_range": [0.0, 100.0],
            "value_kind": "multi_year_dynasty_horizon",
            "phase": phase,
            "horizon_years": HORIZON_YEARS,
            "horizon_year_weights": [
                {"offset": offset, "weight": table["discount"] ** offset}
                for offset in range(HORIZON_YEARS)
            ],
            "projection_value": (
                "Raw stability-adjusted engine value before replacement pricing and table lookup."
            ),
            "projection_stability": (
                "Before the season the raw full-season engine value is used with no ROS blend."
                if preseason else (
                    "Blends raw current-season engine value with the same player's annualized "
                    "ROS true-talent engine value before replacement pricing and table lookup; "
                    "larger current-over-ROS gaps receive larger pullbacks. "
                    "No separate volatility discounts are applied."
                )
            ),
            "true_talent_floor": (
                "Before the season no annualized ROS true-talent floor is applied."
                if preseason else (
                    "Established high-reliability MLB hitters and starters with positive "
                    "annualized ROS raw engine value cannot fall below "
                    f"{TRUE_TALENT_FLOOR_SHARE:.0%} of that value before table lookup."
                )
            ),
            "ros_stability_weights": {
                "base_ros_weight": ROS_STABILITY_BASE_WEIGHT,
                "max_ros_weight": ROS_STABILITY_MAX_WEIGHT,
                "underperformance_ros_weight": ROS_STABILITY_UNDERPERFORMANCE_WEIGHT,
                "gap_to_max_weight": ROS_STABILITY_GAP_TO_MAX,
            },
            "playing_time_reliability": "PA/IP volume shrinkage score from the same projection artifact.",
            "mlb_track_record": (
                "Optional ValuCast-owned factual MLB history context carried on each row "
                "and checked for readiness; it does not change the value or apply a floor."
            ),
            "mlb_availability": (
                "Optional official MLB Stats API transaction contract. Active injured-list "
                "and rehab statuses receive bounded role-aware discounts keyed only by MLBAM ID, "
                "applied to the table value before ordering and display."
            ),
            "availability_adjustments": {
                "max_discount": MLB_AVAILABILITY_MAX_DISCOUNT,
                "hitter_il_discount": MLB_AVAILABILITY_HITTER_IL_DISCOUNT,
                "pitcher_il_discount": MLB_AVAILABILITY_PITCHER_IL_DISCOUNT,
                "rehab_discount": MLB_AVAILABILITY_REHAB_DISCOUNT,
                "sixty_day_il_extra_discount": MLB_AVAILABILITY_60_DAY_EXTRA_DISCOUNT,
            },
            "age_source": (
                "Row age only: April 1 age from projections/data/identity.json birth_date "
                "by MLBAM ID; projection metadata age is not used before the season."
                if preseason else (
                    "Row age only: projection metadata first, else April 1 age from "
                    "projections/data/identity.json birth_date by MLBAM ID."
                )
            ),
            "seasonal_age": (
                "Table age is completed years on June 30 of the projection season from the "
                "identity birth date. In season only, an absent birth date permits projection "
                "metadata age as fallback. With no seasonal age the table value is "
                "max(0, dollars), for this season only."
            ),
            "chain": {
                "steps": [
                    "Run the raw engine on every eligible projection row, then apply "
                    "in-season ROS stability and dedupe by MLBAM ID and role.",
                    "Split surviving hitters and pooled pitchers, sort raw adjusted values, "
                    "and take replacement at the roster-count index, capped at rows minus one. "
                    "A hitter uses the minimum of overall and available exact-position levels.",
                    "Subtract replacement and convert to dollars as 1 + value_above_replacement "
                    "* rate. Category budgets split by hitter_share; points share one rate. "
                    "Small-pool budgets scale by occupied slots; empty groups are skipped "
                    "and zero denominators give zero rates.",
                    "Choose H, RP for reliever-only pitchers, otherwise SP, and use seasonal "
                    "age clamped to 20..42 and truncated to an integer. Dollars interpolate "
                    "linearly between table knots and remain flat outside them.",
                    "Sum discount ** offset times each table season, including season 0, "
                    "then multiply by 1 - availability_discount to obtain T.",
                    "Order by T + order_weight * min(0, dollars), leaving the negative-dollar "
                    "term undiscounted; rank by descending unrounded order, name, MLBAM ID.",
                    "Apply each preset's fixed display curve and round the score to two places. "
                    "The 5x5 pass supplies the layer's rank, score and value.",
                ],
                "league": table["league"],
                "discount": table["discount"],
                "order_weight": table["order_weight"],
                "history": (
                    "The table is counted from 5x5 history in this one fixed league shape "
                    "and applied to all seven presets."
                ),
                "fixed_settings": (
                    "The order weight and per-preset display curves are fixed settings."
                ),
            },
            "value_table": {
                "path": _display_path(VALUE_TABLE_PATH),
                "sha256": table_sha256(table),
            },
            "in_season_caveat": (
                "The reference in-season path has been checked only on three pooled 2026 dates. "
                "Former small-sample guards are removed. ROS_STABILITY_GAP_TO_MAX and the "
                "governor's current-over-ROS limits were set in the old engine's units "
                "and remain unchanged. Season 0 still comes from the table."
            ),
            "projection_source": projection_source,
            "projection_source_kind": projection_source_kind,
        },
        "validation": {
            "ready_for_live_consumers": ready_for_live_consumers,
            "row_count": len(board),
            "eligible_projection_count": len(eligible),
            **_missing_mlbam_validation(
                missing_identity_players,
                missing_mlbam_exceptions or {},
                missing_mlbam_exception_error,
            ),
            "duplicate_identity_count": duplicate_identity_count,
            "horizon_year_count": HORIZON_YEARS,
            "age_coverage_count": age_coverage_count,
            "seasonal_age_count": seasonal_age_count,
            "age_coverage_rate": age_coverage_rate,
            "age_coverage_threshold": MIN_AGE_COVERAGE_RATE,
            "track_record_present": bool(track_record),
            "track_record_ready": track_record_ready if track_record else False,
            "track_record_profile_count": track_record_validation.get("profile_count", 0),
            "track_record_coverage_rate": track_record_validation.get("coverage_rate"),
            "availability_present": bool(availability),
            "availability_ready": availability_ready if availability else False,
            "availability_profile_count": availability_validation.get("profile_count", 0),
            "availability_risk_profile_count": availability_validation.get("risk_profile_count", 0),
            "availability_adjusted_count": availability_adjusted_count,
            "ranks_contiguous": [row["rank"] for row in board] == list(range(1, len(board) + 1)),
            "generated_date": _date_part(generated_at),
            "blockers": blockers,
        },
        "promotion": {
            "live_consumer": "candidate_ready" if ready_for_live_consumers else "blocked",
            "feeds_live_valucast_snapshot": ready_for_live_consumers,
            "next_allowed_step": "owner_review_of_v9_shadow_before_publication",
            "reason": (
                "MLB layer passes standalone multi-year horizon gates."
                if ready_for_live_consumers
                else blockers[0]
            ),
        },
        "limitations": blockers,
        "players": board,
    }


def archive_layer(
    payload: dict,
    date_str: str,
    archive_dir: Path = ARCHIVE_DIR,
) -> tuple[Path, bool]:
    archive_dir.mkdir(parents=True, exist_ok=True)
    path = archive_dir / f"{date_str}.json"
    archive = {
        "date": date_str,
        "layer_version": payload["layer_version"],
        "method_id": payload.get("method_id"),
        "generated_at": payload["generated_at"],
        "validation": payload["validation"],
        "players": payload["players"],
    }
    text = dumps_strict(archive, "mlb dynasty archive", sort_keys=True, separators=(",", ":"))
    if path.exists() and path.read_text(encoding="utf-8") == text:
        return path, False
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return path, True


def run_mlb_dynasty_layer(
    projection_path: Path = PROJECTION_PATH,
    artifact_path: Path = ARTIFACT_PATH,
    track_record_path: Path = TRACK_RECORD_PATH,
    availability_path: Path = MLB_AVAILABILITY_PATH,
    archive_dir: Path = ARCHIVE_DIR,
    identity_data_dir: Path = IDENTITY_DATA_DIR,
    projection_source: str | None = None,
    projection_source_kind: str = "valucast_current_projection",
    missing_mlbam_exceptions_path: Path = MISSING_MLBAM_EXCEPTIONS_PATH,
    established_history_path: Path = ESTABLISHED_HISTORY_PATH,
    recovery_roster: dict | None = None,
) -> dict:
    store = ProjectionStore(projection_path)
    from projections.data.identity import load_identity_store

    identities = load_identity_store(identity_data_dir)
    track_record = (
        json.loads(track_record_path.read_text(encoding="utf-8"))
        if track_record_path.exists()
        else None
    )
    availability = (
        json.loads(availability_path.read_text(encoding="utf-8"))
        if availability_path.exists()
        else None
    )
    missing_mlbam_exceptions, missing_mlbam_exception_error = load_missing_mlbam_exceptions(
        missing_mlbam_exceptions_path
    )
    payload = build_mlb_dynasty_layer(
        store.get_all(),
        _generated_at(store),
        identities=identities,
        track_record=track_record,
        availability=availability,
        missing_mlbam_exceptions=missing_mlbam_exceptions,
        missing_mlbam_exception_error=missing_mlbam_exception_error,
        projection_source=projection_source or _display_path(projection_path),
        projection_source_kind=projection_source_kind,
        recovery_roster=recovery_roster,
        established_history=(
            json.loads(established_history_path.read_text(encoding="utf-8"))
            if ESTABLISHED_PLAYERS else None
        ),
    )
    artifact_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = artifact_path.with_suffix(artifact_path.suffix + ".tmp")
    tmp.write_text(dumps_strict(payload, "mlb dynasty layer", indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, artifact_path)

    date_str = _date_part(payload["generated_at"]) or datetime.now(
        timezone.utc
    ).date().isoformat()
    archive_path, archive_changed = archive_layer(payload, date_str, archive_dir)
    return {
        "artifact_path": str(artifact_path),
        "archive_path": str(archive_path),
        "archive_changed": archive_changed,
        "row_count": payload["validation"]["row_count"],
        "missing_mlbam_count": payload["validation"]["missing_mlbam_count"],
        "missing_mlbam_blocking_count": payload["validation"]["missing_mlbam_blocking_count"],
        "ready_for_live_consumers": payload["validation"]["ready_for_live_consumers"],
        "availability_adjusted_count": payload["validation"]["availability_adjusted_count"],
    }
