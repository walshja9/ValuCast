"""Synthetic public-board examples with deliberately different scouting and fantasy ranks."""
import csv
import io
import re
from types import SimpleNamespace

import pytest

import app as site
from web.public_snapshot_models import PublicSnapshotRow
from web.public_snapshot_store import PublicSnapshotStore


def prospect(mlbam_id, name, fantasy_rank, **context):
    source = "draft_slot_only" if "draft_slot_rank" in context else "prospect_model"
    return PublicSnapshotRow.from_snapshot({
        "id": str(mlbam_id), "mlbam_id": mlbam_id, "name": name,
        "player_type": "prospect", "role": "hitter", "positions": ["OF"],
        "team": "TEST", "rank": fantasy_rank + 200, "prospect_rank": fantasy_rank,
        "value": 55 - fantasy_rank, "value_scale": "0-100", "updated_at": "2026-12-03",
        "value_source": "prospect_curve", "score_source": source, "context": context,
    })


@pytest.fixture
def board(monkeypatch, tmp_path):
    # This fixture supplies a legacy snapshot with deliberately conflicting fantasy,
    # draft and Scout ranks; the clean edition has its own independently published rows.
    monkeypatch.setattr(site, "SCOUT_MANIFEST", None)
    monkeypatch.delitem(site.app.extensions, "public_scout", raising=False)
    snapshot = PublicSnapshotStore(tmp_path / "empty.json")
    snapshot._rows = [
        prospect(11, "North Unrated", 1),
        prospect(12, "South Veteran", 2, prospect_model_rank=18, prospect_model_score=70),
        prospect(13, "North Estimate", 3, draft_slot_rank=5),
        prospect(14, "North Leader", 4, prospect_model_rank=2, prospect_model_score=88),
    ]
    snapshot._by_id = {row.id: row for row in snapshot._rows}
    snapshot._is_available = True
    snapshot._generated_at = "2026-12-03"
    monkeypatch.setattr(site, "dd_store", snapshot)
    monkeypatch.setattr(site, "public_snapshot_store", snapshot)
    monkeypatch.setattr(site, "site_metrics", SimpleNamespace(enabled=False))
    monkeypatch.setattr(site, "_load_artifact", lambda *a, **k: {})
    monkeypatch.setattr(site, "_debuted_prospect_ids", lambda: {})
    monkeypatch.setattr(site, "_call_up_pulse_keys", lambda: set())
    monkeypatch.setattr(site, "_dynasty_metadata", lambda *a, **k: ({}, {}))
    monkeypatch.setattr(site, "_dynasty_z_map", lambda: {})
    monkeypatch.setattr(site, "_native_prospect_movers_strip", lambda: [])
    monkeypatch.setattr(site, "_mlb_availability_by_id", lambda: {})
    # The real tab and export both take their display limit from the dynasty context.
    def context(args, *, full_export=False):
        return {
            "row_limit": None if full_export or args.get("limit") == "all" else 2,
            "search": args.get("search", ""), "position": args.get("position"), "pool": args.get("pool"), "preset_rank_by_id": {},
            "dd_schema_version": "1.1", "league_settings": site.parse_league_settings(args),
        }

    monkeypatch.setattr(site, "_build_dynasty_context", context)
    monkeypatch.setitem(site.app.config, "TESTING", True)
    return site.app.test_client()


def rendered_rows(response):
    assert response.status_code == 200
    return dict(re.findall(
        r'<tr class="player-row[^"]*"\s+data-player-id="([^"]+)"[^>]*>(.*?)</tr>',
        response.get_data(as_text=True), re.S,
    ))


def cells(row, column):
    match = re.search(r'<td class="' + column + r'\b[^"]*"[^>]*>(.*?)</td>', row, re.S)
    assert match is not None
    return " ".join(re.sub(r"<[^>]*>", " ", match[1]).split())


