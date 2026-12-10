"""Dynasty's display forecast is independent of its prices and category-fit scores."""

from types import SimpleNamespace

import pytest
from PIL import ImageDraw
from werkzeug.datastructures import MultiDict

import app as site
from league_values.models import PlayerPool, PlayerProjection


def test_desktop_and_phone_share_vc_stats_without_steamer_tint(monkeypatch):
    def player(key, positions, prospect=False):
        return SimpleNamespace(id=key, dynasty_rank=1, positions=positions,
                               dynasty_value=72, tier=1, mlbam_id=key,
                               is_prospect=prospect, team="NYM", z_scores={})

    soto = player("soto", ["OF"])
    two_way = player("both", ["DH", "SP"])
    starter = player("starter", ["SP"])
    missing = player("missing", ["SP"])
    prospect = player("prospect", ["OF"], prospect=True)
    arm = SimpleNamespace(pool=PlayerPool.STARTER, stats={"K": 180, "BB": 40})
    bat = SimpleNamespace(pool=PlayerPool.HITTER, stats={"HR": 30, "SB": 0})
    forecasts = {soto.id: [bat], two_way.id: [arm, bat], starter.id: [arm], missing.id: []}
    monkeypatch.setattr(site, "_dynasty_vc_projections", lambda row: forecasts[row.id], raising=False)
    ctx = dict(mode="dd_dynasty", board_vc_season=2027, pcats=["K_BB", "K"], cats=["HR", "SB"],
               dd_rows=[soto, two_way, missing, prospect, starter], dynasty_dollars={soto.id: 14},
               dyn_stats_map={p.id: {"HR": 34, "SB": 15, "K": 100} for p in [soto, two_way, missing, prospect]},
               dyn_z_map={soto.id: {"HR": 2}, prospect.id: {"HR": 1}})
    rows = site.board_table(ctx)["rows"]
    assert [(cell["raw"], cell["z"]) for cell in rows[0]["cells"]] == [(30, None), (0, None)]
    assert dict(rows[0]["headline"])["HR"] == 30
    assert rows[0]["dollars"] == 14 and rows[0]["value"] == 72
    assert rows[0]["z"]["HR"] == 2  # existing league fit still uses the pricing source
    assert rows[1]["cells"][0]["raw"] == 30  # hitter side of a two-way row
    assert rows[2]["missing_vc"] and all(c["raw"] is None for c in rows[2]["cells"])
    assert rows[3]["cells"][0]["raw"] == 34 and rows[3]["cells"][0]["z"] == 1
    assert [cell["raw"] for cell in rows[4]["cells"]] == [None, 180]
    assert not rows[4]["missing_vc"]


def test_served_dynasty_list_and_compare_name_vc_source():
    client = site.app.test_client()
    player_id = "vc_mlb_665742_hitter"
    page = client.get("/dynasty", query_string={"search": "Soto"})
    assert page.status_code == 200
    text = page.get_data(as_text=True)
    assert "2027 VC projections" in text
    soto = text.split(f'data-player-id="{player_id}"', 1)[1].split("</tr>", 1)[0]
    assert 'data-stat="HR" data-sort-value="30.124"' in soto
    assert "<b>30</b> HR" in soto
    comparison = client.get("/compare", query_string={"mode": "dd_dynasty", "p1": player_id,
                                                       "p2": "vc_mlb_691406_hitter"})
    assert comparison.status_code == 200
    text = comparison.get_data(as_text=True)
    assert "2027 VC projections" in text
    hr = text.split('<th scope="row">HR</th>')[1].split("</tr>")[0]
    assert ">30</span>" in hr and "--stat-tone" not in hr


@pytest.mark.parametrize("coverage", ["current", "partial", "missing"])
def test_soto_share_png_uses_the_board_forecast(monkeypatch, coverage):
    monkeypatch.setattr(site, "_png_cache_key", lambda: None)
    if coverage != "current":
        projections = [PlayerProjection(id="mlbam_665742_H", name="Juan Soto", pool=PlayerPool.HITTER,
                                        stats={"HR": 0, "PA": 1})] if coverage == "partial" else []
        monkeypatch.setattr(site, "_dynasty_vc_projections", lambda row: projections)
    text, tiles = [], []
    original_text, original_rect = ImageDraw.ImageDraw.text, ImageDraw.ImageDraw.rounded_rectangle

    def record_text(draw, xy, value, *args, **kwargs):
        text.append(value)
        return original_text(draw, xy, value, *args, **kwargs)

    def record_rect(draw, xy, *args, **kwargs):
        if xy[2] - xy[0] == 131 and xy[3] - xy[1] == 84:
            tiles.append(kwargs["fill"])
        return original_rect(draw, xy, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record_text)
    monkeypatch.setattr(ImageDraw.ImageDraw, "rounded_rectangle", record_rect)
    response = site.app.test_client().get("/dynasty/player-card/vc_mlb_665742_hitter.png")
    assert response.status_code == 200 and response.data.startswith(b"\x89PNG")
    if coverage == "missing":
        assert "No 2027 VC projection" in text and "HR" not in text
        assert not tiles
    else:
        assert "2027 VC projections" in text
        assert text[text.index("HR") + 1] == ("30" if coverage == "current" else "0")
        assert len(tiles) > 1 and len(set(tiles)) == 1
        if coverage == "partial":
            assert text[text.index("RBI") + 1] == "—"


def test_vc_only_player_keeps_selected_share_categories(monkeypatch):
    monkeypatch.setattr(site, "find_outlook_projections", lambda *_: [])
    context = site._build_dynasty_player_detail_context(
        "vc_mlb_665742_hitter", MultiDict({"fit_cats": "NSB"}),
    )
    assert context["dyn_result"] is None
    assert tuple(context["projection_format"]["cats"]) == ("NSB",)
