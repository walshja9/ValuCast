import json
from pathlib import Path

from bs4 import BeautifulSoup
import pytest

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

    monkeypatch.setattr(app_module.store, "_target_season", 2026)
    monkeypatch.setattr(app_module.store, "_projection_phase", "in_season_outlook")
    monkeypatch.setattr(app_module, "_artifact_context_for_row", lambda _: {
        "role_profile": {"in_house_season": 2026, "projected_volume": 123, "projected_volume_unit": "PA"},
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
        assert 'Full-time, no impact (450 or more PA)' in html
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


@pytest.mark.parametrize(("season", "phase"), [
    (2027, "preseason_full_season"),
    (2026, "preseason_full_season"),
    (2026, "in_season_outlook"),
])
def test_mlb_player_detail_surfaces_role_tracker_context(monkeypatch, season, phase):
    monkeypatch.setattr(site.store, "_target_season", season)
    monkeypatch.setattr(site.store, "_projection_phase", phase)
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
    page = BeautifulSoup(html, "html.parser")
    heading = page.select_one("h4 a[href='/methodology#opportunity']")
    opportunity = heading.find_parent(class_="detail-section").get_text(" ", strip=True)
    if phase == "preseason_full_season" and season == 2027:
        steamer = site._steamer_match("677951", "hitter")
        assert f"{steamer.stats['PA']:.1f} PA" in opportunity
        assert "2027 Steamer full-season workload" in opportunity
        hp = site._hp_line("677951", "hitter")
        hp_pa = page.select_one('tr[data-feed="valucast"] td[data-stat="PA"]')
        assert hp_pa.get_text(strip=True) == f"{hp.stats['PA']:.1f}"
        return
    if phase == "preseason_full_season":
        player = next(p for p in site.store.get_all() if str(p.metadata.get("mlbam_id")) == "677951")
        assert f"{player.stats['PA']:.0f} PA" in opportunity
        assert f"{season} Steamer full-season" in opportunity
        return
    # In season, use the current year's in-house ROS profile.
    tracker = json.loads(
        Path("data/models/valucast_playing_time_role_tracker.json").read_text(encoding="utf-8")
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
    ) in opportunity


def _arias_card_html():
    client = app.test_client()
    response = client.get(
        "/player/vc_prospect_808265_hitter?mode=prospects",
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200 and "HX-Redirect" not in response.headers
    if site.SCOUT_MANIFEST is not None:
        fragment = BeautifulSoup(response.get_data(as_text=True), "html.parser")
        assert fragment.html is None
        assert fragment.select_one("article[data-scout-player='808265']")
    return response


def test_prospect_card_renders_vc_rank_trend_block():
    from datetime import date

    # The source retains the June observation across changes to the ranking method.
    archive = Path("data/prediction_archive/valucast_prospect_peak_projection_v1/2026-06-18.json")
    historical = json.loads(archive.read_bytes())["projections"]
    assert [r["rank_v1_rank"] for r in historical if str(r["mlbam_id"]) == "808265"] == [1]

    response = _arias_card_html()
    card = BeautifulSoup(response.get_data(as_text=True), "html.parser")

    if site.SCOUT_MANIFEST is not None:
        start = site.SCOUT_MANIFEST["launch_date"]
        path = site.scout_release.RELEASE_DIR / "rank-history.json"
        series = json.loads(path.read_bytes())["players"]["808265"]["series"]
        expected = [(day, str(rank)) for day, rank in series if day >= start]
        assert expected
        panel = card.select_one("[data-history-start]")
        assert panel["data-history-start"] == start
        assert [(item["data-history-observation"], item["data-history-rank"])
                for item in panel.select("[data-history-observation]")] == expected
        if len(expected) == 1:
            day = date.fromisoformat(expected[0][0])
            assert panel.select_one("[data-history-observation]").get_text() == (
                f"Tracking started {day:%b} {day.day}, {day.year}. A chart appears after the next daily update.")
            assert not panel.select("svg,polyline")
        return

    history = json.loads(Path("data/models/valucast_prospect_rank_history.json").read_bytes())
    series = history["players"]["808265"]["series"]
    panel = card.select_one(".vc-rank-trend-card")
    assert panel.h4.get_text(strip=True) == "VC Scout rank trend"
    table = [tuple(cell.get_text(strip=True) for cell in row.select("td"))
             for row in panel.select("tbody tr")]
    assert table == [(day, f"#{rank}") for day, rank in reversed(series)]
    assert ("2026-06-18", "#1") in table

    # The older grades and the December method are visible as separate periods.
    eligibility_change = next(p["start"] for p in history["method_periods"]
                              if p["method"] == "current_scout_positions_v2")
    boundary = date.fromisoformat(eligibility_change)
    assert f"{boundary:%B} {boundary.day}, {boundary.year}" in panel.select_one(".vc-rank-trend-legend").get_text()
    assert len(panel.select("svg .vc-rank-trend-line")) >= 2
    assert panel.select_one("svg .vc-rank-trend-break")
    last_day, last_rank = series[-1]
    latest = date.fromisoformat(last_day)
    prefix = "Latest method ·" if last_day == history["archive_dates"][-1] else "Last recorded"
    assert panel.select_one(".vc-rank-trend-caption").get_text(strip=True) == (
        f"{prefix} #{last_rank} on {latest:%b} {latest.day}, {latest.year}")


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
