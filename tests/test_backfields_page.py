import json
import os
import time
from datetime import date
from types import SimpleNamespace

import pytest

import app as app_module


def _row(name, team, prospect_rank=None, dynasty_rank=None, value=0):
    return SimpleNamespace(
        id=name.lower().replace(" ", "-"),
        mlbam_id=None,
        name=name,
        team=team,
        positions=("SS",),
        position="SS",
        level="AA",
        prospect_rank=prospect_rank,
        dynasty_rank=dynasty_rank,
        dynasty_value=value,
        value=value,
        age=20,
        eta=2027,
        context={},
        metadata={},
        source_ranks={},
    )


def test_backfields_ahead_of_curve_uses_live_buys_graphic_source(monkeypatch):
    graphic_rows = [
        {
            "id": "buy-1",
            "name": "Buy Signal One",
            "team": "SEA",
            "pos": "SS",
            "level": "AA",
            "score": 57.2,
            "spark": {"points": "0,10 40,5 80,0"},
            "spark_label": "up +1.2 in 7d",
        },
        {
            "id": "buy-2",
            "name": "Buy Signal Two",
            "team": "BOS",
            "pos": "OF",
            "level": "A+",
            "score": 55.8,
            "spark": {"points": "0,10 40,7 80,2"},
            "spark_label": "up +0.5 in 7d",
        },
    ]
    monkeypatch.setattr(
        app_module,
        "_build_buys_page_context",
        lambda *_args, **_kwargs: {
            "graphic_rows": graphic_rows,
            "buy_data_source": "valucast_buys",
        },
    )

    ctx = app_module._build_backfields_page_context()

    expected = [row["name"] for row in graphic_rows]
    actual = [row["name"] for row in ctx["risers"][:5]]

    assert actual == expected
    assert all(row["source"] == "valucast_buys" for row in ctx["risers"])


def test_backfields_rankings_repopulate_undebuted_beyond_the_top_100_slice(monkeypatch):
    # 7/6: prospect_rows was a naive _prospect_rows()[:100] slice computed BEFORE any
    # debut filtering, so a "Not debuted" view could only ever show whatever survived
    # after hiding debuted rows out of that fixed top-100 window -- if the top 100
    # happened to be all-debuted, the filtered view showed ZERO rows even though
    # plenty of genuinely top-100-worthy undebuted prospects existed just past rank
    # 100. The main board already solved this for its own filter (row_filter applied
    # BEFORE the slice, in _apply_prospect_board_context) -- Backfields never got it.
    rows = []
    debuted_ids = {}
    for rank in range(1, 101):
        row = _row(f"Debuted {rank}", "BOS", prospect_rank=rank)
        row.mlbam_id = 800000 + rank
        debuted_ids[str(row.mlbam_id)] = "4 PA"
        rows.append(row)
    for rank in range(101, 161):
        row = _row(f"Prospect {rank}", "BOS", prospect_rank=rank)
        row.mlbam_id = 800000 + rank
        row.active_mlb_callup = rank == 101
        rows.append(row)
    fake_store = SimpleNamespace(
        generated_at="2026-07-06",
        is_available=True,
        get_all=lambda: rows,
        get_by_id=lambda _player_id: None,
    )
    monkeypatch.setattr(app_module, "dd_store", fake_store)
    monkeypatch.setattr(app_module, "_prospect_rows", lambda *args, **kwargs: rows)
    monkeypatch.setattr(app_module, "_prospect_tiers", lambda: {})
    monkeypatch.setattr(app_module, "_build_buys_page_context", lambda _size: {"graphic_rows": []})
    monkeypatch.setattr(app_module, "_build_team_board_context", lambda *args, **kwargs: {})
    monkeypatch.setattr(app_module, "_load_artifact", lambda _path: {})
    monkeypatch.setattr(app_module, "_debuted_prospect_ids", lambda: debuted_ids)
    monkeypatch.setattr(app_module, "_call_up_pulse_keys", lambda: frozenset())

    ctx = app_module._build_backfields_page_context()
    rankings = ctx["rankings"]
    undebuted = [row for row in rankings if not row["debuted"]]
    debuted = [row for row in rankings if row["debuted"]]

    # All 60 undebuted prospects must be present -- the old top-100-first slice would
    # have shown 0, since ranks 1-100 are entirely debuted in this fixture.
    assert len(undebuted) == 60
    assert {row["name"] for row in undebuted} == {f"Prospect {r}" for r in range(101, 161)}
    # The debuted subset is still capped at 100 (matches the pre-existing "top 100"
    # contract for that filter state) and true rank is preserved, not re-enumerated.
    assert len(debuted) == 100
    assert sorted(row["rank"] for row in rankings) == list(range(1, 161))


