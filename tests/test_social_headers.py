from pathlib import Path

from PIL import Image, ImageChops
import pytest


BRAND = Path(__file__).resolve().parents[1] / "static" / "brand"
FILES = [
    ("valucast-header-1500x500.png", (1500, 500)),
    ("valucast-header-source.png", (2172, 724)),
    ("valucast-discord-banner-960x540.png", (960, 540)),
]


@pytest.mark.parametrize("name,size", FILES)
def test_committed_headers_leave_mobile_crops_and_profile_overlays_clear(name, size):
    with Image.open(BRAND / name) as image:
        assert image.format == "PNG" and image.mode == "RGB" and image.size == size
        w, h = size
        assert image.getpixel((0, 0)) == (30, 107, 74)
        chalk = (251, 250, 246)
        body = image.crop((0, round(h * .10), w, h))
        bounds = ImageChops.difference(body, Image.new("RGB", body.size, chalk)).getbbox()
        left, top, right, bottom = bounds
        assert .12 * w <= left < right <= .88 * w
        assert .15 * h <= top + round(h * .10) < bottom + round(h * .10) <= .82 * h
        colors = {color for _, color in image.getcolors(w * h)}
        assert {(200, 50, 58), (26, 36, 38)} <= colors
        if w / h == 3:
            scale = w / 1500
            masks = [(0, h - round(220 * scale), round(220 * scale), h),
                     (w - round(200 * scale), h - round(100 * scale), w, h)]
            for rect in masks:
                overlay = image.crop(rect)
                assert overlay.getcolors(1) == [(overlay.width * overlay.height, chalk)]


def test_offline_social_header_builder_produces_only_the_three_assets(tmp_path):
    from scripts.build_social_headers import build_headers

    build_headers(tmp_path)
    assert {f.name for f in tmp_path.iterdir()} == {name for name, _ in FILES}
    for name, size in FILES:
        with Image.open(tmp_path / name) as image:
            assert image.size == size and image.mode == "RGB"
