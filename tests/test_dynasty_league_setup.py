"""League entry points, exact scoring matches and custom season-only prices."""
import csv
import io
import re
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from werkzeug.datastructures import MultiDict

import app as site
from league_values.engine import ValuationEngine
from league_values.models import PlayerProjection
from web import dynasty_league_setup as setup
from web.category_registry import ADDITIONAL_DYNASTY_PRESET_LABELS, DYNASTY_VALUE_PRESETS
from web.public_snapshot_models import PublicSnapshotRow


@pytest.fixture
def board(monkeypatch):
    rows = [PublicSnapshotRow(id=str(i), name=f"Test {i}", player_type="mlb", positions=("SP",),
                              team="SEA", age=26, rank=i, value=80-i, value_scale="", value_source="",
                              confidence={}, updated_at="", mlbam_id=str(i),
                              value_by_preset={p: (i if p != "5x5" else 80-i) for p in DYNASTY_VALUE_PRESETS},
                              value_history=(("2026-01-02", 72), ("2026-01-03", 75)))
            for i in (1, 2)]
    fake = SimpleNamespace(is_available=True, generated_at="synthetic-league-editor", schema_version=1,
                           additional_dynasty_presets=tuple(ADDITIONAL_DYNASTY_PRESET_LABELS),
                           get_all=lambda: rows, filter=lambda *args, **kwargs: rows)
    monkeypatch.setattr(site, "dd_store", fake)
    monkeypatch.setattr(site, "_dynasty_z_map", lambda: {})
    monkeypatch.setattr(site, "_dynasty_stats_map", lambda: {})
    monkeypatch.setattr(site, "_prospect_publication_status", lambda: "ready")
    monkeypatch.setattr(site, "_prospect_gate_notice", lambda: "")
    monkeypatch.setitem(site.app.config, "TESTING", True)
    site._DYNASTY_PRESET_RANK_CACHE.clear()
    site._DYNASTY_METADATA_CACHE.clear()
    return site.app.test_client()


@pytest.mark.parametrize("preset", list(DYNASTY_VALUE_PRESETS))
def test_shortcut_manual_and_complete_import_have_one_board_url(board, monkeypatch, preset):
    scoring = setup.from_preset(preset)
    payload = ({"mode": "categories", "cats": list(reversed(scoring.cats)), "pcats": list(scoring.pcats)}
               if scoring.mode == "categories" else {"mode": "points", "points": dict(scoring.points)})
    dims = {"teams": 12, "budget": 200, "roster": 48, "pslots": 14}
    monkeypatch.setattr(site, "import_league", lambda url: ({**dims, "scoring": payload}, ""))
    route = "/dynasty/league-setup"
    named = board.get(route, query_string={**dims, "preset": preset})
    manual = board.get(route, query_string={**dims, **scoring.params()})
    imported = board.post(route, data={"league_url": "https://example.org/my-private-league"})
    assert named.status_code == manual.status_code == imported.status_code == 303
    assert named.location == manual.location == imported.location
    assert parse_qs(urlsplit(named.location).query)["preset"] == [preset]
    assert urlsplit(imported.location).fragment == "league-applied"


def test_unsupported_adjustment_keeps_current_scoring_and_identifies_missing_dimensions(board, monkeypatch):
    monkeypatch.setattr(site, "import_league", lambda url: ({"teams": 16, "scoring_review": "adjusted-k-bb"}, ""))
    r = board.post("/dynasty/league-setup", data={"preset": "6x6", "budget": 300, "league_url": "private-link"})
    assert "private-link" not in r.location and not urlsplit(r.location).fragment
    params = parse_qs(urlsplit(r.location).query)
    assert params["teams"] == ["16"] and params["budget"] == ["300"]
    assert params["preset"] == ["6x6"]
    assert params["league_review"] == ["adjusted-k-bb"]
    with site.app.test_request_context(r.location):
        state = site._build_dynasty_context(site.request.args)["league_setup"]
        assert state["review"] and "K/BB" in state["notice"] and "prospect slots" in state["notice"]


@pytest.mark.parametrize("form", [
    {"league_scoring": "unknown"}, {"league_scoring": "categories", "cats": "R,K", "pcats": "ERA"},
    {"league_scoring": "categories", "cats": "R"},
    {"league_scoring": "points", "pt_HITTER:R": "inf"},
    {"league_scoring": "points", "pt_HITTER:R": "0"},
    {"league_scoring": "points", "pt_HITTER:R": "1000"},
    {"league_scoring": "points", "pt_HITTER:UNKNOWN": "4"},
])
def test_incomplete_and_unrepresentable_settings_do_not_get_a_board(board, form):
    assert board.get("/dynasty/league-setup", query_string=form).status_code == 400