def test_backfields_rankings_expose_numeric_level_sort_weight(monkeypatch):
    rows = []
    for index, level in enumerate(("MLB", "AAA", "AA", "A+", "A", "CPX", None), 1):
        row = _row(f"{level or 'Unknown'} Prospect", "BOS", prospect_rank=index)
        row.level = level
        rows.append(row)
    fake_store = SimpleNamespace(
        generated_at="2026-06-25",
        is_available=True,
        get_all=lambda: rows,
        get_by_id=lambda _player_id: None,
    )
    monkeypatch.setattr(app_module, "dd_store", fake_store)
    monkeypatch.setattr(app_module, "_prospect_rows", lambda *args, **kwargs: rows)
    monkeypatch.setattr(app_module, "_prospect_tiers", lambda: {})
    monkeypatch.setattr(app_module, "_build_buys_page_context", lambda _size: {"graphic_rows": []})
    monkeypatch.setattr(app_module, "_build_team_board_context", lambda *args, **kwargs: {})
    monkeypatch.setattr(app_module, "_load_artifact", lambda _path: {})

    ctx = app_module._build_backfields_page_context()

    assert {
        row["level"]: row["level_sort"] for row in ctx["rankings"]
    } == {
        "MLB": 7,
        "AAA": 6,
        "AA": 5,
        "A+": 4,
        "A": 3,
        "CPX": 2,
        "-": 0,
    }


def test_backfields_callup_desk_and_stats_are_deeper_than_reference_stub():
    ctx = app_module._build_backfields_page_context()

    assert len(ctx["callups"]) >= 12
    assert len(ctx["stats"]["hitting"]) >= 12
    assert len(ctx["stats"]["pitching"]) >= 12


def test_backfields_callup_desk_excludes_already_debuted_prospects(monkeypatch):
    # 7/6: callup_rows never applied _prospect_has_debuted, so a rookie-eligible
    # player already on an MLB roster (or in the same-day call-up pulse) still showed
    # up "On the doorstep" -- a live self-contradiction with the same player being
    # flagged debuted=True in the rankings a few sections up on the same page.
    rows = []
    for rank, (name, debuted) in enumerate(
        [("On Deck", False), ("Already Debuted", True), ("Also Waiting", False)], 1
    ):
        row = _row(name, "BOS", prospect_rank=rank)
        row.level = "AAA"
        row.active_mlb_callup = debuted
        rows.append(row)
    fake_store = SimpleNamespace(
        generated_at="2026-07-06",
        is_available=True,
        get_all=lambda: rows,
        get_by_id=lambda _player_id: None,
    )
    monkeypatch.setattr(app_module, "dd_store", fake_store)
    monkeypatch.setattr(app_module, "_prospect_rows", lambda *args, **kwargs: rows)
    monkeypatch.setattr(app_module, "_prospect_tiers", lambda: {})
    monkeypatch.setattr(app_module, "_build_buys_page_context", lambda _size: {"graphic_rows": []})
    monkeypatch.setattr(app_module, "_build_team_board_context", lambda *args, **kwargs: {})
    monkeypatch.setattr(app_module, "_load_artifact", lambda _path: {})
    monkeypatch.setattr(app_module, "_debuted_prospect_ids", lambda: {})
    monkeypatch.setattr(app_module, "_call_up_pulse_keys", lambda: frozenset())

    ctx = app_module._build_backfields_page_context()

    desk_names = {c["name"] for c in ctx["callups"]}
    assert "Already Debuted" not in desk_names
    assert {"On Deck", "Also Waiting"} <= desk_names


