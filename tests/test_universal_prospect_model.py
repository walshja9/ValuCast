"""Contract tests for ValuCast's rank-free universal prospect model."""
import inspect
import json

import pytest

from prospects.gate import validate_gate
from prospects.universal import (
    MODEL_VERSION,
    TARGET_SPECS,
    _clamp,
    _coherent_outcome_distribution,
    _raw_target,
    _representative_season,
    _select_current_records,
    _target_rows,
    _validation_score,
    archive_predictions,
    build_shadow_model,
    run_model,
    validate_input_contract,
    write_artifact,
)


def test_horizon_clipped_seasons_drops_post_horizon_outcomes():
    # cohort 2018 + 4-year horizon closes at 2022; outcomes past 2022 are post-fold
    # look-ahead and must never reach the served model's training labels.
    # Regression lock for the universal `_future_seasons` leak (Task 3, audit #2).
    from prospects.universal import _horizon_clipped_seasons

    row = _historical("pitcher", 2018, 10001)
    seasons = {
        "10001_pitcher": [
            {"year": 2019, "ip": 150, "so": 150, "qs": 12, "era": 3.5, "whip": 1.2},
            {"year": 2024, "ip": 200, "so": 260, "qs": 30, "era": 1.9, "whip": 0.8},
        ]
    }
    clipped = _horizon_clipped_seasons([row], seasons)
    years = [season["year"] for season in clipped["10001_pitcher"]]
    assert 2019 in years
    assert 2024 not in years


def _historical(role, year, mlbam_id):
    row = {
        "cohort_year": year,
        "mlbam_id": mlbam_id,
        "name": f"Player {mlbam_id}",
        "role": role,
        "level": "AA" if mlbam_id % 2 else "AAA",
        "age": 21 + mlbam_id % 4,
    }
    if role == "hitter":
        row.update(
            {
                "iso": 0.12 + (mlbam_id % 8) * 0.02,
                "k_pct": 30 - mlbam_id % 12,
                "bb_pct": 6 + mlbam_id % 8,
                "ops": 0.68 + (mlbam_id % 10) * 0.03,
            }
        )
    else:
        row.update(
            {
                "k_per_9": 7 + mlbam_id % 6,
                "bb_per_9": 5 - (mlbam_id % 4) * 0.5,
                "k_bb_pct": 6 + mlbam_id % 14,
                "era": 5 - (mlbam_id % 8) * 0.3,
                "whip": 1.5 - (mlbam_id % 6) * 0.08,
                "is_starter": mlbam_id % 3 != 0,
            }
        )
    return row


def _contract(n_per_role=72):
    rows = []
    seasons = {}
    for role in ("hitter", "pitcher"):
        offset = 0 if role == "hitter" else 10000
        for index in range(1, n_per_role + 1):
            mlbam_id = index + offset
            row = _historical(role, 2014 + index % 6, mlbam_id)
            rows.append(row)
            established = index % 3 != 0
            if not established:
                seasons[f"{mlbam_id}_{role}"] = []
            elif role == "hitter":
                pa = 500 if index % 2 else 350
                seasons[f"{mlbam_id}_hitter"] = [
                    {
                        "year": row["cohort_year"] + 1,
                        "pa": pa,
                        "avg": 0.240 + index % 5 * 0.005,
                        "ops": 0.700 + index % 5 * 0.02,
                        "hr": 10 + index % 15,
                        "r": 60 + index % 30,
                        "rbi": 55 + index % 35,
                        "sb": 4 + index % 12,
                        "so": 80 + index % 40,
                    }
                ]
            else:
                ip = 140 if index % 2 else 75
                seasons[f"{mlbam_id}_pitcher"] = [
                    {
                        "year": row["cohort_year"] + 1,
                        "ip": ip,
                        "era": 3.5 + index % 5 * 0.15,
                        "whip": 1.1 + index % 4 * 0.05,
                        "so": 80 + index % 90,
                        "k_bb": 2.5 + index % 5 * 0.4,
                        "qs": 10 + index % 15,
                        "sv": 0 if index % 3 else 12,
                        "hld": 0 if index % 4 else 15,
                        "l": 4 + index % 8,
                    }
                ]
    return {
        "schema_version": "1.0",
        "generated_at": "2026-06-12T00:00:00+00:00",
        "source_policy": {
            "kind": "factual_only",
            "sources": [
                "prospect_outcome_dataset",
                "milb_season_stats",
                "fantrax_mlb_actuals",
                "mlb_prospect_seasons_cache",
            ],
            "external_rankings_used": False,
            "external_projections_used": False,
            "market_values_used": False,
            "dynasty_values_used": False,
        },
        "historical": {"rows": rows},
        "historical_mlb_seasons": seasons,
        "current": {
            "hitters": [
                {
                    "mlbam_id": 90001,
                    "name": "Current Hitter",
                    "normalized_name": "current hitter",
                    "role": "hitter",
                    "position": "SS",
                    "team": "AAA Club",
                    "level": "AAA",
                    "age": 21,
                    "plate_appearances": 180,
                    "iso": 0.220,
                    "k_pct": 20.0,
                    "bb_pct": 11.0,
                    "ops": 0.850,
                }
            ],
            "pitchers": [
                {
                    "mlbam_id": 90002,
                    "name": "Current Pitcher",
                    "normalized_name": "current pitcher",
                    "role": "pitcher",
                    "position": "P",
                    "team": "AA Club",
                    "level": "AA",
                    "age": 22,
                    "innings_pitched": 42,
                    "k_per_9": 11.0,
                    "bb_per_9": 2.5,
                    "k_bb_pct": 22.0,
                    "era": 2.80,
                    "whip": 1.05,
                    "is_starter": True,
                }
            ],
        },
        "mlb_service": [
            {"mlbam_id": 90001, "role": "hitter", "graduated": False},
            {"mlbam_id": 90002, "role": "pitcher", "graduated": False},
        ],
    }