@pytest.mark.parametrize(("role", "position"), [("pitcher", "SP"), ("hitter", "SS")])
def test_old_fallback_stays_searchable_for_fantasy_and_off_scout_exports(board, role, position):
    stale = PublicSnapshotRow.from_snapshot({
        **prospect(15, "Example Return", 1, prospect_model_rank=1, prospect_model_score=65,
                   stale_scout_sample_season=2024).metadata,
        "role": role, "positions": [position], "score_source": "universal_fallback",
    })
    current = prospect(16, "Example Active", 2, prospect_model_rank=2, scout_list_rank=1,
                       prospect_model_score=64)
    site.dd_store._rows = [stale, current]
    site.dd_store._by_id = {r.id:r for r in site.dd_store._rows}
    assert stale.scouting_rank is None and stale.prospect_score is None
    assert stale.fantasy_prospect_rank == 1
    assert current.scouting_rank == 1
    assert list(rendered_rows(board.get("/prospects?limit=all"))) == [current.id]
    assert list(rendered_rows(board.get("/prospects?rank_by=fantasy&search=Return"))) == [stale.id]
    svg = board.get("/prospects/graphic?limit=50")
    assert svg.status_code == 200
    assert b"Example Return" not in svg.data and b"Example Active" in svg.data


@pytest.mark.parametrize(("query", "format_label", "scout_active", "fantasy_active", "available"), [
    ("", "5×5", True, False, True),
    ("rank_by=fantasy", "5×5", False, True, True),
    ("rank_by=fantasy&format=custom", "Custom", True, False, False),
    ("rank_by=fantasy&format=obp", "OBP", True, False, False),  # No OBP prices in this snapshot.
])
def test_list_switches_show_the_actual_order_and_format(board, query, format_label, scout_active, fantasy_active, available):
    full = board.get("/prospects?" + query).get_data(as_text=True)
    partial = board.get("/rankings?mode=prospects&" + query, headers={"HX-Request": "true"}).get_data(as_text=True)
    for html in (full, partial):
        heading = re.search(r'<header id="prospect-list-heading"[^>]*>(.*?)</header>', html, re.S)[1]
        scout = re.search(r'(<button[^>]*>)Scout list</button>', heading)[1]
        fantasy = re.search(r'(<button[^>]*>)Fantasy list \(' + re.escape(format_label) + r'\)</button>', heading)[1]
        assert ('aria-pressed="true"' in scout) == scout_active
        assert ('aria-pressed="true"' in fantasy) == fantasy_active
        assert (' disabled' not in fantasy) == available
        assert ('Fantasy ranks are unavailable' not in heading) == available
    assert 'hx-swap-oob="outerHTML"' in partial
    assert 'aria-label="Prospect board order"' not in full
    assert 'aria-label="Category fit preset"' in full


def test_unpriced_selection_stays_on_the_form_for_cards_and_shares(board, monkeypatch):
    monkeypatch.setenv("VALUCAST_DYNASTY_PRESET_VALUE", "0")
    for query, selected in (("format=obp", "obp"), ("format=custom", "custom")):
        html = board.get("/prospects?" + query).get_data(as_text=True)
        scoring = re.search(r'<select name="format"[^>]*>(.*?)</select>', html, re.S)[1]
        option = re.search(r'<option value="' + selected + r'"[^>]*>', scoring)[0]
        assert 'selected' in option and 'disabled' not in option
        assert 'Fantasy ranks are unavailable for this scoring format.' in html


@pytest.mark.parametrize("current_team", ["", "MIN"])
def test_drafted_hitter_team_provenance_and_overall_rank(board, current_team):
    player = PublicSnapshotRow.from_snapshot({
        **prospect(13, "North Estimate", 3, draft_slot_rank=5).metadata,
        "team": current_team,
        "components": {"slot_start": {"pick": 1, "draft_team": "Chicago White Sox", "draft_team_id": 145}},
    })
    site.dd_store._rows = [player]
    response = board.get("/prospects")
    assert (
        "<dt>VC Scout Rank</dt><dd>We rank prospects by their odds of reaching three MLB milestones "
        "in six seasons. Fantasy scoring and outside lists play no part.</dd>"
    ) in response.get_data(as_text=True)
    assert "<dt>Dynasty Prospect Rank (5×5)</dt><dd>Where each prospect ranks for fantasy value in your scoring format." in response.get_data(as_text=True)
    [row] = rendered_rows(response).values()
    assert "#203 overall" in cells(row, "col-name")
    assert "Draft estimate" in cells(row, "col-prospect-context")
    assert "Draft" not in cells(row, "col-confidence")
    if current_team:
        assert cells(row, "col-team") == current_team
        assert "Drafted by Chicago White Sox" in cells(row, "col-prospect-context")
    else:
        assert cells(row, "col-team") == "CHW Draft club"
        assert "Chicago White Sox" in row


