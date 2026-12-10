import pytest

from mlb.value_table import PRESETS
from web.public_snapshot_models import PublicSnapshotRow
from web import public_snapshot_store
from web.public_snapshot_store import required_field_problems

pytestmark = pytest.mark.usefixtures("signed_pick_register")


def signed_pick_pitcher():
    source = "scout_clean_signed_pick"
    prices = {preset: 12.34 for preset in PRESETS}
    return {
        "id": "vc_prospect_100001_pitcher", "mlbam_id": 100001,
        "role": "pitcher", "positions": ["P"], "player_type": "prospect", "name": "Test Pitcher",
        "rank": 700, "prospect_rank": 180, "value": 12.34, "value_by_preset": prices,
        "value_scale": "0_100", "value_source": "valucast_prospect_rank_curve_v10_1",
        "score_source": source, "updated_at": "2026-12-06", "confidence": None, "stat_line": None,
        "components": {"signed_pick": {
            "source": "mlb_rule4_draft", "mlbam_id": 100001, "draft_year": 2026,
            "pick": 26, "round": "PPI", "signing_bonus": 2050000, "school_type": "college", "age": 20.5,
        }},
        "context": {
            "clean_scout_rank": 175, "clean_scout_forecast": {
                "grade": 35.0, "p_established": .55, "p_regular": .35, "p_star": .15,
                "forecast_source": "pick, age and school type",
            },
            "scout_list_rank": 175, "prospect_model_score": 35.0, "prospect_model_score_source": source,
            "prospect_curve": {"method": "v10_1_prospect_rank_curve", "rank": 175,
                               "role": "pitcher", "curve_value_by_preset": prices.copy()},
        },
    }


def with_display_line(row):
    row.update(stat_line={"bf": 5, "ip": 1.0, "era": 0.0}, level="A", team="SFG", mlb_team="SFG")
    row["context"].update(
        current_org_evidence={"source": "mlb_statsapi_people_currentTeam", "team": "SFG", "as_of": "2026-12-06"},
        stat_line_source="valucast_input_contract", stat_line_source_kind="current_season",
        stat_line_level="A", stat_line_team="Test club", stat_line_sample=5,
        stat_line_sample_unit="BF", stat_line_sample_season=2026,
    )
    return row


@pytest.fixture
def signed_pick_register(monkeypatch):
    """An invented independent reference used even when the candidate row is edited."""
    def install(*, has_line=False, round_code="PPI", unknown_pedigree=False):
        evidence = {
            "as_of": "2026-12-06", "grading_season": 2026, "scout_board_sha256": "test-board",
            "players": {"100001": {
                "name": "Test Pitcher", "current_org": "SFG" if has_line else None,
                "observed": {"stat_line": {"bf": 5, "ip": 1.0, "era": 0.0}, "level": "A",
                             "team": "Test club"} if has_line else None,
                "pick": {"mlbam_id": 100001, "draft_year": 2026, "pick": 26, "round": round_code,
                         "age": None if unknown_pedigree else 20.5, "signing_bonus": 2050000,
                         "school_type": None if unknown_pedigree else "college", "source": "mlb_rule4_draft"},
            }},
        }
        monkeypatch.setattr(public_snapshot_store, "_signed_pick_evidence", lambda: evidence)
    install()
    return install


@pytest.mark.parametrize("has_line", [False, True])
@pytest.mark.parametrize("round_code", ["1", "PPI"])
def test_signed_pick_price_is_graded_from_the_pick_with_optional_verified_stats(has_line, round_code, signed_pick_register):
    signed_pick_register(has_line=has_line, round_code=round_code)
    row = signed_pick_pitcher()
    row["components"]["signed_pick"]["round"] = round_code
    if has_line:
        with_display_line(row)
    assert required_field_problems([row]) == []
    parsed = PublicSnapshotRow.from_snapshot(row)
    assert parsed.scouting_rank == 175 and parsed.fantasy_prospect_rank == 180
    assert parsed.prospect_score == 35.0 and not parsed.is_draft_slot_only
    assert parsed.fantasy_rank_source("5x5", 12.34) == "pitcher"
    assert bool(parsed.stat_line) == has_line


