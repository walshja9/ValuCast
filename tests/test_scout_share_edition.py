"""The user's filtered Scout order and share exports use the same ranked edition."""
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

import app as site


POSITIONING = "VC Scout · Performance-based rankings"
GRADE_FOOTER = "The grade averages the odds of three MLB milestones over six seasons."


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
    monkeypatch.setitem(site.app.config, "TESTING", True)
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
    assert (POSITIONING in "".join(canvas.itertext())) == (grade != "—")
    assert "VC Scout grade out of 100" in "".join(canvas.itertext())
    assert GRADE_FOOTER in "".join(canvas.itertext())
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
    assert POSITIONING not in "".join(canvas.itertext())


def _png_caption(drawn_text):
    lines = ["".join(text for (_, y), text, _ in drawn_text if y == baseline) for baseline in (139, 171)]
    return " · ".join(filter(None, lines))


def test_long_search_keeps_svg_description_and_png_release_date(client, drawn_text):
    from unittest.mock import patch
    from xml.etree import ElementTree

    from bs4 import BeautifulSoup

    query = "W" * 500
    svg = ElementTree.fromstring(client.get("/prospects/share-card.svg", query_string={"search": query}).data)
    line = svg.find("{*}text[@y='139']")
    assert int(line.get("font-size")) >= 24
    assert "VC Scout grade out of 100" in line.text and line.text.endswith("…")
    assert query in svg.find("{*}desc").text
    bitmap = ImageDraw.ImageDraw.bitmap
    with patch.object(ImageDraw.ImageDraw, "bitmap", autospec=True, side_effect=bitmap) as ink:
        png = client.get("/prospects/share-card.png", query_string={"search": query})
    assert png.status_code == 200
    assert any(text == "No prospects found for this filter." for _, text, _ in drawn_text)
    assert any(y == 139 and text.endswith("VC Scout grade out of 100") for (_, y), text, _ in drawn_text)
    calls = {text: (xy, font) for xy, text, font in drawn_text}
    assert calls["search: "][0] == (56, 171)
    assert calls[query][1].size == 24
    date = " · Updated Dec 8, 2026"
    (right, baseline), date_font = calls[date]
    assert (right, baseline, date_font.size) == (1024, 171, 24)
    ink.assert_called_once()
    _, (x, _), search_mask = ink.call_args.args
    assert search_mask.getbbox() and x + search_mask.width <= right - date_font.getlength(date)
    preview = BeautifulSoup(client.get("/prospects/share-card", query_string={"search": query}).data, "html.parser")
    assert preview.select_one(".caption").get_text().endswith(f" · search: {query}{date}")


def test_unranked_player_is_shareable_without_an_invented_rank(client):
    response = client.get("/prospects/share-card.svg?search=Example+Draftee&state=signed_unranked")
    assert response.status_code == 200
    assert b"Example Draftee" in response.data and b">#1</text>" not in response.data
    preview = client.get("/prospects/player-card/vc_prospect_1102_scout")
    assert preview.status_code == 200 and b"Example Draftee" in preview.data
    image = client.get("/prospects/player-card/vc_prospect_1102_scout.png")
    assert image.status_code == 200 and image.data.startswith(b"\x89PNG")


def test_scout_top_ten_png_shows_the_grade_and_keeps_filtered_global_ranks(client, drawn_text, monkeypatch):
    monkeypatch.setattr(site, "_prospect_publication_status", lambda: "qualified")
    response = client.get("/prospects/share-card.png?limit=10&q=Example+Hitter")
    labels = [text for _, text, _ in drawn_text]
    assert response.status_code == 200
    with Image.open(BytesIO(response.data)) as image:
        assert image.size == (1080, 1350)
        assert image.getpixel((0, 0)) == (30, 107, 74)
    assert "58.50" in labels and "#44" in labels and "Example Hitter" in labels
    assert _png_caption(drawn_text) == "VC Scout grade out of 100 · search: Example Hitter · Updated Dec 8, 2026"
    assert "1 prospect" in labels
    assert POSITIONING in labels
    assert GRADE_FOOTER in labels
    assert drawn_text[labels.index(GRADE_FOOTER)][2].getlength(GRADE_FOOTER) <= 968
    assert "Ranks are overall ranks." in labels
    assert all("5×5 value" not in label for label in labels)

    drawn_text.clear()
    response = client.get("/prospects/share-card.png?limit=10&state=signed_unranked")
    labels = [text for _, text, _ in drawn_text]
    assert response.status_code == 200 and "Example Draftee" in labels
    assert "#1" not in labels and "0.00" not in labels
    assert "—" in labels
    assert _png_caption(drawn_text).endswith(" · listing: Drafted, not yet graded · Updated Dec 8, 2026")


