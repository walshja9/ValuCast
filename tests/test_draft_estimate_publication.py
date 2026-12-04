import copy

import pytest

from prospects.milb_stat_freshness import _history_fallbacks
from prospects.slot_start import SLOT_START_HITTER_V1, SLOT_START_VERSION
from quality.valucast_governor import _draft_estimate_evidence, evaluate_quality_governor
from web.public_snapshot_models import PublicSnapshotRow
from web.public_snapshot_store import required_field_problems


def records(with_line=False):
    start = SLOT_START_HITTER_V1[0]
    slot = dict(version=SLOT_START_VERSION, slot_only=True, draft_year=2026, pick=1, start_rank=start,
                target_rank=start, final_rank=4, weight=1, signed=True, source="mlb_rule4_draft",
                draft_team_id=145, draft_team="Chicago White Sox")
    row = dict(id="vc_prospect_100001_hitter", mlbam_id=100001, role="hitter", player_type="prospect",
               positions=["SS"], name="Test Hitter", rank=8, value=40, prospect_rank=3,
               value_source="valucast_prospect_rank_curve", value_scale="0_100", confidence=None,
               updated_at="2026-12-04", score_source="draft_slot_only", components={"slot_start": slot},
               context={"prospect_model_score_source": "draft_slot_only", "draft_slot_rank": 4})
    facts = {}
    if with_line:
        sample = dict(source="milb_season_stats", season=2026, level="A+", pa=46,
                      team="Sample Team", as_of="2026-12-04")
        facts = dict(observed_sample=sample, stat_line_level="A+", stat_line_sample=46,
                     stat_line_team="Sample Team", stat_line_sample_season=2026, stat_line_sample_unit="PA",
                     stat_line_source_kind="current_season", stat_line_source="valucast_input_contract")
        row["stat_line"] = {"avg": .167, "obp": .326, "slg": .333, "pa": 46}
        row["context"].update(copy.deepcopy(facts))
        facts["stat_line"] = row["stat_line"].copy()
    source = dict(mlbam_id=100001, name="Test Hitter", role="hitter", positions=["SS"], rank=4,
                  score_source="draft_slot_only", components=copy.deepcopy(row["components"]),
                  context_only=facts, universe_source="qualified_draft_slot_roster")
    receipt = dict(draft_year=2026, slot_only_count=1, slot_only_ids=[100001], at_or_above_model_minimum_without_score=[])
    return row, {"board": [source], "validation": {"slot_pool": receipt}}


@pytest.mark.parametrize("with_line", [False, True])
def test_estimate_requires_a_signing_without_model_evidence(with_line):
    row, rank = records(with_line)
    assert required_field_problems([row]) == []
    assert _draft_estimate_evidence([row], rank, None)["status"] == "passed"
    parsed = PublicSnapshotRow.from_snapshot(row)
    assert parsed.is_draft_slot_only and parsed.prospect_score is None
    assert bool(parsed.stat_line) == with_line


@pytest.mark.parametrize(("field", "value"), [
    ("signed", False), ("source", ""), ("draft_team", None), ("draft_team_id", 0), ("pick", 76),
    ("draft_year", 2025), ("signing_bonus", -1), ("weight", .8), ("target_rank", 1),
])
def test_invalid_draft_evidence_fails_closed(field, value):
    row, _ = records()
    row["components"]["slot_start"][field] = value
    assert required_field_problems([row])


def test_absent_stats_cannot_acquire_fake_model_context_or_a_team():
    row, _ = records()
    for extra in (dict(confidence="low"), dict(team="CHW"), dict(stat_line={"pa": 0}), dict(role="pitcher"),
                  dict(peak_projection={"confidence": "low"})):
        assert required_field_problems([{**row, **extra}])
    assert required_field_problems([{**row, "context": {**row["context"], "prospect_model_rank": 9}}])
    problems = required_field_problems([{**row, "score_source": "universal_model"}])
    assert any(".confidence" in p for p in problems)
    assert any(".stat_line" in p for p in problems)


def test_actual_stats_match_verified_sample_and_rank_artifact():
    row, rank = records(with_line=True)
    row["stat_line"]["pa"] -= 1
    assert required_field_problems([row])
    row["stat_line"]["pa"] += 1
    row["stat_line"]["avg"] = 1.0
    assert _draft_estimate_evidence([row], rank, None)["status"] == "blocked"


def test_rogue_estimate_or_previous_model_cannot_skip_modeled_checks():
    row, rank = records()
    prior = {"board": [{"mlbam_id": 100001, "score_source": "universal_model"}]}
    assert _draft_estimate_evidence([row], rank, prior)["status"] == "blocked"
    rank["validation"]["slot_pool"]["slot_only_ids"] = []
    assert _draft_estimate_evidence([row], rank, None)["status"] == "blocked"
    bad = _draft_estimate_evidence([row, row], rank, None)
    assert bad["status"] == "blocked"


def test_freshness_still_checks_fifty_modeled_players():
    _, rank = records()
    modeled = [dict(mlbam_id=i, rank=i, score_source="model",
                    components={"factual_current_context": {"source_kind": "current_season"}})
               for i in range(2, 52)]
    modeled[-1]["components"] = {}
    fallbacks = _history_fallbacks({"board": [rank["board"][0], *modeled]}, 50)
    assert [r["mlbam_id"] for r in fallbacks] == [51]


def test_estimate_insertion_cannot_dilute_pitcher_share_or_modeled_card_checks():
    estimate, rank = records()
    modeled = [dict(mlbam_id=i, role="pitcher" if i <= 7 or i == 25 else "hitter", rank=i+1,
                    prospect_rank=i+1, name=f"Test {i}", player_type="prospect", positions=["P"] if i <= 7 or i == 25 else ["SS"])
               for i in range(1, 51)]
    estimate["prospect_rank"] = 1
    result = evaluate_quality_governor(public_snapshot_or_rows=[estimate, *modeled], prospect_rank=rank,
                                      require_audit_inputs=False)
    checks = {r["id"]: r for r in result["checks"]}
    assert checks["prospect_top_board_role_shape"]["status"] == "passed"
    assert checks["prospect_modeled_role_shape"]["status"] == "blocked"
    assert checks["prospect_top50_team_coverage"]["metrics"]["evaluated_count"] == 50
    assert checks["prospect_top50_team_coverage"]["status"] == "blocked"
