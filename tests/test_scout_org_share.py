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
                            guide_position="LHP", guide_level="Double-A") for i in range(1, 11)]


def test_all_clubs_have_different_headers_and_the_same_empty_list():
    assert len(TEAM_NAMES) == 30
    headers = set()
    for org in TEAM_NAMES:
        guide = share.Guide(org, "Mar 1, 2028", 2028, 2033)
        for path, _, height in guide.backgrounds():
            with Image.open(path) as layer:
                assert layer.size == (1080, height)
                layer.verify()
            if height == 279:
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
