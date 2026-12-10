"""Rebuild the X header, its 2172px source and the Discord banner offline.

Run from the project root with python -m scripts.build_social_headers.
"""
from pathlib import Path

from PIL import Image, ImageDraw

from .build_og_card import ASSETS, CHALK, FIELD, INK, MUTED, brand_font


def _header(size, *, mark_size, word_size, copy_size, gap):
    width, height = size
    image = Image.new("RGB", size, CHALK)
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, width - 1, round(height * .016) - 1), fill=FIELD)
    word = brand_font(word_size, display=True, weight=700)
    left, top, right, bottom = word.getbbox("ValuCast")
    x = round((width - mark_size - gap - (right - left)) / 2)
    middle = round(height * .37)
    # The reviewed lockup art is supplied at 192px, larger than both uses.
    with Image.open(ASSETS / "brand" / "stitched-v-48.png") as artwork:
        mark = artwork.resize((mark_size, mark_size), Image.Resampling.LANCZOS)
    image.paste(mark, (x, middle - mark_size // 2), mark)
    draw.text((x + mark_size + gap - left, middle - (top + bottom) // 2),
              "ValuCast", font=word, fill=INK)

    body = brand_font(copy_size, weight=500)
    for index, line in enumerate(("Fantasy baseball values, projections",
                                  "and prospect grades.")):
        baseline = round(height * .59 + index * copy_size * 1.22)
        draw.text((width // 2, baseline), line, font=body, anchor="ms", fill=MUTED)
    return image


def build_headers(output: Path = ASSETS / "brand") -> None:
    x_master = _header((2172, 724), mark_size=185, word_size=171, copy_size=64, gap=27)
    x_master.save(output / "valucast-header-source.png", optimize=True)
    x_master.resize((1500, 500), Image.Resampling.LANCZOS).save(
        output / "valucast-header-1500x500.png", optimize=True)
    discord = _header((1920, 1080), mark_size=176, word_size=152, copy_size=72, gap=32)
    discord.resize((960, 540), Image.Resampling.LANCZOS).save(
        output / "valucast-discord-banner-960x540.png", optimize=True)


if __name__ == "__main__":
    build_headers()
