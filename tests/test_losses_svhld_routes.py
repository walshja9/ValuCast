"""Public Dynasty formats must be backed by the snapshot served on this request."""
import csv
import io
import re
from collections import OrderedDict
from html import unescape
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

import pytest

import app as site
from web.public_snapshot_models import PublicSnapshotRow
from web.public_snapshot_store import PublicSnapshotStore


FORMATS = {
    "7x7_losses_svhld": "7×7 Losses & SV+HLD",
    "5x5_obp_qs": "5×5 OBP & QS",
    "6x6_ops_qs": "6×6 OPS & QS",
    "7x7_hits_ops": "7×7 Hits & OPS",
}


@pytest.fixture(params=FORMATS)
def fmt(request):
    return request.param


@pytest.fixture
def board(monkeypatch, fmt):
    def row(i):
        return PublicSnapshotRow(id=f"vc_test_{i}", name=f"Test Player {i}", player_type="mlb", positions=("RP" if i == 1 else "SP",),
                                 team="TST", age=27, rank=i, value=100 - i / 3,
                                 value_scale="0_100", value_source="fixture", confidence={"level": "medium"}, updated_at="2026-12-02",
                                 mlbam_id=str(i), role="pitcher", value_by_preset={fmt: round(i / 3, 2)},
                                 value_history=(("2026-12-01", 51), ("2026-12-02", 60)))
    rows = [row(i) for i in range(1, 204)]
    store = PublicSnapshotStore.__new__(PublicSnapshotStore)
    store._rows, store._by_id = rows, {r.id: r for r in rows}
    store._is_available = store._ready_for_live_consumers = True
    store.additional_dynasty_presets = frozenset({fmt})
    store._schema_version = "1.1"
    store._generated_at = "2026-12-02T00:00:00+00:00"
    store._validation = {"dynasty_value_presets": [fmt]}
    monkeypatch.setattr(site, "dd_store", store)
    monkeypatch.setattr(site, "_DYNASTY_PRESET_RANK_CACHE", {})
    monkeypatch.setattr(site, "_DYNASTY_METADATA_CACHE", {})
    monkeypatch.setattr(site, "_dynasty_z_map", lambda: {})
    monkeypatch.setattr(site, "_dynasty_stats_map", lambda: {})
    monkeypatch.setattr(site, "_front_door_digest", lambda: {})
    monkeypatch.setattr(site.fg_fv, "get", lambda player_id: None)
    monkeypatch.setitem(site.app.config, "TESTING", True)
    monkeypatch.setenv("VALUCAST_DYNASTY_PRESET_VALUE", "1")
    return site.app.test_client(), store


def test_board_export_and_compare_use_full_native_ranks(board, fmt):
    client, _ = board
    params = {"mode": "dd_dynasty", "preset": fmt}
    html = client.get("/", query_string=params)
    assert html.status_code == 200
    body = unescape(html.get_data(as_text=True))
    assert f'data-value-preset="{fmt}"' in body and f"re-ranked for {FORMATS[fmt]}" in body
    assert all(f'data-value-preset="{other}"' not in body for other in FORMATS if other != fmt)
    assert body.index('data-player-id="vc_test_203"') < body.index('data-player-id="vc_test_202"')
    exported = client.get("/export", query_string=params)
    assert exported.status_code == 200
    records = list(csv.DictReader(io.StringIO(exported.get_data(as_text=True))))
    assert len(records) == 203 and records[0]["Player"] == "Test Player 203"
    assert all(r["Scoring format"] == FORMATS[fmt] for r in records)
    assert float(records[0]["Dynasty Value"]) == pytest.approx(203 / 3, abs=0.05)
    assert records[0]["Overall Dynasty Rank"] == "1"
    compare = client.get("/compare", query_string={**params, "p1": "vc_test_203", "p2": "vc_test_1"})
    assert compare.status_code == 200
    text = unescape(compare.get_data(as_text=True))
    assert FORMATS[fmt] in text and "Test Player 203" in text and "Test Player 1" in text
    assert "<strong>67.7</strong>" in text and "<strong>0.3</strong>" in text