def test_backfields_early_calls_preserve_archive_start_hedge_flag(monkeypatch):
    # 7/6: _shape_aotc dropped ahead_since_is_archive_start, so
    # templates/backfields.html's honest "tracked since ... may predate our records"
    # branch (for a streak that reaches back to day one of the tracking archive, whose
    # true length is unknown) was permanently dead -- every row rendered the stronger
    # "since ... unbroken streak, verifiable in the dated archive" claim instead.
    rows = [_row("Rank One", "BOS", prospect_rank=1)]
    fake_store = SimpleNamespace(
        generated_at="2026-07-06",
        is_available=True,
        get_all=lambda: rows,
        get_by_id=lambda _player_id: None,
    )
    aotc_payload = {
        "ahead_of_consensus": [
            {
                "name": "Rank One",
                "mlbam_id": None,
                "role": "hitter",
                "valucast_rank": 1,
                "consensus_rank": 50,
                "divergence": 49,
                "board_count": 3,
                "ahead_since": "2026-06-13",
                "ahead_since_is_archive_start": True,
                "days_ahead": 22,
            }
        ],
        "ahead_of_consensus_thin": [],
    }

    def fake_load_artifact(path):
        if str(path).endswith("valucast_ahead_of_consensus.json"):
            return aotc_payload
        return {}

    monkeypatch.setattr(app_module, "dd_store", fake_store)
    monkeypatch.setattr(app_module, "_prospect_rows", lambda *args, **kwargs: rows)
    monkeypatch.setattr(app_module, "_prospect_tiers", lambda: {})
    monkeypatch.setattr(app_module, "_build_buys_page_context", lambda _size: {"graphic_rows": []})
    monkeypatch.setattr(app_module, "_build_team_board_context", lambda *args, **kwargs: {})
    monkeypatch.setattr(app_module, "_load_artifact", fake_load_artifact)
    monkeypatch.setattr(app_module, "_debuted_prospect_ids", lambda: {})
    monkeypatch.setattr(app_module, "_call_up_pulse_keys", lambda: frozenset())

    ctx = app_module._build_backfields_page_context()

    calls = ctx.get("ahead_of_consensus") or []
    assert calls, "expected at least one shaped ahead_of_consensus row"
    assert calls[0]["ahead_since_is_archive_start"] is True


def test_active_mlb_roster_rows_invalidates_on_pulse_mtime_change(monkeypatch, tmp_path):
    # 7/6: _ACTIVE_ROSTER_ROWS cached its entire result forever (compute-once
    # global), while the call-up pulse file it reads refreshes intraday independent
    # of the morning build (confirmed live mtime skew between the pulse and the rest
    # of the daily build). A long-lived worker's first request would freeze "Got the
    # Call" from before a same-day promotion, even though the rankings' debuted flag
    # (which reads the pulse through the already-mtime-aware _load_artifact) would
    # correctly start flagging the newly-pulsed player -- two facts about the same
    # player disagreeing purely from cache-freshness skew, not real data.
    pulse_path = tmp_path / "valucast_call_up_pulse.json"
    pulse_path.write_text('{"by_identity": {}}', encoding="utf-8")
    monkeypatch.setattr(app_module, "_ACTIVE_ROSTER_PULSE_PATH", pulse_path)
    monkeypatch.setattr(app_module, "_ACTIVE_ROSTER_ROWS", None)
    monkeypatch.setattr(app_module, "dd_store", SimpleNamespace(is_available=True, get_all=lambda: []))

    assert app_module._active_mlb_roster_rows() == []

    pulse_path.write_text(
        json.dumps({"by_identity": {"1_hitter": {"name": "Fresh Callup"}}}),
        encoding="utf-8",
    )
    # Force a distinct mtime -- coarse filesystem mtime resolution could otherwise
    # make a same-tick rewrite look unchanged, which would mask the bug this test
    # exists to catch rather than exercise the real invalidation path.
    now_ns = time.time_ns()
    os.utime(pulse_path, ns=(now_ns, now_ns + 10_000_000_000))

    names = {r.get("name") for r in app_module._active_mlb_roster_rows()}
    assert names == {"Fresh Callup"}


def test_debuted_prospect_ids_invalidates_on_model_inputs_mtime_change(monkeypatch, tmp_path):
    # Same cache-freshness bug, same fix, applied to _debuted_prospect_ids: it also
    # cached forever in a bare "compute once" global.
    inputs_path = tmp_path / "prospect_model_inputs.json"
    inputs_path.write_text('{"mlb_service": []}', encoding="utf-8")
    monkeypatch.setattr(app_module, "_DEBUTED_PROSPECT_IDS_PATH", inputs_path)
    monkeypatch.setattr(app_module, "_DEBUTED_PROSPECT_IDS", None)

    assert app_module._debuted_prospect_ids() == {}

    inputs_path.write_text(
        json.dumps({"mlb_service": [{"mlbam_id": 42, "pa": 5, "graduated": False}]}),
        encoding="utf-8",
    )
    now_ns = time.time_ns()
    os.utime(inputs_path, ns=(now_ns, now_ns + 10_000_000_000))

    assert app_module._debuted_prospect_ids() == {"42": "5 PA"}


