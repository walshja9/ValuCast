"""The user's filtered Scout order and share exports use the same ranked edition."""
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

import app as site


@pytest.fixture
def client(monkeypatch):
    def player(pid, name, rank):
        return dict(mlbam_id=pid, name=name, clean_rank=rank, listed_role=None,
                    forecast_role="hitter" if rank else None, listing_state="ranked" if rank else "signed_unranked",
                    grade=58.5 if rank else None)

    rows = [player(1101, "Example Hitter", 44), player(1102, "Example Draftee", None)]
    edition = SimpleNamespace(board=dict(players=rows, grading_season=2026, forecast_window=[2027, 2032]),
                              by_id={r["mlbam_id"]: r for r in rows}, details={}, dynasty_by_id={},
                              prices=dict(players={}, formats=["5x5"], dynasty=[]))
    monkeypatch.setattr(site, "SCOUT_MANIFEST", {"release_date": "2026-12-08"})
    monkeypatch.setitem(site.app.extensions, "public_scout", edition)
    monkeypatch.setitem(site.app.config, "SCOUT_FACT_SOURCES", lambda: ({}, {}))
    return site.app.test_client()


def test_filtered_graphic_keeps_global_rank(client):
    response = client.get("/prospects/share-card.svg?search=Example+Hitter")
    assert response.status_code == 200
    assert b"Example Hitter" in response.data and b">#44</text>" in response.data
    assert b">#1</text>" not in response.data
    assert b"Rank numbers are local" not in response.data


@pytest.mark.parametrize("search,rank,grade", [
    ("Example+Hitter", "#44", "58.50"), ("Example+Draftee", "—", "—"),
])
def test_scout_top_ten_svg_shows_the_actual_grade_and_omits_ungraded_bars(client, search, rank, grade):
    from xml.etree import ElementTree

    state = "&state=signed_unranked" if grade == "—" else ""
    response = client.get(f"/prospects/share-card.svg?limit=10&search={search}{state}")
    canvas = ElementTree.fromstring(response.data)
    assert (canvas.get("width"), canvas.get("height")) == ("1080", "1350")
    assert "VC Scout grade out of 100" in "".join(canvas.itertext())
    row = canvas.find(".//{*}g[@class='scout-row']")
    assert row.find("{*}text[@class='rank']").text == rank
    assert row.find("{*}text[@class='grade']").text == grade
    assert (row.find(".//{*}use") is not None) == (grade != "—")
    if grade != "—":
        assert float(row.find("{*}rect[@class='grade-fill']").get("width")) == pytest.approx(884 * 0.585)


def test_empty_scout_top_ten_svg_preserves_search_and_the_empty_state(client):
    from xml.etree import ElementTree

    canvas = ElementTree.fromstring(client.get("/prospects/share-card.svg?limit=10&search=Absent").data)
    assert (canvas.get("width"), canvas.get("height")) == ("1080", "1350")
    assert canvas.find(".//{*}g[@class='scout-row']") is None
    assert "No prospects found for this filter." in "".join(canvas.itertext())
    assert "Absent" in "".join(canvas.itertext())


def test_scout_long_search_keeps_the_same_legible_caption_in_both_downloads(client, monkeypatch):
    from xml.etree import ElementTree

    query = "W" * 500
    svg = ElementTree.fromstring(client.get("/prospects/share-card.svg", query_string={"search": query}).data)
    line = svg.find("{*}text[@y='139']")
    assert int(line.get("font-size")) >= 24
    assert "VC Scout grade out of 100" in line.text and line.text.endswith("…")
    assert query in svg.find("{*}desc").text
    captions = []
    original = ImageDraw.ImageDraw.text

    def record(draw, xy, text, *args, **kwargs):
        if "VC Scout grade out of 100" in text:
            captions.append((text, kwargs["font"].size))
        return original(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record)
    png = client.get("/prospects/share-card.png", query_string={"search": query})
    assert png.status_code == 200
    assert captions == [(line.text, int(line.get("font-size")))]