def test_universal_module_has_no_rank_or_fantasy_value_target():
    import prospects.universal as universal

    source = inspect.getsource(universal).lower()
    forbidden = (
        "pipeline_rank",
        "get_dynasty_value",
        "category_impact",
        "valucast_prospect_rank",
        "valucast_impact_rank",
    )
    assert not any(token in source for token in forbidden)


def test_representative_season_is_highest_volume_not_best_category():
    row = {"mlbam_id": 1, "cohort_year": 2018}
    seasons = {
        "1_hitter": [
            {"year": 2019, "pa": 320, "hr": 40},
            {"year": 2020, "pa": 600, "hr": 12},
        ]
    }
    assert _representative_season(row, "hitter", seasons)["year"] == 2020
    assert _raw_target(row, "hitter", "representative_hr_per_600", seasons) == 12


def test_probability_targets_include_non_established_players_but_conditionals_do_not():
    contract = _contract()
    probabilities = _target_rows(
        contract["historical"]["rows"],
        contract["historical_mlb_seasons"],
        "hitter",
        "established_probability",
    )
    conditionals = _target_rows(
        contract["historical"]["rows"],
        contract["historical_mlb_seasons"],
        "hitter",
        "representative_ops",
    )
    assert len(probabilities) == 72
    assert len(conditionals) == 48
    assert {row["target"] for row in probabilities} == {0.0, 1.0}


def test_star_probability_is_factual_and_league_independent():
    hitter = {"mlbam_id": 1, "cohort_year": 2018}
    pitcher = {"mlbam_id": 2, "cohort_year": 2018}
    seasons = {
        "1_hitter": [{"year": 2019, "pa": 500, "ops": 0.810}],
        "2_pitcher": [{"year": 2019, "ip": 130, "era": 3.70}],
    }
    assert _raw_target(hitter, "hitter", "star_probability", seasons) == 1.0
    assert _raw_target(pitcher, "pitcher", "star_probability", seasons) == 1.0


def test_outcome_distribution_is_coherent_when_independent_targets_cross():
    outcomes = {
        "established_probability": {"prediction": 0.30},
        "star_probability": {"prediction": 0.40},
    }
    distribution = _coherent_outcome_distribution(outcomes)
    assert distribution == {
        "bust_probability": 0.7,
        "role_probability": 0.0,
        "star_probability": 0.3,
    }
    assert outcomes["star_probability"]["prediction"] == 0.3


