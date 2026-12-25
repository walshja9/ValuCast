"""Display-only Scout grade bands on full pages and HTMX results."""
from bs4 import BeautifulSoup
import pytest
from test_scout_list_restore import list_client

from web.scout_grade_display import board_dividers


def test_ranges_use_displayed_hundredths_and_keep_the_floor():
    grades = [100, 80, 79.99, 60, 59.99, 40, 39.99, 20, 19.99, 10, 9.99, 5, 4.99, 0]
    rows = [dict(mlbam_id=i, clean_rank=i + 1, grade=g) for i, g in enumerate(grades)]
    headings = board_dividers(rows, {"rank_by": "default"}, {})
    assert list(headings) == list(range(0, 14, 2))
    assert [h for h, _ in headings.values()] == [
        "Grade 80–100", "Grade 60–79.99", "Grade 40–59.99", "Grade 20–39.99",
        "Grade 10–19.99", "Grade 5–9.99", "Grade under 5",
    ]


@pytest.mark.parametrize("partial", [False, True])
def test_board_range_headers_do_not_renumber_or_leak_to_fantasy(list_client, partial):
    headers = {"HX-Target": "rankings-container", "HX-Request": "true"} if partial else {}
    edition = list_client.application.extensions["scout_rehearsal"].get()
    edition.by_id[11]["grade"] = 70.704
    edition.by_id[12]["grade"] = 60.704

    def page(query):
        return BeautifulSoup(list_client.get("/?" + query, headers=headers).data, "html.parser")

    board = page("")
    assert [h.text for h in board.select(".grade-range")] == ["Grade 60–79.99", "Ungraded"]
    club = page("org=BOS")
    assert [e.text for e in club.select(".grade-range span")] == ["#1 to #2 · 10.00 pts"]
    assert [e.text for e in club.select(".grade-number")] == ["70.70", "60.70"]
    assert [e["data-scout-rank"] for e in club.select("li[data-mlbam-id]")] == ["44", "76"]
    assert not page("org=BOS&q=Player").select(".grade-range span")
    assert not page("org=BOS&rank_by=fantasy").select(".grade-range")
    assert not page("org=BOS&q=nobody").select(".grade-range")
    assert not page("state=signed_unranked").select(".grade-range")
    edition.by_id[12]["grade"] = 60.71
    assert len(page("org=BOS").select(".grade-range")) == 1
    edition.by_id[12]["grade"] = 59.999
    assert [h.contents[0].strip() for h in page("org=BOS").select(".grade-range")] == [
        "Grade 60–79.99", "Grade gap"]


def test_club_drop_and_range_continue_across_pages(list_client, monkeypatch):
    monkeypatch.setattr("web.scout_rehearsal_views.PAGE_SIZE", 1)
    edition = list_client.application.extensions["scout_rehearsal"].get()
    edition.by_id[11]["grade"] = 70
    page = BeautifulSoup(list_client.get("/?org=BOS&page=2").data, "html.parser")
    assert page.select_one(".grade-range").text == "Grade 60–79.99 #1 to #2 · 10.00 pts"
    last = BeautifulSoup(list_client.get("/?page=3").data, "html.parser")
    assert last.select_one(".grade-range").text == "Ungraded"
