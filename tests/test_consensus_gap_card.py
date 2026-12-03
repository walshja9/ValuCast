"""Historical consensus-gap reads and the card attribution panel."""
from __future__ import annotations

from types import SimpleNamespace

import app as app_module
from web.dynasty_models import DynastyRankingRow

GAP_PAYLOAD = {
    "artifact": "valucast_consensus_gap",
    "higher": [
        {
            "identity_key": "809707_hitter",
            "mlbam_id": "809707",
            "name": "Higher Prospect",
            "valucast_rank": 3,
            "consensus_rank": 66,
            "divergence": 63,
            "board_count": 5,
            "board_min": 30,
            "board_max": 157,
        }
    ],
    "higher_all": [
        {
            "identity_key": "809707_hitter",
            "mlbam_id": "809707",
            "name": "Higher Prospect",
            "valucast_rank": 3,
            "consensus_rank": 66,
            "divergence": 63,
            "board_count": 5,
            "board_min": 30,
            "board_max": 157,
        },
        {
            "identity_key": "700001_hitter",
            "mlbam_id": "700001",
            "name": "Deep Higher Prospect",
            "valucast_rank": 40,
            "consensus_rank": 71,
            "divergence": 31,
            "board_count": 4,
            "board_min": 55,
            "board_max": 90,
        },
    ],
    "lower": [],
    "lower_all": [
        {
            "identity_key": "815888_hitter",
            "mlbam_id": "815888",
            "name": "Lower Prospect",
            "valucast_rank": 44,
            "consensus_rank": 3,
            "divergence": -41,
            "board_count": 5,
            "board_min": 2,
            "board_max": 23,
        }
    ],
}


def _metadata(mlbam_id="999999"):
    return {
        "id": f"vc_prospect_{mlbam_id}_hitter",
        "player_type": "prospect",
        "name": "Gap Prospect",
        "positions": ["SS"],
        "mlb_team": "SEA",
        "age": 19,
        "dynasty_rank": 12,
        "dynasty_value": 64.2,
        "status": "minors",
        "mlbam_id": mlbam_id,
        "role": "hitter",
        "prospect_rank": 53,
        "level": "AA",
        "stat_line": {"pa": 220, "avg": 0.285, "obp": 0.370, "slg": 0.510},
        "context": {"role": "hitter"},
        "last_updated": "2026-06-25",
    }


def _row(metadata) -> DynastyRankingRow:
    return DynastyRankingRow(
        id=metadata["id"],
        name=metadata["name"],
        player_type=metadata["player_type"],
        positions=tuple(metadata["positions"]),
        team=metadata["mlb_team"],
        age=metadata["age"],
        dynasty_rank=metadata["dynasty_rank"],
        dynasty_value=metadata["dynasty_value"],
        status=metadata["status"],
        mlbam_id=metadata["mlbam_id"],
        prospect_rank=metadata.get("prospect_rank"),
        level=metadata["level"],
        source_ranks=metadata.get("source_ranks"),
        stat_line=metadata["stat_line"],
        metadata=metadata,
    )


def _render_detail(row, ahead_of_consensus):
    from flask import render_template

    with app_module.app.test_request_context("/player/x"):
        return render_template(
            "partials/player_detail_dynasty.html",
            row=row,
            ahead_of_consensus=ahead_of_consensus,
        )


# --- _consensus_gap_for_key: the authored-artifact reader ---


def test_consensus_gap_for_key_reads_full_populations(monkeypatch):
    monkeypatch.setattr(app_module, "_load_artifact", lambda _path: GAP_PAYLOAD)

    higher = app_module._consensus_gap_for_key("700001_hitter")  # _all-only row
    lower = app_module._consensus_gap_for_key("815888_hitter")

    assert higher == {
        "valucast_rank": 40,
        "consensus_rank": 71,
        "divergence": 31,
        "board_count": 4,
    }
    assert lower == {
        "valucast_rank": 44,
        "consensus_rank": 3,
        "divergence": -41,
        "board_count": 5,
    }


