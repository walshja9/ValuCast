from bs4 import BeautifulSoup

import app as site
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
    response = _arias_card_html()
    html = response.data.decode("utf-8")

    assert response.status_code == 200
    if site.SCOUT_MANIFEST is not None:
        data = app.extensions["public_scout"]
        row = data.by_id[808265]
        card = BeautifulSoup(html, "html.parser")
        assert card.h1.get_text(strip=True) == row["name"]
        assert card.select_one("[data-scout-rank]")["data-scout-rank"] == str(row["clean_rank"])
        percentages = [int(meter["value"]) for meter in card.select(".odds meter")]
        established, regular, impact = (row[key] for key in ("p_established", "p_regular", "p_star"))
        bands = [impact, regular - impact, established - regular, 1 - established]
        assert len(percentages) == 4 and sum(percentages) == 100
        assert all(abs(percent - 100 * band) < 1 for percent, band in zip(percentages, bands))
        assert 'Everyday player (450 PA in a season)' in html
        assert 'Graded on:' in html
        assert 'Through the 2026 season' in html
        return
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
    client = app.test_client()
    response = client.get(
        "/player/vc_prospect_808265_hitter?mode=prospects",
        headers={"HX-Request": "true"},
    )
    if site.SCOUT_MANIFEST is not None:
        assert response.status_code == 200
        assert "/scout/players/808265" in response.headers["HX-Redirect"]
        return client.get(response.headers["HX-Redirect"])
    return response


def test_prospect_card_renders_vc_rank_trend_block():
    # Arias is #1 on 2026-06-18 in the committed rank-history artifact; the card must
    # surface the inverted-axis sparkline and keep the dated #1 observation.
    response = _arias_card_html()
    html = response.data.decode("utf-8")

    assert response.status_code == 200
    if site.SCOUT_MANIFEST is not None:
        # Compare every rendered observation with the recorded clean history.
        # The older dated series remains available when the legacy selector is restored.
        start = site.SCOUT_MANIFEST["launch_date"]
        history = site.rank_history_store.trend_for(808265)["observations"]
        assert history and all(item["date"] >= start for item in history)
        card = BeautifulSoup(html, "html.parser")
        panel = card.select_one("[data-history-start]")
        assert panel["data-history-start"] == start
        assert [(item["data-history-observation"], item["data-history-rank"])
                for item in panel.select("[data-history-observation]")] == [
                    (item["date"], str(item["rank"]) if item["rank"] is not None else "") for item in history]
        if len(history) == 1:
            assert not panel.select("svg,polyline")
        return
    # The dated series is the model's scouting order.
    assert "VC Scout rank trend" in html
    assert "vc-rank-trend-spark" in html          # the SVG sparkline rendered
    assert "vc-rank-trend-line" in html           # the polyline path rendered
    assert "<td>2026-06-18</td><td>#1</td>" in html


def test_prospect_card_survives_missing_rank_history_artifact(monkeypatch):
    # Missing/absent artifact -> the store degrades to empty, the block is hidden,
    # and the page still renders 200 (never 500).
    import app as app_module
    from web.rank_history_store import RankHistoryStore

    missing = RankHistoryStore(path="data/models/__does_not_exist__.json")
    monkeypatch.setattr(app_module, "rank_history_store", missing)
    if site.SCOUT_MANIFEST is not None:
        monkeypatch.setitem(app.config, "SCOUT_RANK_HISTORY", lambda pid: {
            **missing.trend_for(pid), "public_start_date": site.SCOUT_MANIFEST["launch_date"]})
    response = _arias_card_html()
    html = response.data.decode("utf-8")

    assert response.status_code == 200
    if site.SCOUT_MANIFEST is not None:
        panel = BeautifulSoup(html, "html.parser").select_one("[data-history-start]")
        assert "No VC Scout rank recorded since launch." in panel.get_text()
        assert not panel.select("[data-history-observation],svg")
        return
    # AUDIT: the renamed scouting-history block still hides when history is unavailable.
    assert "VC Scout rank trend" not in html
    assert "vc-rank-trend-spark" not in html