def test_points_are_complete_signed_and_role_specific():
    one = setup.from_form(MultiDict({"league_scoring": "points", "pt_HITTER:BB": "2", "pt_PITCHER:BB": "-0.75",
                                     "pt_HITTER:HR": "0", "pt_HITTER:SB": ""}))
    assert setup.matching_preset(one, DYNASTY_VALUE_PRESETS) is None
    players = [PlayerProjection("h", "Hitter", "hitter", {"BB": 4, "HR": 5, "R": 2}),
               PlayerProjection("p", "Pitcher", "starter", {"BB": 4, "W": 5, "R": 2})]
    assert [r.points for r in ValuationEngine().value_players(players, one.config())] == [8, -3]
    assert setup.from_payload({"mode": "points", "points": {**setup.DEFAULT_POINTS, "HITTER:TB": 0}}) == setup.from_preset("points")


def test_raw_points_keep_negative_two_way_leg_and_exclude_unpriced_assets():
    rules = setup.from_payload({"mode": "points", "points": {"HITTER:R": 2, "PITCHER:BB": -1}})
    players = [
        PlayerProjection("two", "Two", "hitter", {"R": 5, "PA": 30}),
        PlayerProjection("two-p", "Two", "starter", {"BB": 4, "IP": 10}, metadata={"base_id": "two"}),
        PlayerProjection("partial", "Partial", "hitter", {"R": 20}),
        PlayerProjection("partial-p", "Partial", "starter", {"IP": 40}, metadata={"base_id": "partial"}),
        PlayerProjection("zero", "Zero", "hitter", {"R": 0}),
        PlayerProjection("h", "Hitter", "hitter", {"R": 5, "PA": 800}),
    ]
    values = {r.player.id: r for r in site._custom_league_points(players, rules.config())}
    assert {k: r.total_value for k, r in values.items()} == {"two": 6, "zero": 0, "h": 10}
    assert values["two"].category_values == {"R": 10, "BB": -4}
    one_role = setup.from_payload({"mode": "points", "points": {"HITTER:SO": -1}})
    players = [PlayerProjection("h", "Hitter", "hitter", {"SO": 100, "PA": 550}),
               PlayerProjection("p", "Starter", "starter", {"IP": 180}),
               PlayerProjection("q", "Starter 2", "starter", {"IP": 90})]
    assert [(r.player.id, r.total_value) for r in site._custom_league_points(players, one_role.config())] == [("h", -100)]


def test_custom_scoring_is_identical_in_manual_import_board_export_and_share(board, monkeypatch):
    custom = {"mode": "points", "points": {"HITTER:BB": 2, "PITCHER:BB": -0.75}}
    manual = setup.from_payload(custom).params()
    dims = dict(teams=12, roster=26, pslots=5, budget=200)
    monkeypatch.setattr(site, "import_league", lambda url: ({**dims, "scoring": custom}, ""))
    entered = board.get("/dynasty/league-setup", query_string={**dims, **manual}).location
    imported = board.post("/dynasty/league-setup", data={"league_url": "private"}).location
    assert entered == imported
    def prices(cats, pcats, teams, budget, points):
        assert dict(points) == custom["points"]
        return {"2": 13.5}
    monkeypatch.setattr(site, "_custom_dynasty_values", prices)
    params = urlsplit(entered).query
    with site.app.test_request_context("/?" + params + "&rank_by=now"):
        ctx = site._build_dynasty_context(site.request.args)
        assert ctx["league_setup"]["custom"] and ctx["active_preset"] == "5x5"
        assert ctx["dd_rows"][0].id == "2" and ctx["preset_rank_by_id"]["2"] == 2
        assert "Custom points" in ctx["config_summary"]
        selected, label = site._dynasty_share_selection(None, None, None, 2)
        assert selected[0].id == "2" and selected[0].value_history
        assert "5×5" in label and "Now $" in label
    exported = list(csv.DictReader(io.StringIO(board.get("/export?" + params).get_data(as_text=True))))
    assert [(r["Overall Dynasty Rank"], r["Custom season Now $"]) for r in exported] == [("1", ""), ("2", "13.5")]
    assert {r["Scoring format"] for r in exported} == {"Standard 5×5 dynasty"}
    png = board.get("/dynasty/share-card?" + params).get_data(as_text=True)
    assert "pt_PITCHER%3ABB=-0.75" in png and "5×5" in png


def test_unavailable_native_sets_and_roles_are_not_treated_as_an_exact_match(board, monkeypatch):
    site.dd_store.additional_dynasty_presets = ()
    args = setup.from_preset("7x7_losses_svhld").params()
    assert board.get("/dynasty/league-setup?preset=7x7_losses_svhld").status_code == 409
    got = board.get("/dynasty/league-setup", query_string=args)
    params = parse_qs(urlsplit(got.location).query)
    assert params["preset"] == ["5x5"] and params["league_scoring"] == ["categories"]