def test_native_trade_and_board_graphic_use_same_format(board, fmt):
    client, _ = board
    args = {"preset": fmt}
    params = {**args, "league": "1", "give": "vc_test_1", "get": "vc_test_203"}
    trade = client.get("/trade", query_string=params)
    assert trade.status_code == 200 and FORMATS[fmt] in unescape(trade.get_data(as_text=True))
    html = unescape(trade.get_data(as_text=True))
    assert "#203 · TST · RP" in html and "#1 · TST · SP" in html
    assert f"/api/value-map-players?preset={fmt}" in html
    lookup = client.get("/api/value-map-players", query_string=args).get_json()
    by_id = {r["id"]: r for r in lookup["players"]}
    assert by_id["vc_test_1"]["format_rank"] == 203 and by_id["vc_test_1"]["display_value"] == 0.3
    assert by_id["vc_test_203"]["format_rank"] == 1 and by_id["vc_test_203"]["display_value"] == 67.7
    from PIL import ImageDraw
    draw_text = ImageDraw.ImageDraw.text
    drawn = []
    def record_text(draw, xy, text, *draw_args, **kwargs):
        drawn.append(str(text))
        return draw_text(draw, xy, text, *draw_args, **kwargs)
    with patch.object(ImageDraw.ImageDraw, "text", record_text):
        image = client.get("/trade/share-card.png", query_string=params)
        assert image.status_code == 200 and image.data.startswith(b"\x89PNG")
    assert "#203 - TST - RP" in drawn and "#1 - TST - SP" in drawn
    preview = client.get("/dynasty/share-card", query_string=args)
    assert preview.status_code == 200 and f"preset={fmt}" in preview.get_data(as_text=True)
    assert FORMATS[fmt] in unescape(preview.get_data(as_text=True))
    with patch.object(site, "_prospect_graphic_png", return_value=b"native-raster") as render:
        image = client.get("/dynasty/share-card.png", query_string=args)
        assert image.status_code == 200 and image.data == b"native-raster"
        first = render.call_args.args[0][0]
        assert first.id == "vc_test_203" and first.value == pytest.approx(203 / 3, abs=0.01)
        assert first.rank == 1 and not first.chart_value_history
        assert render.call_args.kwargs["footer_note"] == FORMATS[fmt]
    svg = client.get("/dynasty/share-card.svg", query_string=args)
    assert svg.status_code == 200 and FORMATS[fmt] in unescape(svg.get_data(as_text=True))


def test_toolbar_switches_reload_and_custom_prices_match_the_shown_categories(board, fmt):
    client, _ = board
    args = {"mode": "dd_dynasty", "teams": "12", "budget": "200", "roster": "48",
            "pslots": "14", "search": "Test Player 2"}
    def button(html, key):
        return re.search(rf'<button\b[^>]*data-value-preset="{key}"[^>]*>', html).group()
    old = client.get("/", query_string={**args, "preset": "7x7_ops"}).get_data(as_text=True)
    for key in (fmt, "7x7_ops"):
        assert f'form="dynasty-format-shortcut" name="preset" value="{key}"' in button(old, key)
        assert 'hx-get="/rankings"' not in button(old, key)
    with patch.object(site, "_custom_dynasty_values", return_value={}) as now:
        selected = client.get("/", query_string={**args, "preset": fmt, "cats": "SB", "pcats": "W",
                                                 "rank_by": "now"})
        assert selected.status_code == 200
        text = unescape(selected.get_data(as_text=True))
        assert f"14 prospect slots · {FORMATS[fmt]}" in text and "source projection" in text
        assert 'form="dynasty-format-shortcut" name="preset" value="7x7_ops"' in button(text, "7x7_ops")
        assert 'hx-get="/rankings"' not in button(text, "7x7_ops")
        native = site.DYNASTY_VALUE_PRESETS[fmt]
        now.assert_called_once_with(tuple(native["cats"]), tuple(native["pcats"]), 12, 200)
    assert f"re-ranked for {FORMATS[fmt]}" not in unescape(old)