@pytest.fixture
def priced_client(client, monkeypatch):
    edition = site.app.extensions["public_scout"]
    players = edition.board["players"]
    template = players[0]
    players.clear()
    edition.prices["formats"].append("points")
    for rank in range(1, 201):
        pid = 2000 + rank
        player = dict(template, mlbam_id=pid, name=f"Player {rank}", clean_rank=rank, grade=90 - rank / 100)
        players.append(player)
        edition.by_id[pid] = player
        edition.prices["players"][str(pid)] = str(pid)
        edition.dynasty_by_id[str(pid)] = {"role": "hitter", "prices": {
            "5x5": {"repriced": {"prospect_rank": rank, "value": 60 - rank / 10}},
            "points": {"repriced": {"prospect_rank": 201 - rank, "value": 80 - (201 - rank) / 10}},
        }}
    monkeypatch.setattr(site, "_prospect_publication_status", lambda: "qualified")
    return client


@pytest.fixture
def drawn_text(monkeypatch):
    calls = []
    original = ImageDraw.ImageDraw.text

    def record(draw, xy, text, *args, **kwargs):
        calls.append((xy, text, kwargs["font"]))
        return original(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record)
    return calls


@pytest.mark.parametrize("limit", [10, 20, 50, 100])
@pytest.mark.parametrize("order", ["default", "fantasy"])
def test_undebuted_image_numbers_the_selected_order(priced_client, drawn_text, monkeypatch, limit, order):
    monkeypatch.setitem(site.app.config, "SCOUT_DEBUTED_IDS", lambda: {"2001", "2200"})
    query = dict(callups="undebuted", limit=limit, rank_by=order, format="points")
    response = priced_client.get("/prospects/share-card.png", query_string=query)
    assert response.status_code == 200
    labels = [text for _, text, _ in drawn_text]
    assert [text for text in labels if text.startswith("#")] == [f"#{i}" for i in range(1, limit + 1)]
    assert labels[labels.index("#1") + 1] == ("Player 199" if order == "fantasy" else "Player 2")
    assert "Ranked among players with no MLB debut." in labels


def test_top_ten_uses_one_rank_font_and_aligns_names_and_facts(priced_client, drawn_text, monkeypatch):
    players = site.app.extensions["public_scout"].board["players"]
    del players[3:]
    for player, rank in zip(players, (9, 10, 1053)):
        player["clean_rank"] = rank
    facts = {(str(p["mlbam_id"]), "hitter"): SimpleNamespace(positions=["SS"], team="SEA") for p in players}
    monkeypatch.setitem(site.app.config, "SCOUT_FACT_SOURCES", lambda: (facts, {}))
    response = priced_client.get("/prospects/share-card.png?limit=10")
    assert response.status_code == 200
    assert not any("Ranked within" in text or "Ranks are overall" in text for _, text, _ in drawn_text)
    ranks = [(xy, text, font) for xy, text, font in drawn_text if text.startswith("#")]
    assert [text for _, text, _ in ranks] == ["#9", "#10", "#1,053"]
    assert len({font.size for _, _, font in ranks}) == 1
    widest = max(font.getbbox(text)[2] for _, text, font in ranks)
    assert widest <= 76 and all(x == 56 and font.size <= 56 for (x, _), _, font in ranks)
    for text in ("Player 1", "Player 2", "Player 3", "SS · SEA"):
        xs = [x for (x, _), label, _ in drawn_text if label == text]
        assert xs == [56 + widest + 16] * (3 if text == "SS · SEA" else 1)


@pytest.mark.parametrize("order,number,balls", [("fantasy", "59.9", 0), ("default", "89.99", 10)])
def test_top_ten_bars_use_the_printed_metric_and_only_grades_get_balls(
        priced_client, drawn_text, monkeypatch, order, number, balls):
    pastes = []
    bars = []
    paste = Image.Image.paste
    rounded_rectangle = ImageDraw.ImageDraw.rounded_rectangle

    def record_paste(image, im, box=None, mask=None):
        if isinstance(im, Image.Image) and im is mask:
            pastes.append(im.size)
        return paste(image, im, box, mask)

    def record_bar(draw, xy, *args, **kwargs):
        bars.append((xy, kwargs["fill"]))
        return rounded_rectangle(draw, xy, *args, **kwargs)

    monkeypatch.setattr(Image.Image, "paste", record_paste)
    monkeypatch.setattr(ImageDraw.ImageDraw, "rounded_rectangle", record_bar)
    response = priced_client.get(f"/prospects/share-card.png?limit=10&rank_by={order}")
    assert response.status_code == 200
    assert pastes == [(56, 56)] + [(22, 22)] * balls
    labels = [label for _, label, _ in drawn_text]
    assert number in labels and labels.count("#1") == 1
    metric = "Grade" if balls else "Value"
    assert labels.count("Rank") == labels.count("Player") == labels.count(metric) == 1
    calls = {label: (xy, font) for xy, label, font in drawn_text}
    heading_y = calls["Rank"][0][1]
    for heading, first in (("Rank", "#1"), ("Player", "Player 1"), (metric, number)):
        (x, y), font = calls[heading]
        assert y == heading_y < calls[first][0][1] and x == calls[first][0][0]
        assert font is site._graphic_font(16)
    assert all("current board" not in label.lower() and "valucast value" not in label.lower() for label in labels)
    name_x = next(x for (x, _), label, _ in drawn_text if label == "Player 1")
    assert len(bars) == 20
    track, fill = bars[:2]
    assert track[1] == site._GRAPHIC_PALETTE["track"] and fill[1] == site._GRAPHIC_PALETTE["green"]
    assert track[0][0] == fill[0][0] == name_x and track[0][2] == 1023
    assert fill[0][2] + 1 == name_x + round((1024 - name_x) * float(number) / 100)


