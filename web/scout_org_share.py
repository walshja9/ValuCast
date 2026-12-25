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
from web.scout_grade_display import GAP_POINTS, displayed_grade

ART = Path(__file__).with_name("scout_art")
FONTS = ART.parents[1] / "static" / "fonts"
LEVELS = {"AAA": "Triple-A", "AA": "Double-A", "A+": "High-A", "A": "Single-A"}
MINT, CREAM, MUTED = "#74e6c1", "#fff9ec", "#d0dfdd"


POSITIONING = "VC Scout · Performance-based rankings"
ROOKIE_BALL = "Find DSL, ACL and FCL players on the Rookie Ball board."
ELIGIBILITY = "Single-A or higher, plus eligible first-round picks in their draft year."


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

    @property
    def font(self):
        return _font(self.size, self.weight, self.width)

    def draw(self, draw):
        draw.text((self.x, self.y), self.text, font=self.font, fill=self.fill, anchor=self.anchor + "s")

    def svg(self):
        anchor = {"l": "start", "r": "end", "m": "middle"}[self.anchor]
        style = (f"font-family:Archivo;font-variation-settings:'wdth' {self.width},'wght' {self.weight}"
                 if self.weight else "font-family:Anton")
        return (f'<text class="{self.kind}" x="{self.x}" y="{self.y}" text-anchor="{anchor}" '
                f'fill="{self.fill}" font-size="{self.size}" '
                f'style="{style}">{escape(self.text)}</text>')


def _fit(text, size, weight, width, space):
    """Fit the label in its column. Keep the complete name in the SVG title."""
    while size > 25 and _font(size, weight, width).getlength(text) > space:
        size -= 1
    font = _font(size, weight, width)
    if font.getlength(text) > space:
        while text and font.getlength(text + "…") > space:
            text = text[:-1]
        text += "…"
    return text, size


TABLE_Y, ROW_HEIGHT = 339, 81
ODDS_COLUMNS = (("part-time", "Part-time+", 564), ("full-time", "Full-time+", 709), ("impact", "Impact", 843))
DRAFT_NOTE = "Draft-year grades use pick, age and school type."
IMPACT_NOTE = "Impact seasons count toward full-time odds."


@dataclass(frozen=True)
class _Slot:
    top: int
    height: int
    gap_height: int
    gap: str


