"""Public prospect-card coverage of retired Buy signals and AAA Statcast samples."""
from __future__ import annotations

import pytest

import app as app_module
from web.dynasty_models import DynastyRankingRow


def _prospect_row() -> DynastyRankingRow:
    record = {
        "id": "vc_prospect_999999_hitter",
        "player_type": "prospect",
        "name": "Receipt Prospect",
        "positions": ["SS"],
        "mlb_team": "SEA",
        "age": 19,
        "dynasty_rank": 12,
        "dynasty_value": 64.2,
        "status": "minors",
        "mlbam_id": "999999",
        "role": "hitter",
        "prospect_rank": 12,
        "level": "AA",
        "stat_line": {"pa": 220, "avg": 0.285, "obp": 0.370, "slg": 0.510, "ops": 0.880},
        "context": {"role": "hitter"},
        "source_ranks": {"ba": 60, "mlb": 66, "kb": 72},
        "last_updated": "2026-06-25",
    }
    return DynastyRankingRow(
        id=record["id"],
        name=record["name"],
        player_type=record["player_type"],
        positions=tuple(record["positions"]),
        team=record["mlb_team"],
        age=record["age"],
        dynasty_rank=record["dynasty_rank"],
        dynasty_value=record["dynasty_value"],
        status=record["status"],
        mlbam_id=record["mlbam_id"],
        prospect_rank=record["prospect_rank"],
        level=record["level"],
        source_ranks=record["source_ranks"],
        stat_line=record["stat_line"],
        metadata=record,
    )


def _render_detail(row, **context):
    from flask import render_template

    with app_module.app.test_request_context("/player/x"):
        return render_template("partials/player_detail_dynasty.html", row=row, **context)


@pytest.mark.parametrize("evidence_key", ["established_workload", "starter_workload"])
def test_workload_card_uses_the_priced_innings_and_present_starter_seasons(evidence_key):
    from web.public_snapshot_models import PublicSnapshotRow

    record = dict(id="test", name="Starter", rank=1, value=10, value_scale="0-100", value_source="mlb",
                  player_type="mlb", updated_at="2026-12-02", stat_line={"stats": {"IP": 1}})
    evidence = dict(role="SP", workload=45.698, latest_completed_season=2026,
                    history={"2026": 35 + 1/3, "2024": 186 + 2/3})
    record["context"] = {"components": {evidence_key: evidence}}
    html = _render_detail(PublicSnapshotRow.from_snapshot(record))
    assert "45.7 projected innings" in html
    assert "started at least half his appearances" in html
    assert "35⅓ IP in 2026, 186⅔ IP in 2024" in html
    assert "ten-year estimate starts from that season price" in html
    for invalid in ({}, dict(evidence, role="RP"), dict(evidence, role="H"), dict(evidence, workload=None),
                    dict(evidence, workload=float("nan")), dict(evidence, history={})):
        record["context"] = {"components": {evidence_key: invalid}}
        assert "Innings behind this value" not in _render_detail(PublicSnapshotRow.from_snapshot(record))


def _receipt(**overrides):
    receipt = {
        "valucast_rank": 3,
        "consensus_rank": 66,
        "divergence": 63,
        "board_count": 5,
        "days_ahead": None,
        "ahead_since": None,
        "ahead_since_is_archive_start": None,
    }
    receipt.update(overrides)
    return receipt


# ---------------------------------------------------------------------------
# A stored Buy signal must not surface on the public card.
# ---------------------------------------------------------------------------

def test_buy_rank_and_reason_stay_off_public_card():
    html = _render_detail(
        _prospect_row(),
        recent_signal={"buy_rank": 12, "buy_reason": "Young runway"},
    )
    assert "Buy Board" not in html
    assert "Young runway" not in html
    assert html == _render_detail(_prospect_row())


@pytest.mark.parametrize("signal", [
    {"buy_rank": 12},
    {"buy_rank": 12, "buy_reason": None},
    {"buy_rank": 12, "buy_reason": ""},
])
def test_missing_buy_reason_does_not_expose_rank(signal):
    baseline = _render_detail(_prospect_row())
    html = _render_detail(_prospect_row(), recent_signal=signal)
    assert "Buy Board" not in html
    assert html == baseline


def test_buy_terms_and_score_history_never_surface():
    """Keep historical Buy values and the reason off the public card."""
    html = _render_detail(
        _prospect_row(),
        recent_signal={
            "buy_rank": 12,
            "buy_reason": "Young runway",
            "buy_terms": {
                "buy_window": 0.9,
                "conviction": 0.67,
                "model_strength": 0.7,
                "momentum": 0.4,
                "runway": 0.6,
            },
            "score_history": [["2026-07-14", 43.1]],
        },
    )
    for term in ("Young runway", "buy_window", "conviction", "model_strength", "momentum",
                 "score_history", "0.9", "0.67", "0.4", "0.6", "43.1"):
        assert term not in html


# ---------------------------------------------------------------------------
# Raw Buy signals and legacy consensus timing on a routed card
# ---------------------------------------------------------------------------