def test_team_board_org_normalization():
    assert app_module._canonical_team_board_org("KC") == "KC"
    assert app_module._canonical_team_board_org("KCR") == "KC"
    assert app_module._canonical_team_board_org("kcr") == "KC"
    assert app_module._canonical_team_board_org("SD") == "SDP"
    assert app_module._canonical_team_board_org("SF") == "SFG"
    assert app_module._canonical_team_board_org("TB") == "TBR"
    assert app_module._canonical_team_board_org("WSH") == "WSN"
    assert app_module._canonical_team_board_org("ATH") == "ATH"
    assert app_module._canonical_team_board_org("FA") is None
    assert app_module._canonical_team_board_org("") is None
    assert app_module._canonical_team_board_org(None) is None


def test_farm_rankings_sum_top_20_and_use_documented_tiebreaks(monkeypatch):
    bos = [
        _row(f"Boston {index}", "BOS", prospect_rank=index, value=1)
        for index in range(1, 22)
    ]
    bos[-1].dynasty_value = bos[-1].value = 999
    sea = [
        _row(f"Seattle {index}", "SEA", prospect_rank=100 + index, value=1)
        for index in range(1, 21)
    ]
    mil = [_row("Milwaukee One", "MIL", prospect_rank=50, value=30)]
    monkeypatch.setattr(
        app_module,
        "_team_board_prospect_rows",
        lambda rows=None: mil + bos + sea,
    )

    context = app_module._build_farm_rankings_context()

    assert context["available"] is True
    assert [system["org"] for system in context["systems"]] == ["MIL", "BOS", "SEA"]
    assert [system["rank"] for system in context["systems"]] == [1, 2, 3]
    assert context["systems"][1]["top20_value"] == 20.0
    assert context["systems"][1]["top100_count"] == 21
    assert context["systems"][1]["pool_count"] == 21
    assert [player["name"] for player in context["systems"][1]["top_prospects"]] == [
        "Boston 1",
        "Boston 2",
        "Boston 3",
    ]


def test_farm_rankings_sort_before_rounding_display_values(monkeypatch):
    monkeypatch.setattr(
        app_module,
        "_team_board_prospect_rows",
        lambda rows=None: [
            _row("Better Total", "BOS", prospect_rank=2, value=1.04),
            _row("Better Rank", "SEA", prospect_rank=1, value=1.01),
        ],
    )

    systems = app_module._build_farm_rankings_context()["systems"]

    assert [system["org"] for system in systems] == ["BOS", "SEA"]
    assert [system["top20_value"] for system in systems] == [1.0, 1.0]


def test_team_board_pool_uses_full_prospect_pool_not_top_200_slice():
    rows = [
        _row("Top Public", "BOS", prospect_rank=1, dynasty_rank=1, value=60),
        _row("Deep Prospect", "BOS", prospect_rank=650, dynasty_rank=650, value=12),
    ]

    ordered = app_module._team_board_prospect_rows(rows)

    assert [row.name for row in ordered] == ["Top Public", "Deep Prospect"]
    assert len(ordered) == 2


def test_team_board_pool_dedups_two_way_players_by_identity():
    # 7/6: a two-way player has separate hitter/pitcher store rows sharing one
    # mlbam_id (confirmed live: Sean Barnett, SDP, mlbam 826141). Undeduped, the org
    # pool count, picker pill, and top-N slice all double-counted him, and any
    # two-way player ranked inside an org's top-N would render as two identical rows.
    hitter = _row("Two Way Guy", "BOS", prospect_rank=5, dynasty_rank=5, value=40)
    hitter.mlbam_id = 999001
    pitcher = _row("Two Way Guy", "BOS", prospect_rank=2300, dynasty_rank=2300, value=5)
    pitcher.mlbam_id = 999001
    other = _row("Someone Else", "BOS", prospect_rank=10, dynasty_rank=10, value=30)
    other.mlbam_id = 999002

    ordered = app_module._team_board_prospect_rows([hitter, pitcher, other])

    assert len(ordered) == 2
    assert [row.name for row in ordered] == ["Two Way Guy", "Someone Else"]
    # The better-ranked (hitter) role is the one kept.
    assert ordered[0] is hitter