@pytest.mark.parametrize(("source", "context", "scout", "score", "fantasy"), [
    # Pre-V10 snapshots stored scouting results directly in value and prospect_rank.
    ("prospect_model_v0_6", {}, 12, 43, None),
    ("prospect_pedigree_v0_7", {}, 12, 43, None),
    ("universal_fallback", {}, 12, 43, None),
    ("identity_only_fallback", {}, 12, 43, None),
    ("valucast_prospect_rank_curve_v10", {"prospect_model_score": 60}, 12, 60, None),
    ("valucast_prospect_rank_curve_v10", {}, 12, None, None),
    ("valucast_prospect_rank_curve_v10_1", {}, None, None, 12),
    ("valucast_prospect_rank_curve_v10_1", {"prospect_model_rank": 33, "prospect_model_score": 0}, 33, 0, 12),
    ("unrecognized_source", {}, None, None, 12),
])
def test_historical_ranks_and_scores_require_their_original_units(source, context, scout, score, fantasy):
    row = PublicSnapshotRow.from_snapshot({
        **prospect(14, "North Leader", 12, **context).metadata, "value_source": source,
    })
    assert (row.scouting_rank, row.prospect_score, row.fantasy_prospect_rank) == (scout, score, fantasy)
    expected_value = None if source in {
        "prospect_model_v0_6", "prospect_pedigree_v0_7", "universal_fallback", "identity_only_fallback",
    } else 43
    assert row.prospect_fantasy_value == expected_value


def test_historical_scouting_value_keeps_an_explicit_separate_5x5_value():
    row = PublicSnapshotRow.from_snapshot({
        **prospect(14, "North Leader", 12).metadata,
        "value_source": "prospect_model_v0_6", "value_by_preset": {"5x5": 0.0},
    })
    assert row.prospect_score == 43
    assert row.prospect_fantasy_value == 0


def test_early_snapshot_csv_keeps_original_rank_and_leaves_fantasy_units_blank(board):
    legacy = PublicSnapshotRow.from_snapshot({
        **prospect(14, "North Leader", 12).metadata, "value_source": "prospect_model_v0_6",
    })
    site.dd_store._rows = [legacy]
    response = board.get("/export?mode=prospects")
    [row] = csv.DictReader(io.StringIO(response.get_data(as_text=True)))
    assert row["Prospect Rank"] == row["VC Scout rank"] == "12"
    assert row["Dynasty Prospect Rank (5×5)"] == row["Dynasty Value"] == ""


def test_card_neighbors_follow_5x5_value_with_the_board_in_scouting_order(board):
    ranked = site._prospect_rows(limit=None, scouting=True)
    assert ranked[0].id == "14" and ranked[0].fantasy_prospect_rank == 4
    card = site._card_board_metadata({
        "dd_rows": ranked, "mode": "prospects", "dynasty_dollars": {}, "tiers": {},
    }, "14")
    assert card["card_prospect_rank"] == 4
    assert [row["rank"] for row in card["card_neighbors"]] == [2, 3]


@pytest.mark.parametrize("query", ["search=North+Leader", "position=OF", "pool=hitter", "callups=undebuted"])
def test_filtered_prospects_keep_global_card_and_position_ranks(board, query):
    card = board.get("/player/14?mode=prospects&" + query)
    assert card.status_code == 200
    text = card.get_data(as_text=True)
    assert 'href="/methodology#vc-scout-rank" aria-label="How VC Scout rank works">VC Scout</a></dt><dd>#2' in text
    assert 'aria-label="How Dynasty Prospect Rank (5×5) works">Dynasty Prospect (5×5)</a></dt><dd>#4' in text
    assert "<dt>OF rank</dt>" not in text
    row = rendered_rows(board.get("/rankings?mode=prospects&" + query))["14"]
    assert 'class="position-pill">OF<sub>1</sub>' in row  # first OF in scouting order across filters