def test_real_card_omits_buy_reason_and_external_lead_time(monkeypatch):
    if not app_module.dd_store.is_available:
        pytest.skip("dd feed not available")
    prospect = next(
        (
            r
            for r in app_module.dd_store.get_all()
            if getattr(r, "is_prospect", False)
            and not r.active_mlb_callup
            and r.source_ranks
        ),
        None,
    )
    if prospect is None:
        pytest.skip("no prospect rows in dd feed")

    monkeypatch.setattr(
        app_module,
        "_artifact_context_for_row",
        lambda _row: {
            "scouting_report": None,
            "recent_signal": {"buy_rank": 12, "buy_reason": "Young runway"},
            "recent_form": None,
            "call_up": None,
            "card_data_status": None,
            "role_profile": None,
            "ahead_of_consensus": _receipt(days_ahead=17, ahead_since="2026-06-29"),
        },
    )

    client = app_module.app.test_client()
    resp = client.get(
        f"/player/{prospect.id}?mode=prospects", headers={"HX-Request": "true"}
    )
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Ahead of the field for" not in html
    assert "Young runway" not in html
    assert "Buy Board" not in html
    if app_module.SCOUT_MANIFEST and int(prospect.mlbam_id) in app_module.app.extensions["public_scout"].by_id:
        expected = app_module.app.extensions["public_scout"].by_id[int(prospect.mlbam_id)]["clean_rank"]
        assert f'data-scout-rank="{expected if expected is not None else ""}"' in html
        assert "HX-Redirect" not in resp.headers
        assert "<html" not in html and 'scout-detail' in html
    else:
        assert 'class="player-detail night-game-card dynasty-detail prospect-detail"' in html


# ---------------------------------------------------------------------------
# AAA-Statcast card: honest sample labels + visible as_of (F4 / P2-6,
# audit 2026-07-30). ev_n is absent on artifacts built before 2026-07-30, so
# the template must fail soft to the n_bip-only wording until a fresh rebuild.
# ---------------------------------------------------------------------------

def _contact_quality(**overrides):
    section = {
        "as_of": "2026-07-14",
        "season": 2026,
        "n_pitches": 700,
        "n_bip": 120,
        "ev_n": None,  # legacy default: pre-fix artifacts lack ev_n
        "rows": [{"key": "avg_ev", "label": "Avg Exit Velo", "value": "90.4 mph"}],
    }
    section.update(overrides)
    return section


def test_aaa_sample_line_legacy_artifact_without_ev_n():
    html = _render_detail(_prospect_row(), aaa_contact_quality=_contact_quality())
    # n_bip counts ALL balls in play — never labeled "tracked".
    assert "120 balls in play" in html
    assert "tracked balls in play" not in html
    assert "with tracked EV" not in html


def test_aaa_sample_line_shows_ev_sample_when_present():
    html = _render_detail(
        _prospect_row(), aaa_contact_quality=_contact_quality(ev_n=110)
    )
    assert "120 balls in play" in html
    assert "Exit velocity tracked on 110 of 120 balls in play." in html


def test_aaa_card_shows_artifact_as_of():
    html = _render_detail(_prospect_row(), aaa_contact_quality=_contact_quality())
    assert "Triple-A Statcast · 2026" in html
    assert 'Baseball Savant · Updated <time datetime="2026-07-14">Jul 14, 2026</time>' in html


def test_aaa_card_omits_as_of_when_absent():
    html = _render_detail(
        _prospect_row(), aaa_contact_quality=_contact_quality(as_of=None)
    )
    assert "Triple-A Statcast · 2026" in html and "Baseball Savant · Updated" not in html


def test_aaa_chase_counts_render_beside_the_rate_for_each_role():
    pitcher = {"outcomes": [{"label": "Chase%", "value": "25.0%", "opportunities": "3 swings / 12 out-of-zone pitches"}]}
    hitter = _contact_quality(rows=[{"label": "Chase%", "value": "30.0%", "opportunities": "6 swings / 20 out-of-zone pitches"}])
    page = _render_detail(_prospect_row(), aaa_pitch_shape=pitcher, aaa_contact_quality=hitter)
    assert "3 swings / 12 out-of-zone pitches" in page
    assert "6 swings / 20 out-of-zone pitches" in page


def test_aaa_sample_note_only_compares_rates_shown_in_both_triple_a_feeds():
    chase = dict(key="chase_pct", label="Chase%", display="27.2%", sample="184/677 out-of-zone pitches")
    whiff = dict(key="whiff_pct", label="Whiff%", display="17.9%")
    discipline = dict(level="AAA", pitches=1158, metrics=[chase, whiff])
    contact = _contact_quality(n_pitches=1066, rows=[
        dict(key="whiff_pct", label="Whiff%", value="17.2%"),
        dict(key="chase_pct", label="Chase%", value="28.4%", opportunities="178 swings / 627 out-of-zone pitches"),
    ])
    page = _render_detail(_prospect_row(), plate_discipline=[discipline], aaa_contact_quality=contact)
    assert "27.2%" in page and "184/677 out-of-zone pitches" in page
    assert "28.4%" in page and "178 swings / 627 out-of-zone pitches" in page
    assert "Tracking covers 1,066 pitches here. Plate Discipline uses 1,158 from MLB play-by-play." in page
    assert "Pitch samples or zone definitions can differ." in page

    for groups, quality in (([], contact), ([dict(discipline, level="AA")], contact),
                            ([discipline], _contact_quality())):
        page = _render_detail(_prospect_row(), plate_discipline=groups, aaa_contact_quality=quality)
        assert "Compare with MLB play-by-play" not in page