def test_team_board_sort_places_ranked_rows_before_fallback_rows():
    rows = [
        _row("Dynasty Only", "BOS", prospect_rank=None, dynasty_rank=20, value=20),
        _row("Ranked Prospect", "BOS", prospect_rank=5, dynasty_rank=50, value=50),
    ]

    ordered = app_module._team_board_prospect_rows(rows)

    assert [row.name for row in ordered] == ["Ranked Prospect", "Dynasty Only"]


def test_team_board_system_summary_uses_top_20_value_roles_levels_and_positive_risers():
    rows = [
        _row(f"Boston {index}", "BOS", prospect_rank=index, value=21 - index)
        for index in range(1, 21)
    ]
    levels = ("AAA", "AA", "A+", "A", "ROK")
    for index, row in enumerate(rows):
        row.level = levels[index % len(levels)]
        if index % 4 == 0:
            row.positions = ("P",)
            row.position = "P"
            row.role = "pitcher"
    outside_top20 = _row("Boston 21", "BOS", prospect_rank=21, value=0)
    outside_top20.level = "DSL"
    rows.append(outside_top20)
    movements = {
        "name:boston 2|team:BOS": {"rank_delta_7d": 4},
        "name:boston 3|team:BOS": {"rank_delta_7d": -8},
        "name:boston 4|team:BOS": {"rank_delta_7d": 2},
    }

    summary = app_module._team_board_system_summary(rows, movements)

    assert summary["top20_value"] == 210.0
    assert summary["top5_concentration_pct"] == 42.9
    assert summary["top20_hitters"] == 15
    assert summary["top20_pitchers"] == 5
    assert summary["levels"] == [
        {"level": "AAA", "count": 4},
        {"level": "AA", "count": 4},
        {"level": "A+", "count": 4},
        {"level": "A", "count": 4},
        {"level": "ROK", "count": 4},
    ]
    assert [row["name"] for row in summary["risers"]] == ["Boston 2", "Boston 4"]
    assert [row["move"]["sort"] for row in summary["risers"]] == [4.0, 2.0]


def test_team_board_move_labels_only_claim_a_known_window():
    known = app_module._team_board_move_from_signal({"rank_delta_7d": 3})
    fallback = app_module._team_board_move_from_signal({"rank_delta": 3})

    assert known["window_label"] == "7 days"
    assert fallback["window_label"] == "recent snapshot"


def test_team_board_buys_respect_ahead_of_curve_hold(monkeypatch):
    monkeypatch.setattr(app_module, "AHEAD_OF_THE_CURVE_HOLD", True)
    payload = {
        "board": [
            {"rank": 1, "team": "BOS", "name": "Held Buy"},
        ]
    }

    assert app_module._team_board_buys("BOS", payload=payload) == []


def test_team_board_buys_are_org_filtered_ranked_and_fail_open():
    payload = {
        "board": [
            {
                "rank": 3,
                "team": "BOS",
                "name": "Third Buy",
                "player_id": "vc_prospect_3_hitter",
                "score": 52.4,
                "reason": "Young runway",
                "availability_status": "available",
            },
            {
                "rank": 1,
                "team": "BOS",
                "name": "First Buy",
                "player_id": "vc_prospect_1_hitter",
                "score": 61.2,
                "reason": "Underlying skill",
                "availability_status": "available",
            },
            {"rank": 2, "team": "SEA", "name": "Other Org"},
        ]
    }

    buys = app_module._team_board_buys("BOS", payload=payload)

    assert [row["name"] for row in buys] == ["First Buy", "Third Buy"]
    assert buys[0]["url"] == "/player/vc_prospect_1_hitter?mode=prospects"
    assert buys[0]["reason"] == "Underlying skill"
    assert app_module._team_board_buys("BOS", payload={}) == []