def test_player_card_links_preserve_preset_and_never_draw_default_history(board, fmt):
    client, _ = board
    params = {"mode": "dd_dynasty", "preset": fmt}
    detail = client.get("/player/vc_test_1", query_string=params, headers={"HX-Request": "true"})
    assert detail.status_code == 200
    text = unescape(detail.get_data(as_text=True))
    assert FORMATS[fmt] in text and f"/dynasty/player-card/vc_test_1?preset={fmt}" in text
    direct = client.get("/player/vc_test_1", query_string=params, headers={"Accept": "text/html"})
    assert direct.status_code == 302 and parse_qs(urlsplit(direct.location).query)["preset"] == [fmt]
    with patch.object(site, "_player_value_card_png", return_value=b"native-player") as render:
        image = client.get("/dynasty/player-card/vc_test_1.png", query_string=params)
        assert image.status_code == 200 and image.data == b"native-player"
        row, context, mode = render.call_args.args
        assert (row.rank, row.value, mode) == (203, 0.33, "dynasty")
        assert not row.chart_value_history and not row.value_history
        assert context["preset_label"] == FORMATS[fmt]
        assert site._card_value_fields("dynasty", row, context)["subtitle"].startswith(FORMATS[fmt])


@pytest.mark.parametrize("limit", [10, 20, 50])
def test_filtered_graphics_draw_overall_rank_in_each_layout(board, fmt, limit, monkeypatch):
    from PIL import ImageDraw
    client, _ = board
    params = {"preset": fmt, "position": "RP", "limit": limit}
    svg = client.get("/dynasty/share-card.svg", query_string=params)
    text = unescape(svg.get_data(as_text=True))
    assert svg.status_code == 200 and "Top Dynasty" in text and "Top Prospects" not in text
    assert ">#203</text>" in text and ">#1</text>" not in text and FORMATS[fmt] in text
    drawn = []
    original = ImageDraw.ImageDraw.text
    def capture(draw, xy, text, *args, **kwargs):
        drawn.append(str(text))
        return original(draw, xy, text, *args, **kwargs)
    monkeypatch.setattr(ImageDraw.ImageDraw, "text", capture)
    png = client.get("/dynasty/share-card.png", query_string=params)
    assert png.status_code == 200 and png.data.startswith(b"\x89PNG")
    assert any(FORMATS[fmt] in label for label in drawn)
    assert ("#203" if limit == 50 else "DYNASTY RANK #203") in drawn
    assert "LIST RANK #1" not in drawn and "TOP DYNASTY ASSET" not in drawn


def test_legacy_snapshot_keeps_original_formats_and_declines_missing_formats(board, fmt):
    client, store = board
    store.additional_dynasty_presets = frozenset()
    args = {"mode": "dd_dynasty"}
    page = client.get("/", query_string=args)
    text = page.get_data(as_text=True)
    assert page.status_code == 200
    assert f'data-value-preset="{fmt}"' not in text and 'data-value-preset="7x7_ops"' in text
    trade = client.get("/trade", query_string={"league": "1"})
    assert trade.status_code == 200 and f'value="{fmt}"' not in trade.get_data(as_text=True)
    args.update({"preset": fmt, "league": "1", "give": "vc_test_1", "get": "vc_test_203"})
    for path in ("/", "/export", "/compare", "/api/value-map-players", "/trade", "/trade/share-card", "/trade/share-card.png",
                 "/dynasty/player-card/vc_test_1", "/dynasty/player-card/vc_test_1.png",
                 "/dynasty/share-card", "/dynasty/share-card.png", "/dynasty/share-card.svg"):
        declined = client.get(path, query_string=args)
        assert declined.status_code == 409, path
        assert FORMATS[fmt] in unescape(declined.get_data(as_text=True))


def test_warm_png_and_search_require_the_current_snapshot_format(board, fmt, monkeypatch):
    client, store = board
    monkeypatch.setitem(site.app.config, "TESTING", False)
    monkeypatch.setattr(site, "_PNG_CACHE", OrderedDict())
    with patch.object(site, "_prospect_graphic_png", return_value=b"cached-raster") as renderer:
        args = {"preset": fmt}
        for _ in range(2):
            assert client.get("/dynasty/share-card.png", query_string=args).data == b"cached-raster"
        assert renderer.call_count == 1
        # Form submissions with duplicate preset controls follow the first control.
        for first, second in ((fmt, "5x5"), ("5x5", fmt)):
            with site.app.test_request_context("/dynasty/share-card.png", query_string=[("preset", first), ("preset", second)]):
                assert ("preset", first) in site._png_cache_key()[2]
                assert ("preset", second) not in site._png_cache_key()[2]
        assert client.get("/api/value-map-players", query_string=args).status_code == 200
        store.additional_dynasty_presets = frozenset()
        for path in ("/dynasty/share-card.png", "/api/value-map-players"):
            assert client.get(path, query_string=args).status_code == 409
        assert renderer.call_count == 1