@pytest.mark.parametrize(("path", "change"), [
    ("components.signed_pick.signing_bonus", 0), ("components.signed_pick.mlbam_id", 100002),
    ("components.signed_pick.draft_year", 2027), ("components.signed_pick.pick", True),
    ("components.signed_pick.round", "1C"), ("components.signed_pick.school_type", "invented"),
    ("components.signed_pick.round", "1"), ("components.signed_pick.draft_year", 2025),
    ("components.signed_pick.pick", 27), ("components.signed_pick.signing_bonus", 2050001),
    ("name", "Other Pitcher"), ("components.signed_pick.school_type", "high_school"),
    ("components.signed_pick.age", 21.0),
    ("components.signed_pick.age", float("nan")), ("components.signed_pick.source", ""),
    ("player_type", "mlb"), ("role", "hitter"), ("positions", ["1B"]), ("id", "vc_prospect_100002_pitcher"),
    ("confidence", "low"), ("stat_line", {"bf": 0}), ("eta", 2028), ("team", "BOS"),
    ("context.stat_line_sample", 0), ("context.prospect_model_score", 101),
    ("context.scout_list_rank", 0), ("context.prospect_curve.rank", 174),
    ("context.prospect_curve.role", "hitter"), ("context.prospect_model_score_source", "draft_slot_only"),
    ("context.prospect_curve.curve_value_by_preset.obp", 9.0), ("value", 7.0),
    ("score_source", "draft_slot_only"), ("score_source", "universal_model"),
])
def test_a_missing_or_conflicting_source_cannot_acquire_a_price(path, change):
    row = signed_pick_pitcher()
    assert required_field_problems([row]) == []
    parent = row
    *parts, key = path.split(".")
    for part in parts:
        parent = parent[part]
    parent[key] = change
    assert required_field_problems([row])


@pytest.mark.parametrize(("path", "change"), [
    ("stat_line.bf", 4), ("stat_line.era", float("inf")), ("context.stat_line_sample", 0),
    ("context.stat_line_sample_season", 2025), ("context.stat_line_sample_unit", "IP"),
    ("context.current_org_evidence.as_of", "2026-12-07"), ("mlb_team", "BOS"),
    ("stat_line.era", 1.2), ("context.stat_line_team", "Other club"),
])
def test_playing_line_and_org_must_match_their_display_evidence(path, change, signed_pick_register):
    signed_pick_register(has_line=True)
    row = with_display_line(signed_pick_pitcher())
    assert required_field_problems([row]) == []
    parent = row
    *parts, key = path.split(".")
    for part in parts:
        parent = parent[part]
    parent[key] = change
    assert required_field_problems([row])


def test_unknown_pick_inputs_remain_explicit(signed_pick_register):
    signed_pick_register(unknown_pedigree=True)
    row = signed_pick_pitcher()
    pick = row["components"]["signed_pick"]
    pick.update(age=None, school_type=None)
    assert required_field_problems([row]) == []
    del pick["school_type"]
    assert required_field_problems([row])


def test_self_consistent_fabrications_lack_independent_evidence():
    row = signed_pick_pitcher()
    assert required_field_problems([row]) == []
    assert required_field_problems([with_display_line(row)])
    row = signed_pick_pitcher()
    row.update(mlbam_id=100002, id="vc_prospect_100002_pitcher")
    row["components"]["signed_pick"]["mlbam_id"] = 100002
    assert required_field_problems([row])


def test_refresh_keeps_original_grading_and_evidence_dates(signed_pick_register):
    signed_pick_register(has_line=True)
    row = with_display_line(signed_pick_pitcher())
    row["updated_at"] = "2027-01-05"
    assert required_field_problems([row]) == []
    row["context"]["current_org_evidence"]["as_of"] = "2027-01-05"
    assert required_field_problems([row])


def test_per_format_fantasy_ranks_when_supplied_match_the_base_rank():
    row = signed_pick_pitcher()
    ranks = dict.fromkeys(PRESETS, 190)
    ranks["5x5"] = row["prospect_rank"]
    row["context"]["fantasy_prospect_rank_by_preset"] = ranks.copy()
    assert required_field_problems([row]) == []
    for invalid in (None, [], {"5x5": 180}, {**ranks, "points": True},
                    {**ranks, "obp": 0}, {**ranks, "5x5": 181}, {**ranks, "8x8": 190}):
        row["context"]["fantasy_prospect_rank_by_preset"] = invalid
        assert required_field_problems([row])


def test_a_standard_row_cannot_claim_signed_pick_components():
    row = with_display_line(signed_pick_pitcher())
    row.update(confidence="low", score_source="universal_model")
    assert required_field_problems([row])


@pytest.mark.parametrize(("field", "value"), [
    ("clean_scout_rank", 10), ("clean_scout_rank", None), ("grade", 36.0), ("grade", "35"),
    ("p_star", -0.1), ("p_established", float("nan")), ("forecast_source", "clean"),
])
def test_the_displayed_clean_forecast_matches_the_evidence_used_to_price_it(field, value):
    row = signed_pick_pitcher()
    forecast = dict(grade=35.0, p_established=.55, p_regular=.35, p_star=.15,
                    forecast_source="pick, age and school type")
    row["context"].update(clean_scout_rank=175, clean_scout_forecast=forecast)
    assert required_field_problems([row]) == []
    (row["context"] if field == "clean_scout_rank" else forecast)[field] = value
    assert required_field_problems([row])
