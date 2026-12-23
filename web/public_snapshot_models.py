"""Public ValuCast dynasty snapshot row models.

These rows intentionally mirror the read surface used by the current dynasty
templates while avoiding DD ownership language in the snapshot contract.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from math import isfinite

from prospects.availability import eta_window as prospect_eta_window
from prospects.availability import eta_window_label
from prospects.peak_projection import ceiling_label

from .prospect_context import (
    attribution_components,
    context_note,
    outcome_mix,
    skill_band_label,
    stat_items,
    uncertainty_driver_items,
    uncertainty_note,
    why_rank_chips,
)
from .prospect_percentiles import card_line, named_sample_levels


# cfr is a deep stat-formula list (scale ~1-5700) on a different axis than the
# top-N scouting/market boards, so it poisons a median consensus — excluded.
_INTERNAL_SOURCES = frozenset({"milb_perf", "milb_breakout", "cfr", "cfr_raw"})
# Boards run to different depths; only count a rank inside the top-prospect
# ceiling (600, ~PL+/HKB depth) so deep-list ranks can't poison the median.
_CONSENSUS_RANK_CAP = 600
# A single board is not a consensus. Must stay equal to
# prospects.ahead_of_consensus.MIN_BOARDS (2) -- deliberately duplicated rather
# than imported so the live request path never couples to the frozen AOTC module.
_MIN_CONSENSUS_BOARDS = 2

# Before V10 the snapshot's top-level value was the prospect scoring output.
_RAW_PROSPECT_SCORE_SOURCES = {
    "prospect_model_v0_6", "prospect_model_v0_8", "prospect_model_v0_9",
    "prospect_pedigree_v0_7", "universal_fallback", "identity_only_fallback",
}

def _clean_float(raw) -> float | None:
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def sort_dynasty_value_ties(ranked, display_value, raw_order):
    """Break displayed ties in place using comparable, unrounded orders."""
    by_value = {}
    for index, row in enumerate(ranked):
        order = raw_order(row)
        if type(order) in (int, float) and isfinite(order):
            by_value.setdefault(display_value(row), []).append((index, order))
    # Move only comparable MLB rows within each displayed tie.
    for tied in by_value.values():
        if len(tied) > 1:
            ordered_rows = [ranked[index] for index, _ in sorted(tied, key=lambda pair: -pair[1])]
            for (index, _), row in zip(tied, ordered_rows):
                ranked[index] = row
    return ranked


def sort_dynasty_preset_rows(rows, preset):
    def display_value(row):
        return row.value_for(preset)

    def raw_order(row):
        context = getattr(row, "context", None) or {}
        return (context.get("order_by_preset") or {}).get(preset)

    ranked = sorted(rows, key=lambda row: (-display_value(row), row.dynasty_rank, row.name))
    return sort_dynasty_value_ties(ranked, display_value, raw_order)


def _format_status(raw) -> str | None:
    if not raw:
        return None
    return str(raw).replace("_", " ").title()


def _format_sample(sample: float | None, unit: str | None) -> str | None:
    if sample is None or not unit:
        return None
    if unit == "IP" and abs(sample*3 - round(sample*3)) < 1e-7:
        outs = round(sample*3)
        return f"{outs // 3}{('', '⅓', '⅔')[outs % 3]} IP"
    if sample.is_integer():
        sample_text = str(int(sample))
    else:
        sample_text = f"{sample:.1f}"
    return f"{sample_text} {unit}"


@dataclass(frozen=True)
class PublicSnapshotRow:
    id: str
    name: str
    player_type: str
    positions: tuple[str, ...]
    team: str
    age: int | None
    rank: int
    value: float
    value_scale: str
    value_source: str
    confidence: str | dict | None
    updated_at: str
    mlbam_id: str | None
    value_by_preset: dict = field(default_factory=dict)
    bats: str | None = None
    throws: str | None = None
    role: str | None = None
    status: str | None = None
    tier: str | int | None = None
    value_type: str | None = None
    market_value: float | None = None
    trend_delta: float | None = None
    trend_direction: str | None = None
    proj_pa: float | None = None
    proj_ip: float | None = None
    is_rp_only: bool | None = None
    dna: str | None = None
    z_scores: dict | None = None
    prospect_rank: int | None = None
    level: str | None = None
    eta: int | None = None
    source_ranks: dict | None = None
    source_divergence: float | None = None
    value_history: tuple = ()
    stat_line: dict | None = None
    mlb_stat_line: dict | None = None
    stat_line_translated: dict | None = None
    best_single_level_stat_line: dict | None = None
    combined_season_stat_line: dict | None = None
    peak_projection: dict | None = None
    drivers: tuple[str, ...] = ()
    context: dict = field(default_factory=dict)
    metadata: dict = field(default_factory=dict)

    @property
    def dynasty_rank(self) -> int:
        return self.rank

    @property
    def dynasty_value(self) -> float:
        return self.value

    def _recorded_rank(self, field: str) -> int | None:
        raw = self.context.get(field)
        if isinstance(raw, str) and raw.isascii() and raw.isdecimal():
            raw = int(raw)
        return raw if type(raw) is int and raw > 0 else None

    @property
    def _has_clean_scout_record(self) -> bool:
        # An explicit blank is authoritative for an ungraded role with a carried price.
        return self.is_prospect and "clean_scout_rank" in self.context

    @property
    def is_draft_slot_only(self) -> bool:
        if self._has_clean_scout_record:
            return False
        return (
            self.metadata.get("score_source") == "draft_slot_only"
            or self.context.get("prospect_model_score_source") == "draft_slot_only"
            or (self._recorded_rank("prospect_model_rank") is None and self._recorded_rank("draft_slot_rank") is not None)
        )

    @property
    def _legacy_scouting_order(self) -> bool:
        # V10 converted the value to fantasy units; V10-1 first reordered the rank.
        return self.value_source in _RAW_PROSPECT_SCORE_SOURCES or self.value_source == "valucast_prospect_rank_curve_v10"

    @property
    def scouting_rank(self) -> int | None:
        if self._has_clean_scout_record:
            return self._recorded_rank("clean_scout_rank")
        if not self.is_prospect or self.is_draft_slot_only or self.context.get("stale_scout_sample_season"):
            return None
        return self._recorded_rank("scout_list_rank") or self._recorded_rank("prospect_model_rank") or (self.prospect_rank if self._legacy_scouting_order else None)

    @property
    def _scout_grade_source(self) -> str | None:
        if self.scouting_rank is None:
            return None
        if self._has_clean_scout_record:
            forecast = self.context.get("clean_scout_forecast")
            return forecast.get("forecast_source") if isinstance(forecast, dict) else None
        source = self.metadata.get("score_source")
        recorded = self.context.get("prospect_model_score_source")
        if source and recorded and source != recorded:
            return None
        return source or recorded or self.value_source

    @property
    def is_estimated_scout_grade(self) -> bool:
        return (self._scout_grade_source in ("universal_fallback", "prospect_pedigree_v0_7", "identity_only_fallback")
                and self.prospect_components.get("model_score") is None)

    @property
    def scout_graded_sample(self) -> str | None:
        components = self.prospect_components
        line = components.get("primary_performance_line")
        if self._scout_grade_source != "prospect_model_v0_6" or not isinstance(line, dict):
            return None
        score = components.get("model_score")
        if "model_score" in components and (type(score) not in (int, float) or not isfinite(score)):
            return None
        unit = {"hitter": "PA", "pitcher": "IP"}.get(self.role)
        sample, level, season = line.get("sample"), line.get("level"), line.get("sample_season")
        if (not unit or line.get("role") != self.role or line.get("sample_unit") != unit
                or level not in ("A", "A+", "AA", "AAA")
                or type(sample) not in (int, float) or not isfinite(sample) or sample <= 0
                or (unit == "PA" and not float(sample).is_integer())):
            return None
        label = f"{_format_sample(float(sample), unit)} at {named_sample_levels([level])[0]}"
        return f"{label} ({season})" if type(season) is int and 1900 <= season <= 2100 else label

    @property
    def draft_estimate_rank(self) -> int | None:
        if self.is_prospect and self.is_draft_slot_only:
            return self._recorded_rank("scout_list_rank") or self._recorded_rank("draft_slot_rank")
        return None

    @property
    def fantasy_prospect_rank(self) -> int | None:
        return self.prospect_rank if self.is_prospect and not self._legacy_scouting_order else None

    def fantasy_rank_source(self, preset: str | None, selected_value: float | None) -> str | None:
        """Identify the source only when it reproduces the selected format's published value."""
        trace = self.context.get("prospect_curve")
        if not preset or not isinstance(trace, dict) or trace.get("method") != "v10_1_prospect_rank_curve":
            return None
        curve_values = trace.get("curve_value_by_preset")
        mlb_values = trace.get("mlb_layer_value_by_preset") or {}
        if not isinstance(curve_values, dict) or not isinstance(mlb_values, dict):
            return None
        curve, mlb, final = curve_values.get(preset), mlb_values.get(preset), self.value_by_preset.get(preset)
        if not all(type(v) in (float, int) and 0 <= v <= 100 for v in (selected_value, curve, final)):
            return None
        if final != selected_value:
            return None
        if mlb is not None:
            if type(mlb) not in (float, int) or not 0 <= mlb <= 100:
                return None
            if mlb > curve:
                return "mlb" if mlb == final else None
        if self._has_clean_scout_record:
            pricing_rank = (self.scouting_rank or self._recorded_rank("prospect_model_rank")
                            or self._recorded_rank("draft_slot_rank"))
            if trace.get("role") != self.role:
                return None
        else:
            pricing_rank = self._recorded_rank("prospect_model_rank") or self.scouting_rank
        if curve == final and type(trace.get("rank")) is int and trace["rank"] == pricing_rank:
            role = trace.get("role")
            return role if role in ("hitter", "pitcher") else None
        return None

    @property
    def prospect_fantasy_value(self) -> float | None:
        if not self.is_prospect:
            return None
        if self.value_source in _RAW_PROSPECT_SCORE_SOURCES:
            return self.value_by_preset.get("5x5")
        return self.value_for("5x5")

    @property
    def prospect_score(self) -> float | None:
        if self._has_clean_scout_record:
            forecast = self.context.get("clean_scout_forecast")
            if self.scouting_rank and isinstance(forecast, dict):
                return forecast.get("grade")
            return None
        if not self.is_prospect or self.is_draft_slot_only or self.context.get("stale_scout_sample_season"):
            return None
        return self.context.get(
            "prospect_model_score", self.value if self.value_source in _RAW_PROSPECT_SCORE_SOURCES else None,
        )

    @property
    def eta_display(self) -> str | None:
        if self.eta is not None:
            return str(self.eta)
        return eta_window_label(
            self.metadata.get("eta_window")
            or self.peak_projection_context.get("eta_window")
            or prospect_eta_window({"eta": self.eta, "level": self.level})
        )

    def value_for(self, preset: str | None) -> float:
        if preset and preset in self.value_by_preset:
            return self.value_by_preset[preset]
        return self.value

    def value_is_league_tuned(self, preset: str | None) -> bool:
        return bool(preset and preset in self.value_by_preset)

    @property
    def is_prospect(self) -> bool:
        return self.player_type == "prospect"

    @property
    def starter_workload(self) -> dict | None:
        """Innings used to price a workload-affected starter, as recorded in this snapshot."""
        components = self.prospect_components
        workload = components.get("established_workload") or components.get("starter_workload")
        if self.player_type != "mlb" or not isinstance(workload, dict) or workload.get("role") != "SP":
            return None
        latest, projected, history = (workload.get(k) for k in ("latest_completed_season", "workload", "history"))
        if (type(latest) is not int or type(projected) not in (int, float)
                or not isfinite(projected) or projected < 0 or not isinstance(history, dict)):
            return None
        seasons = []
        for year in range(latest, latest - 3, -1):
            innings = history.get(str(year))
            if type(innings) in (int, float) and isfinite(innings) and innings >= 0:
                whole, outs = divmod(round(innings * 3), 3)
                seasons.append((year, f"{whole}{('', '⅓', '⅔')[outs]}"))
        return {"projected": projected, "seasons": seasons} if seasons else None

    @property
    def valued_age(self) -> int | None:
        """MLB chain age on June 30 of the valued season, with legacy model-age fallback.

        The snapshot carries the chain in context components; prospects are unchanged.
        """
        if self.player_type != "mlb" or not isinstance(self.context, dict):
            return None
        components = self.context.get("components")
        if not isinstance(components, dict):
            # A merged two-way row keeps each role's context; both roles share one birth date.
            roles = self.context.get("role_components")
            first = roles[0].get("context") if isinstance(roles, list) and roles and isinstance(roles[0], dict) else None
            components = first.get("components") if isinstance(first, dict) else None
            if not isinstance(components, dict):
                return None
        chain = components.get("chain")
        if isinstance(chain, dict) and type(chain.get("seasonal_age")) is int:
            return chain["seasonal_age"]
        if components.get("age_source") != "valucast_identity_birth_date":
            return None
        return self._coerce_int(self.context.get("model_age"))

    @property
    def public_source_ranks(self) -> dict:
        return {
            source: rank
            for source, rank in (self.source_ranks or {}).items()
            if source not in _INTERNAL_SOURCES
            and isinstance(rank, (int, float))
            and rank <= _CONSENSUS_RANK_CAP
        }

    @property
    def public_source_consensus(self) -> int | None:
        ranks = list(self.public_source_ranks.values())
        if len(ranks) < _MIN_CONSENSUS_BOARDS:
            # a single board is not a consensus (MIN_BOARDS)
            return None
        # statistics.median averages the two middle values for even n (same math
        # as the prior hand-rolled midpoint average).
        return round(statistics.median(ranks))

    @property
    def milb_performance_rank(self) -> int | float | None:
        return (self.source_ranks or {}).get("milb_perf")

    @property
    def prospect_components(self) -> dict:
        for raw in (
            self.metadata.get("components") if isinstance(self.metadata, dict) else None,
            self.context.get("components") if isinstance(self.context, dict) else None,
        ):
            if isinstance(raw, dict) and raw:
                return raw
        return {}

    @property
    def availability_context(self) -> dict:
        raw = self.prospect_components.get("availability")
        return raw if isinstance(raw, dict) else {}

    @property
    def availability_adjusted(self) -> bool:
        discount = _clean_float(self.prospect_components.get("availability_risk_discount"))
        return self.prospect_components.get("availability_adjusted") is True or (discount or 0.0) > 0

    @property
    def availability_risk_discount(self) -> float | None:
        return _clean_float(self.prospect_components.get("availability_risk_discount"))

    @property
    def availability_status_label(self) -> str | None:
        return _format_status(self.availability_context.get("status"))

    @property
    def availability_sample_label(self) -> str | None:
        sample = _clean_float(self.availability_context.get("sample"))
        unit = self.availability_context.get("sample_unit")
        return _format_sample(sample, unit)

    @property
    def stat_line_sample_label(self) -> str | None:
        sample = _clean_float(self.context.get("stat_line_sample"))
        unit = self.context.get("stat_line_sample_unit")
        return _format_sample(sample, unit)

    @property
    def stat_line_level_label(self) -> str | None:
        level = self.context.get("stat_line_level") or self.level
        return str(level) if level else None

    @staticmethod
    def _is_mlb_level(level: str | None) -> bool:
        return str(level or "").strip().upper() == "MLB"

    @property
    def _current_season_stat_line_level_label(self) -> str | None:
        if self.context.get("stat_line_source_kind") != "current_season":
            return None
        if not self.stat_line_sample_label:
            return None
        level = self.context.get("stat_line_level")
        return str(level) if level else None

    @property
    def has_graduated(self) -> bool:
        context = self.graduation_context
        return context.get("graduated") is True or context.get("status") == "graduated"

    @property
    def card_level_label(self) -> str | None:
        feed_level = str(self.level) if self.level else None
        current_level = self._current_season_stat_line_level_label
        if not self.is_prospect:
            return feed_level
        if self.has_graduated:
            return "MLB"
        if self._is_mlb_level(current_level) or self._is_mlb_level(feed_level):
            return "MLB"
        # Single source of truth: when the bars rank the combined season line, the
        # sub-header level must name that line's combined level (e.g. "AAA & AA"),
        # not just the current-level slice.
        combined_level = self._card_combined_level_label
        if combined_level:
            return combined_level
        return current_level or feed_level

    @property
    def _card_combined_level_label(self) -> str | None:
        """Combined level label when card_line selects the combined season line, else None.
        Reads the SAME selector the bars/percentiles use so the sub-header can't diverge.
        Returns None for an effectively single-level combined line so the existing
        single-level label stands; only a genuine multi-level line gets the joined label."""
        selection = card_line(self)
        if not selection.is_combined or not isinstance(selection.line, dict):
            return None
        line = selection.line
        levels = [str(item) for item in (line.get("levels") or []) if item]
        # The "A+" level contains a literal "+", so never split level_label on "+";
        # build the joined label from the unambiguous levels list instead.
        if len(levels) <= 1:
            return None
        return " & ".join(levels)

    @staticmethod
    def _season_text(value) -> str | None:
        if value in (None, ""):
            return None
        text = str(value).strip()
        return text or None

    @property
    def _current_sample_season(self) -> str | None:
        return self._season_text(self.context.get("stat_line_sample_season"))

    @property
    def _cross_season_split(self) -> bool:
        """The current sample and the season-total are tagged to DIFFERENT seasons.

        When true, the current half must carry its own season tag so a prior-year
        total (e.g. a 2025 line shown beside a 2026 current sample) can't read as the
        current season — and vice versa. Only triggers when the split is actually shown.
        """
        if not self.has_split_level_sample:
            return False
        current_season = self._current_sample_season
        total_season = self._season_text(self._season_total_sample_parts[2])
        return bool(current_season and total_season and current_season != total_season)

    @property
    def current_level_sample_label(self) -> str | None:
        combined = self._combined_line_sample_label
        if combined:
            return combined
        sample = self.stat_line_sample_label
        if not sample:
            return None
        level = self.stat_line_level_label
        prefix = f"{level} " if level else ""
        if self._cross_season_split:
            # Tag the current half with its season so the cross-season split is
            # unambiguous (the other half is already year-tagged).
            return f"{self._current_sample_season} {prefix}sample: {sample}"
        return f"{prefix}sample: {sample}" if level else f"Current sample: {sample}"

    @property
    def current_level_sample_badge(self) -> str | None:
        sample = self.stat_line_sample_label
        if not sample:
            return None
        level = self.stat_line_level_label
        prefix = f"{level} " if level else ""
        if self._cross_season_split:
            return f"{self._current_sample_season} {prefix}{sample}"
        return f"{prefix}{sample}".strip() if level else sample

    @property
    def _season_total_sample_parts(self) -> tuple[float | None, str | None, str | None, str | None]:
        combined = self.combined_season_stat_line or {}
        sample = _clean_float(combined.get("sample"))
        if sample is None:
            sample = _clean_float(combined.get("ip") or combined.get("pa"))
        unit = combined.get("sample_unit")
        if not unit:
            if combined.get("ip") is not None:
                unit = "IP"
            elif combined.get("pa") is not None:
                unit = "PA"
        season = combined.get("season")
        levels = combined.get("level_label")
        if not levels and isinstance(combined.get("levels"), list):
            levels = "+".join(str(level) for level in combined["levels"] if level)
        if sample is not None and unit:
            return sample, unit, str(season) if season else None, str(levels) if levels else None

        translated = self.stat_line_translated or {}
        sample = _clean_float(translated.get("sample"))
        unit = translated.get("sample_unit")
        if sample is None:
            sample = _clean_float(self.availability_context.get("sample"))
        if not unit:
            unit = self.availability_context.get("sample_unit")
        season = translated.get("season") or self.context.get("stat_line_sample_season")
        levels = translated.get("level_label")
        if not levels and isinstance(translated.get("levels"), list):
            levels = "+".join(str(level) for level in translated["levels"] if level)
        return sample, unit, str(season) if season else None, str(levels) if levels else None

    @property
    def _combined_line_sample_label(self) -> str | None:
        # Only label "Combined ... line" when the combined line actually exists on the
        # row (the snapshot-build field the percentile bars rank on). Before that field
        # lands the bars show a single level, so don't claim "combined" from the
        # translated fallback or the label and bars disagree.
        combined = self.combined_season_stat_line or {}
        if not combined:
            return None
        sample = _clean_float(combined.get("sample"))
        if sample is None:
            sample = _clean_float(combined.get("ip") or combined.get("pa"))
        unit = combined.get("sample_unit") or ("IP" if combined.get("ip") is not None else "PA")
        sample_label = _format_sample(sample, unit)
        if not sample_label:
            return None
        season = combined.get("season")
        levels = combined.get("level_label")
        if not levels and isinstance(combined.get("levels"), list):
            levels = "+".join(str(level) for level in combined["levels"] if level)
        label = f"Combined {season or 'season'} line"
        if levels:
            label = f"{label} - {levels}"
        return f"{label} - {sample_label}"

    @property
    def has_split_level_sample(self) -> bool:
        total, unit, _season, levels = self._season_total_sample_parts
        current = _clean_float(self.context.get("stat_line_sample"))
        current_unit = self.context.get("stat_line_sample_unit")
        if total is None or current is None or not unit or unit != current_unit:
            return False
        threshold = 1.0 if str(unit).upper() == "PA" else 0.5
        return total > current + threshold and bool(levels)

    @property
    def season_total_sample_label(self) -> str | None:
        combined = self._combined_line_sample_label
        if combined:
            return combined
        # No combined line yet: keep the original season-total display.
        if not self.has_split_level_sample:
            return None
        sample, unit, season, levels = self._season_total_sample_parts
        sample_label = _format_sample(sample, unit)
        if not sample_label:
            return None
        label = f"{season or 'Season'} total: {sample_label}"
        if levels:
            label = f"{label} across {levels}"
        return label

    @property
    def season_total_sample_badge(self) -> str | None:
        if not self.has_split_level_sample:
            return None
        sample, unit, season, _levels = self._season_total_sample_parts
        sample_label = _format_sample(sample, unit)
        if not sample_label:
            return None
        return f"{season or 'Season'} total {sample_label}"

    @property
    def sample_context_label(self) -> str | None:
        combined = self._combined_line_sample_label
        if combined:
            return combined
        labels = [
            self.current_level_sample_label,
            self.season_total_sample_label,
        ]
        labels = [label for label in labels if label]
        return " | ".join(labels) if labels else None

    @property
    def availability_note(self) -> str | None:
        note = self.availability_context.get("note")
        return str(note) if note else None

    @property
    def bucket_calibration_context(self) -> dict:
        raw = self.prospect_components.get("bucket_calibration")
        return raw if isinstance(raw, dict) else {}

    @property
    def bucket_calibration_adjusted(self) -> bool:
        return bool(self.bucket_calibration_context)

    @property
    def bucket_calibration_label(self) -> str | None:
        context = self.bucket_calibration_context
        if not context:
            return None
        if context.get("label"):
            return str(context["label"])
        bucket = str(context.get("bucket") or "").replace("_", " ").title()
        if "Lower Minors" in bucket:
            return "Lower-minors context"
        return bucket or "Model context"

    @property
    def factual_current_context(self) -> dict:
        raw = self.prospect_components.get("factual_current_context")
        return raw if isinstance(raw, dict) else {}

    @property
    def factual_skill_label(self) -> str | None:
        return skill_band_label(self.factual_current_context)

    @property
    def factual_context_note(self) -> str | None:
        return context_note(self.factual_current_context)

    @property
    def factual_context_stat_items(self) -> tuple[dict[str, str], ...]:
        return stat_items(self.factual_current_context)

    @property
    def factual_context_level(self) -> str | None:
        # The level of the SAME line the stat strip prints, so the strip's numbers
        # can never sit unlabeled under a badge naming a different (combined) level.
        level = self.factual_current_context.get("level")
        return str(level) if level not in (None, "") else None

    @property
    def uncertainty_context(self) -> dict:
        raw = self.prospect_components.get("uncertainty")
        return raw if isinstance(raw, dict) else {}

    @property
    def uncertainty_label(self) -> str | None:
        context = self.uncertainty_context
        band = str(context.get("band") or "").replace("_", " ").title()
        return band or None

    @property
    def prospect_score_range_label(self) -> str | None:
        if self.context.get("stale_scout_sample_season"):
            return None
        context = self.uncertainty_context
        lower = _clean_float(context.get("lower"))
        upper = _clean_float(context.get("upper"))
        if lower is None or upper is None:
            return None
        return f"VC Scout grade range {lower:.1f}-{upper:.1f}"

    @property
    def uncertainty_driver_items(self) -> tuple[dict[str, str], ...]:
        return uncertainty_driver_items(self.uncertainty_context)

    @property
    def uncertainty_note(self) -> str | None:
        if self.context.get("stale_scout_sample_season"):
            return None
        return uncertainty_note(self.uncertainty_context)

    @property
    def why_rank_chips(self) -> tuple[dict[str, str], ...]:
        return why_rank_chips(self.prospect_components, self.role)

    @property
    def dynasty_signal(self) -> dict:
        """The model's outcome-probability signal (prospect rows only). Read from
        the snapshot record passthrough; empty dict when absent."""
        raw = self.metadata.get("dynasty_signal") if isinstance(self.metadata, dict) else None
        return raw if isinstance(raw, dict) else {}

    @property
    def outcome_mix(self) -> tuple[dict, ...]:
        """T1 attribution stacked-bar segments (whole percents)."""
        return outcome_mix(self.dynasty_signal)

    @property
    def attribution_components(self) -> tuple[dict, ...]:
        """T3 attribution component list (real score_effect + context items)."""
        return attribution_components(self.prospect_components)

    @property
    def peak_projection_context(self) -> dict:
        raw = self.peak_projection
        return raw if isinstance(raw, dict) else {}

    @property
    def has_peak_projection(self) -> bool:
        return bool(self.peak_projection_context)

    @property
    def peak_projection_summary(self) -> str | None:
        summary = self.peak_projection_context.get("summary")
        if not summary:
            return None
        text = str(summary)
        for marker in (
            "; this is a role and skill-shape projection, not a full stat forecast.",
            " This is a role and skill-shape projection, not a full stat forecast.",
        ):
            text = text.replace(marker, ".")
        return text.replace("Peak read:", "Projection:")

    @property
    def peak_card_v2_context(self) -> dict:
        raw = self.peak_projection_context.get("card_v2")
        return raw if isinstance(raw, dict) else {}

    @property
    def peak_projection_card_copy(self) -> str | None:
        text = self.peak_card_v2_context.get("card_copy")
        return str(text) if text else self.peak_projection_summary

    @property
    def peak_projection_note(self) -> str:
        return "Where he projects to peak — separate from today's value."

    @property
    def peak_score_label(self) -> str | None:
        value = _clean_float(self.peak_projection_context.get("peak_score"))
        return f"{value:.1f}" if value is not None else None

    @property
    def peak_role_label(self) -> str | None:
        role = self.peak_projection_context.get("peak_role")
        return _format_status(ceiling_label(role)) if role else _format_status(role)

    @property
    def peak_floor_label(self) -> str | None:
        floor = self.peak_projection_context.get("floor_band")
        return _format_status(floor)

    @property
    def peak_risk_label(self) -> str | None:
        risk = self.peak_projection_context.get("risk_band")
        return _format_status(risk)

    @property
    def peak_confidence_label(self) -> str | None:
        confidence = self.peak_projection_context.get("confidence")
        return _format_status(confidence)

    @property
    def peak_eta_label(self) -> str | None:
        eta = self.peak_projection_context.get("eta_window")
        if eta in (None, ""):
            return None
        return str(eta).replace("_", " ").title()

    @property
    def peak_delta_label(self) -> str | None:
        value = _clean_float(self.peak_card_v2_context.get("score_delta"))
        if value is None:
            return None
        sign = "+" if value > 0 else ""
        return f"{sign}{value:.1f}"

    @property
    def peak_trajectory_label(self) -> str | None:
        trajectory = self.peak_card_v2_context.get("trajectory")
        if not trajectory:
            return None
        labels = {
            "more_peak_than_current_value": "More upside than today's value",
            "current_value_ahead_of_peak_read": "Priced ahead of the peak read",
            "current_and_peak_aligned": "Price and peak in line",
        }
        return labels.get(str(trajectory), str(trajectory).replace("_", " ").title())

    @property
    def peak_role_probability_items(self) -> tuple[dict[str, str], ...]:
        raw = self.peak_card_v2_context.get("role_probabilities")
        if not isinstance(raw, dict):
            return ()
        labels = {
            "regular_or_better": "Regular+",
            "bench_or_platoon": "Bench/platoon",
            "depth_or_reserve": "Depth/reserve",
            "starter_or_better": "Starter+",
            "multi_inning_or_setup": "Multi-inning/setup",
            "relief_or_depth": "Relief/depth",
            "starter_or_late_inning": "Starter/late inning",
            "useful_mlb_arm": "Useful MLB arm",
            "depth_or_relief": "Depth/relief",
        }
        items = []
        for key, label in labels.items():
            value = _clean_float(raw.get(key))
            if value is None:
                continue
            pct = max(0, min(100, round(value * 100)))
            items.append(
                {
                    "key": key,
                    "label": label,
                    "pct": pct,
                    "value": f"{pct}%",
                }
            )
        return tuple(items)

    @property
    def peak_shape_items(self) -> tuple[dict[str, str | int], ...]:
        items = []
        for raw in self.peak_projection_context.get("shape") or ():
            if not isinstance(raw, dict):
                continue
            grade = self._coerce_int(raw.get("grade"))
            label = raw.get("label")
            if grade is None or not label:
                continue
            items.append(
                {
                    "label": str(label),
                    "grade": grade,
                    "metrics": str(raw.get("source") or ""),
                }
            )
        return tuple(items)

    @property
    def graduation_context(self) -> dict:
        raw = self.context.get("graduation_context")
        return raw if isinstance(raw, dict) else {}

    @property
    def active_mlb_callup(self) -> bool:
        """Rookie-rule retention (7/2): on an active MLB roster but still rookie-
        eligible, so he stays ranked — the board chip explains why he's here."""
        raw = self.context.get("active_mlb_callup")
        return isinstance(raw, dict) and raw.get("graduated") is False

    @property
    def graduation_context_label(self) -> str | None:
        context = self.graduation_context
        if not context:
            return None
        if context.get("status") == "near_graduation":
            unit = context.get("unit") or ""
            current = _clean_float(context.get("current"))
            limit = _clean_float(context.get("limit"))
            if current is not None and limit is not None:
                return f"Near grad {current:.1f}/{limit:.0f} {unit}".strip()
            return "Near graduation"
        if context.get("status") == "graduated":
            return "Graduated"
        return str(context.get("label") or "").strip() or None

    @property
    def graduation_context_note(self) -> str | None:
        context = self.graduation_context
        if not context:
            return None
        unit = context.get("unit") or "rookie-limit units"
        current = _clean_float(context.get("current"))
        limit = _clean_float(context.get("limit"))
        remaining = _clean_float(context.get("remaining"))
        if current is None or limit is None:
            return None
        if context.get("graduated") is True:
            return (
                f"MLB service is at {current:.1f}/{limit:.0f} {unit}; this player "
                "has crossed the rookie-limit line and should move to the MLB surface."
            )
        if remaining is not None:
            return (
                f"MLB service is at {current:.1f}/{limit:.0f} {unit}, about "
                f"{remaining:.1f} {unit} from prospect graduation."
            )
        return f"MLB service is at {current:.1f}/{limit:.0f} {unit}."

    @staticmethod
    def _coerce_int(raw):
        try:
            return int(raw) if raw is not None else None
        except (TypeError, ValueError):
            return None

    @property
    def chart_value_history(self) -> tuple:
        if "chart_value_history" in self.context:
            return self._coerce_value_history(self.context["chart_value_history"])
        return self.value_history

    @staticmethod
    def _coerce_value_history(raw) -> tuple:
        out = []
        for item in raw or ():
            try:
                date, value = item[0], float(item[1])
            except (TypeError, ValueError, IndexError):
                continue
            if isinstance(date, str) and date:
                out.append((date, value))
        return tuple(out)

    @staticmethod
    def _coerce_dict(raw):
        return raw if isinstance(raw, dict) and raw else None

    @staticmethod
    def _coerce_confidence(raw):
        if isinstance(raw, dict):
            return raw or None
        if isinstance(raw, str) and raw:
            return {"level": raw}
        return None

    @staticmethod
    def _normalize_positions(raw) -> tuple[str, ...]:
        positions = []
        for position in raw or []:
            if position in (None, "", "N/A"):
                continue
            text = str(position)
            if text not in positions:
                positions.append(text)
        return tuple(positions) if positions else ("DH",)

    @classmethod
    def from_snapshot(cls, record: dict) -> "PublicSnapshotRow":
        context = record.get("context") if isinstance(record.get("context"), dict) else {}
        if "clean_scout_rank" in context and "stale_scout_sample_season" in context:
            # Keep the old withholding evidence in metadata, outside the clean display context.
            context = context.copy()
            del context["stale_scout_sample_season"]
        return cls(
            id=record["id"],
            name=record["name"],
            player_type=record["player_type"],
            positions=cls._normalize_positions(record.get("positions")),
            team=record.get("team") or record.get("mlb_team") or "",
            age=cls._coerce_int(record.get("age")),
            rank=int(record["rank"]),
            value=float(record["value"]),
            value_scale=record["value_scale"],
            value_source=record["value_source"],
            confidence=cls._coerce_confidence(record.get("confidence")),
            updated_at=record["updated_at"],
            mlbam_id=str(record["mlbam_id"]) if record.get("mlbam_id") not in (None, "") else None,
            value_by_preset=dict(record.get("value_by_preset") or {}),
            bats=record.get("bats") or context.get("bats"),
            throws=record.get("throws") or context.get("throws"),
            role=record.get("role"),
            status=record.get("status"),
            tier=record.get("tier"),
            value_type=record.get("value_type"),
            market_value=record.get("market_value"),
            trend_delta=record.get("trend_delta"),
            trend_direction=record.get("trend_direction"),
            proj_pa=record.get("proj_pa"),
            proj_ip=record.get("proj_ip"),
            is_rp_only=record.get("is_rp_only"),
            dna=record.get("dna"),
            z_scores=cls._coerce_dict(record.get("z_scores")),
            prospect_rank=cls._coerce_int(record.get("prospect_rank")),
            level=record.get("level"),
            eta=cls._coerce_int(record.get("eta")),
            source_ranks=cls._coerce_dict(context.get("source_ranks")),
            source_divergence=record.get("source_divergence"),
            value_history=cls._coerce_value_history(context.get("value_history")),
            stat_line=cls._coerce_dict(record.get("stat_line")),
            mlb_stat_line=cls._coerce_dict(record.get("mlb_stat_line")),
            stat_line_translated=cls._coerce_dict(record.get("stat_line_translated")),
            best_single_level_stat_line=cls._coerce_dict(
                record.get("best_single_level_stat_line")
            ),
            combined_season_stat_line=cls._coerce_dict(
                record.get("combined_season_stat_line")
            ),
            peak_projection=cls._coerce_dict(record.get("peak_projection")),
            drivers=tuple(str(item) for item in record.get("drivers") or ()),
            context=context,
            metadata=record,
        )
