"""The clean Scout card shows the published snapshot aggregate for the graded role."""
from types import SimpleNamespace

from bs4 import BeautifulSoup
import pytest

import app as site


@pytest.mark.parametrize("inline", [False, True])
@pytest.mark.parametrize(("ranks", "wording"), [
    ({"a": 70, "b": 144, "c": 262}, "Outside median #144 · 3 lists"),
    ({"a": 219}, "On 1 list · too few for a median"),
    ({}, "Outside comparison unavailable in this snapshot"),
    (None, "Outside comparison unavailable in this snapshot"),
])
def test_rank_tile_and_methodology(monkeypatch, ranks, wording, inline):
    edition = site.app.extensions["public_scout"]
    player = next(r["mlbam_id"] for r in edition.board["players"] if r["forecast_role"] == "hitter")
    matched = {} if ranks is None else {(str(player), "hitter"): SimpleNamespace(role="hitter", public_source_ranks=ranks)}
    original = site._dynasty_snapshot_identity_index
    monkeypatch.setattr(site, "_dynasty_snapshot_identity_index", lambda store=None: (
        matched if store is site.public_snapshot_store else original(store)
    ))
    client = site.app.test_client()
    response = client.get(f"/scout/players/{player}", headers={"HX-Request": "true"} if inline else {})
    assert response.status_code == 200
    page = BeautifulSoup(response.data, "html.parser")
    block = page.select_one(".rank-tile .outside-median")
    assert block is not None and wording in block.get_text(" ", strip=True)
    assert block.time["datetime"] == site.public_snapshot_store.generated_at[:10]
    link = block.find("a", string="How the outside median works")
    url, anchor = link["href"].split("#")
    glossary = BeautifulSoup(client.get(url).data, "html.parser").find(id=anchor)
    assert "outside median uses eligible ranks from at least two tracked lists" in glossary.find_next_sibling("dd").text.lower()
    if ranks is not None and len(ranks) == 1:
        assert "#" not in block.get_text()
        assert "219" not in block.get_text()


def test_exact_identity_and_role_keep_single_board_private(monkeypatch):
    single = SimpleNamespace(role="hitter", public_source_ranks={"invented": 312})
    multiple = SimpleNamespace(role="pitcher", public_source_ranks={"invented": 35, "other": 61, "third": 99})
    combined = SimpleNamespace(role="two_way", public_source_ranks=multiple.public_source_ranks)
    matched = {("10", "hitter"): single, ("10", "pitcher"): multiple, ("12", "hitter"): combined}
    monkeypatch.setattr(site, "_dynasty_snapshot_identity_index", lambda store: matched)
    assert site._scout_outside_median(10, "hitter")["count"] == 1
    assert site._scout_outside_median(10, "hitter")["rank"] is None
    assert site._scout_outside_median(10, "pitcher")["rank"] == 61
    assert site._scout_outside_median(11, "pitcher")["count"] is None
    assert site._scout_outside_median(12, "hitter")["count"] is None