@pytest.mark.parametrize("limit,columns,height", [(20, 2, 1350), (50, 2, 1350), (100, 4, 1350), (200, 4, 2400)])
def test_scout_grids_show_grades_and_fill_each_column_in_rank_order(priced_client, drawn_text, monkeypatch,
                                                            limit, columns, height):
    positions = ("SS", "CF", "C", "2B")
    facts = {(str(2000 + rank), "hitter"): SimpleNamespace(positions=[positions[(rank - 1) % 4], "OF"])
             for rank in range(1, limit + 1)}
    monkeypatch.setitem(site.app.config, "SCOUT_FACT_SOURCES", lambda: (facts, {}))
    response = priced_client.get(f"/prospects/share-card.png?limit={limit}")
    assert response.status_code == 200
    with Image.open(BytesIO(response.data)) as image:
        assert image.size == (1080, height)
        assert image.getpixel((0, 0)) == site._GRAPHIC_PALETTE["green"]

    labels = [label for _, label, _ in drawn_text]
    assert f"Top {limit} prospects" in labels
    assert _png_caption(drawn_text) == "VC Scout grade out of 100 · Updated Dec 8, 2026"
    assert GRADE_FOOTER in labels
    numbers = [label for label in labels if label.replace(".", "", 1).isdigit()]
    assert numbers == [f"{90 - rank / 100:.2f}" for rank in range(1, limit + 1)]
    assert labels.count("Grade") == labels.count("Rank") == labels.count("Player") == columns
    assert labels.count("Pos · Team") == (2 if columns == 2 else 0)
    if columns == 4:
        for rank in range(1, limit + 1):
            assert labels[labels.index(f"Player {rank}") + 1] == positions[(rank - 1) % 4]
        with Image.open(BytesIO(response.data)) as image:
            for group in range(1, columns):
                divider = 56 + group * (968 // columns)
                next_rank = 1 + group * (limit // columns)
                (rank_x, y), _, _ = drawn_text[labels.index(f"#{next_rank}")]
                previous_value = f"{90 - (next_rank - limit // columns) / 100:.2f}"
                (number_x, _), _, _ = drawn_text[labels.index(previous_value)]
                assert rank_x - number_x >= 12 and divider - number_x == rank_x - divider
                assert image.getpixel((divider, y)) == site._GRAPHIC_PALETTE["line_strong"]
    ranks = {label: xy for xy, label, _ in drawn_text if label.startswith("#")}
    assert list(ranks) == [f"#{n}" for n in range(1, limit + 1)]
    for column in range(columns):
        start = column * (limit // columns) + 1
        x, y = ranks[f"#{start}"]
        assert x == ranks["#1"][0] + column * (968 // columns)
        assert y == ranks["#1"][1]
        last_x, last_y = ranks[f"#{start + limit // columns - 1}"]
        assert last_x == x and y < last_y < height - 142


@pytest.mark.parametrize("limit,fmt,label,value,player", [
    (10, "points", "Points", "79.9", "Player 200"),
    (20, "5x5", "5×5", "59.9", "Player 1"),
    (100, "points", "Points", "79.9", "Player 200"),
])
def test_fantasy_png_prints_the_selected_value(priced_client, drawn_text, limit, fmt, label, value, player):
    response = priced_client.get(f"/prospects/share-card.png?limit={limit}&rank_by=fantasy&format={fmt}")
    assert response.status_code == 200
    labels = [text for _, text, _ in drawn_text]
    assert value in labels and player in labels and "#1" in labels
    ceiling = 80 if fmt == "points" else 60
    numbers = [text for text in labels if text.replace(".", "", 1).isdigit()]
    assert numbers == [f"{ceiling - rank / 10:.1f}" for rank in range(1, limit + 1)]
    assert "Grade" not in labels
    assert _png_caption(drawn_text) == f"Fantasy rank · {label} value out of 100 · Updated Dec 8, 2026"
    assert f"Fantasy rank among prospects in {label} scoring. It shifts with league settings." in labels
    assert labels.count("Value") == {10: 1, 20: 2, 100: 4}[limit]


@pytest.mark.parametrize("limit", [100, 200])
def test_filtered_fantasy_grid_fits_long_names_and_primary_positions(priced_client, drawn_text, monkeypatch, limit):
    players = site.app.extensions["public_scout"].board["players"]
    names = ("Deyvison De Los Santos", "Joshua Kuroda-Grauer", "Joe Sample")
    for player, name in zip(players, names):
        player.update(name=name, forecast_role="pitcher")
    facts = {("2001", "pitcher"): SimpleNamespace(positions=["SP", "RP"]),
             ("2002", "pitcher"): SimpleNamespace(positions=["RP", "SP"])}
    monkeypatch.setitem(site.app.config, "SCOUT_FACT_SOURCES", lambda: (facts, {}))
    monkeypatch.setitem(site.app.config, "SCOUT_DEBUTED_IDS", lambda: {"2001", "2002", "2003"})
    query = dict(limit=limit, rank_by="fantasy", position="SP", search="o", callups="debuted")
    response = priced_client.get("/prospects/share-card.png", query_string=query)
    assert response.status_code == 200
    labels = [text for _, text, _ in drawn_text]
    assert "3 pitcher prospects" in labels
    assert labels.count("Rank") == labels.count("Player") == labels.count("Value") == 1
    for full, short, position, value in zip(names, ("D. De Los Santos", "J. Kuroda-Grauer", "J. Sample"),
                                            ("SP", "RP", None), ("59.9", "59.8", "59.7")):
        index = next(i for i, text in enumerate(labels) if text in (full, short))
        (name_x, y), name, font = drawn_text[index]
        if position:
            (pos_x, pos_y), text, pos_font = drawn_text[index + 1]
            assert text == position and pos_font.size == font.size - 1
            assert pos_y == y and pos_x == name_x + font.getlength(name + " ")
            (value_x, _), number, value_font = drawn_text[index + 2]
            assert pos_x + pos_font.getbbox(position)[2] + 4 <= value_x - value_font.getlength(number)
        else:
            number = labels[index + 1]
        assert number == value
    assert not any(text.endswith(("...", "…")) for text in labels)
    assert _png_caption(drawn_text) == "Fantasy rank · 5×5 value out of 100 · Debuted in MLB · search: o · Updated Dec 8, 2026"
    footer, footer_font = next((text, font) for _, text, font in drawn_text if text == "Ranked within this filtered list.")
    assert footer_font.size == 24 and footer_font.getlength(footer) <= 968


@pytest.mark.parametrize("limit,gap", [(20, 8), (100, 10), (200, 10)])
def test_grid_reserves_the_widest_global_rank_for_every_name(client, drawn_text, limit, gap):
    rows = site.app.extensions["public_scout"].board["players"]
    rows[0]["clean_rank"], rows[1]["clean_rank"] = 10, 1053
    response = client.get(f"/prospects/share-card.png?limit={limit}")
    assert response.status_code == 200
    calls = {text: (xy, font) for xy, text, font in drawn_text}
    name_starts = []
    for rank, full, short in (("#10", "Example Hitter", "E. Hitter"), ("#1,053", "Example Draftee", "E. Draftee")):
        (rank_x, rank_y), font = calls[rank]
        drawn_name, = calls.keys() & {full, short}
        (name_x, name_y), _ = calls[drawn_name]
        assert rank_y == name_y and rank_x + font.getbbox(rank)[2] + gap <= name_x
        name_starts.append(name_x)
    assert name_starts[0] == name_starts[1]


@pytest.mark.parametrize("limit,count,groups", [(20, 0, 0), (20, 1, 1), (50, 7, 1), (100, 7, 1), (200, 51, 2)])
def test_short_catcher_lists_only_draw_populated_groups(priced_client, drawn_text, monkeypatch, limit, count, groups):
    from bs4 import BeautifulSoup

    facts = {(str(2000 + i), "hitter"): SimpleNamespace(positions=["C"]) for i in range(1, count + 1)}
    monkeypatch.setitem(site.app.config, "SCOUT_FACT_SOURCES", lambda: (facts, {}))
    query = {"limit": limit, "position": "C"}
    title = f"{count} C prospect" + ("" if count == 1 else "s")
    doc = BeautifulSoup(priced_client.get("/prospects/share-card", query_string=query).data, "html.parser")
    assert doc.h1.get_text() == title
    assert doc.select_one("img")["alt"].startswith(title + " ranked by VC Scout grade, ")
    response = priced_client.get(doc.select_one("img")["src"])
    labels = [text for _, text, _ in drawn_text]
    assert title in labels
    assert labels.count("Rank") == labels.count("Player") == labels.count("Grade") == groups
    assert labels.count("Pos · Team") == (groups if limit <= 50 else 0)
    columns = 2 if limit <= 50 else 4
    with Image.open(BytesIO(response.data)) as image:
        assert image.size == (1080, 2400 if limit == 200 else 1350)
        for column in range(max(1, groups), columns):
            assert image.getpixel((56 + column * (968 // columns), 210)) == site._GRAPHIC_PALETTE["bg"]


@pytest.mark.parametrize("limit", [20, 50, 100, 200])
def test_unknown_position_only_has_a_placeholder_in_the_facts_cell(client, drawn_text, monkeypatch, limit):
    facts = {("1101", "hitter"): SimpleNamespace(positions=[], team="TEX")}
    monkeypatch.setitem(site.app.config, "SCOUT_FACT_SOURCES", lambda: (facts, {}))
    response = client.get(f"/prospects/share-card.png?limit={limit}&search=Example+Hitter")
    assert response.status_code == 200
    labels = [text for _, text, _ in drawn_text]
    i = labels.index("Example Hitter")
    cells = ["— · TEX", "58.50"] if limit <= 50 else ["58.50"]
    assert labels[i + 1:i + 1 + len(cells)] == cells


def test_top_200_fits_pablo_gutierrez_contreras_at_the_common_name_size(priced_client, drawn_text, monkeypatch):
    players = site.app.extensions["public_scout"].board["players"]
    players[-2]["clean_rank"] = 1053
    players[-1].update(name="Pablo Gutierrez-Contreras", clean_rank=985)
    facts = {("2200", "hitter"): SimpleNamespace(positions=["RF"])}
    monkeypatch.setitem(site.app.config, "SCOUT_FACT_SOURCES", lambda: (facts, {}))
    assert priced_client.get("/prospects/share-card.png?limit=200").status_code == 200
    labels = [text for _, text, _ in drawn_text]
    names = [drawn_text[i + 1] for i, text in enumerate(labels) if text.startswith("#")]
    assert len(names) == 200 and len({font.size for _, _, font in names}) == 1
    assert all("..." not in name and "…" not in name for _, name, _ in names)

    i = labels.index("#985")
    (name_x, y), shown, font = drawn_text[i + 1]
    (right, value_y), number, number_font = drawn_text[labels.index("88.00")]
    heading_font = drawn_text[labels.index("Grade")][2]
    width = right - max(number_font.getlength(number), heading_font.getlength("Grade")) - 10 - name_x
    tag_font = site._graphic_font(font.size - 1)
    candidates = [("Pablo Gutierrez-Contreras", "RF"), ("P. Gutierrez-Contreras", "RF"),
                  ("P. Gutierrez-Contreras", ""), ("Gutierrez-Contreras", "")]
    for name, tag in candidates:
        ink = font.getlength(name + " ") + tag_font.getbbox(tag)[2] if tag else font.getbbox(name)[2]
        if ink <= width:
            break
    else:
        pytest.fail("The complete surname must fit before the value")
    assert shown == name and y == value_y
    assert labels[i + 2] == (tag or number)


@pytest.mark.parametrize("board", ["Dynasty", "Redraft"])
def test_other_boards_keep_the_legacy_png_renderer(client, drawn_text, monkeypatch, board):
    monkeypatch.setattr(site, "_dynasty_share_rows", lambda *args: [])
    monkeypatch.setattr(site, "_build_context", lambda args: {"results": [], "as_of": "2026-12-08"})
    response = client.get(f"/{board.lower()}/share-card.png?limit=20")
    assert response.status_code == 200
    assert ((112, 86), f"Top {board}") in [(xy, text) for xy, text, _ in drawn_text]


@pytest.mark.parametrize("query,metric,order,leaders", [
    ("", "VC Scout grade out of 100", "VC Scout grade", "1 Player 1 89.99, 2 Player 2 89.98, 3 Player 3 89.97"),
    ("&rank_by=fantasy&format=points", "Fantasy rank · Points value out of 100", "fantasy value (Points)",
     "1 Player 200 79.9, 2 Player 199 79.8, 3 Player 198 79.7"),
])
def test_scout_top_ten_preview_names_the_quantity_it_displays(priced_client, query, metric, order, leaders):
    from bs4 import BeautifulSoup

    response = priced_client.get(f"/prospects/share-card?limit=10{query}")
    assert response.status_code == 200
    doc = BeautifulSoup(response.data, "html.parser")
    title = "Top 10 prospects"
    assert [h.get_text() for h in doc.select("h1")] == [title]
    assert doc.title.get_text() == doc.select_one('meta[property="og:title"]')["content"] == title
    assert doc.select_one(".caption").get_text() == f"{metric} · Updated Dec 8, 2026"
    footer = "" if query else f" {POSITIONING}. {GRADE_FOOTER}"
    assert doc.select_one(".card-wrap img")["alt"] == f"{title} ranked by {order}, Dec 8, 2026: {leaders}.{footer}"
    if query:
        assert "VC Scout grade out of 100" not in response.text


@pytest.mark.parametrize("query,title,summary", [
    ("q=Example+Hitter", "1 prospect", "44 Example Hitter 58.50"),
    ("state=signed_unranked", "1 prospect", "unranked Example Draftee no grade"),
    ("q=Absent", "0 prospects", "no prospects found for this filter"),
])
def test_filtered_preview_describes_only_the_available_rows(client, query, title, summary):
    from bs4 import BeautifulSoup

    response = client.get(f"/prospects/share-card?limit=100&{query}")
    assert response.status_code == 200
    doc = BeautifulSoup(response.data, "html.parser")
    assert doc.h1.get_text() == title
    label = f" {POSITIONING}." if query.startswith("q=Example") else ""
    assert doc.select_one(".card-wrap img")["alt"] == (
        f"{title} ranked by VC Scout grade, Dec 8, 2026: {summary}.{label} {GRADE_FOOTER}"
    )


@pytest.mark.parametrize("limit,role,callups,wording", [
    (10, "pitcher", "debuted", "Pitchers · listing: Ranked · Debuted in MLB"),
    (100, "hitter", "undebuted", "Hitters · listing: Ranked · No MLB debut yet"),
])
def test_wrapped_filters_match_preview_and_move_rows_below_caption(
        priced_client, drawn_text, monkeypatch, limit, role, callups, wording):
    from bs4 import BeautifulSoup
    from urllib.parse import parse_qsl, urlsplit

    player = site.app.extensions["public_scout"].by_id[2001]
    player.update(name="Luis Rodriguez", forecast_role=role)
    position = "SP" if role == "pitcher" else "C"
    facts = {("2001", role): SimpleNamespace(positions=[position])}
    monkeypatch.setitem(site.app.config, "SCOUT_FACT_SOURCES", lambda: (facts, {}))
    monkeypatch.setitem(site.app.config, "SCOUT_DEBUTED_IDS", lambda: {"2001"} if callups == "debuted" else set())
    query = dict(limit=limit, rank_by="fantasy", format="points")
    assert priced_client.get("/prospects/share-card.png", query_string=query).status_code == 200
    descriptor = "Fantasy rank among prospects in Points scoring. It shifts with league settings."
    reference = {text: (xy, font.size) for xy, text, font in drawn_text}
    assert "Ranks are overall ranks." not in reference
    drawn_text.clear()
    query.update(role=role, state="ranked", position=position, callups=callups, search="Rodriguez")
    doc = BeautifulSoup(priced_client.get("/prospects/share-card", query_string=query).data, "html.parser")
    back = urlsplit(doc.select_one("a.back")["href"])
    assert back.path == "/prospects" and dict(parse_qsl(back.query)) == {k: v for k, v in query.items() if k != "limit"}
    download = doc.select_one("a.download")
    filename = f"valucast-top-{limit}-{position.lower()}-{callups}-prospects-fantasy-points.png"
    assert download["download"] == filename
    png = priced_client.get(download["href"])
    assert png.status_code == 200 and png.headers["Content-Disposition"] == f'inline; filename="{filename}"'
    caption = f"Fantasy rank · Points value out of 100 · {wording} · search: Rodriguez · Updated Dec 8, 2026"
    assert _png_caption(drawn_text) == doc.select_one(".caption").get_text() == caption
    lines = [(xy, text, font) for xy, text, font in drawn_text if xy in ((56, 139), (56, 171))]
    assert len(lines) == 2 and all(font.size == 24 and font.getlength(text) <= 968 for _, text, font in lines)
    calls = {text: (xy, font.size) for xy, text, font in drawn_text}
    heading_y = next(xy[1] for xy, text, _ in drawn_text if text == "Rank")
    assert heading_y == reference["Rank"][0][1] + 32
    assert lines[-1][0][1] < heading_y < calls["Luis Rodriguez"][0][1]
    assert calls[descriptor] == reference[descriptor] and calls[descriptor][1] == 28
    note_xy, note_size = calls["Ranked within this filtered list."]
    assert calls[descriptor][0][1] < note_xy[1] < 1350 and note_size == 24


@pytest.mark.parametrize("query,suffix", [
    ("", "scout"), ("&position=all", "scout"), ("&rank_by=fantasy", "fantasy-5x5"),
    ("&rank_by=fantasy&format=points", "fantasy-points"), ("&rank_by=fantasy&format=custom", "scout"),
])
def test_prospect_preview_and_png_name_the_rendered_order(priced_client, query, suffix):
    from bs4 import BeautifulSoup

    doc = BeautifulSoup(priced_client.get(f"/prospects/share-card?limit=100{query}").data, "html.parser")
    if not query:
        assert doc.select_one("a.back")["href"] == "/prospects"
    download = doc.select_one("a.download")
    filename = f"valucast-top-100-prospects-{suffix}.png"
    assert download["download"] == filename
    png = priced_client.get(download["href"])
    assert png.status_code == 200 and png.headers["Content-Disposition"] == f'inline; filename="{filename}"'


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


def test_player_share_download_preview_and_forecast_use_the_same_edition(client, monkeypatch, drawn_text):
    from bs4 import BeautifulSoup
    from urllib.parse import urlsplit

    edition = site.app.extensions["public_scout"]
    edition.by_id[1101].update(grade=33.33, p_established=1, p_regular=0, p_star=0)
    monkeypatch.setitem(site.app.config, "TESTING", True)
    url = "/prospects/player-card/vc_prospect_1101_hitter"
    preview = BeautifulSoup(client.get(url + "?format=custom").data, "html.parser")
    image = preview.select_one("main img")
    nav = preview.select_one("nav.save-actions")
    assert nav and nav.select_one("a[download]")["href"] == image["src"]
    assert "format=custom" in preview.select_one("main > a")["href"]
    assert "Example Hitter" in preview.h1.get_text()
    assert image["alt"] == preview.select_one("meta[property='og:image:alt']")["content"]
    labels = ("Impact season", "Full-time, no impact", "Part-time only", "No part-time season")
    for token in ("#44", "33.33/100", "Best MLB season within six years (2027–2032 forecast)",
                  "Impact season 0%", "Full-time, no impact 0%", "Part-time only 100%", "No part-time season 0%",
                  "No published price"):
        assert token in image["alt"]
    shared = urlsplit(preview.select_one("meta[property='og:image']")["content"])
    assert shared.path + "?" + shared.query == image["src"]
    downloaded = client.get(image["src"])
    assert downloaded.status_code == 200 and downloaded.mimetype == "image/png"
    rendered = [(text, font) for _, text, font in drawn_text if text in labels]
    assert tuple(text for text, _ in rendered) == labels
    assert all(font.getlength(text) <= 246 for text, font in rendered)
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

    assert key("") == key("style=standard") == key("style=invalid")
    assert key("style=detailed") != key("style=standard")
    assert key("format=custom") != key("format=typo")
    assert key("format=obp&format=5x5") == key("preset=obp")
    assert key("format=5x5&format=obp") == key("format=typo") == key("")
    assert key("format=obp") != key("format=5x5")
    assert key("format=obp") != key("format=obp", "pitcher")


@pytest.mark.parametrize("name", ["Jo   Lee", "Jo\u00a0Lee"])
def test_scout_share_normalizes_name_spacing(client, name):
    site.app.extensions["public_scout"].by_id[1101]["name"] = name
    response = client.get("/prospects/share-card.svg?search=Jo")
    assert response.status_code == 200
    assert b">Jo Lee</text>" in response.data


@pytest.mark.parametrize("limit,level,svg_facts,png_facts", [
    (10, None, "SS · SEA", "SS · SEA"), (20, "-", "SS · SEA", "SS · SEA"),
    (50, "AA", "SS · SEA · AA", "SS · SEA"),
])
def test_prospect_share_facts_in_svg_and_png(client, monkeypatch, limit, level, svg_facts, png_facts):
    from xml.etree import ElementTree

    monkeypatch.setitem(site.app.config, "TESTING", True)
    native = SimpleNamespace(positions=["SS"], team="SEA", level=level)
    monkeypatch.setitem(site.app.config, "SCOUT_FACT_SOURCES", lambda: ({("1101", "hitter"): native}, {}))
    query = {"limit": limit, "search": "Example Hitter"}
    svg = client.get("/prospects/share-card.svg", query_string=query)
    assert svg.status_code == 200
    assert svg_facts in [node.text for node in ElementTree.fromstring(svg.data).findall(".//{*}text")]

    labels = []
    original = ImageDraw.ImageDraw.text

    def record(draw, xy, text, *args, **kwargs):
        labels.append(text)
        return original(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record)
    png = client.get("/prospects/share-card.png", query_string=query)
    assert png.status_code == 200
    assert png_facts in labels


def test_share_facts_omits_all_missing_parts():
    assert site._share_facts(None, "", "-", "—") == ""


@pytest.mark.parametrize(("query", "note"), [
    ("pool=hitter", "Ranks count within this filtered list."),
    ("", "Ranks shown are from the full board."),
])
def test_svg_share_footer_says_how_its_ranks_are_counted(client, query, note):
    svg = client.get("/prospects/share-card.svg?limit=20&" + query).get_data(as_text=True)
    assert note in svg


@pytest.mark.parametrize(("query", "note"), [
    ("pool=hitter", "Ranked among hitters."),
    ("state=ranked", "Ranks are overall ranks."),
    ("", None),
])
def test_top_ten_svg_says_how_filtered_ranks_are_counted(client, query, note):
    svg = client.get("/prospects/share-card.svg?limit=10&" + query).get_data(as_text=True)
    assert "Ranked within this listing" not in svg
    assert (note in svg) if note else ("Ranked among" not in svg and "overall ranks" not in svg)


@pytest.mark.parametrize("limit", [10, 20])
def test_share_svg_of_unranked_players_makes_no_claim_about_ranks(client, limit, monkeypatch):
    monkeypatch.setitem(site.app.config, "SCOUT_DEBUTED_IDS", lambda: set())
    svg = client.get(f"/prospects/share-card.svg?limit={limit}&state=signed_unranked&callups=undebuted").get_data(as_text=True)
    assert "Example Draftee" in svg
    assert "Ranked among" not in svg and "filtered list" not in svg and "full board" not in svg


def test_club_guide_preview_and_downloads_use_the_same_edition(client, monkeypatch):
    from xml.etree import ElementTree

    edition = site.app.extensions["public_scout"]
    players = [dict(edition.board["players"][0], mlbam_id=100 + n, name=f"Prospect {n}",
                    clean_rank=n * 3, grade=71.25 - n, p_established=.89, p_regular=.70,
                    p_star=round(.5475 - .03 * n, 4),
                    forecast_source="pick, age and school type" if n == 2 else "clean")
               for n in range(1, 11)]
    edition.board["players"] = players
    edition.by_id = {row["mlbam_id"]: row for row in players}
    sources = {(str(row["mlbam_id"]), "hitter"): SimpleNamespace(team="MIA", positions=("SS",), level="AA")
               for row in players}
    monkeypatch.setitem(site.app.config, "SCOUT_FACT_SOURCES", lambda: (sources, {}))
    monkeypatch.setattr(site, "_prospect_publication_status", lambda: "qualified")
    query = "?limit=10&org=MIA&rank_by=default&format=5x5"
    path = "/prospects/share-card"
    preview = client.get(path + query).get_data(as_text=True)
    assert "Miami Marlins Top 10 prospects" in preview
    assert "Prospect 10 61.25" in preview
    assert "Rookie Ball" in preview and "Draft-year grades" in preview
    assert "org=MIA" in preview
    for ext in ("svg", "png"):
        response = client.get(f"{path}.{ext}{query}")
        assert response.status_code == 200
        assert f"valucast-2027-mia-top-10-prospects-scout.{ext}" in response.headers["Content-Disposition"]
        if ext == "svg":
            canvas = ElementTree.fromstring(response.data)
            assert canvas.find("{*}g/{*}text[@class='grade']").text == "70.25"
            assert canvas.find("{*}g/{*}text[@class='level']").text == "Double-A"
            first, second = canvas.findall("{*}g")[:2]
            assert first.find("{*}text[@class='part-time']").text == "89%"
            assert first.find("{*}text[@class='full-time']").text == "70%"
            assert first.find("{*}text[@class='impact']").text == "52%"
            assert first.find("{*}text[@class='draft-year']") is None
            assert second.find("{*}text[@class='draft-year']").text.endswith("Draft-year grade")
        else:
            assert Image.open(BytesIO(response.data)).size == (1080, 1350)
    players[-1].update(p_star=.004, grade=53.13)
    assert "&lt;1%" in client.get(path + ".svg" + query).text
    missing = players[-1].pop("p_star")
    assert "Miami Marlins Top 10 prospects" not in client.get(path + query).get_data(as_text=True)
    players[-1]["p_star"] = missing
    assert "Miami Marlins Top 10 prospects" not in client.get(path + query + "&q=Prospect").get_data(as_text=True)
    monkeypatch.setattr(site, "_prospect_publication_status", lambda: "preliminary")
    assert "Miami Marlins Top 10 prospects" not in client.get(path + query).get_data(as_text=True)


@pytest.mark.parametrize("limit", [10, 20, 50, 100])
def test_positioning_only_for_scout_order(priced_client, drawn_text, limit):
    for order in ("default", "fantasy"):
        route = f"/prospects/share-card.{{}}?limit={limit}&rank_by={order}"
        svg = priced_client.get(route.format("svg"))
        assert svg.status_code == 200
        assert (POSITIONING in svg.text) == (order == "default")
        drawn_text.clear()
        png = priced_client.get(route.format("png"))
        assert png.status_code == 200
        assert (POSITIONING in [text for _, text, _ in drawn_text]) == (order == "default")
