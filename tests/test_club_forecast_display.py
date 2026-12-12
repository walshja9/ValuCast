"""2027 projections change the display only. No results or validation data needed."""
from collections import Counter
import csv
from io import StringIO
import json
import math
from types import SimpleNamespace

from bs4 import BeautifulSoup
import pytest
from werkzeug.datastructures import MultiDict

import app as site
from web import club_projections


def test_club_roles_cover_every_depth_chart_player_once_per_side():
    clubs, lines = club_projections.snapshot()
    assert len(clubs) == 30
    assert len(lines) == 978
    assert sum(len(c["players"]) for c in clubs.values()) == 977
    assert Counter(p.metadata["chart_source"] for p in lines.values()) == {
        "individual": 955, "partial": 17, "prior": 6,
    }
    assert sum(p.metadata["chart_conditional"] for p in lines.values()) == 250
    seen = set()
    openings = []
    for code, club in clubs.items():
        for pos, ids in club["depth"].items():
            side = "P" if pos in ("P", "RP", "CP", "SP") else "H"
            for pid in ids:
                key = f"mlbam_{pid}_{side}"
                line = lines[key]
                assert line.metadata["team"] == code
                assert line.stats == club["players"][pid][side]["hp"]
                assert all(math.isfinite(x) for x in line.stats.values())
                assert line.stats["IP" if side == "P" else "PA"] > 0
                assert site._dynasty_vc_by_id()[key] is line
                seen.add(key)
        assert len(club["lineup"]) == 9
        for pos, pid in club["lineup"]:
            if pid:
                assert "H" in club["players"][pid]
            else:
                openings.append((code, pos))
                assert not club["depth"].get(pos)
    assert openings == [("AZ", "1B")]
    assert seen == lines.keys()


def test_club_only_serves_one_team_and_no_substitute_when_steamer_is_missing(monkeypatch):
    monkeypatch.setattr(site, "_steamer_match", lambda *args: None)
    client = site.app.test_client()
    response = client.get("/clubs?club=sea&player=807739")
    assert response.status_code == 200
    page = BeautifulSoup(response.data, "html.parser")
    assert len(page.select("#club option")) == 30
    payload = json.loads(page.select_one("#club-data").string)
    assert list(payload) == ["SEA"]
    line = payload["SEA"]["players"]["807739"]["P"]
    assert line["hp"]["K"] == 139 and line["hp"]["IP"] == 144.9
    assert "steamer" not in line and "href" not in line
    assert client.get("/clubs?club=bogus").status_code == 404


def test_three_cards_have_the_same_lines_and_keep_steamer_as_the_default():
    client = site.app.test_client()
    steamer = site._steamer_match("807739", "pitcher")
    paths = [f"/player/{steamer.id}?mode=categories", "/player/vc_prospect_807739_pitcher?mode=dd_dynasty"]
    if "public_scout" in site.app.extensions:
        paths.append("/scout/players/807739")
    for url in paths:
        response = client.get(url)
        assert response.status_code == 200
        pair = BeautifulSoup(response.data, "html.parser").select_one(".forecast-pair")
        assert pair["data-projection-source"] == "steamer"
        for source, ks in (("steamer", str(round(steamer.stats["K"]))), ("valucast", "139")):
            assert pair.select_one(f'tr[data-feed="{source}"] td[data-stat="K"]').text.strip() == ks


@pytest.mark.parametrize("mode", ["dd_dynasty", "categories", "roto", "points"])
def test_display_switch_preserves_prices_order_and_category_values(mode):
    def build(feed):
        with site.app.test_request_context("/"):
            args = MultiDict({"mode": mode, "forecast": feed, "search": "Kade Anderson"})
            if mode == "dd_dynasty":
                ctx = site._build_dynasty_context(args)
            else:
                ctx = site._build_context(args)
                assert ctx["source"] == "steamer"
            return site.board_table(ctx)["rows"]
    base, switched = build("steamer"), build("hp")
    def prices(rows):
        return [(r["player"].id, r["rank"], r["value"], r["tier"], r["dollars"]) for r in rows]
    assert prices(base) == prices(switched)
    assert round(dict(base[0]["headline"])["K"]) == round(site._steamer_match("807739", "pitcher").stats["K"])
    assert dict(switched[0]["headline"])["K"] == 139


def test_csv_exports_the_selected_stats_with_their_source():
    response = site.app.test_client().get("/export?mode=categories&search=Kade+Anderson&forecast=hp")
    row = next(csv.DictReader(StringIO(response.get_data(as_text=True))))
    assert row["Strikeouts (pitcher)"] == "139"
    assert row["Stats source"] == "ValuCast H+P"
    assert row["Pricing source"] == "Steamer"


def test_no_cross_role_or_ambiguous_match():
    from league_values.models import PlayerPool
    bat = SimpleNamespace(metadata={"mlbam_id": "123"}, pool=PlayerPool.HITTER)
    arm = SimpleNamespace(metadata={"mlbam_id": "123"}, pool=PlayerPool.STARTER)

    class Provider:
        def get_all(self):
            return [bat, bat, arm]

    index = site._steamer_index(Provider())
    assert index["123", "hitter"] is None
    assert index["123", "pitcher"] is arm


@pytest.mark.parametrize("board,mlbam,role,stat", [
    ("redraft", "665742", "hitter", "HR"),
    ("redraft", "807739", "pitcher", "K"),
    ("dynasty", "665742", "hitter", "HR"),
])
def test_share_graphic_tracks_the_selected_feed_and_caches_it_separately(board, mlbam, role, stat, monkeypatch):
    player = site._steamer_match(mlbam, role)
    pid = player.id if board == "redraft" else f"vc_mlb_{mlbam}_{role}"
    path = f"/{board}/player-card/{pid}.png"
    client = site.app.test_client()
    from PIL import ImageDraw
    labels = []
    draw_text = ImageDraw.ImageDraw.text

    def record(draw, xy, text, *args, **kwargs):
        labels.append(str(text))
        return draw_text(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record)
    monkeypatch.setattr(site, "_PNG_CACHE", site.OrderedDict())
    results = {}
    for feed in ("steamer", "hp", "both"):
        labels.clear()
        response = client.get(path + "?forecast=" + feed)
        assert response.status_code == 200
        assert response.mimetype == "image/png"
        results[feed] = response.data
        if feed != "steamer":
            assert any("H+P" in label for label in labels)
        observed = [labels[i + 1] for i, text in enumerate(labels) if text == stat]
        expected = []
        if feed != "hp":
            expected.append(str(round(player.stats[stat])))
        if feed != "steamer":
            expected.append(str(round(site._hp_line(mlbam, role).stats[stat])))
        assert observed == expected
    assert len(set(results.values())) == 3
    for feed, expected in results.items():
        assert client.get(path + "?forecast=" + feed).data == expected