def test_outcome_distribution_enforces_volume_monotonicity():
    # Reaching 300 PA (established) must be at least as likely as reaching 450 PA
    # (regular); when the independently-trained heads cross, established clamps up so
    # bust = 1 - established stays coherent (Sirota: 0.16 established / 0.36 regular).
    outcomes = {
        "established_probability": {"prediction": 0.16},
        "regular_probability": {"prediction": 0.36},
        "star_probability": {"prediction": 0.05},
    }
    distribution = _coherent_outcome_distribution(outcomes)
    assert distribution["bust_probability"] == pytest.approx(0.64)
    assert distribution["role_probability"] == pytest.approx(0.31)
    assert distribution["star_probability"] == pytest.approx(0.05)
    # the stored node is rewritten so it agrees with the distribution
    assert outcomes["established_probability"]["prediction"] == pytest.approx(0.36)


def test_outcome_distribution_handles_pitcher_rotation_threshold():
    outcomes = {
        "established_probability": {"prediction": 0.20},
        "rotation_probability": {"prediction": 0.45},
        "star_probability": {"prediction": 0.10},
    }
    distribution = _coherent_outcome_distribution(outcomes)
    assert distribution["bust_probability"] == pytest.approx(0.55)
    assert outcomes["established_probability"]["prediction"] == pytest.approx(0.45)


@pytest.mark.parametrize("volume_key", ["regular_probability", "rotation_probability"])
def test_star_probability_cannot_exceed_the_stricter_volume_probability(volume_key):
    # AUDIT-5: established 0.80 / volume 0.20 caps star at 0.20, previously 0.70.
    outcomes = {
        "established_probability": {"prediction": 0.80},
        volume_key: {"prediction": 0.20},
        "star_probability": {"prediction": 0.70},
    }

    distribution = _coherent_outcome_distribution(outcomes)

    assert distribution == {
        "bust_probability": 0.20,
        "role_probability": 0.60,
        "star_probability": 0.20,
    }
    assert outcomes["star_probability"]["prediction"] == 0.20
    assert outcomes["established_probability"]["prediction"] == 0.80


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_universal_clamp_refuses_non_finite_values(bad):
    assert _clamp(1.5) == 1.0
    assert _clamp(-1.0) == 0.0
    with pytest.raises(ValueError, match="non-finite"):
        _clamp(bad)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"), "NaN", "Infinity"])
@pytest.mark.parametrize("location", ["historical", "current", "ineligible_current", "outcome_season", "service"])
def test_universal_rejects_non_finite_inputs_before_training(location, bad, monkeypatch):
    contract = _contract()
    if location == "historical":
        row = contract["historical"]["rows"][0]
        row["cohort_year"] = 2099
        row["ops"] = bad
    elif location in {"current", "ineligible_current"}:
        row = contract["current"]["hitters"][0]
        row["ops"] = bad
        if location == "ineligible_current":
            row["plate_appearances"] = 0
    elif location == "outcome_season":
        row = next(seasons[0] for seasons in contract["historical_mlb_seasons"].values() if seasons)
        row["ops"] = bad
    else:
        contract["mlb_service"][0]["current"] = bad

    def unexpected_training(*args, **kwargs):
        pytest.fail("non-finite inputs reached training")

    monkeypatch.setattr("prospects.universal.train_target", unexpected_training)
    with pytest.raises(ValueError, match="non-finite"):
        build_shadow_model(contract)


@pytest.mark.parametrize("missing", [None, "", "unparseable"])
def test_universal_input_validation_keeps_missing_values_legal(missing):
    contract = _contract()
    contract["current"]["hitters"][0]["ops"] = missing
    validate_input_contract(contract)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize("writer", ["artifact", "archive"])
def test_universal_writers_refuse_non_finite_values(writer, bad, tmp_path):
    payload = {
        "model_version": MODEL_VERSION,
        "research_status": "mixed_evidence",
        "target_status_counts": {},
        "roles": {},
        "candidate_count": 1,
        "profiles": [{"sample_reliability": bad}],
    }
    path = tmp_path / ("universal.json" if writer == "artifact" else "2026-11-29.json")
    path.write_text("previous artifact", encoding="utf-8")

    with pytest.raises(ValueError, match="non-finite"):
        if writer == "artifact":
            write_artifact(payload, path)
        else:
            archive_predictions(payload, "2026-11-29", tmp_path)

    assert path.read_text(encoding="utf-8") == "previous artifact"
    assert not path.with_suffix(".json.tmp").exists()


