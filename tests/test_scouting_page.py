from app import app


def test_scouting_display_report_text_prefers_valid_llm_report():
    from app import _scouting_display_report_text

    report = {
        "report": "Deterministic fallback.",
        "report_llm": {
            "valid": True,
            "text": "A sharper Claude-written scouting read.",
        },
    }

    assert _scouting_display_report_text(report) == "A sharper Claude-written scouting read."


def test_scouting_display_report_text_falls_back_when_llm_invalid():
    from app import _scouting_display_report_text

    report = {
        "report": "Deterministic fallback.",
        "report_llm": {
            "valid": False,
            "text": "Do not publish this.",
        },
    }

    assert _scouting_display_report_text(report) == "Deterministic fallback."


def test_public_adapter_refreshes_stale_deterministic_prospect_shape_language():
    from app import _scouting_display_report_text

    report = {
        "player_type": "prospect",
        "published_report_source": "deterministic",
        "published_report": (
            "He consistently finishes at-bats with contact. "
            "Table-setter ceiling; the present floor is a light-hitting reserve."
        ),
        "report": (
            "He consistently finishes at-bats with contact. "
            "Table-setter ceiling; the present floor is a light-hitting reserve."
        ),
    }

    public = _scouting_display_report_text(report)

    assert "Contact-first table-setter shape" in public
    assert "ceiling" not in public.lower()
    assert "floor" not in public.lower()


def test_public_prospect_read_rejects_uncalibrated_peak_claims():
    from app import _scouting_display_report

    for published, fallback, expected in (
        (
            "Mid-rotation starter is the projection floor.",
            "This profiles as a mid-rotation starter.",
            "Current-performance ceiling scenario: mid-rotation starter.",
        ),
        (
            "The projection puts a 70% chance on a regular outcome.",
            "The likely outcome is an everyday run-producing bat.",
            "The current-performance ceiling scenario is an everyday run-producing bat.",
        ),
        (
            "If the bat softens, he is a low-risk bench option.",
            "Observed performance read.",
            "Observed performance read.",
        ),
    ):
        public = _scouting_display_report({
            "player_type": "prospect",
            "report": fallback,
            "published_report": published,
            "published_report_source": "llm",
            "report_llm": {"valid": True, "text": published},
        })

        assert public["display_report"] == expected
        assert public["display_report_source"] == "deterministic"


def test_public_prospect_read_fails_closed_when_fallback_is_still_uncalibrated():
    from app import _scouting_display_report_text

    assert _scouting_display_report_text({
        "player_type": "prospect",
        "report": "He has a 60% chance to become an everyday regular.",
    }) == ""


def test_public_mlb_read_keeps_supported_projection_language():
    from app import _scouting_display_report_text

    report = {
        "player_type": "mlb",
        "report": "Deterministic fallback.",
        "published_report": "The projection gives him a 12.5% walk rate.",
    }

    assert _scouting_display_report_text(report) == report["published_report"]


def test_prospect_player_detail_surfaces_scouting_and_role_context(monkeypatch):
    import app as app_module

    monkeypatch.setattr(app_module, "_artifact_context_for_row", lambda _: {
        "role_profile": {"projected_volume": 123, "projected_volume_unit": "PA"},
        "scouting_report": {"report": "The contact rate improved."},
    })
    client = app.test_client()

    response = client.get(
        "/player/vc_prospect_808265_hitter?mode=prospects",
        headers={"HX-Request": "true"},
    )
    html = response.data.decode("utf-8")

    assert response.status_code == 200
    opportunity = '<h4><a href="/methodology#opportunity" aria-label="How ValuCast assesses opportunity">Opportunity</a></h4>'
    assert html.count(opportunity) == 1
    assert html.index("The contact rate improved.") < html.index(opportunity) < html.index("123 PA")
    assert 'href="/scouting' not in html
    assert "Peak Outlook" not in html
    assert "<b>Ceiling scenario</b>" not in html
    assert "<b>Floor scenario</b>" not in html
    assert "Regular+" not in html


def test_mlb_player_detail_surfaces_role_tracker_context():
    client = app.test_client()

    response = client.get(
        "/player/vc_mlb_677951_hitter?mode=dd_dynasty",
        headers={"HX-Request": "true"},
    )
    html = response.data.decode("utf-8")

    assert response.status_code == 200
    # 7/14 declutter: the standalone "Playing-Time Tracker" card folded into the
    # Opportunity card; the tracker grid now renders under that hierarchy header
    # with a "Projected Role" stat label (matching the prospect path).
    assert html.count('<h4>Opportunity <a href="/methodology#opportunity"') == 1
    assert "Projected Role" in html
    # Wiring test: the tracker artifact regenerates daily, so read the expected
    # role from it instead of pinning a label that drifts with the data.
    import json
    from pathlib import Path as _Path
    tracker = json.loads(
        _Path("data/models/valucast_playing_time_role_tracker.json").read_text(encoding="utf-8")
    )
    profile = next(
        p for p in tracker["profiles"] if str(p.get("mlbam_id")) == "677951"
    )
    from app import _format_context_label
    # The page shows a blocked role as "Not rated".
    assert (
        "Not rated"
        if profile.get("role_context_status") == "blocked"
        else _format_context_label(profile["projected_role"])
    ) in html


def _arias_card_html():
    return app.test_client().get(
        "/player/vc_prospect_808265_hitter?mode=prospects",
        headers={"HX-Request": "true"},
    )


def test_prospect_card_renders_vc_rank_trend_block():
    import json
    from datetime import date
    from pathlib import Path

    # The source retains the June observation across changes to the ranking method.
    archive = Path("data/prediction_archive/valucast_prospect_peak_projection_v1/2026-06-18.json")
    historical = json.loads(archive.read_bytes())["projections"]
    assert [r["rank_v1_rank"] for r in historical if str(r["mlbam_id"]) == "808265"] == [1]

    history = json.loads(Path("data/models/valucast_prospect_rank_history.json").read_bytes())
    series = history["players"]["808265"]["series"]
    best_date, best_rank = min(series, key=lambda point: (point[1], point[0]))
    best = date.fromisoformat(best_date)
    latest_rank = series[-1][1]
    response = _arias_card_html()
    html = response.data.decode("utf-8")

    assert response.status_code == 200
    # The dated series is the model's scouting order.
    assert "VC Scout rank trend" in html
    assert "vc-rank-trend-spark" in html          # the SVG sparkline rendered
    assert "vc-rank-trend-line" in html           # the polyline path rendered
    assert f"Best #{best_rank} ({best:%b} {best.day}) - now #{latest_rank}" in html


def test_prospect_card_survives_missing_rank_history_artifact(monkeypatch):
    # Missing/absent artifact -> the store degrades to empty, the block is hidden,
    # and the page still renders 200 (never 500).
    import app as app_module
    from web.rank_history_store import RankHistoryStore

    monkeypatch.setattr(
        app_module,
        "rank_history_store",
        RankHistoryStore(path="data/models/__does_not_exist__.json"),
    )
    response = _arias_card_html()
    html = response.data.decode("utf-8")

    assert response.status_code == 200
    # AUDIT: the renamed scouting-history block still hides when history is unavailable.
    assert "VC Scout rank trend" not in html
    assert "vc-rank-trend-spark" not in html