def _layout(rows):
    """Reserve room for qualifying drops inside the existing ten-row table."""
    if len(rows) != 10 or any(row.share_rank != i for i, row in enumerate(rows, 1)):
        raise ValueError("A club guide requires ten rows numbered 1 through 10")
    grades = [displayed_grade(row.scout_grade) for row in rows]
    drops = [0] + [a - b for a, b in zip(grades, grades[1:])]
    count = sum(drop >= GAP_POINTS for drop in drops)
    divider = min(36, max(26, 160 // count)) if count else 0
    available = ROW_HEIGHT * len(rows) - divider * count
    y = TABLE_Y
    for i, drop in enumerate(drops):
        gap = drop >= GAP_POINTS
        height = round((i + 1) * available / len(rows)) - round(i * available / len(rows))
        if gap:
            y += divider
        yield _Slot(y, height, divider if gap else 0, f"{drop:.2f}" if gap else "")
        y += height


def _gap_labels(row, slot):
    top = slot.top
    if slot.gap:
        y = top - slot.gap_height // 2 + round(slot.gap_height / 4)
        size = min(25, slot.gap_height - 5)
        pair = f"BETWEEN #{row.share_rank - 1} AND #{row.share_rank}"
        yield Label("gap-ranks", pair, 40, y, size, 790, "#98ecd0", width=90)
        yield Label("grade-gap", f"{slot.gap} grade points", 1040, y, size, 600, "#fff4d8", width=90, anchor="r")


def _row_labels(row, slot):
    top, height = slot.top, slot.height
    middle = top + height // 2
    detail_y = top + height - (13 if height == ROW_HEIGHT else 8)
    detail_size = min(29, round(height * .40))
    name, size = _fit(row.name, min(39, round(height * .51)), 745, 80, 370)
    yield Label("rank", str(row.share_rank), 60, middle + 16, 36, 0, MINT, anchor="m")
    yield Label("name", name, 114, middle - (3 if height >= 70 else 5), size, 745, CREAM, width=80)
    level, sub_size = _fit(row.guide_level, detail_size, 540, 80, 123 if row.guide_draft else 285)
    pos = Label("position", row.guide_position, 114, detail_y, sub_size, 760, MINT, width=80)
    yield pos
    x = pos.x + round(pos.font.getlength(pos.text))
    yield Label("separator", "·", x + 10, pos.y, sub_size, 540, MUTED, anchor="m")
    detail = Label("level", level, x + 20, pos.y, sub_size, 540, MUTED, width=80)
    yield detail
    if row.guide_draft:
        x = detail.x + round(detail.font.getlength(level))
        text, draft_size = _fit(" · Draft-year grade", detail_size, 640, 80, 484 - x)
        yield Label("draft-year", text, x, pos.y, draft_size, 640, "#ffe5ac", width=80)
    for (kind, _, x), odds in zip(ODDS_COLUMNS, row.guide_odds, strict=True):
        yield Label(kind, odds, x, middle + 14, 38, 610, CREAM, width=86, anchor="m")
    yield Label("grade", f"{row.scout_grade:.2f}", 988, middle + 16, 44, 780, MINT, width=86, anchor="m")


def _panels(layout):
    """Shared rectangles for the PNG and SVG, as x, y, width, height, fill."""
    yield 0, 241, 1080, 38, "#0b1b21"
    yield 0, 279, 1080, 60, "#1b383c"
    yield 905, 279, 2, 60, "#386057"
    for index, slot in enumerate(layout):
        y = slot.top
        if slot.gap:
            yield 0, y - slot.gap_height, 1080, slot.gap_height, "#19373b"
            yield 0, y - slot.gap_height, 1080, 1, "#3d6e67"
        color = "#11252a" if index % 2 == 0 else "#0c1e23"
        yield 0, y, 1080, slot.height - 1, "#153d34" if index == 0 else color
        yield 906, y, 174, slot.height - 1, "#18473d" if index == 0 else "#16312f"
        yield 905, y, 2, slot.height, "#386057"
    yield 0, TABLE_Y, 8, layout[0].height, MINT
    yield 0, 1149, 1080, 201, "#0c1c21"
    yield 0, 1149, 1080, 3, "#55a391"
    yield 40, 1295, 1000, 1, "#3c5358"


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

    @property
    def window(self):
        return f"{self.start}–{self.end % 100:02d}"

    @property
    def definition(self):
        return f"Grades average the odds of reaching each MLB milestone at least once in {self.window}."

    def description(self, rows):
        draft = f" {DRAFT_NOTE}" if any(row.guide_draft for row in rows) else ""
        gaps = "".join(f" Grade gap between #{i - 1} and #{i}: {slot.gap} points."
                       for i, slot in enumerate(_layout(rows), 1) if slot.gap)
        return (f"Includes players with MLB experience. {self.definition} {IMPACT_NOTE} "
                f"{ELIGIBILITY} {ROOKIE_BALL}{draft}{gaps}")

    def labels(self, rows):
        draft = any(row.guide_draft for row in rows)
        yield Label("season", f"VC SCOUT / {self.window}", 300, 47, 28, 780, MINT)
        yield Label("positioning", "Performance-based rankings · Includes players with MLB experience",
                    47, 268, 30, 500, "#e3eeed", width=82)
        for text, x, anchor in (("#", 60, "m"), ("Player", 114, "l")):
            yield Label("heading", text, x, 320, 30, 730, "#b8d8d8", width=76, anchor=anchor)
        for _, text, x in ODDS_COLUMNS:
            yield Label("heading", text, x, 320, 30, 730, "#b8d8d8", width=76, anchor="m")
        yield Label("heading", "Grade / 100", 988, 320, 30, 775, MINT, width=76, anchor="m")
        definition, size = _fit(self.definition, 32, 500, 78, 990)
        yield Label("definition", definition, 40, 1195, size, 500, MUTED, width=78)
        yield Label("eligibility", ELIGIBILITY, 40, 1235, 32, 500, MUTED, width=82)
        yield Label("rookie-ball", ROOKIE_BALL, 40, 1275, 32, 740, MINT, width=82)
        yield Label("site", "valucast.app", 40, 1330, 31, 750, CREAM, width=82)
        yield Label("note", DRAFT_NOTE if draft else IMPACT_NOTE, 540, 1328, 28, 500,
                    "#ffe5ac" if draft else MUTED, width=82, anchor="m")
        yield Label("date", self.date, 1040, 1328, 28, 500, MUTED, width=82, anchor="r")

    def header(self):
        if self.org not in TEAM_NAMES:
            raise ValueError("Unknown organization")
        return ART / f"{self.org}.png"

    def png(self, rows):
        image = Image.new("RGB", (1080, 1350), "#294044")
        with Image.open(self.header()) as layer:
            image.paste(layer, (0, 0))
        draw = ImageDraw.Draw(image)
        layout = list(_layout(rows))
        for x, y, width, height, color in _panels(layout):
            draw.rectangle((x, y, x + width - 1, y + height - 1), fill=color)
        for label in self.labels(rows):
            label.draw(draw)
        for row, slot in zip(rows, layout, strict=True):
            for label in _gap_labels(row, slot):
                label.draw(draw)
            for label in _row_labels(row, slot):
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
            f'<desc>{escape(POSITIONING)}. VC Scout grade out of 100. {escape(self.description(rows))}</desc>',
            '<style>@font-face{font-family:Archivo;src:url(data:font/woff2;base64,' + archivo + ')}'
            '@font-face{font-family:Anton;src:url(data:font/ttf;base64,' + anton + ')}</style>',
            '<rect width="1080" height="1350" fill="#294044"/>',
            f'<image width="1080" height="279" xlink:href="data:image/png;base64,{encoded(self.header())}"/>',
        ]
        layout = list(_layout(rows))
        for x, y, width, height, color in _panels(layout):
            parts.append(f'<rect x="{x}" y="{y}" width="{width}" height="{height}" fill="{color}"/>')
        parts.extend(label.svg() for label in self.labels(rows))
        for row, slot in zip(rows, layout, strict=True):
            parts.extend(label.svg() for label in _gap_labels(row, slot))
            parts.append(f'<g class="scout-row"><title>{escape(row.name)}</title>')
            parts.extend(label.svg() for label in _row_labels(row, slot))
            parts.append('</g>')
        return "".join(parts) + "</svg>"