def test_single_player_share_keeps_selected_format_for_draft_rank(board):
    redirect = board.get("/dynasty/player-card/13?format=points")
    assert redirect.location == "/prospects/player-card/13?format=points"
    preview = board.get(redirect.location).get_data(as_text=True)
    assert "Points" in preview and "Based on draft position" in preview
    assert ".png?v=" in preview and "&amp;format=points" in preview


def set_grade_evidence_player(source, trace, **fields):
    record = prospect(14, "North Leader", 4, prospect_model_rank=2, prospect_model_score=88).metadata
    player = PublicSnapshotRow.from_snapshot({
        **record, "score_source": source, "components": {"primary_performance_line": trace}, **fields,
    })
    site.dd_store._rows = [player]
    site.dd_store._by_id = {player.id: player}
    return player


@pytest.mark.parametrize(("source", "board_rank", "grade_note"), [
    ("prospect_model_v0_6", "2", "Graded on: 333 PA at Double-A"),
    ("universal_fallback", "2 Est. grade", "Est. grade"),
    ("prospect_pedigree_v0_7", "2 Est. grade", "Est. grade"),
    ("identity_only_fallback", "2 Est. grade", "Est. grade"),
    ("draft_slot_only", "Draft est.", ""),
    ("unknown_source", "2", ""),
])
def test_scout_grade_evidence_is_tied_to_its_numeric_rank_and_source(board, source, board_rank, grade_note):
    player = set_grade_evidence_player(
        source, {"role": "hitter", "level": "AA", "sample": 333, "sample_unit": "PA"},
        confidence="low", combined_season_stat_line={
            "role": "hitter", "levels": ["AAA", "AA"], "sample": 501,
            "sample_unit": "PA", "season": 2026, "ops": .987,
        },
    )
    row = rendered_rows(board.get("/prospects"))[player.id]
    assert cells(row, "col-rank") == board_rank
    assert cells(row, "col-fantasy-rank") == "4"

    for headers in ({}, {"HX-Request": "true"}):
        response = board.get("/player/14?mode=prospects", headers=headers)
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        if grade_note:
            tile = re.search(r'<dt><a href="/methodology#vc-scout-rank".*?</div>', html, re.S)[0]
            visible = " ".join(re.sub(r"<[^>]+>", " ", tile).split())
            assert "#2" in visible and grade_note in visible
        assert ("Est. grade" in html) == (grade_note == "Est. grade")
        assert ("Graded on:" in html) == grade_note.startswith("Graded on:")


@pytest.mark.parametrize("trace", [
    None,
    {"role": "pitcher", "level": "AA", "sample": 333, "sample_unit": "IP"},
    {"role": "hitter", "level": "AA", "sample": 333, "sample_unit": "IP"},
    {"role": "hitter", "level": "AA", "sample": 0, "sample_unit": "PA"},
])
def test_card_suppresses_unverified_scout_samples(board, trace):
    set_grade_evidence_player("prospect_model_v0_6", trace, context={
        "prospect_model_rank": 2, "prospect_model_score": 88, "stat_line_level": "AAA",
        "stat_line_sample": 501, "stat_line_sample_unit": "PA",
    })
    response = board.get("/player/14?mode=prospects", headers={"HX-Request": "true"})
    assert response.status_code == 200
    assert "Graded on:" not in response.get_data(as_text=True)


def test_pitcher_scout_sample_uses_innings_on_a_single_level_card(board):
    set_grade_evidence_player("prospect_model_v0_6", {
        "role": "pitcher", "level": "AAA", "sample": 42, "sample_unit": "IP",
    }, role="pitcher", positions=["P"])
    response = board.get("/player/14?mode=prospects", headers={"HX-Request": "true"})
    visible = " ".join(re.sub(r"<[^>]+>", " ", response.get_data(as_text=True)).split())
    assert response.status_code == 200 and "Graded on: 42 IP at Triple-A" in visible


@pytest.mark.parametrize(("source", "recorded", "score"), [
    ("prospect_model_v0_6", "universal_fallback", 33.0),
    ("prospect_model_v0_6", "prospect_model_v0_6", None),
    ("universal_fallback", "universal_fallback", 33.0),
])
def test_contradictory_grade_evidence_is_not_displayed(source, recorded, score):
    base = prospect(14, "North Leader", 4, prospect_model_rank=2, prospect_model_score_source=recorded)
    row = PublicSnapshotRow.from_snapshot({**base.metadata, "score_source": source, "components": {
        "model_score": score,
        "primary_performance_line": {"role": "hitter", "level": "AA", "sample": 333, "sample_unit": "PA"},
    }})
    assert row.scouting_rank == 2
    assert not row.is_estimated_scout_grade
    assert row.scout_graded_sample is None


