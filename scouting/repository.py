"""Build the ValuCast scouting report repository.

The repository stores a stat-grounded read keyed by MLBAM identity. When the
optional LLM writer is enabled and passes the voice guard, its text becomes the
published read; the deterministic stat read remains the fallback.
"""
from __future__ import annotations

import json
import os
from bisect import bisect_right
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from scouting import report_generator
from scouting.mlb_read import build_mlb_scouting_read, is_scouting_performance_metric, stat_line_stats
from scouting.voice import (
    handedness_problems, projection_problems, supported_scouting_sentences, validate_report_text,
)
from web.statcast_store import StatcastStore
from web.public_snapshot_store import PublicSnapshotStore
from web import prospect_percentiles

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT_PATH = ROOT / "data" / "public" / "public_dynasty_snapshot.json"
ARTIFACT_PATH = ROOT / "data" / "models" / "valucast_scouting_reports.json"
RECENT_SIGNAL_PATH = ROOT / "data" / "models" / "valucast_recent_signal_report.json"
CARD_DATA_AUDIT_PATH = ROOT / "data" / "models" / "valucast_prospect_card_data_audit.json"
LLM_CACHE_PATH = ROOT / "data" / "models" / "valucast_scouting_llm_cache.json"
DEFAULT_LLM_MAX_GENERATE = 25

ARTIFACT_NAME = "valucast_scouting_report_repository"
REPOSITORY_VERSION = "0.1.0"
DEFAULT_MAX_PROSPECT_RANK = None
DEFAULT_MAX_DYNASTY_RANK = None


class ScoutingRepositorySentinelError(RuntimeError):
    """Raised when a generated repository fails a semantic sentinel and must not
    publish (e.g. the no-sample read contradicts a real current stat line)."""


def _report_status(text: str | None) -> str:
    if not text:
        return "missing"
    lowered = text.lower()
    if "no current performance sample" in lowered:
        return "thin_sample"
    if "injured" in lowered or "availability risk" in lowered:
        return "availability_context"
    return "stat_grounded"


# Lead sentence emitted by web.prospect_percentiles._no_sample_report for a
# genuinely sample-less prospect (see the f"No current performance sample is
# available for this {descriptor}." templates there). This exact prefix is the
# unambiguous marker of the no-evidence read; it is never produced for a player
# whose current line has real rate values. Keep this string in sync with the
# generator template if it ever changes.
_NO_SAMPLE_MARKER = "No current performance sample is available"


def _no_sample_template_in(text: str | None) -> bool:
    return bool(text) and _NO_SAMPLE_MARKER in text


def _stat_line_has_values(row) -> bool:
    """True when the prospect's current stat_line carries at least one readable
    hitter/pitcher rate metric (real performance sample), using the SAME rule the
    read logic uses (prospect_percentiles._has_stat_values). A sample-only dict
    ({"pa": 40}) or empty/None line is NOT a performance sample."""
    return prospect_percentiles._has_stat_values(getattr(row, "stat_line", None))


def _no_sample_contradiction(row, report: dict) -> bool:
    """A prospect report uses the no-sample template while the player HAS a real
    current stat line. This is always a bug: the read claims no evidence exists
    for a player who has non-empty PA/IP + rate values (e.g. Ronny Hernandez 90
    PA .329/.456/.671). Gates the build so the bad artifact cannot publish."""
    if getattr(row, "is_prospect", True) is False:
        return False
    return _no_sample_template_in(report.get("report")) and _stat_line_has_values(row)


def _no_sample_contradictions(rows, reports) -> list[str]:
    """Names of prospects whose no-sample read contradicts a real stat line."""
    offenders: list[str] = []
    for row, report in zip(rows, reports):
        if _no_sample_contradiction(row, report):
            offenders.append(str(report.get("name") or getattr(row, "name", "") or "unknown"))
    return offenders


def _valid_llm_text(report: dict) -> str | None:
    llm = report.get("report_llm")
    if not isinstance(llm, dict):
        return None
    if llm.get("valid") is not True:
        return None
    text = str(llm.get("text") or "").strip()
    handedness = handedness_problems(text, report)
    if handedness:
        llm["valid"] = False
        llm["hard_ok"] = False
        llm["handedness_problems"] = handedness
        problems = llm.get("problems")
        if isinstance(problems, dict):
            problems["handedness_problems"] = handedness
        else:
            llm["problems"] = {"handedness_problems": handedness}
        return None
    return supported_scouting_sentences(text, report.get("player_type")) or None


def _publish_report_fields(reports: list[dict]) -> dict:
    """Set the public report text with guarded row-level LLM fallback."""
    llm_count = 0
    deterministic_count = 0
    for report in reports:
        llm_text = _valid_llm_text(report)
        if llm_text:
            report["published_report"] = llm_text
            report["published_report_source"] = "llm"
            llm_count += 1
        else:
            report["published_report"] = supported_scouting_sentences(
                str(report.get("report") or "").strip(), report.get("player_type")
            )
            report["published_report_source"] = "deterministic"
            deterministic_count += 1
    return {
        "llm_published_report_count": llm_count,
        "deterministic_published_report_count": deterministic_count,
    }