def test_team_board_context_groups_by_mlb_org_not_affiliate(monkeypatch):
    rows = [
        _row("Portland Guy", "BOS", prospect_rank=1, dynasty_rank=1, value=60),
        _row("Worcester Guy", "BOS", prospect_rank=2, dynasty_rank=2, value=55),
        _row("Kansas City Guy", "KCR", prospect_rank=3, dynasty_rank=3, value=50),
        _row("Free Agent Guy", "FA", prospect_rank=4, dynasty_rank=4, value=45),
    ]
    rows[0].context = {"stat_line_team": "Portland Sea Dogs"}
    rows[1].context = {"stat_line_team": "Worcester Red Sox"}
    rows[2].context = {"stat_line_team": "Omaha Storm Chasers"}

    monkeypatch.setattr(app_module, "_team_board_prospect_rows", lambda rows_arg=None: rows)
    monkeypatch.setattr(app_module, "_team_board_movements", lambda: {})

    board = app_module._build_team_board_context("BOS", limit=20)
    assert board["selected"]["org"] == "BOS"
    assert [row["name"] for row in board["rows"]] == ["Portland Guy", "Worcester Guy"]
    assert board["rows"][0]["affiliate"] == "Portland Sea Dogs"
    assert board["rows"][0]["team"] == "BOS"
    assert board["rows"][0]["org_rank"] == 1
    assert board["rows"][1]["org_rank"] == 2

    kc_board = app_module._build_team_board_context("KCR", limit=20)
    assert kc_board["selected"]["org"] == "KC"
    assert [row["name"] for row in kc_board["rows"]] == ["Kansas City Guy"]

    all_teams = {team["org"] for team in board["teams"]}
    assert "FA" not in all_teams


def test_team_board_uses_current_affiliate_when_snapshot_org_is_missing(monkeypatch):
    rows = [
        _row("David Sandlin", "FA", prospect_rank=1, dynasty_rank=1, value=40),
    ]
    rows[0].context = {"stat_line_team": "Charlotte Knights"}

    monkeypatch.setattr(app_module, "_team_board_prospect_rows", lambda rows_arg=None: rows)
    monkeypatch.setattr(app_module, "_team_board_movements", lambda: {})

    white_sox = app_module._build_team_board_context("CHW", limit=20)
    assert white_sox["selected"]["org"] == "CHW"
    assert [row["name"] for row in white_sox["rows"]] == ["David Sandlin"]
    assert white_sox["rows"][0]["team"] == "CHW"
    assert white_sox["rows"][0]["affiliate"] == "Charlotte Knights"

    with pytest.raises(KeyError):
        app_module._build_team_board_context("BOS", limit=20)


def test_team_board_prefers_current_snapshot_org_over_stale_fantrax(monkeypatch):
    rows = [
        _row("Anthony Eyanson", "BAL", prospect_rank=1, dynasty_rank=1, value=40),
    ]
    rows[0].context = {"stat_line_team": "Chesapeake Baysox"}

    monkeypatch.setattr(app_module, "_team_board_current_roster_org", lambda row: "BOS")

    assert app_module._team_board_org_for(rows[0]) == "BAL"


def test_team_board_uses_roster_when_snapshot_org_is_missing_and_affiliate_historical(monkeypatch):
    rows = [
        _row("Brandon Clarke", "FA", prospect_rank=1, dynasty_rank=1, value=40),
    ]
    rows[0].context = {
        "stat_line_team": "Greenville Drive",
        "stat_line_sample_season": 2025,
        "stat_line_source_kind": "latest_milb_history",
    }

    monkeypatch.setattr(app_module, "_team_board_prospect_rows", lambda rows_arg=None: rows)
    monkeypatch.setattr(app_module, "_team_board_movements", lambda: {})
    monkeypatch.setattr(app_module, "_team_board_current_roster_org", lambda row: "STL", raising=False)

    cardinals = app_module._build_team_board_context("STL", limit=20)
    assert cardinals["selected"]["org"] == "STL"
    assert [row["name"] for row in cardinals["rows"]] == ["Brandon Clarke"]
    assert cardinals["rows"][0]["team"] == "STL"
    assert cardinals["rows"][0]["affiliate"] == "Greenville Drive"

    with pytest.raises(KeyError):
        app_module._build_team_board_context("BOS", limit=20)