def test_scout_pool_counts_a_slot_estimate_without_assigning_it_a_scout_grade():
    estimate = prospect(12, "Draft Estimate", 1, draft_slot_rank=2)
    rows = [
        prospect(11, "Lead Scout", 2, prospect_model_rank=1), estimate,
        prospect(13, "Third Scout", 3, prospect_model_rank=3),
        prospect(14, "Unrated", 4),
    ]
    _, totals = site._published_prospect_rank_index(SimpleNamespace(get_all=lambda: rows), "5x5")
    assert (totals["scout_pool_size"], totals["scout_pool_label"]) == (3, "prospects")
    assert estimate.scouting_rank is estimate.prospect_score is None


def test_draft_only_source_with_missing_estimate_does_not_publish_a_model_score(board):
    row = PublicSnapshotRow.from_snapshot({
        **prospect(14, "North Estimate", 12, prospect_model_rank=40, prospect_model_score=60).metadata,
        "score_source": "draft_slot_only",
    })
    assert row.scouting_rank is row.draft_estimate_rank is row.prospect_score is None
    assert row.fantasy_prospect_rank == 12
    site.dd_store._rows = [row]
    rendered = rendered_rows(board.get("/prospects?rank_by=fantasy"))[row.id]
    assert cells(rendered, "col-rank") == "Draft est."
    assert cells(rendered, "col-fantasy-rank") == "12"


def test_modeled_row_with_prior_slot_estimate_uses_its_scouting_rank():
    row = PublicSnapshotRow.from_snapshot({
        **prospect(14, "North Leader", 12, prospect_model_rank=18, prospect_model_score=60,
                   draft_slot_rank=5).metadata,
        "score_source": "prospect_model_v0_6",
    })
    assert (row.scouting_rank, row.prospect_score, row.draft_estimate_rank) == (18, 60, None)


def test_prospects_open_in_global_scouting_order_before_display_limit(board):
    response = board.get("/prospects")
    rows = rendered_rows(response)
    assert list(rows) == ["14", "13"]
    assert cells(rows["14"], "col-rank") == "2"
    assert cells(rows["14"], "col-fantasy-rank") == "4"
    assert cells(rows["13"], "col-rank") == "Draft est."
    assert cells(rows["13"], "col-fantasy-rank") == "3"

    updated = board.get("/rankings?mode=prospects&search=North&limit=all",
                        headers={"HX-Request": "true"})
    filtered = rendered_rows(updated)
    assert list(filtered) == ["14", "13", "11"]
    assert cells(filtered["11"], "col-rank") == "—"
    assert cells(filtered["11"], "col-fantasy-rank") == "1"
    assert "search=North" in updated.headers["HX-Replace-Url"]


@pytest.mark.parametrize(("order", "expected_ids"), [
    ("default", ["14", "13", "12", "11"]),
    ("fantasy", ["11", "12", "13", "14"]),
])
def test_board_and_export_use_the_same_global_order_and_distinct_ranks(board, order, expected_ids):
    rows = rendered_rows(board.get(f"/prospects?rank_by={order}"))
    assert list(rows) == expected_ids[:2]
    response = board.get(f"/export?mode=prospects&rank_by={order}")
    assert response.status_code == 200
    exported = list(csv.DictReader(io.StringIO(response.get_data(as_text=True))))
    assert [row["MLBAM ID"] for row in exported] == expected_ids
    by_id = {row["MLBAM ID"]: row for row in exported}
    assert by_id["11"]["VC Scout grade"] == ""
    assert by_id["11"]["VC Scout rank"] == ""
    assert by_id["11"]["Dynasty Prospect Rank (5×5)"] == "1"
    assert by_id["13"]["Publication Status"] == "draft_estimate"
    assert by_id["13"]["Scouting score"] == by_id["13"]["VC Scout grade"] == ""
    assert by_id["13"]["Scouting rank"] == by_id["13"]["VC Scout rank"] == ""
    assert by_id["13"]["Draft estimate rank"] == "5"
    assert by_id["14"]["Scouting rank"] == by_id["14"]["VC Scout rank"] == "2"
    assert float(by_id["14"]["Scouting score"]) == float(by_id["14"]["VC Scout grade"]) == 88
    assert by_id["14"]["Dynasty Prospect Rank (5×5)"] == "4"