@pytest.mark.parametrize("preset", [p for p in DYNASTY_VALUE_PRESETS if p != "5x5"])
def test_selected_preset_also_reaches_share_title_order_and_value(board, preset):
    with site.app.test_request_context("/dynasty/share-card?preset=" + preset):
        selected, label = site._dynasty_share_selection(None, None, None, 2)
        assert (selected[0].id, selected[0].rank, selected[0].value) == ("2", 1, 2)
        assert label == site._TRADE_PRESET_LABELS[preset]


def test_warm_graphic_cache_separates_signed_points_and_checks_invalid_settings(board, monkeypatch):
    monkeypatch.setitem(site.app.config, "TESTING", False)
    monkeypatch.setattr(site, "_png_cache_generation", lambda: "mock-league")
    monkeypatch.setattr(site, "_PNG_CACHE", site.OrderedDict())
    monkeypatch.setattr(site, "_custom_dynasty_values",
                        lambda cats, pcats, teams, budget, pts: {"1": dict(pts)["HITTER:R"], "2": 0})
    calls = []
    def graphic(rows, **kwargs):
        calls.append(rows[0].id)
        return rows[0].id.encode()
    monkeypatch.setattr(site, "_prospect_graphic_png", graphic)
    base = "/dynasty/share-card.png?rank_by=now&league_scoring=points&pt_HITTER:R="
    assert [board.get(base + weight).data for weight in ("1", "-1", "1.00", "-1")] == [b"1", b"2", b"1", b"2"]
    assert calls == ["1", "2"]
    for extra in ("&pt_HITTER:R=1", "&pt_HITTER:UNSUPPORTED=2", "&league_scoring=categories"):
        assert board.get(base + "1" + extra).status_code == 400
    assert calls == ["1", "2"]


@pytest.mark.parametrize("preset", [None, "obp"])
def test_legacy_custom_filter_export_editor_and_card_keep_the_original_rank_basis(board, monkeypatch, preset):
    original = {"mode": "dd_dynasty", "cats": "HR,TB", "pcats": "K,QS", "rank_by": "now"}
    if preset:
        original["preset"] = preset
    monkeypatch.setattr(site, "_custom_dynasty_values", lambda *args: {"1": 9, "2": 0})
    monkeypatch.setattr(site, "_front_door_digest", lambda: {})
    monkeypatch.setattr(site.fg_fv, "get", lambda player_id: None)
    site.dd_store.get_by_id = lambda pid: next((r for r in site.dd_store.get_all() if r.id == pid), None)
    page = board.get("/", query_string=original)
    assert page.status_code == 200
    text = page.get_data(as_text=True)
    applied = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"[^>]*data-applied-league', text))
    assert applied["cats"] == "HR,TB" and applied["pcats"] == "K,QS"
    assert applied.get("preset") == preset and "league_scoring" not in applied
    editor = text.split('id="dynasty-league-manual"', 1)[1].split("</form>", 1)[0]
    assert set(re.findall(r'<input type="checkbox" name="(?:cats|pcats)" value="([^"]+)" checked>', editor)) == {"HR", "TB", "K", "QS"}
    params = {"mode": "dd_dynasty", "rank_by": "now", **applied}
    refreshed = board.get("/rankings", query_string=params)
    assert refreshed.status_code == 200
    body = refreshed.get_data(as_text=True)
    leader = "2" if preset else "1"
    assert body.index('data-player-id="' + leader + '"') < body.index('data-player-id="' + ("1" if preset else "2") + '"')
    csv_rows = list(csv.DictReader(io.StringIO(board.get("/export", query_string=params).get_data(as_text=True))))
    assert csv_rows[0]["Player"] == "Test " + leader
    assert {r["Player"]: r["Custom season Now $"] for r in csv_rows} == {"Test 1": "9", "Test 2": "0"}
    with site.app.test_request_context("/player/1", query_string=params):
        ctx = site._build_dynasty_player_detail_context("1", site.request.args)
        assert ctx["league_setup"]["params"]["cats"] == "HR,TB"
        assert ctx["league_setup"]["params"].get("preset") == preset
        assert ctx["custom_now_dollars"] == 9
    with site.app.test_request_context("/dynasty/share-card", query_string=params):
        rows, _ = site._dynasty_share_selection(None, None, None, 2)
        assert rows[0].id == leader
    preview = board.get("/dynasty/share-card", query_string=params).get_data(as_text=True)
    assert "cats=HR%2CTB" in preview and "pcats=K%2CQS" in preview
