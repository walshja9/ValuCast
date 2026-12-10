import re

import pytest

import app as app_module
from web.public_snapshot_models import PublicSnapshotRow
from web.public_snapshot_store import PublicSnapshotStore


def player(rank, name, value, points, *, prospect=False, mlbam=None, role="pitcher"):
    kind = "prospect" if prospect else "mlb"
    mlbam = mlbam or str(rank)
    return PublicSnapshotRow.from_snapshot(dict(
        id=f"vc_{kind}_{mlbam}_{role}", name=name, player_type=kind, role=role, mlbam_id=mlbam,
        confidence=None, team=None, age=26, positions=["SP"], updated_at="2026-12-02",
        rank=rank, value=value, value_scale="0-100", value_source="fixture",
        value_by_preset={"points": points}, prospect_rank=rank if prospect else None,
    ))


@pytest.fixture
def board(monkeypatch, tmp_path):
    # The invented ID/role pairs here exercise the legacy store.
    monkeypatch.setattr(app_module, "SCOUT_MANIFEST", None)
    rows = [player(i, f"Other {i}", 80, 80) for i in range(1, 201)]
    rows.extend([
        player(201, "Starter A", 30, 12), player(202, "Starter B", 20, 38),
        player(203, "Prospect A", 18, 16, prospect=True),
        player(204, "Prospect B", 17, 10, prospect=True),
        player(205, "Alternate prospect leg", 15, 7, prospect=True, mlbam="203", role="hitter"),
        player(206, "Editorial exclusion", 10, 4, mlbam="661403"),
    ])
    store = PublicSnapshotStore(tmp_path / "empty.json")
    store._rows = rows
    store._by_id = {row.id: row for row in rows}
    store._generated_at = "synthetic-compare"
    monkeypatch.setattr(app_module, "dd_store", store)
    monkeypatch.setattr(app_module, "_ineligible_mlbam_ids", lambda: {"661403"})
    monkeypatch.setattr(app_module, "_DYNASTY_METADATA_CACHE", {})
    monkeypatch.setattr(app_module, "_DYNASTY_PRESET_RANK_CACHE", {})
    return app_module.app.test_client(), rows


def compare(client, left, right, **params):
    response = client.get("/compare", query_string={
        "mode": "dd_dynasty", "p1": left, "p2": right, **params,
    })
    assert response.status_code == 200
    return response.get_data(as_text=True)


def cells(html, label):
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", html, re.S):
        values = [re.sub(r"<[^>]+>", "", cell).strip()
                  for cell in re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.S)]
        if values and values[0] == label:
            return values[1:]
    raise AssertionError(f"Missing comparison row {label}")


@pytest.mark.parametrize("search", ["", "Starter B", "Starter"])
def test_deep_selections_survive_search_and_page_limit(board, search):
    client, rows = board
    a, b = rows[200:202]
    html = compare(client, a.id, b.id, search=search, preset="points", teams="12", budget="200")
    assert "Starter A" in html and "Starter B" in html
    assert cells(html, "Dynasty Value") == ["12.0", "38.0"]
    ranks = app_module._preset_rank_by_id("points")
    assert cells(html, "Overall Dynasty Rank") == [str(ranks[a.id]), str(ranks[b.id])]
    settings = app_module.parse_league_settings({"teams": "12", "budget": "200"})
    dollars, _ = app_module._dynasty_metadata(settings, preset="points")
    assert cells(html, "Dynasty $") == [f"${dollars[r.id]:.0f}" for r in (a, b)]


def test_selected_format_keeps_the_board_fallback_for_an_unpriced_row(board):
    client, rows = board
    a, b = rows[200:202]
    a.value_by_preset.pop("points")
    html = compare(client, a.id, b.id, preset="points")
    assert cells(html, "Dynasty Value") == ["30.0", "38.0"]


def test_base_and_prospect_comparisons_respect_their_universe(board, monkeypatch):
    client, rows = board
    a, b, first, second, extra_leg, excluded = rows[200:]
    monkeypatch.setenv("VALUCAST_DYNASTY_PRESET_VALUE", "0")
    html = compare(client, a.id, b.id, preset="points", position="C")
    assert cells(html, "Dynasty Value") == ["30.0", "20.0"]
    assert cells(html, "Overall Dynasty Rank") == ["201", "202"]
    for mode, left in [("prospects", a.id), ("prospects", extra_leg.id),
                       ("dd_dynasty", excluded.id), ("dd_dynasty", "unknown")]:
        assert "One or both players not found." in compare(client, left, second.id, mode=mode)
    html = compare(client, first.id, second.id, mode="prospects", search="Prospect B")
    assert cells(html, "Overall Dynasty Rank") == ["203", "204"]
    assert cells(html, "Dynasty Prospect Rank (5×5)") == ["203", "204"]
    # Disabling format prices cannot put standard numbers under a Points label.
    from html import unescape
    html = unescape(compare(client, first.id, second.id, mode="prospects", preset="points"))
    assert cells(html, "Dynasty Value (Points)") == ["—", "—"]
    assert cells(html, "Overall Dynasty Rank") == ["—", "—"]
    assert cells(html, "Dynasty Prospect Rank (Points)") == ["—", "—"]


def test_prospect_compare_uses_the_same_two_way_role_as_the_format_board(board):
    client, rows = board
    first, second, alternate = rows[202:205]
    alternate.value_by_preset["points"] = 45.0
    params = dict(mode="prospects", format="points", rank_by="fantasy")
    assert "One or both players not found." in compare(client, first.id, second.id, **params)
    html = compare(client, alternate.id, second.id, search="Prospect B", **params)
    assert cells(html, "Dynasty Value (Points)") == ["45.0", "10.0"]
