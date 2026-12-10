from io import BytesIO
from hashlib import sha256
import runpy
from unittest.mock import patch

from PIL import Image, ImageChops, ImageDraw, ImageStat

from scripts import build_og_card


def test_importing_preview_generator_leaves_the_default_asset_untouched():
    with patch.object(Image.Image, "save", side_effect=AssertionError("Unexpected write on import")):
        runpy.run_path(str(build_og_card.ROOT / "scripts/build_og_card.py"))


def test_link_preview_rebuilds_the_served_image_offline(tmp_path):
    path = tmp_path / "preview.png"
    rendered_text = []
    draw_text = ImageDraw.ImageDraw.text

    def capture(draw, xy, text, *args, **kwargs):
        rendered_text.append(text)
        bounds = draw.textbbox(xy, text, font=kwargs["font"], anchor=kwargs["anchor"])
        if xy[0] >= 700:
            assert 716 <= bounds[0] < bounds[2] <= 1094, (text, bounds)
        else:
            assert 74 <= bounds[0] < bounds[2] <= 650, (text, bounds)
        return draw_text(draw, xy, text, *args, **kwargs)

    with patch("socket.socket.connect", side_effect=AssertionError("Unexpected network request")):
        with patch.object(ImageDraw.ImageDraw, "text", capture):
            assert build_og_card.build_og_card(path) == path

    assert path.stat().st_size < 300_000
    assert "Read between the baselines" in " ".join(rendered_text)
    assert "Fantasy baseball values, projections and prospect grades." in " ".join(rendered_text)
    for literal in ("ValuCast", "Kade Anderson", "VC Scout rank", "#1", "Grade", "87.01", "/ 100", "valucast.app"):
        assert literal in rendered_text
    with Image.open(path) as image:
        assert image.size == (1200, 630)
        assert image.getpixel((0, 0)) == (30, 107, 74)
        lockup = image.crop((70, 65, 145, 140))
        colors = {color for _, color in lockup.getcolors(6000)}
        assert (255, 255, 255) in colors  # White baseball
        assert (200, 50, 58) in colors  # Red stitched V
        with Image.open(build_og_card.ASSETS / "og-card.png") as packaged:
            # FreeType can rasterize text edges differently on different systems.
            assert max(ImageStat.Stat(ImageChops.difference(image, packaged)).mean) < 0.85


def test_site_social_metadata_serves_the_new_link_preview():
    from bs4 import BeautifulSoup
    from app import app

    client = app.test_client()
    image_path = "/static/og-card.png"
    image_digest = sha256((build_og_card.ASSETS / "og-card.png").read_bytes()).hexdigest()[:12]
    versioned_path = f"{image_path}?v={image_digest}"
    for path in ("/redraft", "/dynasty", "/prospects", "/methodology"):
        page = client.get(path + "?league=1", follow_redirects=True)
        assert page.status_code == 200
        metadata = BeautifulSoup(page.data, "html.parser")
        expected_title = metadata.title.get_text(strip=True)
        assert metadata.select_one('meta[property="og:title"]')["content"] == expected_title
        assert metadata.select_one('meta[name="twitter:title"]')["content"] == expected_title
        assert metadata.select_one('meta[property="og:url"]')["content"] == "https://valucast.app" + page.request.path
        for selector in ('meta[property="og:image"]', 'meta[name="twitter:image"]'):
            assert metadata.select_one(selector)["content"] == "https://valucast.app" + versioned_path
    response = client.get(versioned_path)
    assert response.status_code == 200 and response.mimetype == "image/png"
    with Image.open(BytesIO(response.data)) as served:
        assert served.size == (1200, 630) and served.getpixel((0, 0)) == (30, 107, 74)