def test_unranked_player_is_shareable_without_an_invented_rank(client):
    response = client.get("/prospects/share-card.svg?search=Example+Draftee&state=signed_unranked")
    assert response.status_code == 200
    assert b"Example Draftee" in response.data and b">#1</text>" not in response.data
    preview = client.get("/prospects/player-card/vc_prospect_1102_scout")
    assert preview.status_code == 200 and b"Example Draftee" in preview.data
    image = client.get("/prospects/player-card/vc_prospect_1102_scout.png")
    assert image.status_code == 200 and image.data.startswith(b"\x89PNG")


def test_scout_top_ten_png_shows_the_grade_and_keeps_filtered_global_ranks(client, monkeypatch):
    labels = []
    original = ImageDraw.ImageDraw.text

    def record(draw, xy, text, *args, **kwargs):
        labels.append(text)
        return original(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record)
    response = client.get("/prospects/share-card.png?limit=10&q=Example+Hitter")
    assert response.status_code == 200
    with Image.open(BytesIO(response.data)) as image:
        assert image.size == (1080, 1350)
        assert image.getpixel((0, 0)) == (30, 107, 74)
    assert "58.50" in labels and "#44" in labels and "Example Hitter" in labels
    assert any("VC Scout grade out of 100" in label and "Dec 8, 2026" in label for label in labels)
    assert "Fantasy baseball values, projections and prospect grades." in labels
    assert all("5×5 value" not in label for label in labels)

    labels.clear()
    response = client.get("/prospects/share-card.png?limit=10&state=signed_unranked")
    assert response.status_code == 200 and "Example Draftee" in labels
    assert "#1" not in labels and "0.00" not in labels
    assert "—" in labels


def test_scout_top_ten_preview_names_the_quantity_it_displays(client):
    assert "VC Scout grade out of 100" in client.get("/prospects/share-card?limit=10").text
    assert "VC Scout grade out of 100" not in client.get("/prospects/share-card?limit=10&rank_by=fantasy").text


@pytest.mark.parametrize("query_a,query_b", [
    ("role=hitter", "state=signed_unranked"),
    ("q=Example+Hitter", "q=Missing"),
    ("q=Example+Hitter&q=Example+Draftee", "q=Example+Draftee&q=Example+Hitter"),
    ("role=hitter&role=pitcher", "role=pitcher&role=hitter"),
    ("state=ranked&state=signed_unranked", "state=signed_unranked&state=ranked"),
    ("limit=10&limit=20", "limit=20&limit=10"),
])
def test_cached_filtered_scout_graphic_matches_its_own_uncached_download(client, monkeypatch, query_a, query_b):
    from collections import OrderedDict

    path = "/prospects/share-card.png?"
    monkeypatch.setitem(site.app.config, "TESTING", True)
    cold = [client.get(path + query) for query in (query_a, query_b)]
    assert all(r.status_code == 200 and r.mimetype == "image/png" for r in cold)
    assert cold[0].data != cold[1].data

    monkeypatch.setattr(site, "_PNG_CACHE", OrderedDict())
    monkeypatch.setitem(site.app.config, "TESTING", False)
    for query, expected in zip((query_a, query_b, query_a), (*cold, cold[0])):
        response = client.get(path + query)
        assert response.data == expected.data, query
        assert response.headers["Content-Disposition"] == expected.headers["Content-Disposition"]


def test_cached_scout_graphic_ignores_inert_keys_and_separates_editions(client, monkeypatch):
    path = "/prospects/share-card.png?"

    def key(query):
        with site.app.test_request_context(path + query):
            return site._png_cache_key()

    basic = key("q=Example&state=ranked")
    assert key("junk=123&state=ranked&q=Example&q=Ignored") == basic
    assert key("pool=hitter&callups=milb") == key("role=hitter&callups=undebuted")
    assert key("role=invalid&state=invalid&limit=999") == key("")
    monkeypatch.setattr(site, "SCOUT_MANIFEST", None)
    assert key("q=Example&state=ranked") != basic
    assert key("role=hitter&state=ranked&q=Example") == key("")