def test_consensus_gap_for_key_absent_player_or_artifact_is_none(monkeypatch):
    monkeypatch.setattr(app_module, "_load_artifact", lambda _path: GAP_PAYLOAD)
    assert app_module._consensus_gap_for_key("111111_hitter") is None
    assert app_module._consensus_gap_for_key(None) is None

    monkeypatch.setattr(app_module, "_load_artifact", lambda _path: None)
    assert app_module._consensus_gap_for_key("809707_hitter") is None


def test_consensus_gap_for_key_malformed_row_never_fabricates(monkeypatch):
    payload = {
        "higher_all": [
            {
                "identity_key": "809707_hitter",
                "valucast_rank": 3,
                "consensus_rank": 66,
                "divergence": "63",  # non-int -> no override
                "board_count": 5,
            }
        ]
    }
    monkeypatch.setattr(app_module, "_load_artifact", lambda _path: payload)
    assert app_module._consensus_gap_for_key("809707_hitter") is None


# --- the merge: gap artifact backs the AOTC receipt (one set of numbers) ---


def _fake_loader(gap=None, aotc=None):
    def fake_load(path):
        s = str(path)
        if s.endswith("valucast_consensus_gap.json"):
            return gap
        if s.endswith("valucast_ahead_of_consensus.json"):
            return aotc
        return {}

    return fake_load


def test_gap_row_overrides_aotc_receipt_numbers(monkeypatch):
    aotc = {
        "ahead_of_consensus": [
            {
                "identity_key": "809707_hitter",
                "valucast_rank": 5,  # drifted copy — the authored artifact wins
                "consensus_rank": 60,
                "divergence": 55,
                "board_count": 4,
                "days_ahead": 17,
                "ahead_since": "2026-06-28",
            }
        ]
    }
    monkeypatch.setattr(
        app_module, "_load_artifact", _fake_loader(gap=GAP_PAYLOAD, aotc=aotc)
    )

    context = app_module._artifact_context_for_row(
        SimpleNamespace(mlbam_id="809707", role="hitter")
    )
    receipt = context["ahead_of_consensus"]

    # Gap fields win; the lead-time receipt survives from the AOTC artifact.
    assert receipt["valucast_rank"] == 3
    assert receipt["consensus_rank"] == 66
    assert receipt["divergence"] == 63
    assert receipt["board_count"] == 5
    assert receipt["days_ahead"] == 17
    assert receipt["ahead_since"] == "2026-06-28"


def test_gap_only_lower_side_player_gets_a_receipt(monkeypatch):
    monkeypatch.setattr(
        app_module, "_load_artifact", _fake_loader(gap=GAP_PAYLOAD, aotc=None)
    )

    context = app_module._artifact_context_for_row(
        SimpleNamespace(mlbam_id="815888", role="hitter")
    )

    assert context["ahead_of_consensus"] == {
        "valucast_rank": 44,
        "consensus_rank": 3,
        "divergence": -41,
        "board_count": 5,
    }


def test_absent_from_artifact_leaves_context_unchanged(monkeypatch):
    monkeypatch.setattr(
        app_module, "_load_artifact", _fake_loader(gap=GAP_PAYLOAD, aotc=None)
    )

    context = app_module._artifact_context_for_row(
        SimpleNamespace(mlbam_id="111111", role="hitter")
    )

    assert context["ahead_of_consensus"] is None


# --- attribution panel Model Verdicts link ---


def test_attribution_panel_omits_retired_model_verdicts_link():
    metadata = _metadata("999999")
    metadata["components"] = {
        "uncertainty": {"band": "medium", "lower": 60.0, "upper": 70.0}
    }

    html = _render_detail(_row(metadata), None)

    assert "How ValuCast graded him" in html
    assert "Model Verdicts" not in html
    for href in ("/models", "#model-verdicts", "/methodology#model-verdicts"):
        assert f'href="{href}"' not in html


def test_models_link_absent_without_attribution_panel():
    html = _render_detail(_row(_metadata("999999")), None)

    assert "How ValuCast graded him" not in html
    for href in ("/models", "#model-verdicts", "/methodology#model-verdicts"):
        assert f'href="{href}"' not in html
