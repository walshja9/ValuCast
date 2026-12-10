"""Build the 1200 × 630 link preview offline: python scripts/build_og_card.py."""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "static"
FIELD, CHALK, INK = "#1E6B4A", "#FBFAF6", "#1A2426"
MUTED, LINE, TRACK = "#546064", "#E2DFD3", "#C2D1C7"

TAGLINE = ("Read between", "the baselines")


def brand_font(size, *, display=False, weight=400):
    stem = "BricolageGrotesque" if display else "PublicSans"
    # Match the approved lettering even when Pillow has optional RAQM shaping.
    font = ImageFont.truetype(str(ASSETS / "fonts" / f"{stem}-Graphics.ttf"), size,
                              layout_engine=ImageFont.Layout.BASIC)
    font.set_variation_by_axes([size, weight, 100] if display else [weight])
    return font


def build_og_card(out: Path = ASSETS / "og-card.png") -> Path:
    image = Image.new("RGB", (1200, 630), FIELD)
    draw = ImageDraw.Draw(image)
    with Image.open(ASSETS / "brand/app-icons/icon-192.png") as icon:
        mark = icon.resize((80, 80), Image.Resampling.LANCZOS)
    image.paste(mark, (67, 65), mark)
    draw.text((151, 105), "ValuCast", anchor="lm", font=brand_font(56, display=True, weight=700), fill=CHALK)

    headline = brand_font(64, display=True, weight=700)
    for row, line in enumerate(TAGLINE):
        draw.text((80, 211 + row * 68), line, anchor="lt", font=headline, fill=CHALK)
    body = brand_font(36)
    draw.text((80, 361), "Fantasy baseball values,", anchor="lt", font=body, fill=CHALK)
    draw.text((80, 405), "projections and prospect grades.", anchor="lt", font=body, fill=CHALK)
    draw.text((80, 519), "valucast.app", anchor="lt", font=brand_font(32, weight=600), fill=CHALK)

    # The approved 2026 Scout example is fixed so rebuilding the brand art never reads player data.
    grade = 87.01
    draw.rounded_rectangle((690, 126, 1119, 504), radius=16, fill=CHALK)
    draw.text((718, 163), "Kade Anderson", anchor="lt", font=brand_font(40, display=True, weight=700), fill=INK)
    draw.text((718, 220), "P · SEA · AA · 2026 board", anchor="lt", font=brand_font(26, weight=500), fill=MUTED)
    draw.line((718, 281, 1091, 281), fill=LINE)
    label = brand_font(22, weight=600)
    draw.text((718, 311), "VC Scout rank", anchor="lt", font=label, fill=MUTED)
    draw.text((882, 311), "Grade", anchor="lt", font=label, fill=MUTED)
    value = brand_font(56, display=True, weight=700)
    draw.text((718, 409), "#1", anchor="ls", font=value, fill=INK)
    grade_text = f"{grade:.2f}"
    draw.text((882, 409), grade_text, anchor="ls", font=value, fill=INK)
    draw.text((890 + draw.textlength(grade_text, font=value), 409), "/ 100", anchor="ls",
              font=brand_font(20, weight=500), fill=MUTED)

    end = 718 + round(374 * grade / 100)
    draw.rounded_rectangle((718, 455, 1091, 468), radius=7, fill=TRACK)
    draw.rounded_rectangle((718, 455, end, 468), radius=7, fill=FIELD)
    with Image.open(ASSETS / "brand/grade-ball-32.png") as ball:
        image.paste(ball, (end - 16, 446), ball)
    image.save(out, format="PNG", optimize=True)
    return out


if __name__ == "__main__":
    print(build_og_card())