def test_probability_gate_uses_brier_while_continuous_targets_use_mae():
    predictions = [0.2, 0.6]
    targets = [0.0, 1.0]
    assert _validation_score(predictions, targets, "probability") == pytest.approx(0.1)
    assert _validation_score(predictions, targets, "conditional") == pytest.approx(0.3)


def test_shadow_output_is_rank_free_and_independently_gated():
    payload = build_shadow_model(_contract(), now="2026-06-12T00:00:00+00:00")
    assert payload["status"] == "shadow_only"
    assert payload["research_status"] == "mixed_evidence"
    assert payload["target_contract"]["rank_free"] is True
    assert payload["target_contract"]["league_scoring_independent"] is True
    assert payload["candidate_count"] == 2
    assert all("rank" not in profile for profile in payload["profiles"])
    assert {
        "star_probability",
        "representative_r_per_600",
        "representative_rbi_per_600",
    } <= set(payload["roles"]["hitter"])
    assert {
        "star_probability",
        "representative_qs_per_180",
        "representative_sv_hld_per_60",
        "representative_l_per_180",
    } <= set(payload["roles"]["pitcher"])
    for role, targets in payload["roles"].items():
        assert set(targets) == set(TARGET_SPECS[role])
        for target in targets.values():
            assert validate_gate(target["gate"])
            assert target["transform"]["kind"] in {
                "identity_clamped_0_1",
                "fixed_linear_clamped_0_1",
            }
            assert target["prediction_source"] in {
                "ridge",
                "level_age_prior",
                "historical_neighbors_25",
                "canonical_historical_neighbors_25",
            }
            assert set(target["rank_concordance_by_source"]) == {
                "ridge",
                "level_age_prior",
                "historical_neighbors_25",
                "canonical_historical_neighbors_25",
            }
    for profile in payload["profiles"]:
        assert sum(profile["outcome_distribution"].values()) == pytest.approx(1.0)


def test_universal_output_declares_its_indirect_live_consumer():
    payload = build_shadow_model(_contract())
    assert payload["status"] == "shadow_only"
    assert payload["release_contract"] == {
        "artifact_status_semantics": "provenance_label_not_serving_status",
        "consumer": "prospect_dynasty_layer",
        "indirect_consumer": "prospect_rank_v1",
        "feeds_live_valucast_rank": True,
        "standalone_public_board": False,
    }
    assert not any(
        "never consumed by the live prospect board" in text
        for text in payload["limitations"]
    )


def test_v11_contract_accepts_lower_minors_and_expanded_factual_sources():
    contract = _contract()
    contract["schema_version"] = "1.1"
    contract["source_policy"]["sources"] = [
        "valucast_universal_prospect_dataset",
        "milb_season_stats",
        "fantrax_mlb_actuals",
        "mlb_prospect_seasons_cache",
        "mlb_statsapi_draft",
    ]
    lower = contract["historical"]["rows"][0]
    lower.update(
        {
            "level": "A",
            "plate_appearances": 300,
            "avg": 0.270,
            "obp": 0.360,
            "slg": 0.450,
            "babip": 0.320,
            "home_runs": 15,
            "stolen_bases": 20,
            "draft_record_known": True,
            "rule4_drafted": True,
            "draft_pick_number": 25,
            "signing_bonus": 3_000_000,
            "school_type": "college",
        }
    )
    rows = _target_rows(
        contract["historical"]["rows"],
        contract["historical_mlb_seasons"],
        "hitter",
        "established_probability",
    )
    selected = next(row for row in rows if row["mlbam_id"] == lower["mlbam_id"])
    assert selected["level"] == "A"
    assert len(selected["features"]) == len(
        build_shadow_model(contract, now="2026-06-12T00:00:00+00:00")["roles"][
            "hitter"
        ]["established_probability"]["feature_names"]
    )
    assert len(selected["features"]) > len(selected["baseline_features"])


def test_hitter_fallback_needs_fifty_pa_at_one_level_to_replace_the_older_season():
    from prospects.dynasty import build_layer

    contract = _contract()
    old = contract["current"]["hitters"][0]
    old["sample_season"] = 2024
    stints = contract["current"]["hitters"]
    stints.extend({**old, "sample_season": 2026, "level": level, "plate_appearances": 49}
                  for level in ("AA", "AAA"))
    universal = build_shadow_model(contract, now="2026-12-05T00:00:00+00:00")
    for payload in (universal, build_layer(universal)):
        hitter = next(p for p in payload["profiles"] if p["role"] == "hitter")
        assert (hitter["sample_season"], hitter["sample"]) == (2024, 180)
    stints[-1]["plate_appearances"] = 50
    assert _select_current_records(contract["current"], "hitter") == [stints[-1]]


