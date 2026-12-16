"""Offline presentation and cache contracts. All tracking records here are synthetic."""
import hashlib
import json
from io import BytesIO

from bs4 import BeautifulSoup
from PIL import Image
import pytest

import app as site
from web.level_tracking import LevelTracking


def _sample(contact=True):
    return dict(
        n=210, games=3, outside=100, chase=30, bip=50, hard=10, ev_n=50 if contact else 10,
        shape={}, by_type=[["FF", 10, 50]],
        values=dict(chase_pct=30.0, hardhit_pct=20.0, avg_ev=89.0) if contact else dict(chase_pct=30.0),
    )


def _store(tmp_path, samples, role="pitcher"):
    body = dict(season=2026, hitter={}, pitcher={})
    body[role]["101"] = samples
    body["sha256"] = hashlib.sha256(json.dumps(body, separators=(",", ":")).encode()).hexdigest()
    path = tmp_path / "tracking.json"
    path.write_text(json.dumps(body), encoding="utf-8")
    return LevelTracking(path, 2026)


def test_tracking_sample_selection_preserves_role_floor_and_last_good(tmp_path):
    store = _store(tmp_path, {"AAA": _sample(False), "FCL": _sample()})
    samples = store.for_card(101, "pitcher")
    assert [row["level"] for row in samples if row.get("primary")] == ["FCL"]
    assert not store.for_card(101, "hitter")
    store.path.write_text("{", encoding="utf-8")
    assert store.for_card(101, "pitcher") == samples
    assert not LevelTracking(None, 2026).for_card(101, "pitcher")


@pytest.mark.parametrize("role", ["hitter", "pitcher"])
def test_summary_keeps_one_measured_sample_and_details_keep_every_level(tmp_path, monkeypatch, role):
    store = _store(tmp_path, {"AAA": _sample(), "FCL": _sample()}, role)
    monkeypatch.setattr(site, "level_tracking_store", store)
    with site.app.test_request_context("/?style=standard"):
        short, skey = site._scout_share_tracking(101, role)
        assert len(short) == 1 and "Triple-A" in short[0]["title"]
        assert not short[0]["splits"]
    with site.app.test_request_context("/?style=detailed"):
        full, fkey = site._scout_share_tracking(101, role)
        assert len(full) == 2 and fkey != skey
        assert full[0]["cells"] == short[0]["cells"]
        assert bool(full[0]["splits"]) == (role == "pitcher")


def test_summary_never_labels_an_estimate_as_measured(tmp_path, monkeypatch):
    store = _store(tmp_path, {"A-est": dict(n=130, outside=50, chase=10)})
    monkeypatch.setattr(site, "level_tracking_store", store)
    with site.app.test_request_context("/"):
        assert not site._scout_share_tracking(101, "pitcher")[0]
    with site.app.test_request_context("/?style=detailed"):
        panel, = site._scout_share_tracking(101, "pitcher")[0]
        assert "Estimated chase 20.0%" in panel["estimate"]


def test_preview_download_and_png_remain_in_sync_across_switches(tmp_path, monkeypatch):
    store = _store(tmp_path, {"AAA": _sample(), "FCL": _sample()})
    # Supply invented measurements through the public card's normal lookup.
    monkeypatch.setattr(site.level_tracking_store, "for_card", lambda pid, role: store.for_card(101, role))
    client = site.app.test_client()
    path = "/prospects/player-card/vc_prospect_807739_pitcher"
    heights = []
    for style in ("standard", "detailed", "standard"):
        response = client.get(path, query_string={"style": style, "format": "5x5"})
        assert response.status_code == 200
        doc = BeautifulSoup(response.data, "html.parser")
        assert doc.select_one(".formats [aria-current]").text == style.title()
        image = doc.select_one("main img")
        download = doc.select_one("a[download]")
        assert image["src"] == download["href"] and f"style={style}" in download["href"]
        assert doc.select_one('meta[property="og:image"]')["content"].endswith(image["src"])
        assert ("Florida Complex League" in image["alt"]) == (style == "detailed")
        png = client.get(download["href"])
        assert download["download"] in png.headers["Content-Disposition"]
        with Image.open(BytesIO(png.data)) as graphic:
            assert graphic.width == 1080
            heights.append(graphic.height)
    assert heights[0] == heights[2] < heights[1]