def test_league_fit_can_reorder_scouting_without_overwriting_either_rank(board, monkeypatch):
    monkeypatch.setattr(site, "_UNIVERSAL_PROSPECT_AVAILABLE", True)
    monkeypatch.setattr(site, "_custom_prospect_ranks", lambda *args: {
        "role_status": {role: {"status": "research_ranked"} for role in ("hitter", "pitcher")},
        "ranks": {(12, "hitter"): {"adapter_rank": 1}, (14, "hitter"): {"adapter_rank": 2}},
    })
    response = board.get("/rankings?mode=prospects&rank_by=league&cats=HR",
                         headers={"HX-Request": "true"})
    rows = rendered_rows(response)
    assert list(rows) == ["12", "14"]
    assert cells(rows["12"], "col-rank") == "18"
    assert cells(rows["12"], "col-fantasy-rank") == "—"
    assert cells(rows["12"], "col-league-rank") == "H#1"


def test_selected_published_format_orders_the_full_mixed_pool_before_filters(board):
    stored = site.dd_store
    base = {row.id: row for row in stored._rows}
    # 5x5 favors South over North. Points reverses them with two MLB players
    # interleaved; the missing points value cannot inherit a 5x5 price.
    points = {"11": None, "12": 24.0, "13": 18.0, "14": 33.0}
    players = []
    for row in base.values():
        values = {} if points[row.id] is None else {"points": points[row.id]}
        players.append(PublicSnapshotRow.from_snapshot({**row.metadata, "value_by_preset": values}))
    for player_id, value in ((21, 48.0), (22, 30.0)):
        players.append(PublicSnapshotRow.from_snapshot({
            **base["12"].metadata, "id": str(player_id), "mlbam_id": player_id, "player_type": "mlb",
            "name": f"Major {player_id}", "value_by_preset": {"points": value},
        }))
    stored._rows = players
    stored._by_id = {row.id: row for row in players}

    def export(query):
        response = board.get("/export?mode=prospects&rank_by=fantasy&" + query)
        assert response.status_code == 200
        return {row["MLBAM ID"]: row for row in csv.DictReader(io.StringIO(response.get_data(as_text=True)))}

    standard = export("format=5x5")
    assert list(standard) == ["11", "12", "13", "14"]
    assert standard["14"]["Overall Dynasty Rank"] == "204"
    assert standard["14"]["Dynasty Prospect Rank (5×5)"] == "4"
    selected = export("format=points")
    assert list(selected) == ["14", "12", "13", "11"]
    assert selected["14"]["Dynasty Prospect Rank (Points)"] == "1"
    assert selected["14"]["Overall Dynasty Rank"] == "2"
    assert selected["14"]["Dynasty Value"] == "33.0"
    assert (selected["12"]["Dynasty Prospect Rank (Points)"], selected["12"]["Overall Dynasty Rank"]) == ("2", "4")
    assert selected["11"]["Dynasty Value"] == selected["11"]["Dynasty Prospect Rank (Points)"] == ""
    assert selected["11"]["Overall Dynasty Rank"] == selected["11"]["Dynasty $"] == ""
    from xml.etree import ElementTree
    graphic_query = "rank_by=fantasy&format=points&limit=50"
    preview = board.get("/prospects/share-card?" + graphic_query).get_data(as_text=True)
    assert re.search(r'/prospects/share-card\.png\?[^"]*format=points', preview)
    graphic = board.get("/prospects/share-card.svg?" + graphic_query)
    labels = [node.text for node in ElementTree.fromstring(graphic.data).findall(".//{*}text")]
    assert [label for label in labels if label in ("33.0", "24.0", "18.0", "--")] == ["33.0", "24.0", "18.0", "--"]
    assert not set(labels) & {"51.0", "52.0", "53.0", "54.0"}
    single = export("preset=points&search=South+Veteran")["12"]
    for key in ("Dynasty Value", "Dynasty Prospect Rank (Points)", "Overall Dynasty Rank"):
        assert single[key] == selected["12"][key]
    with site.app.test_request_context("/player/12?mode=prospects&format=points&search=South"):
        card = site._build_dynasty_player_detail_context("12", site.request.args, prospect_score_mode=True)
    assert (card["card_prospect_format_label"], card["card_format_prospect_rank"],
            card["card_format_overall_rank"], card["card_format_prospect_value"]) == ("Points", 2, 4, 24)
    assert card["card_fantasy_pool_size"] == 3 and card["card_fantasy_pool_label"] == "prospects"
    assert card["card_overall_pool_size"] == 5 and card["card_overall_pool_label"] == "players"
    assert card["card_scout_pool_size"] is None  # Only raw ranks 2 and 18 survive in this fixture.
    compare = board.get("/compare?mode=prospects&format=points&p1=14&p2=12")
    assert compare.status_code == 200
    from html.parser import HTMLParser
    class ComparisonRows(HTMLParser):
        def __init__(self):
            super().__init__()
            self.result = []
        def handle_starttag(self, tag, attrs):
            if tag == "tr":
                self.result.append([])
        def handle_data(self, data):
            if self.result and data.strip():
                self.result[-1].append(data.strip())
    parsed = ComparisonRows()
    parsed.feed(compare.get_data(as_text=True))
    assert ["Dynasty Value (Points)", "33.0", "24.0"] in parsed.result
    assert ["Overall Dynasty Rank", "2", "4"] in parsed.result
    assert ["Dynasty Prospect Rank (Points)", "1", "2"] in parsed.result