def _display_path(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def _load_optional(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _identity_key(row) -> str | None:
    if getattr(row, "mlbam_id", None) in (None, "") or getattr(row, "role", None) in (None, ""):
        return None
    return f"{row.mlbam_id}_{str(row.role).lower()}"


def _hand_code(value) -> str | None:
    if isinstance(value, dict):
        value = value.get("code") or value.get("description") or value.get("side")
    text = str(value or "").strip().upper()
    if text in {"L", "LEFT"} or text.startswith("LEFT "):
        return "L"
    if text in {"R", "RIGHT"} or text.startswith("RIGHT "):
        return "R"
    return None


def _index_rows(payload: dict, rows_key: str) -> dict[str, dict]:
    indexed = {}
    for raw in payload.get(rows_key) or []:
        if not isinstance(raw, dict):
            continue
        key = raw.get("identity_key")
        if not key and raw.get("mlbam_id") not in (None, "") and raw.get("role"):
            key = f"{raw['mlbam_id']}_{str(raw['role']).lower()}"
        if key and key not in indexed:
            indexed[str(key)] = raw
    return indexed


def _statcast_grounding_groups(display_groups) -> list[dict]:
    groups = []
    for group in display_groups or ():
        if not isinstance(group, dict):
            continue
        metrics = []
        for metric in group.get("metrics") or ():
            if not isinstance(metric, dict) or not is_scouting_performance_metric(metric):
                continue
            pct = metric.get("pct")
            if not isinstance(pct, (int, float)):
                continue
            item = {
                "label": str(metric.get("label") or "").strip(),
                "pct": int(max(0, min(100, pct))),
                "raw": metric.get("raw") if isinstance(metric.get("raw"), (int, float)) else None,
                "display": metric.get("display"),
            }
            if item["label"]:
                metrics.append(item)
        if metrics:
            groups.append({
                "label": str(group.get("label") or "").strip(),
                "metrics": metrics,
            })
    return groups


def _mlb_row_report(row, statcast_groups: list[dict] | None = None) -> dict:
    stats = stat_line_stats(row.stat_line)
    groups = _statcast_grounding_groups(statcast_groups)
    text = build_mlb_scouting_read(row, groups, stats)
    source = row.stat_line.get("source") if isinstance(row.stat_line, dict) else None
    return {
        "id": row.id,
        "identity_key": _identity_key(row),
        "mlbam_id": str(row.mlbam_id),
        "name": row.name,
        "role": row.role,
        "team": row.team,
        "positions": list(row.positions or []),
        "player_type": row.player_type,
        "prospect_rank": None,
        "confidence": row.confidence,
        "level": row.level,
        "age": row.age,
        "report": text,
        "report_status": _report_status(text),
        "peak_summary": None,
        "recent_signal": None,
        "card_data_status": None,
        "statcast_groups": groups,
        "stat_line_stats": stats,
        "source_fields": {
            "stat_line_source": source or "valucast_current_projection",
            "stat_line_label": "projection",
            "statcast_percentiles": bool(groups),
        },
        "usage": "scouting_repository_context_not_live_rank_or_value",
    }


# Rate stats carry false precision off the raw runtime line (e.g. 14.597 K/9). Round
# them in the grounding before the LLM sees them so a model read cannot echo the
# spurious decimals: 1 decimal for per-9 / ERA / WHIP, whole number for percentages.
_RATE_ROUND_1DP = ("k_per_9", "bb_per_9", "era", "whip", "ip")
_RATE_ROUND_WHOLE = ("k_pct", "bb_pct", "k_bb_pct", "pa", "ab")


def _round_grounding_rates(line: dict) -> dict:
    rounded = dict(line)
    for key in _RATE_ROUND_1DP:
        value = rounded.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            rounded[key] = round(float(value), 1)
    for key in _RATE_ROUND_WHOLE:
        value = rounded.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            rounded[key] = round(float(value))
    return rounded


def _pooled_level_label(line: dict) -> str | None:
    """The citable level for a multi-level pooled line: its combined label, never a
    single sub-level. Returns None for a single-level line (the bare level is honest)."""
    levels = [lv for lv in (line.get("levels") or []) if lv]
    if len(levels) <= 1:
        return None
    return line.get("level_label") or " & ".join(str(lv) for lv in levels)


def _card_display_line_grounding(
    line: dict | None,
    is_best: bool,
    source_kind: str | None = None,
) -> dict | None:
    if not isinstance(line, dict) or not line:
        return None
    grounding = {
        **_round_grounding_rates(line),
        "usage": "the line shown on the card skill bars",
        "source_kind": source_kind
        or ("best_single_level_stat_line" if is_best else "current_minor_league_line"),
    }
    # A pooled multi-level line carries a bare sub-level "level" (e.g. "AA") copied off
    # the raw line. Exposed to the model it becomes the direct cause of "a .475 OBP at
    # AA" when the sample was actually AA+A+. Replace the bare sub-level with the pooled
    # label everywhere the model can cite it, so the ONLY level string in this line is
    # the combined one; keep the per-level "levels" list for reference.
    pooled = _pooled_level_label(line)
    if pooled is not None:
        grounding["level"] = pooled
        grounding["level_label"] = pooled
    # Rate-only stats the voice prompt invites the model to cite as counts must be
    # supplied AS counts, not left for the model to derive (or, worse, reuse the walk
    # total for). Strikeouts is the measured failure (Sirota: 74 walks -> "74 strikeouts").
    _inject_citable_counts(grounding, line)
    return grounding


# The voice prompt lets the model "weave numbers into the prose"; a K% with a PA count in
# view is an open invitation to state a strikeout COUNT. When the count is absent the model
# fabricates it (Sirota reused the 74 walks). Precompute every rate-derived count the prose
# might cite so the guard can hold the model to a supplied figure, never a derived one.
# (walks already ride the line as a real count; strikeouts is the one it lacked.)
_COUNT_FROM_RATE = (
    # (count_key, rate_pct_key) — count = round(rate_pct/100 * pa)
    ("strikeouts", "k_pct"),
)


def _inject_citable_counts(grounding: dict, line: dict) -> None:
    pa = line.get("pa")
    if pa is None:
        pa = line.get("sample")
    if not isinstance(pa, (int, float)) or isinstance(pa, bool) or pa <= 0:
        return
    for count_key, rate_key in _COUNT_FROM_RATE:
        if count_key in grounding:
            continue
        rate = line.get(rate_key)
        if isinstance(rate, (int, float)) and not isinstance(rate, bool):
            grounding[count_key] = round(rate / 100.0 * float(pa))


def _line_sample_context(
    row,
    line: dict | None,
    level: str | None,
    is_best: bool,
    source_kind: str | None = None,
) -> dict | None:
    if not isinstance(line, dict) or not line:
        return None
    is_pitcher = any(key in line for key in ("era", "whip", "k_per_9", "bb_per_9", "k_bb_pct"))
    sample = line.get("ip" if is_pitcher else "pa")
    if sample is None:
        sample = line.get("sample")
    sample_unit = line.get("sample_unit") or ("IP" if is_pitcher else "PA")
    context = row.context if isinstance(getattr(row, "context", None), dict) else {}
    # A combined multi-level line's sample spans every level it pooled. Ground the level
    # as the combined label (and expose the levels) so a generated report never claims
    # "235 PA in Triple-A" when only part of that sample was at Triple-A. Reuse the same
    # pooled-label helper the card_display_line uses so both surfaces name one string
    # ("358 PA across AA & A+"), which the level-attribution guard keys on.
    sample_levels = [lv for lv in (line.get("levels") or []) if lv]
    pooled = _pooled_level_label(line)
    if pooled is not None:
        level_value = pooled
    else:
        level_value = level or line.get("level") or row.level
    return {
        "sample": sample,
        "sample_unit": sample_unit,
        "season": line.get("season") or context.get("stat_line_sample_season"),
        "level": level_value,
        "levels": sample_levels or None,
        "source_kind": source_kind
        or ("best_single_level_stat_line" if is_best else context.get("stat_line_source_kind")),
    }


def _mlb_equivalent_translation_grounding(translated: dict | None) -> dict | None:
    if not isinstance(translated, dict) or not translated:
        return None
    grounding = {
        key: value
        for key, value in translated.items()
        if key != "stats" and value not in (None, {}, [], "")
    }
    # Same pooled-line trap as card_display_line: a multi-level translation carries a
    # bare sub-level "level" alongside its pooled "level_label". Collapse the bare
    # sub-level to the pooled label so no citable view offers a single level for a
    # pooled sample.
    pooled = _pooled_level_label(translated)
    if pooled is not None:
        grounding["level"] = pooled
        grounding["level_label"] = pooled
    grounding["usage"] = (
        "MLB-equivalent context only; lead with card_display_line for displayed MiLB values"
    )
    stats = []
    for stat in translated.get("stats") or ():
        if not isinstance(stat, dict):
            continue
        item = {
            key: stat.get(key)
            for key in ("key", "label", "fmt", "mlb", "mlb_avg")
            if stat.get(key) not in (None, {}, [], "")
        }
        if item:
            stats.append(item)
    if stats:
        grounding["stats"] = stats
    return grounding or None


def _row_report(
    row,
    recent_signal: dict | None = None,
    card_data: dict | None = None,
    statcast_groups: list[dict] | None = None,
) -> dict:
    if getattr(row, "is_prospect", True) is False:
        return _mlb_row_report(row, statcast_groups=statcast_groups)
    text = prospect_percentiles.identity_line(row, {}) or ""
    peak = row.peak_projection_summary if row.has_peak_projection else None
    bats = _hand_code(
        getattr(row, "bats", None)
        or row.context.get("bats")
        or row.metadata.get("bats")
    )
    throws = _hand_code(
        getattr(row, "throws", None)
        or row.context.get("throws")
        or row.metadata.get("throws")
    )
    recent_context = None
    if recent_signal:
        recent_context = {
            "movement_label": recent_signal.get("movement_label"),
            "score_delta_3d": recent_signal.get("score_delta_3d"),
            "rank_delta_3d": recent_signal.get("rank_delta_3d"),
            "buy_rank": recent_signal.get("buy_rank"),
            "buy_score": recent_signal.get("buy_score"),
            "buy_reason": recent_signal.get("buy_reason"),
            "usage": recent_signal.get("usage"),
        }
    card_context = None
    if card_data:
        card_context = {
            "status": card_data.get("status"),
            "problems": list(card_data.get("problems") or []),
            "card_level": card_data.get("card_level"),
            "sample": card_data.get("sample"),
            "sample_unit": card_data.get("sample_unit"),
            "stat_line_source_kind": card_data.get("stat_line_source_kind"),
        }
    return {
        "id": row.id,
        "identity_key": _identity_key(row),
        "mlbam_id": str(row.mlbam_id),
        "name": row.name,
        "role": row.role,
        "bats": bats,
        "throws": throws,
        "team": row.team,
        "positions": list(row.positions or []),
        "player_type": row.player_type,
        "prospect_rank": row.prospect_rank,
        "dynasty_value": row.dynasty_value,
        "confidence": row.confidence,
        "level": row.level,
        "age": row.age,
        "report": text,
        "report_status": _report_status(text),
        "peak_summary": peak,
        "recent_signal": recent_context,
        "card_data_status": card_context,
        "source_fields": {
            "stat_line_source": row.context.get("stat_line_source"),
            "stat_line_sample": row.context.get("stat_line_sample"),
            "stat_line_sample_unit": row.context.get("stat_line_sample_unit"),
            "stat_line_sample_season": row.context.get("stat_line_sample_season"),
            "score_source": row.value_source,
            "peak_projection": row.has_peak_projection,
        },
        "usage": "scouting_repository_context_not_live_rank_or_value",
    }


def _llm_enabled() -> bool:
    return os.environ.get("VALUCAST_SCOUTING_LLM", "").strip().lower() in ("1", "true", "yes", "on")


def _llm_generation_limit() -> int | None:
    raw = os.environ.get("VALUCAST_SCOUTING_LLM_MAX_GENERATE")
    if raw is None or raw.strip() == "":
        return DEFAULT_LLM_MAX_GENERATE
    value = raw.strip().lower()
    if value in {"all", "none", "unbounded", "unlimited"}:
        return None
    try:
        return max(0, int(value))
    except ValueError:
        return DEFAULT_LLM_MAX_GENERATE


def _env_optional_int(name: str, default: int) -> int | None:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    value = raw.strip().lower()
    if value in {"all", "none", "unbounded", "unlimited"}:
        return None
    try:
        return max(0, int(value))
    except ValueError:
        return default


@lru_cache(maxsize=1)
def _reviewed_edition():
    # Immutable editorial copy ships independently of the nightly cache.
    return _load_optional(Path(__file__).with_name("reviewed_reports.json"))


def reviewed_entry(row):
    """A candidate only. The card must still check the live inputs and text."""
    key = _identity_key(row)
    if not key:
        return None
    edition = _reviewed_edition()
    if not isinstance(edition, dict) or edition.get("model") != report_generator.SHORT_MODEL:
        return None
    reports = edition.get("reports")
    item = reports.get(key) if isinstance(reports, dict) else None
    if not isinstance(item, dict) or not isinstance(item.get("text"), str) or not item["text"].strip():
        return None
    stamp = edition.get("written_at")
    if not isinstance(stamp, str) or not stamp:
        return None
    return {"identity_key": key, "report_llm": {
        "text": item["text"], "model": edition["model"], "written_at": stamp,
        "grounding_hash": item.get("grounding_hash"), "hard_ok": True, "valid": True,
    }}


def _steamer_writer_facts(row, groups, displayed):
    """Use only this card's displayed Steamer line, including its own SLG and PA."""
    fields = ("IP", "K", "W", "QS", "SV", "HLD", "ERA", "WHIP") if row.role == "pitcher" else (
        "PA", "R", "HR", "RBI", "SB", "AVG", "OBP", "SLG", "OPS",
    )
    precision = {"IP": 1, "PA": 1, "ERA": 2, "WHIP": 2, "AVG": 3, "OBP": 3, "SLG": 3, "OPS": 3}
    stats = {
        k: round(float(displayed[k]), precision.get(k, 0))
        for k in fields if type((displayed or {}).get(k)) in (int, float)
    }
    if not stats or not stats.get(fields[0]) or len(stats) < 2:
        return None
    facts = _llm_grounding(row, {}, None, statcast_groups=groups)
    facts["stat_line_stats"] = {"label": "projection", "source": "steamer", "stats": stats}
    return facts


def current_mlb_writeup(report, row, groups, displayed):
    """Only return the dated original if it still fits both the snapshot and card."""
    llm = (report or {}).get("report_llm")
    if not isinstance(llm, dict) or llm.get("valid") is not True or not llm.get("text"):
        return None
    if not isinstance(llm.get("text"), str) or llm.get("reused_against_updated_grounding"):
        return None
    if not isinstance(llm.get("written_at"), str) or not llm["written_at"]:
        return None
    if report.get("identity_key") != _identity_key(row):
        return None
    measured = _statcast_grounding_groups(groups)
    if llm.get("model") == report_generator.SHORT_MODEL:
        facts = _steamer_writer_facts(row, measured, displayed)
        if not facts or llm.get("grounding_hash") != report_generator.grounding_hash(facts):
            return None
        text = llm["text"]
        if llm.get("hard_ok") is not True or not validate_report_text(text, facts)["ok"]:
            return None
        return supported_scouting_sentences(text, "mlb") or None
    facts = _llm_grounding(row, {}, None, statcast_groups=measured)
    if llm.get("grounding_hash") != report_generator.grounding_hash(facts):
        return None
    # The adjacent table can be newer or more precise than the snapshot.
    # SLG is inferred from rounded OPS and OBP, so check it directly if cited.
    line = facts["stat_line_stats"]
    current = stat_line_stats({"stats": displayed})
    for key, expected in line["stats"].items():
        if key == "SLG":
            continue
        value = current.get(key)
        if key in {"ERA", "WHIP"} and isinstance(value, (float, int)):
            value = round(value, 2)
        if value != expected:
            return None
    text = llm["text"]
    if not validate_report_text(text, facts)["ok"]:
        return None
    if projection_problems(text, {"stat_line_stats": {**line, "stats": displayed}}):
        return None
    return supported_scouting_sentences(text, "mlb") or None


def _llm_grounding(
    row,
    percentiles: dict,
    pool_label: str | None,
    recent_signal: dict | None = None,
    statcast_groups: list[dict] | None = None,
) -> dict:
    """Source-tagged, ValuCast-owned facts for the LLM read. No DD values/ranks, no
    external rankings, no market values — only what the card already owns."""
    if getattr(row, "is_prospect", True) is False:
        stat_line = row.stat_line if isinstance(row.stat_line, dict) else {}
        source = stat_line.get("source")
        stats = stat_line_stats(row.stat_line)
        # Give the writer the precision the projection table actually displays.
        for key in ("ERA", "WHIP"):
            if isinstance(stats.get(key), (float, int)):
                stats[key] = round(stats[key], 2)
        grounding = {
            "name": row.name,
            "role": row.role,
            "positions": list(row.positions or []),
            "team": row.team,
            "player_type": row.player_type,
            "age": row.age,
            "confidence": row.confidence,
            "statcast_groups": statcast_groups or None,
            "stat_line_stats": {
                "label": "projection",
                "source": source or "valucast_current_projection",
                "stats": stats,
            },
        }
        return {key: value for key, value in grounding.items() if value not in (None, {}, [])}
    peak_detail = None
    if row.has_peak_projection:
        peak_detail = {key: value for key, value in {
            "role_ceiling": getattr(row, "peak_role_label", None),
            "floor": getattr(row, "peak_floor_label", None),
            "evidence_strength": getattr(row, "peak_confidence_label", None),
            "eta": getattr(row, "peak_eta_label", None),
        }.items() if value not in (None, {}, [], "")} or None
    rank_movement = None
    if recent_signal and recent_signal.get("movement_label"):
        rank_movement = {key: value for key, value in {
            "direction": recent_signal.get("movement_label"),
            "score_delta_3d": recent_signal.get("score_delta_3d"),
            "rank_delta_3d": recent_signal.get("rank_delta_3d"),
        }.items() if value not in (None, "")} or None
    card_selection = prospect_percentiles.card_line(row)
    card_stat_line, card_level, card_line_is_best = card_selection
    card_source_kind = (
        card_selection.source_kind
        if card_selection.is_combined or card_selection.is_best
        else None
    )
    # For a combined-line card the citable level is the pooled label, not row.level's
    # bare sub-level. Expose the pooled label as the top-level "level" too, so no view
    # the model reads (top-level level / card_display_line / sample_context) offers a
    # single sub-level to hang "at AA" on for a pooled sample.
    citable_level = row.level
    if card_selection.is_combined and isinstance(card_stat_line, dict):
        citable_level = _pooled_level_label(card_stat_line) or row.level
    grounding = {
        "name": row.name,
        "player_type": "prospect",
        "role": row.role,
        "bats": _hand_code(getattr(row, "bats", None) or row.context.get("bats")),
        "throws": _hand_code(getattr(row, "throws", None) or row.context.get("throws")),
        "positions": list(row.positions or []),
        "team": row.team,
        "level": citable_level,
        "age": row.age,
        "prospect_rank": row.prospect_rank,
        "card_display_line": _card_display_line_grounding(
            card_stat_line,
            card_line_is_best,
            card_source_kind,
        ),
        "mlb_equivalent_translation": _mlb_equivalent_translation_grounding(row.stat_line_translated),
        "current_skill_percentiles": percentiles or None,
        "percentile_pool": pool_label,
        "peak_projection_detail": peak_detail,
        "valucast_rank_movement": rank_movement,
        "availability": row.availability_context or None,
        "sample_context": _line_sample_context(
            row,
            card_stat_line,
            card_level,
            card_line_is_best,
            card_source_kind,
        ),
    }
    return {key: value for key, value in grounding.items() if value not in (None, {}, [])}


def _writer_projection_store():
    from scraper.season import TARGET_SEASON
    from web.projection_store import ProjectionStore

    path = ROOT / "data/projections/current.json"
    store = ProjectionStore(path) if path.is_file() else None
    return store if store and store.target_season == TARGET_SEASON else None


def _steamer_writer_lookup(store):
    from web.season_outlook import build_outlook_match_index

    index = build_outlook_match_index(store.get_all() if store else [])

    def lookup(row, groups):
        matches = index.find(row)
        if len(matches) != 1 or str(matches[0].metadata.get("mlbam_id")) != str(row.mlbam_id):
            return None
        if (matches[0].pool.value == "hitter") != (row.role == "hitter"):
            return None
        return _steamer_writer_facts(row, groups, matches[0].stats)

    return lookup


def _prospect_debut_lookup():
    """One index per writing run. Use the card's evidence and actuals rules."""
    from scraper.season import context_season
    from web.projection_store import ProjectionStore
    from web.roster_event_display import qualified_appearance_display
    from web.scout_debut import debut_note

    year = context_season()
    pulse = _load_optional(ROOT / "data/models/valucast_call_up_pulse.json")
    appearances = qualified_appearance_display(pulse.get("appearance_display_evidence"))
    source = ROOT / "data/projections/current.json"
    store = ProjectionStore(source) if appearances and source.is_file() else None

    def lookup(row):
        pid = str(row.mlbam_id)
        return debut_note(pid, row.role, year, appearances.get(pid), store, year)

    return lookup


def _prospect_writer_facts(row, pool, *, debut=None):
    # The daily inputs and displayed Scout edition have different rank orders.
    # Scouting prose describes the playing record, independent of either order.
    facts = _llm_grounding(
        row, prospect_percentiles.card_percentiles(pool, row), prospect_percentiles.pool_label(row),
    )
    facts.pop("prospect_rank", None)
    if debut and debut.get("lines"):
        # An observed season replaces hypothetical equivalents in the writer's
        # context only. Keep each year's sample separate, including tiny ones.
        facts.pop("mlb_equivalent_translation", None)
        facts["mlb_appearances"] = {
            "debut_date": debut["date"],
            "regular_seasons": [
                {"season": year, "actuals": parts} for year, parts in debut["lines"]
            ],
        }
    return facts


def current_prospect_writeup(report, row, pool, *, debut=None):
    """Reject undated, changed, cross-role or unverified text on the live Scout card."""
    if not report or report.get("identity_key") != _identity_key(row):
        return None
    llm = report.get("report_llm")
    if not isinstance(llm, dict) or llm.get("valid") is not True or llm.get("hard_ok") is not True:
        return None
    stamp, text = llm.get("written_at"), llm.get("text")
    if not isinstance(stamp, str) or not stamp or not isinstance(text, str) or not text.strip():
        return None
    if report_generator.EDITION_WORD.search(text):
        return None
    facts = _prospect_writer_facts(
        row, pool, debut=debut if llm.get("model") == report_generator.SHORT_MODEL else None,
    )
    if llm.get("grounding_hash") != report_generator.grounding_hash(facts):
        return None
    if llm.get("reused_against_updated_grounding") or not validate_report_text(text, facts)["ok"]:
        return None
    return text.strip()


def _save_llm_cache(entries: dict) -> None:
    LLM_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {"artifact": "valucast_scouting_llm_cache", "entries": entries}
    tmp = LLM_CACHE_PATH.with_suffix(LLM_CACHE_PATH.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, LLM_CACHE_PATH)


def _attach_llm_reports(rows, reports, store) -> dict:
    """Attach `report_llm` to each report when available.

    Grounding-hash cached so only changed reports re-call the API. Offline / no
    key -> no calls, reports unchanged.
    """
    generation_limit = _llm_generation_limit()
    client = report_generator.default_client()
    if client is None:
        return {
            "enabled": True,
            "available": False,
            "generated": 0,
            "reused": 0,
            "reused_stale": 0,
            "flagged": 0,
            "errored": 0,
            "skipped_due_to_budget": 0,
            "generation_limit": generation_limit,
        }
    pool = prospect_percentiles.build_pool(store.get_all())
    debut_lookup = None
    steamer_lookup = None
    cache = _load_optional(LLM_CACHE_PATH)
    entries = cache.get("entries") if isinstance(cache.get("entries"), dict) else {}
    generated = reused = reused_stale = flagged = errored = skipped_due_to_budget = 0
    fresh: dict = dict(entries)

    # Give uncovered MLB cards the first slots during the transition. Avoid
    # starving the rest of the queue if early players change every day.
    def priority(pair):
        row, report = pair
        entry = entries.get(report.get("identity_key"))
        written = entry.get("written_at") if isinstance(entry, dict) else None
        return (bool(written), str(written or ""), row.is_prospect)

    for row, report in sorted(zip(rows, reports), key=priority):
        report.pop("report_llm", None)
        key = report.get("identity_key")
        if not key:
            continue
        # Rows without a usable minor-league line and two-way projections have dedicated summaries.
        # Don't spend generation slots on prose those cards cannot display.
        if row.role == "two_way" or (row.is_prospect and not prospect_percentiles.card_line(row).line):
            continue
        reviewed = reviewed_entry(row)
        short = report_generator.DEFAULT_MODEL == report_generator.SHORT_MODEL
        if reviewed or short:
            if row.is_prospect:
                if debut_lookup is None:
                    debut_lookup = _prospect_debut_lookup()
                grounding = _prospect_writer_facts(row, pool, debut=debut_lookup(row))
            else:
                if steamer_lookup is None:
                    steamer_lookup = _steamer_writer_lookup(_writer_projection_store())
                grounding = steamer_lookup(row, report.get("statcast_groups") or [])
            # Don't spend a generation slot replacing an approved, unchanged read.
            if reviewed and grounding:
                approved = reviewed["report_llm"]
                if (approved["grounding_hash"] == report_generator.grounding_hash(grounding)
                        and validate_report_text(approved["text"], grounding)["ok"]):
                    report["report_llm"] = approved
                    reused += 1
                    continue
        if short:
            if not grounding:
                continue
        elif row.is_prospect:
            grounding = _prospect_writer_facts(row, pool)
        else:
            grounding = _llm_grounding(
                row,
                {},
                None,
                recent_signal=report.get("recent_signal"),
                statcast_groups=report.get("statcast_groups") or [],
            )
        digest = report_generator.grounding_hash(grounding)
        cached = entries.get(key)
        result = None
        current_model = report_generator.DEFAULT_MODEL
        # Reuse only when the grounding, the model, AND the voice-prompt fingerprint all
        # match the current build — so a model or prompt change forces regeneration
        # instead of serving the old voice's prose.
        current_prompt = (report_generator.prompt_fingerprint(current_model, debut=True)
                          if grounding.get("mlb_appearances") else report_generator.PROMPT_FINGERPRINT)
        if (
            isinstance(cached, dict)
            and cached.get("hash") == digest
            and isinstance(cached.get("written_at"), str) and cached["written_at"]
            and not cached.get("reused_against_updated_grounding")
            and isinstance(cached.get("text"), str) and cached["text"]
            and cached.get("valid") is True
            and cached.get("model") == current_model
            and cached.get("prompt") == current_prompt
        ):
            # Re-validate cached text against the CURRENT guard before serving it verbatim.
            # Without this, a guard tightening is invisible to every already-cached entry:
            # the hash/model/prompt still match, so old prose that a new check would reject
            # keeps publishing until its grounding happens to change. Re-running the guard
            # makes tightenings retroactive -- on failure, flip valid:false so the entry
            # falls through to regeneration on budget instead of being reused.
            guard = validate_report_text(cached["text"], grounding)
            if guard["ok"]:
                result = {**cached, "valid": True, "hard_ok": guard["hard_ok"], "problems": guard}
                reused += 1
            else:
                fresh[key] = {**cached, "valid": False, "hard_ok": guard["hard_ok"], "problems": guard}
        # Never re-stamp old text with a new hash. Pre-migration hashes may
        # already have been reassigned, so only dated originals can be reused.
        generated_now = False
        if result is None:
            # Attempts (success or failure) count against the budget, not just successes —
            # otherwise a run of API errors (rate limit, outage) never trips the cutoff and
            # retries every eligible row instead of stopping at generation_limit calls.
            if generation_limit is not None and generated + errored >= generation_limit:
                skipped_due_to_budget += 1
                continue
            try:
                gen = report_generator.generate_report(grounding, client=client)
            except Exception:  # noqa: BLE001 - one bad call must not fail the daily build
                errored += 1
                continue
            if gen is None:
                errored += 1
                continue
            result = {
                "hash": digest, "text": gen["text"], "model": gen["model"],
                "prompt": current_prompt, "written_at": datetime.now(timezone.utc).isoformat(),
                "valid": gen["valid"], "hard_ok": gen["hard_ok"], "problems": gen["problems"],
            }
            generated += 1
            generated_now = True
        fresh[key] = result
        if generated_now:
            _save_llm_cache(fresh)
        if not result.get("valid"):
            flagged += 1
        report["report_llm"] = {
            "text": result["text"], "model": result["model"],
            "written_at": result["written_at"], "grounding_hash": digest,
            "valid": result["valid"], "hard_ok": result.get("hard_ok"),
            "problems": result.get("problems"),
            "handedness_problems": (result.get("problems") or {}).get("handedness_problems"),
        }
    _save_llm_cache(fresh)
    return {
        "enabled": True, "available": True, "generated": generated,
        "reused": reused, "reused_stale": reused_stale, "flagged": flagged,
        "errored": errored, "skipped_due_to_budget": skipped_due_to_budget,
        "generation_limit": generation_limit, "report_count": len(fresh),
    }


def build_scouting_repository(
    *,
    snapshot_path: Path = SNAPSHOT_PATH,
    recent_signal_path: Path = RECENT_SIGNAL_PATH,
    card_data_audit_path: Path = CARD_DATA_AUDIT_PATH,
    generated_at: str | None = None,
    max_prospect_rank: int | None = DEFAULT_MAX_PROSPECT_RANK,
    max_dynasty_rank: int | None = None,
) -> dict:
    generated_at = generated_at or datetime.now(timezone.utc).isoformat()
    if max_dynasty_rank is None:
        max_dynasty_rank = _env_optional_int(
            "VALUCAST_SCOUTING_MAX_DYNASTY_RANK",
            DEFAULT_MAX_DYNASTY_RANK,
        )
    store = PublicSnapshotStore(snapshot_path)
    all_rows = store.get_all() if store.is_available else []
    estimate_ranks = sorted(row.prospect_rank for row in all_rows if row.is_draft_slot_only)

    def modeled_rank(rank: int) -> int:
        # A signing alone cannot support a scouting report or displace one from the coverage window.
        return rank - bisect_right(estimate_ranks, rank)

    rows = []
    for row in all_rows:
        if row.is_prospect:
            if (
                not row.is_draft_slot_only
                and row.prospect_rank is not None
                and (max_prospect_rank is None or modeled_rank(row.prospect_rank) <= max_prospect_rank)
            ):
                rows.append(row)
        elif (
            row.mlbam_id not in (None, "") and row.stat_line
            and (max_dynasty_rank is None or row.dynasty_rank <= max_dynasty_rank)
        ):
            rows.append(row)
    recent_payload = _load_optional(recent_signal_path)
    card_audit_payload = _load_optional(card_data_audit_path)
    recent_index = _index_rows(recent_payload, "signals")
    card_index = _index_rows(card_audit_payload, "cards")
    statcast_store = StatcastStore()
    statcast_by_key = {
        _identity_key(row): _statcast_grounding_groups(
            statcast_store.display_groups(
                row.mlbam_id,
                prefer_pitching=str(row.role or "").lower() == "pitcher",
            )
        )
        for row in rows
        if not row.is_prospect and _identity_key(row)
    }
    reports = [
        _row_report(
            row,
            recent_signal=recent_index.get(_identity_key(row) or ""),
            card_data=card_index.get(_identity_key(row) or ""),
            statcast_groups=statcast_by_key.get(_identity_key(row) or ""),
        )
        for row in rows
    ]
    llm_shadow = {
        "enabled": False,
        "available": False,
        "generated": 0,
        "reused": 0,
        "reused_stale": 0,
        "flagged": 0,
        "errored": 0,
        "skipped_due_to_budget": 0,
        "generation_limit": None,
    }
    if _llm_enabled():
        llm_shadow = _attach_llm_reports(rows, reports, store)
    publish_summary = _publish_report_fields(reports)
    identity_keys = [(row["mlbam_id"], row["role"]) for row in reports]
    duplicate_identity_count = len(identity_keys) - len(set(identity_keys))
    missing_report_count = sum(1 for row in reports if not row.get("report"))
    prospect_report_count = sum(1 for row in reports if row.get("player_type") == "prospect")
    mlb_report_count = sum(1 for row in reports if row.get("player_type") != "prospect")
    top100_count = sum(
        1
        for row in reports
        if row.get("player_type") == "prospect"
        and row.get("prospect_rank") is not None
        and modeled_rank(row["prospect_rank"]) <= 100
    )
    no_sample_contradictions = _no_sample_contradictions(rows, reports)
    # Held-prose boundary (docs/policy-2026-07-27-held-content-and-deploy-key.md):
    # peak_summary is never rendered — every display path strips it — so the
    # committed artifact must not carry it. It stays available in-process above
    # (LLM grounding and the read/peak contradiction checks run before this
    # line); only the serialized payload drops it. The validator forbids the key.
    for row in reports:
        row.pop("peak_summary", None)
    blockers = []
    if not reports:
        blockers.append("Scouting repository has no reports.")
    if duplicate_identity_count:
        blockers.append("Scouting repository has duplicate MLBAM+role reports.")
    if top100_count < min(100, prospect_report_count):
        blockers.append("Scouting repository does not cover the top 100 modeled prospects.")
    if no_sample_contradictions:
        preview = ", ".join(no_sample_contradictions[:10])
        if len(no_sample_contradictions) > 10:
            preview += f", +{len(no_sample_contradictions) - 10} more"
        blockers.append(
            "Scouting repository emits the no-sample read for "
            f"{len(no_sample_contradictions)} prospect(s) with a real stat line: {preview}."
        )
    return {
        "artifact": ARTIFACT_NAME,
        "repository_version": REPOSITORY_VERSION,
        "generated_at": generated_at,
        "generated_by": "valucast",
        "source_policy": {
            "kind": "valucast_scouting_report_repository",
            "dd_values_used": False,
            "dd_ranks_used": False,
            "external_rankings_used_for_report": False,
            "market_values_used_for_report": False,
            "recent_signal_used_for_context": bool(recent_index),
            "card_data_audit_used_for_context": bool(card_index),
            "llm_generated": publish_summary["llm_published_report_count"] > 0,
            "llm_generated_for_report_text_only": publish_summary["llm_published_report_count"] > 0,
            "llm_shadow_enabled": False,
            "feeds_live_rank": False,
            "feeds_live_value": False,
        },
        "input_artifacts": {
            "public_snapshot_path": _display_path(snapshot_path),
            "public_snapshot_generated_at": store.generated_at,
            "public_snapshot_schema_version": store.schema_version,
            "recent_signal_path": _display_path(recent_signal_path),
            "recent_signal_generated_at": recent_payload.get("generated_at"),
            "card_data_audit_path": _display_path(card_data_audit_path),
            "card_data_audit_generated_at": card_audit_payload.get("generated_at"),
        },
        "summary": {
            "report_count": len(reports),
            "top100_report_count": top100_count,
            "missing_report_count": missing_report_count,
            "max_prospect_rank": max_prospect_rank,
            "max_dynasty_rank": max_dynasty_rank,
            "prospect_report_count": prospect_report_count,
            "mlb_report_count": mlb_report_count,
            "llm_shadow": llm_shadow,
            **publish_summary,
        },
        "validation": {
            "ready_for_repository": not blockers,
            "report_count": len(reports),
            "duplicate_identity_count": duplicate_identity_count,
            "missing_report_count": missing_report_count,
            "no_sample_contradiction_count": len(no_sample_contradictions),
            "no_sample_contradiction_players": no_sample_contradictions,
            "blockers": blockers,
        },
        "reports": reports,
    }


def run_scouting_repository(
    *,
    snapshot_path: Path = SNAPSHOT_PATH,
    recent_signal_path: Path = RECENT_SIGNAL_PATH,
    card_data_audit_path: Path = CARD_DATA_AUDIT_PATH,
    artifact_path: Path = ARTIFACT_PATH,
) -> dict:
    payload = build_scouting_repository(
        snapshot_path=snapshot_path,
        recent_signal_path=recent_signal_path,
        card_data_audit_path=card_data_audit_path,
    )
    # Fail loud BEFORE writing: a no-sample read for a player who has a real
    # current stat line is always a bug, and a stale/contradictory artifact must
    # never publish over a good one. Tolerance is zero — the gate only fires on
    # this unambiguous contradiction, never on legitimately sample-less players.
    offenders = payload["validation"].get("no_sample_contradiction_players") or []
    if offenders:
        preview = ", ".join(offenders[:25])
        if len(offenders) > 25:
            preview += f", +{len(offenders) - 25} more"
        raise ScoutingRepositorySentinelError(
            f"{len(offenders)} scouting report(s) claim 'no current performance sample' "
            f"for a prospect with a real stat line; refusing to publish: {preview}."
        )
    artifact_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = artifact_path.with_suffix(artifact_path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, artifact_path)
    return {
        "artifact_path": str(artifact_path),
        "ready_for_repository": payload["validation"]["ready_for_repository"],
        "report_count": payload["validation"]["report_count"],
    }
