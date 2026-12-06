"""The ranked prospect card explains only a material gap supported in the selected format."""
import re
from types import SimpleNamespace as NS

import pytest

import app as site
from app import app
from web.public_snapshot_models import PublicSnapshotRow


def card(scout=108, rank=10, preset="5x5", selected=44.09, role="hitter", trace=None, source="prospect_model_v0_6",
         projection_note="His 2027 projection is 8 home runs in 303 plate appearances.", stale_year=None):
    if trace is None:
        trace = {
            "method": "v10_1_prospect_rank_curve", "rank": scout, "role": role,
            "curve_value_by_preset": {"5x5": 20.84, "obp": 28.5},
            "mlb_layer_value_by_preset": {"5x5": 44.09, "obp": 20.3},
        }
    row = PublicSnapshotRow.from_snapshot({
        "id": "test", "name": "Test Prospect", "player_type": "prospect", "role": role, "rank": 140,
        "updated_at": "2026-12-04", "prospect_rank": 10, "value": 44.09, "value_scale": "0-100",
        "value_by_preset": {"5x5": 44.09, "obp": 28.5}, "score_source": source,
        "value_source": "valucast_prospect_rank_curve_v10_1",
        "context": {"prospect_model_rank": scout, "prospect_curve": trace, "stale_scout_sample_season": stale_year},
    })
    html = app.jinja_env.get_template("partials/_prospect_rank_explanation.html").render(
        row=row, card_prospect_format=preset, card_prospect_format_label={"obp": "OBP", "5x5": "5×5"}.get(preset),
        card_format_prospect_rank=rank, card_format_prospect_value=selected, card_rank_projection_note=projection_note,
    )
    assert not re.search(r"<(?:section|h[1-6]|details)\b", html)
    if not html.strip():
        return ""
    assert len(re.findall(r"<p\b", html)) == 1 and 'prospect-rank-read' in html
    text = " ".join(re.sub(r"<[^>]*>", " ", html).split())
    assert not any(x in text for x in ("44.09", "20.84", "grade", "curve"))
    return text


def test_salas_style_mlb_lift_and_opposite_rank_direction():
    basis = "His fantasy rank uses his projected ten-year MLB value."
    assert card() == f"{basis} His 2027 projection is 8 home runs in 303 plate appearances."
    assert card(scout=3, rank=31) == card()
    assert card(projection_note=None) == basis


@pytest.mark.parametrize(("role", "stint"), [("pitcher", "pitching"), ("hitter", "batting")])
def test_withheld_scout_rank_explains_the_actual_fantasy_value_source(role, stint):
    start = f"No current VC Scout rank. His last qualifying {stint} stint was in 2024."
    assert card(role=role, stale_year=2024, preset="obp", selected=28.5) == (
        start + " His OBP fantasy value still uses that 2024 performance."
    )
    assert card(role=role, stale_year=2024) == start + " His 5×5 fantasy value comes from his MLB projection."
    assert card(role=role, stale_year=2024, preset=None, selected=None) == start


def test_withheld_rank_does_not_invent_a_role_or_a_fantasy_value_source():
    assert card(role=None, stale_year=2024, trace={}) == (
        "No current VC Scout rank. His last qualifying stint was in 2024."
    )


@pytest.mark.parametrize(("preset", "role", "stats", "expected"), [
    ("5x5", "hitter", {"HR": 8.119, "PA": 302.771}, "8 home runs in 303 plate appearances"),
    ("obp", "hitter", {"OBP": .308, "PA": 302.771}, ".308 OBP in 303 plate appearances"),
    ("5x5", "pitcher", {"SO": 50.2, "IP": 60.7}, "50 strikeouts in 61 innings"),
    ("points", "pitcher", {"SO": 50.2, "IP": 60.7}, "61 innings"),
])
def test_future_stat_matches_role_format_and_season(monkeypatch, preset, role, stats, expected):
    monkeypatch.setattr(site, "store", NS(projection_phase="preseason_full_season", target_season=2027))
    row = NS(role=role, mlbam_id="42", mlb_stat_line={"pa": 40, "ip": 2})
    pool = site.PlayerPool.HITTER if role == "hitter" else site.PlayerPool.STARTER
    match = NS(metadata={"mlbam_id": 42}, pool=pool, stats=stats)
    assert site._prospect_mlb_projection_note(row, [match], {"format": preset}) == (
        f"His 2027 projection is {expected}.")
    # A matching name, wrong role, or ambiguous identity cannot supply the projected numbers.
    wrong_id = NS(metadata={"mlbam_id": 24}, pool=pool, stats=stats)
    wrong_role = NS(metadata=match.metadata, pool=site.PlayerPool.RELIEVER if role == "hitter" else site.PlayerPool.HITTER, stats=stats)
    for matches in ([wrong_id], [wrong_role], [match, match]):
        assert "2027" not in site._prospect_mlb_projection_note(row, matches, {"format": preset})
    row.mlb_stat_line = {}
    assert "already reached" not in site._prospect_mlb_projection_note(row, [match], {"format": preset})
    assert site._prospect_mlb_projection_note(row, [], {"format": preset}) is None


@pytest.mark.parametrize("role", ["hitter", "pitcher"])
def test_selected_format_has_no_mlb_lift_even_when_standard_does(role):
    text = card(preset="obp", rank=11, selected=28.5, role=role)
    assert "similarly ranked " + role + "s" in text and "OBP" in text
    assert "5×5" not in text and "major-league" not in text


@pytest.mark.parametrize(("scout", "rank", "shown"), [(35, 10, True), (34, 10, False), (3, 27, False), (3, 28, True)])
def test_material_gap_boundary(scout, rank, shown):
    assert bool(card(scout=scout, rank=rank)) is shown


@pytest.mark.parametrize("kwargs", [
    {"rank": None}, {"scout": None}, {"preset": None}, {"preset": "points", "selected": None},
    {"preset": "obp", "selected": 44.09}, {"trace": {}}, {"source": "draft_slot_only"},
    {"preset": "obp", "selected": 28.5, "role": "unknown"},
    {"trace": {"method": "v10_1_prospect_rank_curve", "role": "hitter", "rank": 108,
               "curve_value_by_preset": {"5x5": 20.84}, "mlb_layer_value_by_preset": {"5x5": True}}},
])
def test_no_fabricated_material_gap_or_format_attribution(kwargs):
    assert not card(**kwargs)
