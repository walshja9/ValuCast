"""Outside comparisons on Scout cards use the snapshot for the graded player-role."""
from dataclasses import replace

from bs4 import BeautifulSoup
import pytest

import app as site


def published_row(role, source_ranks, *, verified=True):
    base = site.public_snapshot_store.get_all()[0]
    context = {"national_baseball_lists_verified": True} if verified else {}
    return replace(base, role=role, source_ranks=source_ranks, context=context)


def stub_snapshot_rows(monkeypatch, rows):
    original = site._dynasty_snapshot_identity_index
    monkeypatch.setattr(site, "_dynasty_snapshot_identity_index", lambda store=None: (
        rows if store is site.public_snapshot_store else original(store)
    ))


@pytest.mark.parametrize("inline", [False, True])
@pytest.mark.parametrize(("ranks", "wording", "on_both"), [
    ({"pipeline": 70, "fg_ord": 100, "hkb": 144, "sts": 220, "pl": 262}, "Outside median #144 · 5 lists", True),
    ({"pipeline": 15, "hkb": 27}, "Outside median #21 · 2 lists", False),
    ({"pipeline": 69}, "On 1 list · too few for a median", False),
    ({}, "Outside comparison unavailable in this snapshot", False),
    (None, "Outside comparison unavailable in this snapshot", False),
])
def test_comparisons_stay_with_their_respective_ranks(monkeypatch, ranks, wording, on_both, inline):
    edition = site.app.extensions["public_scout"]
    player = next(r["mlbam_id"] for r in edition.board["players"] if r["forecast_role"] == "hitter")
    matched = {} if ranks is None else {(str(player), "hitter"): published_row("hitter", ranks)}
    stub_snapshot_rows(monkeypatch, matched)
    client = site.app.test_client()
    for fmt in ("5x5", "points"):
        response = client.get(f"/scout/players/{player}?format={fmt}", headers={"HX-Request": "true"} if inline else {})
        assert response.status_code == 200
        page = BeautifulSoup(response.data, "html.parser")
        rank_tile = page.select_one(".rank-tile")
        assert rank_tile.select_one(".outside-median") is None
        assert ("On both national baseball lists we track" in rank_tile.get_text()) == on_both
        block = page.select_one('.role-price[data-price-role="hitter"] dd .outside-median')
        assert block is not None
        assert block.find_parent("dd").find_previous_sibling("dt").get_text(strip=True) == "Fantasy prospect rank"
        assert wording in block.get_text(" ", strip=True)
        assert block.time["datetime"] == site.public_snapshot_store.generated_at[:10]
        if ranks is not None and len(ranks) >= 2:
            assert "baseball, fantasy and composite lists" in block.get_text()
            assert "same across scoring formats" in block.get_text()
        if ranks is not None and len(ranks) == 1:
            assert "#" not in block.get_text()
            assert "69" not in block.get_text()
        link = block.find("a", string="How the outside median works")
        url, anchor = link["href"].split("#")
        glossary = BeautifulSoup(client.get(url).data, "html.parser").find(id=anchor)
        assert "baseball, fantasy and composite" in glossary.find_next_sibling("dd").get_text(" ", strip=True)


@pytest.mark.parametrize("other", [{"fg_ord": 0}, {"fg_ord": -1}, {"fg_ord": True}, {"fg_ord": 1.5}, {"fg_ord": 601},
                                  {"fg_org_rank": 2, "fv": 60}, {"pipeline": 101, "fg_ord": 70}])
def test_both_lists_requires_a_valid_national_slot(monkeypatch, other):
    native = published_row("pitcher", {"pipeline": 5, **other})
    stub_snapshot_rows(monkeypatch, {("10", "pitcher"): native})
    assert not site._scout_outside_median(10, "pitcher")["national_both"]


def test_legacy_snapshot_without_national_verification_omits_note(monkeypatch):
    native = published_row("pitcher", {"fg_ord": 4, "pipeline": 8}, verified=False)
    stub_snapshot_rows(monkeypatch, {("10", "pitcher"): native})
    result = site._scout_outside_median(10, "pitcher")
    assert result["rank"] == 6
    assert not result["national_both"]


def test_exact_identity_and_role_keep_single_board_private(monkeypatch):
    single = published_row("hitter", {"pipeline": 31})
    multiple = published_row("pitcher", {"pipeline": 35, "fg_ord": 61, "hkb": 99})
    combined = published_row("two_way", multiple.public_source_ranks)
    matched = {("10", "hitter"): single, ("10", "pitcher"): multiple, ("12", "hitter"): combined}
    stub_snapshot_rows(monkeypatch, matched)
    assert site._scout_outside_median(10, "hitter")["count"] == 1
    assert site._scout_outside_median(10, "hitter")["rank"] is None
    assert not site._scout_outside_median(10, "hitter")["national_both"]
    assert site._scout_outside_median(10, "pitcher")["rank"] == 61
    assert site._scout_outside_median(10, "pitcher")["national_both"]
    for pid, role in [(11, "pitcher"), (12, "hitter")]:
        result = site._scout_outside_median(pid, role)
        assert result["count"] is None
        assert not result["national_both"]


def test_two_way_card_shows_the_mixed_comparison_only_with_the_graded_role(monkeypatch):
    edition = site.app.extensions["public_scout"]
    pitchers = {r["mlbam_id"] for r in edition.prices["dynasty"] if r["role"] == "pitcher"}
    player = next(r["mlbam_id"] for r in edition.board["players"]
                  if r["forecast_role"] == "hitter" and r["mlbam_id"] in pitchers)
    stub_snapshot_rows(monkeypatch, {
        (str(player), "hitter"): published_row("hitter", {"hkb": 55, "sts": 65}),
        (str(player), "pitcher"): published_row("pitcher", {"fg_ord": 30, "pipeline": 20}),
    })
    page = BeautifulSoup(site.app.test_client().get(f"/scout/players/{player}?view_role=pitcher").data, "html.parser")
    assert len(page.select(".outside-median")) == 1
    assert "Outside median #60" in page.select_one('.role-price[data-price-role="hitter"] .outside-median').get_text()
    assert page.select_one('.role-price[data-price-role="pitcher"] .outside-median') is None
    assert page.select_one(".national-list-note") is None


def test_carried_price_keeps_comparison_without_conferring_a_scout_grade(monkeypatch):
    edition = site.app.extensions["public_scout"]
    ungraded = {r["mlbam_id"] for r in edition.board["players"] if r["clean_rank"] is None}
    player = next(r for r in edition.prices["dynasty"]
                  if r["mlbam_id"] in ungraded and r["role"] == "pitcher"
                  and r["player_type"] == "prospect" and r["prices"]["5x5"]["repriced"])
    pid = player["mlbam_id"]
    stub_snapshot_rows(monkeypatch, {
        (str(pid), "pitcher"): published_row("pitcher", {"pipeline": 12, "fg_ord": 18})
    })
    page = BeautifulSoup(site.app.test_client().get(f"/scout/players/{pid}").data, "html.parser")
    assert "Outside median #15" in page.select_one(".role-price .outside-median").get_text()
    assert page.select_one(".rank-tile")["data-scout-rank"] == ""
    assert not page.select(".national-list-note, .scout-grade-number")
