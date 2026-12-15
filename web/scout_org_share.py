"""Stacked organization Top 10. Only the artwork is static, never the leaderboard."""
import io
import json
from base64 import b64encode
from dataclasses import dataclass
from functools import lru_cache
from html import escape
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from web.mlb_images import TEAM_NAMES

ART = Path(__file__).with_name("scout_art")
FONTS = ART.parents[1] / "static" / "fonts"
LEVELS = {"AAA": "Triple-A", "AA": "Double-A", "A+": "High-A", "A": "Single-A"}
MINT, CREAM, MUTED = "#74e6c1", "#fff9ec", "#d0dfdd"


def eligible(filters, limit, rows):
    """Only a complete, unqualified club list can carry the illustrated title."""
    org = filters.get("org")
    return (
        limit == len(rows) == 10 and org in TEAM_NAMES and filters["rank_by"] == "default"
        and not any(value for key, value in filters.items() if key not in {"org", "rank_by"})
        and all(r.team == org and r.share_rank == n and r.scout_grade is not None
                for n, r in enumerate(rows, 1))
    )


@lru_cache(maxsize=1)
def _profile_positions():
    # MLB public player profiles, 2026-12-15. Fill gaps only, keyed by MLBAM ID.
    return json.loads((ART / "profile_positions.json").read_bytes())


def position(row, throws):
    pos = row.positions[0]
    fallback = _profile_positions().get(str(row.id))
    if pos in {"P", "RP", "SP"}:
        if throws in {"L", "R", "S"}:
            return f"{throws}HP"
        return fallback if fallback in {"LHP", "RHP", "SHP"} else pos
    if pos == "—" and fallback and not fallback.endswith("HP"):
        return fallback
    return pos


def level(row, pick):
    if row.level == "—" and pick:
        year, number, _ = pick
        return f"{year} pick No. {number.lstrip('#')}"
    return LEVELS.get(row.level, row.level)


@lru_cache(maxsize=32)
def _font(size, weight, width):
    if not weight:
        return ImageFont.truetype(str(ART / "Anton.ttf"), size, layout_engine=ImageFont.Layout.BASIC)
    font = ImageFont.truetype(str(FONTS / "Archivo[wdth,wght].ttf"), size, layout_engine=ImageFont.Layout.BASIC)
    font.set_variation_by_axes([weight, width])
    return font


@dataclass(frozen=True)
class Label:
    kind: str
    text: str
    x: int
    y: int
    size: int
    weight: int
    fill: str
    width: int = 100
    anchor: str = "l"
    spacing: int = 0

    @property
    def font(self):
        return _font(self.size, self.weight, self.width)

    def draw(self, draw):
        if self.spacing:
            x = self.x
            for char in self.text:
                draw.text((x, self.y), char, font=self.font, fill=self.fill, anchor="ls")
                x += self.font.getlength(char) + self.spacing
        else:
            draw.text((self.x, self.y), self.text, font=self.font, fill=self.fill, anchor=self.anchor + "s")

    def svg(self):
        anchor = {"l": "start", "r": "end", "m": "middle"}[self.anchor]
        style = (f"font-family:Archivo;font-variation-settings:'wdth' {self.width},'wght' {self.weight}"
                 if self.weight else "font-family:Anton")
        return (f'<text class="{self.kind}" x="{self.x}" y="{self.y}" text-anchor="{anchor}" '
                f'fill="{self.fill}" font-size="{self.size}" letter-spacing="{self.spacing}" '
                f'style="{style}">{escape(self.text)}</text>')


def _fit_name(text):
    for size in range(44, 27, -2):
        font = _font(size, 740, 82)
        if font.getlength(text) <= 680:
            return text, size
    while text and font.getlength(text + "…") > 680:
        text = text[:-1]
    return text + "…", size


def _row_labels(row):
    top = 333 + (row.share_rank - 1) * 91
    first = row.share_rank == 1
    name, size = _fit_name(row.name)
    pos = Label("position", row.guide_position, 145, top + 78, 31, 800, MINT)
    divider = 158 + round(pos.font.getlength(pos.text))
    return (
        Label("rank", str(row.share_rank), 79, top + 64, 44, 0, "#0b1a20" if first else MINT, anchor="m"),
        Label("name", name, 145, top + 42, size, 740, CREAM, width=82),
        pos,
        Label("level", row.guide_level, divider + 15, top + 78, 31, 560, "#cadad9"),
        Label("grade", f"{row.scout_grade:.2f}", 1034, top + 61, 48, 780, MINT if first else CREAM, anchor="r"),
    ), (divider, top + 52, divider + 1, top + 82)


@dataclass(frozen=True)
class Guide:
    org: str
    date: str
    start: int
    end: int

    @property
    def title(self):
        return f"{TEAM_NAMES[self.org]} Top 10 prospects"

    @property
    def filename(self):
        return f"valucast-{self.start}-{self.org.lower()}-top-10-prospects-scout"

    def labels(self):
        return (
            Label("season", f"{self.start} PROSPECT GUIDE", 300, 49, 21, 650, "#b4c7ca", spacing=3),
            Label("definition", "The grade averages the odds of three MLB", 46, 1289, 29, 500, MUTED),
            Label("window", f"milestones in {self.start}–{self.end % 100:02d}.", 46, 1324, 29, 500, MUTED),
            Label("site", "valucast.app", 1034, 1292, 31, 780, MINT, anchor="r"),
            Label("date", self.date, 1034, 1323, 24, 500, MUTED, anchor="r"),
        )

    def backgrounds(self):
        if self.org not in TEAM_NAMES:
            raise ValueError("Unknown organization")
        return ((ART / f"{self.org}.png", 0, 279), (ART / "list.png", 279, 1071))

    def png(self, rows):
        image = Image.new("RGB", (1080, 1350))
        for path, y, _ in self.backgrounds():
            with Image.open(path) as layer:
                image.paste(layer, (0, y))
        draw = ImageDraw.Draw(image)
        for label in self.labels():
            label.draw(draw)
        for row in rows:
            labels, divider = _row_labels(row)
            draw.rectangle(divider, fill="#536569")
            for label in labels:
                label.draw(draw)
        output = io.BytesIO()
        image.save(output, format="PNG")
        return output.getvalue()

    def svg(self, rows):
        def encoded(path):
            return b64encode(path.read_bytes()).decode("ascii")

        archivo = encoded(FONTS / "Archivo[wdth,wght].woff2")
        anton = encoded(ART / "Anton.ttf")
        parts = [
            '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
            'width="1080" height="1350" viewBox="0 0 1080 1350" role="img">',
            f'<title>{escape(self.title)}</title>',
            '<desc>VC Scout grade out of 100. Includes players with MLB experience.</desc>',
            '<style>@font-face{font-family:Archivo;src:url(data:font/woff2;base64,' + archivo + ')}'
            '@font-face{font-family:Anton;src:url(data:font/ttf;base64,' + anton + ')}</style>',
        ]
        for path, y, height in self.backgrounds():
            parts.append(f'<image y="{y}" width="1080" height="{height}" '
                         f'xlink:href="data:image/png;base64,{encoded(path)}"/>')
        parts.extend(label.svg() for label in self.labels())
        for row in rows:
            labels, (x, y, _, _) = _row_labels(row)
            parts.append(f'<g class="scout-row"><title>{escape(row.name)}</title>'
                         f'<rect x="{x}" y="{y}" width="2" height="31" fill="#536569"/>')
            parts.extend(label.svg() for label in labels)
            parts.append('</g>')
        return "".join(parts) + "</svg>"
