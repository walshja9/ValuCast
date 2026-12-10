from base64 import b64decode
import re
from types import SimpleNamespace
from xml.etree import ElementTree

from PIL import Image, ImageDraw, ImageFont
import pytest

import app


@pytest.mark.parametrize("family,size,weight,width,sample", [
    ("body", 20, 600, 100, "Jesús Peña #3,194"),
    ("display", 110, 700, 66, "Jesús Peña 11.11"),
    ("wordmark", 38, 800, 70, "VALUCAST"),
])
def test_graphic_family_uses_expected_face_and_axes(family, size, weight, width, sample):
    path = {"body": "PublicSans-Graphics.ttf", "display": "BricolageGrotesque-Graphics.ttf",
            "wordmark": "Archivo[wdth,wght].ttf"}[family]
    font = app._graphic_font(size, bold=True, width=width, family=family)
    expected = ImageFont.truetype(str(app._GRAPHIC_FONT_DIR / path), size, layout_engine=ImageFont.Layout.BASIC)
    axes = {"body": [weight], "display": [96, weight, 75], "wordmark": [weight, width]}[family]
    expected.set_variation_by_axes(axes)
    assert bytes(font.getmask(sample)) == bytes(expected.getmask(sample))


@pytest.mark.parametrize("family,size,width", [("body", 20, 100), ("display", 110, 66)])
def test_graphic_data_faces_use_tabular_digits_for_prices_and_ranks(family, size, width):
    font = app._graphic_font(size, bold=True, width=width, family=family)
    for digit in "0123456789":
        assert font.getlength(f"{digit}{digit}.{digit}{digit}") == font.getlength("88.88")
        assert font.getlength(f"#{digit},{digit}{digit}{digit}") == font.getlength("#8,888")


def test_font_loader_uses_axis_names_for_order_and_limits(monkeypatch):
    class Font:
        def get_variation_axes(self):
            return [dict(name=b"Width", minimum=75, default=100, maximum=100),
                    dict(name=b"Weight", minimum=200, default=800, maximum=800),
                    dict(name=b"Optical size", minimum=12, default=96, maximum=96)]

        def set_variation_by_axes(self, values):
            self.values = values

    with monkeypatch.context() as m:
        m.setattr(ImageFont, "truetype", lambda *args, **kwargs: Font())
        app._graphic_font.cache_clear()
        assert app._graphic_font(10, width=65, bold=True, family="display").values == [75, 700, 12]
    app._graphic_font.cache_clear()


@pytest.mark.parametrize("limit", [10, 20, 50, 100])
def test_svg_embeds_each_registered_family_and_keeps_rank_value_and_name(monkeypatch, limit):
    monkeypatch.setattr(app, "dd_store", SimpleNamespace(generated_at="2026-12-09"))
    monkeypatch.setattr(app, "_prospect_publication_status", lambda: "ready")
    row = SimpleNamespace(id="demo", name="Jesús Peña", share_rank=12, value=18.25,
                          positions=["SS"], team="ZZ", age=20, level="AA", status="prospect")
    svg = app._prospect_graphic_svg([row], limit=limit)
    root = ElementTree.fromstring(svg)
    tags = {e.text: e for e in root.findall(".//{*}text")}
    title = f"Top {limit} Prospects"
    assert {"J. Peña" if limit == 100 else "Jesús Peña", "#12", "ValuCast", title} <= tags.keys()
    if limit >= 50:
        assert "18.2" in tags
    assert "Public Sans" in root.get("font-family")
    assert "Bricolage Grotesque" in tags[title].get("font-family", "")
    assert "Bricolage Grotesque" in tags["ValuCast"].get("font-family", "")
    assert tags["ValuCast"].get("font-weight") == "700"
    mark = root.find(".//{*}svg[@aria-label='ValuCast mark']")
    assert mark is not None
    reference = ElementTree.parse(app._GRAPHIC_FONT_DIR.parent / "brand" / "stitched-v-48.svg")
    assert [p.attrib for p in mark.findall(".//{*}path")] == [
        p.attrib for p in reference.findall(".//{*}path")
    ]
    assert mark.find("{*}g").get("stroke") == "#C8323A"
    assert "#0a1220" not in svg
    style = root.find(".//{*}style").text
    files = [(app._GRAPHIC_FONT_DIR / filename).read_bytes() for filename in
             ("PublicSans.woff2", "BricolageGrotesque.woff2")]
    embedded = [b64decode(s, validate=True) for s in re.findall(r"base64,([A-Za-z0-9+/=]+)", style)]
    assert len(embedded) == len(files) and set(embedded) == set(files)
    assert "tabular-nums" in svg


