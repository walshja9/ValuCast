"""Organization art, dynamic labels and the boundary with filtered exports."""
from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest
from PIL import Image

from web import scout_org_share as share
from web.mlb_images import TEAM_NAMES


def rows_for(org):
    return [SimpleNamespace(team=org, share_rank=i, name=f"José & Smith <{i}>", scout_grade=75 - i / 100,
                            guide_position="LHP", guide_level="Double-A",
                            guide_odds=("90%", "70%", "42%"), guide_draft=False) for i in range(1, 11)]


def test_all_clubs_have_different_headers_with_team_art():
    assert len(TEAM_NAMES) == 30
    headers = set()
    for org in TEAM_NAMES:
        guide = share.Guide(org, "Mar 1, 2028", 2028, 2033)
        path = guide.header()
        with Image.open(path) as layer:
            assert layer.size == (1080, 279)
            layer.verify()
        headers.add(sha256(path.read_bytes()).digest())
    assert len(headers) == 30


@pytest.mark.parametrize("other", [
    {"search": "Smith"}, {"rank_by": "fantasy"}, {"position": "P"}, {"callups": "undebuted"},
    {"state": "signed_unranked"}, {"role": "hitter"}, {"level": "AAA"}, {"age_max": 22},
    {"rank_min": 3}, {"draft_year": "2026"}, {"availability": "injured"}, {"rank_move": "rising"},
    {"org": "unknown"}, {"org": "../list"}, {"org": ""},
])
def test_club_art_cannot_mislabel_a_subset(other):
    rows = rows_for("BOS")
    filters = {"org": "BOS", "rank_by": "default", "search": "", "rank_max": None}
    assert share.eligible(filters, 10, rows)
    assert not share.eligible({**filters, **other}, 10, rows)


def test_requires_ten_ranked_players_from_one_team():
    filters = {"org": "SEA", "rank_by": "default"}
    rows = rows_for("SEA")
    assert not share.eligible(filters, 20, rows)
    assert not share.eligible(filters, 10, rows[:-1])
    for key, value in (("team", "MIA"), ("share_rank", 11), ("scout_grade", None)):
        rows = rows_for("SEA")
        setattr(rows[-1], key, value)
        assert not share.eligible(filters, 10, rows)


def test_no_guessed_hands_or_levels():
    row = SimpleNamespace(id=1, positions=("P",), level="—")
    assert share.position(row, "L") == "LHP"
    assert share.position(row, None) == "P"
    assert share.level(row, None) == "—"
    assert share.level(row, ("2027", "#7", "1")) == "2027 pick No. 7"
    row.level = "A+"
    assert share.level(row, ("2027", "#7", "1")) == "High-A"


@pytest.mark.parametrize("draft", [True, False])
def test_milestone_footer_and_columns_fit(draft):
    guide = share.Guide("KC", "Sep 30, 2027", 2028, 2033)
    rows = rows_for("KC")
    rows[0].guide_draft = draft
    rows[0].guide_odds = ("100%", "45%", "<1%")
    labels = {label.kind: label for label in guide.labels(rows)}
    assert labels["eligibility"].text == "Single-A or higher, plus eligible first-round picks in their draft year."
    assert "Rookie Ball" in labels["rookie-ball"].text
    assert "at least once in 2028–33" in labels["definition"].text
    assert labels["note"].text == (share.DRAFT_NOTE if draft else share.IMPACT_NOTE)
    for key in ("definition", "rookie-ball", "eligibility", "positioning"):
        label = labels[key]
        assert label.x + label.font.getlength(label.text) <= 1050
    site, note, date = (labels[k] for k in ("site", "note", "date"))
    half = note.font.getlength(note.text) / 2
    assert site.x + site.font.getlength(site.text) + 12 < note.x - half
    assert date.x - date.font.getlength(date.text) - 12 > note.x + half
    svg = ElementTree.fromstring(guide.svg(rows))
    assert share.ROOKIE_BALL in svg.find("{*}desc").text
    assert share.ELIGIBILITY in svg.find("{*}desc").text
    first = svg.find("{*}g")
    assert [first.find(f"{{*}}text[@class='{key}']").text for key in
            ("part-time", "full-time", "impact")] == ["100%", "45%", "<1%"]
    assert (first.find("{*}text[@class='draft-year']") is not None) == draft


def test_dynamic_labels_safe_svg_and_png():
    guide = share.Guide("MIA", "Mar 1, 2028", 2028, 2033)
    rows = rows_for("MIA")
    rows[-1].name = "Very Long Name " * 12
    svg = ElementTree.fromstring(guide.svg(rows))
    assert "2028–33" in "".join(svg.itertext())
    assert svg.find("{*}text[@class='date']").text == guide.date
    groups = svg.findall("{*}g[@class='scout-row']")
    assert [g.find("{*}text[@class='rank']").text for g in groups] == [str(i) for i in range(1, 11)]
    assert groups[0].find("{*}text[@class='name']").text == rows[0].name
    assert groups[0].find("{*}text[@class='grade']").text == "74.99"
    assert groups[-1].find("{*}text[@class='name']").text.endswith("…")
    assert groups[-1].find("{*}title").text == rows[-1].name
    png = guide.png(rows)
    with Image.open(BytesIO(png)) as image:
        assert image.size == (1080, 1350)
        image.verify()
    rows[0].scout_grade = 82.54
    assert guide.png(rows) != png


def test_club_gaps_use_printed_grades_in_both_images_and_description(monkeypatch):
    rows = rows_for("SEA")
    guide = share.Guide("SEA", "Dec 25, 2026", 2027, 2032)
    for row, value in zip(rows, [90.004, 80.006, 70.014, 70, 30, 29, 28, 27, 26, 25], strict=True):
        row.scout_grade = value
    svg = ElementTree.fromstring(guide.svg(rows))
    assert [t.text for t in svg.findall(".//{*}text[@class='gap-ranks']")] == [
        "BETWEEN #2 AND #3", "BETWEEN #4 AND #5"]
    assert "between #4 and #5: 40.00 points" in svg.find("{*}desc").text
    png_labels = []
    draw = share.Label.draw

    def capture(label, canvas):
        if label.kind == "grade-gap":
            png_labels.append(label.text)
        draw(label, canvas)

    monkeypatch.setattr(share.Label, "draw", capture)
    guide.png(rows)
    assert png_labels == [t.text for t in svg.findall(".//{*}text[@class='grade-gap']")] == [
        "10.00 grade points", "40.00 grade points"]
    assert "grade-gap" not in guide.svg(rows_for("SEA"))


@pytest.mark.parametrize("count", range(10))
def test_gap_layout_keeps_all_ten_rows_inside_the_table(count):
    rows = rows_for("SEA")
    for i, row in enumerate(rows):
        row.scout_grade = 100 - 10 * min(i, count)
        row.guide_draft = True
    layout = list(share._layout(rows))
    assert sum(bool(slot.gap) for slot in layout) == count
    bottom = share.TABLE_Y
    for row, slot in zip(rows, layout, strict=True):
        assert slot.top - slot.gap_height == bottom
        bottom = slot.top + slot.height
        for label in (*share._gap_labels(row, slot), *share._row_labels(row, slot)):
            left, top, right, end = label.font.getbbox(label.text, anchor=label.anchor + "s")
            assert 0 <= label.x + left < label.x + right <= 1080
            if label.kind in {"gap-ranks", "grade-gap"}:
                assert slot.top - slot.gap_height <= label.y + top < label.y + end <= slot.top
            else:
                assert slot.top <= label.y + top < label.y + end <= bottom
    assert bottom == 1149