def test_pitcher_fallback_carries_the_qualified_season_through_the_dynasty_layer():
    from prospects.dynasty import build_layer

    contract = _contract()
    old = contract["current"]["pitchers"][0]
    old["sample_season"] = 2024
    contract["current"]["pitchers"].append({**old, "sample_season": 2026, "innings_pitched": 11.7})
    universal = build_shadow_model(contract, now="2026-12-05T00:00:00+00:00")
    for payload in (universal, build_layer(universal)):
        pitcher = next(p for p in payload["profiles"] if p["role"] == "pitcher")
        assert pitcher["sample_season"] == 2024
        assert pitcher["sample"] == 42

    # Exactly 15 IP in the current season clears the existing eligibility rule.
    contract["current"]["pitchers"][-1]["innings_pitched"] = 15
    selected = _select_current_records(contract["current"], "pitcher")
    assert [(p["sample_season"], p["innings_pitched"]) for p in selected] == [(2026, 15)]


def test_current_record_selection_prefers_promoted_level_over_larger_old_stint():
    current = {
        "hitters": [
            {
                "mlbam_id": 805796,
                "name": "Arjun Nimmala",
                "role": "hitter",
                "level": "A+",
                "age": 20,
                "position": "SS",
                "plate_appearances": 105,
                "sample_season": 2026,
                "iso": 0.242,
                "k_pct": 22.9,
                "bb_pct": 15.2,
                "ops": 0.845,
            },
            {
                "mlbam_id": 805796,
                "name": "Arjun Nimmala",
                "role": "hitter",
                "level": "AA",
                "age": 20,
                "position": "SS",
                "plate_appearances": 72,
                "sample_season": 2026,
                "iso": 0.061,
                "k_pct": 22.2,
                "bb_pct": 9.7,
                "ops": 0.744,
            },
        ]
    }

    selected = _select_current_records(current, "hitter")

    assert len(selected) == 1
    assert selected[0]["level"] == "AA"


def test_v12_contract_accepts_factual_roster_status_source():
    contract = _contract()
    contract["schema_version"] = "1.2"
    contract["source_policy"]["sources"] = [
        "valucast_universal_prospect_dataset",
        "milb_season_stats",
        "fantrax_mlb_actuals",
        "mlb_prospect_seasons_cache",
        "mlb_statsapi_draft",
        "fantrax_roster_status",
    ]

    payload = build_shadow_model(contract, now="2026-06-12T00:00:00+00:00")

    assert payload["input_contract"]["schema_version"] == "1.2"
    assert payload["profiles"]


def test_missing_service_fact_fails_closed():
    contract = _contract()
    contract["mlb_service"] = []
    payload = build_shadow_model(contract, now="2026-06-12T00:00:00+00:00")
    assert payload["profiles"] == []


def test_archive_is_deterministic(tmp_path):
    payload = build_shadow_model(_contract(), now="2026-06-12T00:00:00+00:00")
    path, changed = archive_predictions(payload, "2026-06-12", tmp_path / "archive")
    first = path.read_text(encoding="utf-8")
    same_path, changed_again = archive_predictions(
        payload, "2026-06-12", tmp_path / "archive"
    )
    assert path == same_path
    assert changed is True
    assert changed_again is False
    assert same_path.read_text(encoding="utf-8") == first


def test_run_model_writes_separate_artifact_and_archive(tmp_path):
    input_path = tmp_path / "inputs.json"
    input_path.write_text(json.dumps(_contract()), encoding="utf-8")
    result = run_model(
        input_path=input_path,
        artifact_path=tmp_path / "universal.json",
        archive_dir=tmp_path / "archive",
        now="2026-06-12T00:00:00+00:00",
    )
    assert result["research_status"] == "mixed_evidence"
    assert result["candidates"] == 2
    assert set(result["target_status_counts"]) == {
        "active",
        "fallback",
        "failed",
        "insufficient_sample",
    }
    assert (tmp_path / "universal.json").exists()
    assert (tmp_path / "archive" / "2026-06-12.json").exists()