@pytest.mark.parametrize("board", ["Dynasty", "Redraft"])
def test_svg_board_source_and_empty_state_identify_the_right_board(board):
    graphic = ElementTree.fromstring(app._prospect_graphic_svg([], limit=20, noun=board))
    lines = [node.text for node in graphic.findall(".//{*}text")]
    assert f"{board} board" in lines
    assert any(f"Filtered from the current {board} board | Updated " in s for s in lines)
    assert any(f"Generated from the {board} tab filters." in s for s in lines)
    assert "No players found for this filter." in lines
    assert not any("prospect" in s.lower() for s in lines)


@pytest.mark.parametrize("end,token,signed,triangle", [
    (12, "up", "+2.0", ((560, 145), (565, 136), (570, 145))),
    (8, "clay", "−2.0", ((560, 136), (565, 145), (570, 136))),
    (10, "muted", "0.0", None),
])
def test_png_value_history_curve_and_label_share_movement_style(end, token, signed, triangle):
    from unittest.mock import patch

    image = Image.new("RGB", (1080, 245), app._GRAPHIC_PALETTE["bg"])
    draw = ImageDraw.Draw(image)
    color = app._GRAPHIC_PALETTE[token]
    with patch.object(draw, "text", wraps=draw.text) as text, patch.object(draw, "polygon", wraps=draw.polygon) as glyph:
        with patch.object(app, "_aa_strokes", wraps=app._aa_strokes) as curve:
            app._graphic_header(image, draw, headline="Demo", subtitle="Demo",
                                value_history=[("2026-12-01", 10), ("2026-12-08", end)])
    assert curve.call_args.args[2][0][0] == color
    caption = next(call for call in text.call_args_list if call.args[1].startswith("VALUE  "))
    assert caption.args[1] == f"VALUE  {signed} over 7d"
    assert caption.kwargs["fill"] == color
    if triangle:
        glyph.assert_called_once_with(triangle, fill=color)
    else:
        glyph.assert_not_called()


def test_png_header_draws_the_stitched_mark_and_bricolage_wordmark():
    image = Image.new("RGB", (1080, 245), app._GRAPHIC_PALETTE["bg"])
    expected = image.copy()
    app._graphic_header(image, ImageDraw.Draw(image), headline="Demo", subtitle="Demo", decorative_curve=False)
    wordmark = ImageFont.truetype(str(app._GRAPHIC_FONT_DIR / "BricolageGrotesque-Graphics.ttf"), 44,
                                  layout_engine=ImageFont.Layout.BASIC)
    wordmark.set_variation_by_axes([44, 700, 100])
    ImageDraw.Draw(expected).text((112, 54), "ValuCast", anchor="lm", font=wordmark, fill=app._GRAPHIC_PALETTE["text"])
    crop = (112, 26, 400, 82)
    assert image.crop(crop).tobytes() == expected.crop(crop).tobytes()
    with Image.open(app._GRAPHIC_FONT_DIR.parent / "brand/stitched-v-48.png") as master:
        mark = master.resize((56, 56), Image.Resampling.LANCZOS)
    expected.paste(mark, (48, 26), mark)
    assert image.crop((48, 26, 104, 82)).tobytes() == expected.crop((48, 26, 104, 82)).tobytes()


def test_top20_badges_fit_inside_each_encoded_grid_cell():
    from io import BytesIO

    rows = [
        SimpleNamespace(id=str(i), share_rank=i, name=f"Player {i}", positions=["SP"],
                        team="ZZ", age=None, level="MLB", value=90-i, eta=None)
        for i in range(1, 9)
    ]
    png = app._prospect_graphic_png(rows, limit=20, noun="Redraft", as_of="2026-12-08")
    with Image.open(BytesIO(png)) as image:
        for x in (48, 376, 704):
            # The first grid row covers ranks 6 to 8. Inspect the returned
            # pixels after each neighboring cell has been painted.
            box = (x + 150, 574, x + 328 - 8, 608)
            actual = image.crop(box)
            expected = Image.new("RGB", actual.size, app._GRAPHIC_PALETTE["card_2"])
            ImageDraw.Draw(expected).text(
                (328 - 14 - 150, 4), "BOARD RANK", anchor="ra",
                font=app._graphic_font(14, bold=True), fill=app._GRAPHIC_PALETTE["muted"],
            )
            assert actual.tobytes() == expected.tobytes()