def test_png_share_surfaces_use_day_colors():
    palette = site._GRAPHIC_PALETTE
    assert palette["bg"] == (244, 242, 235)
    assert palette["card"] == (251, 250, 246)
    assert palette["text"] == (26, 36, 38)
    assert palette["green"] == (30, 107, 74)


def test_player_share_download_preview_and_forecast_use_the_same_edition(client, monkeypatch):
    from bs4 import BeautifulSoup
    from urllib.parse import urlsplit

    edition = site.app.extensions["public_scout"]
    edition.by_id[1101].update(grade=33.33, p_established=1, p_regular=0, p_star=0)
    monkeypatch.setitem(site.app.config, "TESTING", True)
    url = "/prospects/player-card/vc_prospect_1101_hitter"
    preview = BeautifulSoup(client.get(url + "?format=custom").data, "html.parser")
    image = preview.select_one("main img")
    nav = preview.select_one("nav")
    assert nav and nav.select_one("a[download]")["href"] == image["src"]
    assert "format=custom" in nav.select_one("a:not([download])")["href"]
    assert "Example Hitter" in preview.h1.get_text()
    assert image["alt"] == preview.select_one("meta[property='og:image:alt']")["content"]
    for token in ("#44", "33.33/100", "2027–2032", "Impact season 0%", "Everyday player 0%",
                  "Reaches the majors 100%", "Doesn’t stick 0%", "No published price"):
        assert token in image["alt"]
    shared = urlsplit(preview.select_one("meta[property='og:image']")["content"])
    assert shared.path + "?" + shared.query == image["src"]
    downloaded = client.get(image["src"])
    assert downloaded.status_code == 200 and downloaded.mimetype == "image/png"
    assert nav.select_one("a[download]")["download"] in downloaded.headers["Content-Disposition"]
    with Image.open(BytesIO(downloaded.data)) as png:
        assert png.width == 1080
        # All four endpoints carry the actual seam art, including zero and a completely filled rail.
        for index, percent in enumerate((0, 0, 100, 0)):
            x = 312 + round(520 * percent / 100)
            y = 441 + 60 + index * 64
            pixels = (png.getpixel((column, line)) for column in range(x-11, x+12) for line in range(y-11, y+12))
            assert any(red > 130 and green < red * .65 and blue < red * .65 for red, green, blue in pixels)
        assert png.getpixel((580, 441 + 60 + 2*64)) == site._GRAPHIC_PALETTE["green"]
        assert png.getpixel((580, 441 + 60)) != site._GRAPHIC_PALETTE["green"]


def test_ungraded_share_uses_the_listing_reason_without_a_forecast_or_price(client):
    from bs4 import BeautifulSoup

    page = BeautifulSoup(client.get("/prospects/player-card/vc_prospect_1102_scout").data, "html.parser")
    alt = page.select_one("main img")["alt"]
    assert "Unranked" in alt and "Drafted, not yet graded" in alt and "No published price" in alt
    assert "Impact season" not in alt and "%" not in alt


def test_scout_player_png_cache_uses_the_rendered_format_and_role(client):
    edition = site.app.extensions["public_scout"]
    edition.prices["formats"].append("obp")

    def key(query, role="hitter"):
        with site.app.test_request_context(f"/prospects/player-card/vc_prospect_1101_{role}.png?{query}"):
            return site._png_cache_key()

    assert key("format=custom") != key("format=typo")
    assert key("format=obp&format=5x5") == key("preset=obp")
    assert key("format=5x5&format=obp") == key("format=typo") == key("")
    assert key("format=obp") != key("format=5x5")
    assert key("format=obp") != key("format=obp", "pitcher")