def test_format_and_role_fit_are_independent_and_custom_stays_unpriced(board):
    for query in ("preset=ops_7x7&rank_by=league", "cats=HR&pcats=K", "format=custom", "format=unknown",
                  "preset=points&pt_HR=8", "preset=obp&cats=SB", "rules=HR:8"):
        with site.app.test_request_context("/prospects?" + query):
            valuation = site._prospect_valuation(site.request.args)
        assert valuation["preset"] is None and valuation["rows"] == {}
    with site.app.test_request_context("/prospects?format=5x5&preset=ops_7x7&rank_by=league"):
        valuation = site._prospect_valuation(site.request.args)
    assert valuation["preset"] == "5x5" and valuation["rows"]["12"]["rank"] == 2


@pytest.mark.parametrize(("query", "hitters", "pitchers"), [
    ("format=5x5", {"R", "HR", "RBI", "SB", "AVG"}, {"W", "SV", "K", "ERA", "WHIP"}),
    ("format=obp", {"R", "HR", "RBI", "SB", "OBP"}, {"W", "SV", "K", "ERA", "WHIP"}),
    ("format=7x7_ops", {"R", "HR", "RBI", "SB", "AVG", "SO", "OPS"},
     {"W", "QS", "SV_HLD", "K", "ERA", "WHIP", "K_BB"}),
    ("format=custom&cats=SB&pcats=K_BB", {"SB"}, {"K_BB"}),
    ("format=points", set(), set()),
])
def test_selected_format_supplies_the_actual_hitter_and_pitcher_categories(query, hitters, pitchers):
    with site.app.test_request_context("/prospects?" + query):
        picked = site._prospect_production_cats(site.request.args)
    assert list(map(set, picked)) == [hitters, pitchers]


def test_board_counts_players_once_and_explains_full_rank_denominators(board):
    bat = prospect(21, "Two Way", 2, prospect_model_rank=1)
    arm = PublicSnapshotRow.from_snapshot({
        **bat.metadata, "id": "21-pitcher", "role": "pitcher", "positions": ["SP"],
        "prospect_rank": 1, "context": {"prospect_model_rank": 4},
    })
    site.dd_store._rows = [
        bat, arm, prospect(22, "Other One", 3, prospect_model_rank=2),
        prospect(23, "Other Two", 4, prospect_model_rank=3),
    ]
    for order in ("", "&rank_by=fantasy"):
        for query, count in (("", "3 of 3 prospects"), ("&search=Two+Way", "1 of 1 prospect")):
            html = board.get("/rankings?mode=prospects&limit=all" + order + query).get_data(as_text=True)
            assert count in html
            assert "4 ranked entries" in html and "separate hitting and pitching ranks" in html