def test_team_board_does_not_assign_org_from_historical_affiliate(monkeypatch):
    rows = [
        _row("Orelvis Martinez", "FA", prospect_rank=1, dynasty_rank=1, value=40),
    ]
    rows[0].context = {
        "stat_line_team": "Buffalo Bisons",
        "stat_line_sample_season": 2025,
        "stat_line_source_kind": "latest_milb_history",
    }

    monkeypatch.setattr(app_module, "_team_board_prospect_rows", lambda rows_arg=None: rows)
    monkeypatch.setattr(app_module, "_team_board_movements", lambda: {})
    monkeypatch.setattr(app_module, "_team_board_current_roster_org", lambda row: None)

    assert app_module._team_board_org_for(rows[0]) is None
    with pytest.raises(KeyError):
        app_module._build_team_board_context("TOR", limit=20)


def test_team_board_includes_org_callups_and_reports(monkeypatch):
    rows = [
        _row("Portland Guy", "BOS", prospect_rank=1, dynasty_rank=1, value=60),
        _row("Worcester Guy", "BOS", prospect_rank=2, dynasty_rank=2, value=55),
        _row("Kansas City Guy", "KCR", prospect_rank=3, dynasty_rank=3, value=50),
    ]
    rows[0].level = "AAA"
    rows[0].eta = date.today().year  # This year -> On the doorstep
    repository = {
        "generated_at": "2026-06-22",
        "reports": [
            {
                "identity_key": "name:portland guy|team:BOS",
                "name": "Portland Guy",
                "positions": ["SS"],
                "level": "AAA",
                "team": "BOS",
                "report_status": "fresh_look",
                "report": "Smooth actions, advanced bat.",
            }
        ],
    }
    monkeypatch.setattr(app_module, "_team_board_prospect_rows", lambda rows_arg=None: rows)
    monkeypatch.setattr(app_module, "_team_board_movements", lambda: {})
    monkeypatch.setattr(app_module, "_load_artifact", lambda _path: repository)

    board = app_module._build_team_board_context("BOS", limit=20)

    callup_names = [c["name"] for c in board["callups"]]
    assert "Portland Guy" in callup_names
    assert "Kansas City Guy" not in callup_names  # org-filtered
    doorstep = next(c for c in board["callups"] if c["name"] == "Portland Guy")
    assert doorstep["status"] == "On the doorstep"

    assert [r["name"] for r in board["reports"]] == ["Portland Guy"]
    assert board["reports"][0]["line"] == "Smooth actions, advanced bat."

    empty = app_module._build_team_board_context()
    assert empty["callups"] == []
    assert empty["reports"] == []


def test_team_board_rows_expose_numeric_level_sort_weight():
    rows = []
    for index, level in enumerate(("MLB", "AAA", "AA", "A+", "A", "CPX", None), 1):
        row = _row(f"{level or 'Unknown'} Prospect", "BOS", prospect_rank=index)
        row.level = level
        rows.append(row)

    rendered = [
        app_module._team_board_row(row, index, {}, {})
        for index, row in enumerate(rows, 1)
    ]

    assert {
        row["level"]: row["level_sort"] for row in rendered
    } == {
        "MLB": 7,
        "AAA": 6,
        "AA": 5,
        "A+": 4,
        "A": 3,
        "CPX": 2,
        "-": 0,
    }


def test_team_board_current_roster_org_reads_unique_fantrax_team(tmp_path, monkeypatch):
    path = tmp_path / "fantrax.csv"
    path.write_text(
        '"ID","Player","Team","Position","Roster Status"\n'
        '"*1*","Brandon Clarke","STL","SP","Minors"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(app_module, "_TEAM_BOARD_FANTRAX_FILES", (path,))
    app_module._team_board_current_roster_org_lookup.cache_clear()
    try:
        assert app_module._team_board_current_roster_org(_row("Brandon Clarke", "BOS")) == "STL"
    finally:
        app_module._team_board_current_roster_org_lookup.cache_clear()


def test_backfields_callup_desk_explains_why_each_player_is_listed():
    ctx = app_module._build_backfields_page_context()

    assert ctx["callups"]
    for player in ctx["callups"][:8]:
        assert player["sort_score"] > 0
        assert player["status"] in {"On the doorstep", "Near-term watch", "Monitor"}
        assert player["why"]
        assert player["value"] in player["why"]


def test_backfields_scouting_feed_has_enough_latest_looks():
    ctx = app_module._build_backfields_page_context()

    assert len(ctx["scouting_reports"]) >= 6