def test_unrounded_order_only_breaks_ties_and_keeps_best_two_way_row(board):
    original = site.dd_store._rows[0]
    metadata = {**original.metadata, "value_by_preset": {"obp": 40}, "context": {"order_by_preset": {"obp": 18.1}}}
    # Equal display prices reverse the base order using comparable unrounded units.
    weaker = PublicSnapshotRow.from_snapshot({**metadata, "id": "same-arm", "rank": 1,
                                             "role": "pitcher", "positions": ["SP"]})
    stronger = PublicSnapshotRow.from_snapshot({**metadata, "id": "same-bat", "rank": 2,
                                               "context": {"order_by_preset": {"obp": 18.2}}})
    site.dd_store._rows = [weaker, stronger]
    with site.app.test_request_context("/prospects?format=obp&rank_by=fantasy"):
        valuation = site._prospect_valuation(site.request.args)
        rows = site._prospect_rows(limit=None, scouting=False, valuation=valuation)
    assert [row.id for row in rows] == ["same-bat"]
    assert valuation["rows"]["same-bat"] == {"rank": 1, "overall": 1, "value": 40}
    assert (valuation["fantasy_pool_size"], valuation["fantasy_pool_label"]) == (2, "prospect entries")
    assert (valuation["overall_pool_size"], valuation["overall_pool_label"]) == (2, "player entries")


@pytest.mark.parametrize(("query", "names"), [
    ("limit=10", ["North Leader", "North Estimate", "South Veteran", "North Unrated"]),
    ("limit=10&rank_by=fantasy", ["North Unrated", "South Veteran", "North Estimate", "North Leader"]),
])
def test_share_preview_svg_and_drawn_png_use_the_selected_order(board, monkeypatch, query, names):
    from PIL import ImageDraw
    from xml.etree import ElementTree

    preview = board.get("/prospects/share-card?" + query)
    assert preview.status_code == 200
    assert "/prospects/share-card.png?" + query.replace("&", "&amp;") in preview.get_data(as_text=True)

    svg = board.get("/prospects/share-card.svg?" + query)
    assert svg.status_code == 200
    root = ElementTree.fromstring(svg.data)
    labels = [node.text for node in root.findall(".//{*}text")]
    estimate_marker = f"#{names.index('North Estimate') + 1}*"
    assert [label for label in labels if label in names] == names
    assert estimate_marker in labels and any("* Draft estimate." in (label or "") for label in labels)
    assert root.findtext("{*}desc") == "Draft estimates: North Estimate."

    drawn = []
    draw_text = ImageDraw.ImageDraw.text

    def record_text(draw, position, text, *args, **kwargs):
        drawn.append(text)
        return draw_text(draw, position, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record_text)
    png = board.get("/prospects/share-card.png?" + query)
    assert png.status_code == 200
    assert png.data.startswith(b"\x89PNG\r\n\x1a\n")
    assert [text for text in drawn if text in names] == names
    assert estimate_marker in drawn and any("* Draft estimate." in text for text in drawn)


@pytest.mark.parametrize("order", ["default", "fantasy", "league"])
def test_pitcher_only_share_matches_the_filtered_export(board, order):
    from xml.etree import ElementTree

    arm = prospect(99, "Only Pitcher", 11, prospect_model_rank=50)
    site.dd_store._rows.append(PublicSnapshotRow.from_snapshot({
        **arm.metadata, "role": "pitcher", "positions": ["SP"],
    }))
    query = f"rank_by={order}&pool=pitcher"
    exported = board.get("/export?mode=prospects&" + query)
    assert [row["Player"] for row in csv.DictReader(io.StringIO(exported.get_data(as_text=True)))] == [arm.name]
    preview = board.get("/prospects/share-card?" + query).get_data(as_text=True)
    assert re.search(r'/prospects/share-card\.png\?[^"]*pool=pitcher', preview)
    svg = board.get("/prospects/share-card.svg?" + query)
    labels = {node.text for node in ElementTree.fromstring(svg.data).findall(".//{*}text")}
    assert labels & {row.name for row in site.dd_store._rows} == {arm.name}
