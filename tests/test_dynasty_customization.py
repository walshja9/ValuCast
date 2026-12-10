import csv
import io
import os
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import app as app_module
from app import _compute_dynasty_dollars, app as flask_app
from web.dynasty_models import DynastyRankingRow
from web.league_settings import LeagueSettings, parse_league_settings
from web.public_snapshot_models import PublicSnapshotRow
from werkzeug.datastructures import MultiDict


def _row(i, value):
    return DynastyRankingRow(
        id=f"p{i}", name=f"Player {i}", player_type="mlb", positions=("OF",),
        team="NYY", age=27, dynasty_rank=i, dynasty_value=value,
        status="mlb", mlbam_id=None,
    )


def _snapshot_row(row_id, name, rank, value, positions=("OF",), player_type="mlb",
                  value_by_preset=None):
    return PublicSnapshotRow(
        id=row_id,
        name=name,
        player_type=player_type,
        positions=positions,
        team="NYY",
        age=27,
        rank=rank,
        value=value,
        value_scale="0_150",
        value_source="test",
        confidence=None,
        updated_at="2026-06-24",
        mlbam_id=None,
        value_by_preset=value_by_preset or {},
    )


class _PresetValueStore:
    is_available = True
    generated_at = "2026-06-24T00:00:00Z"
    schema_version = "1.1"

    def __init__(self, rows):
        self._rows = sorted(rows, key=lambda row: row.dynasty_rank)

    def get_all(self):
        return list(self._rows)

    def get_by_id(self, player_id):
        return next((row for row in self._rows if row.id == player_id), None)

    def filter(self, player_type=None, position=None, search=None, pool=None):
        rows = self._rows
        if player_type:
            rows = [row for row in rows if row.player_type == player_type]
        if pool == "prospect":
            rows = [row for row in rows if row.is_prospect]
        elif pool == "mlb":
            rows = [row for row in rows if not row.is_prospect]
        if position:
            rows = [row for row in rows if position in row.positions]
        if search:
            query = search.lower()
            rows = [row for row in rows if query in row.name.lower()]
        return list(rows)


class TestDynastyDollars(unittest.TestCase):
    def setUp(self):
        # 10 players, values 100, 90, ..., 10
        self.rows = [_row(i + 1, 100 - 10 * i) for i in range(10)]

    def test_budget_conserved(self):
        # 2 teams x 3 roster = 6 rostered; total budget 2 x 100 = 200
        s = LeagueSettings(teams=2, budget=100, roster=3, pslots=0)
        dollars = _compute_dynasty_dollars(self.rows, s)
        rostered = [dollars[f"p{i}"] for i in range(1, 7)]
        self.assertAlmostEqual(sum(rostered), 200.0, delta=0.5)

    def test_parsed_30_team_settings_reach_dollars(self):
        rows = [_row(i, 1000 - i) for i in range(1, 302)]
        settings = parse_league_settings({"teams": "30", "roster": "10"})
        dollars = _compute_dynasty_dollars(rows, settings)
        self.assertEqual(settings.total_budget, 6000)
        self.assertEqual(dollars["p300"], 1.0)
        self.assertEqual(dollars["p301"], 0.0)
        self.assertAlmostEqual(sum(dollars.values()), 6000.0, delta=15.0)

    def test_roster_capped_at_budget_funds_every_slot(self):
        settings = parse_league_settings({"teams": "4", "budget": "100", "roster": "101"})
        rows = [_row(i, 100 - i / 10) for i in range(1, 402)]
        dollars = _compute_dynasty_dollars(rows, settings)
        self.assertEqual({dollars[row.id] for row in rows[:400]}, {1.0})
        self.assertEqual(dollars["p401"], 0.0)

    def test_below_cutoff_is_zero(self):
        s = LeagueSettings(teams=2, budget=100, roster=3, pslots=0)
        dollars = _compute_dynasty_dollars(self.rows, s)
        for i in range(7, 11):
            self.assertEqual(dollars[f"p{i}"], 0.0)

    def test_rostered_minimum_one_dollar(self):
        s = LeagueSettings(teams=2, budget=100, roster=3, pslots=0)
        dollars = _compute_dynasty_dollars(self.rows, s)
        # p6 (value 50) sits AT the cutoff: value - replacement = 0, floor kicks in
        self.assertEqual(dollars["p6"], 1.0)

    def test_hand_computed_top_player(self):
        # replacement value = value at rank 6 = 50.
        # surplus: p1..p5 = 50,40,30,20,10 (sum 150). Budget above the $1 floors
        # = 200 - 6 = 194. p1 = 1 + 50/150 * 194 = 65.67
        s = LeagueSettings(teams=2, budget=100, roster=3, pslots=0)
        dollars = _compute_dynasty_dollars(self.rows, s)
        self.assertAlmostEqual(dollars["p1"], 65.7, delta=0.1)

    def test_league_size_moves_dollars(self):
        small = _compute_dynasty_dollars(self.rows, LeagueSettings(2, 100, 3, 0))
        deep = _compute_dynasty_dollars(self.rows, LeagueSettings(2, 100, 5, 0))
        # Deeper league -> more rostered players to share budget -> top player worth less
        self.assertLess(deep["p1"], small["p1"])

    def test_cutoff_beyond_pool_all_rostered(self):
        s = LeagueSettings(teams=12, budget=200, roster=26, pslots=0)  # cutoff 312 > 10 rows
        dollars = _compute_dynasty_dollars(self.rows, s)
        self.assertTrue(all(dollars[f"p{i}"] >= 1.0 for i in range(1, 11)))
        self.assertAlmostEqual(sum(dollars.values()), 12 * 200, delta=1.0)

    def test_unsorted_input_handled(self):
        s = LeagueSettings(teams=2, budget=100, roster=3, pslots=0)
        expected = _compute_dynasty_dollars(self.rows, s)
        shuffled = list(reversed(self.rows))
        self.assertEqual(_compute_dynasty_dollars(shuffled, s), expected)


class TestTierPool(unittest.TestCase):
    def test_below_cutoff_rows_get_last_tier_not_zero(self):
        rows = [_row(i + 1, 150 - i) for i in range(30)]
        s = LeagueSettings(teams=2, budget=100, roster=10, pslots=0)  # cutoff 20
        from app import _dynasty_tiers_for
        tiers = _dynasty_tiers_for(rows, s)
        max_tier = max(tiers.values())
        for i in range(21, 31):
            self.assertEqual(tiers[f"p{i}"], max_tier)
        self.assertNotIn(0, tiers.values())


class TestDynastyPresetValueContext(unittest.TestCase):
    def setUp(self):
        self.original_store = app_module.dd_store
        self.original_flag = os.environ.get("VALUCAST_DYNASTY_PRESET_VALUE")
        app_module.dd_store = _PresetValueStore([
            _snapshot_row("ace", "Default Ace", 1, 120.0, positions=("SP",),
                          value_by_preset={"5x5": 120.0, "sv_hld": 95.0}),
            _snapshot_row("bat", "Default Bat", 2, 110.0,
                          value_by_preset={"5x5": 110.0, "sv_hld": 100.0}),
            _snapshot_row("prospect", "Fallback Prospect", 3, 80.0,
                          player_type="prospect"),
            _snapshot_row("reliever", "Hold Reliever", 4, 70.0, positions=("RP",),
                          value_by_preset={"5x5": 70.0, "sv_hld": 140.0}),
        ])
        self.z_patch = patch("app._dynasty_z_map", return_value={})
        self.z_patch.start()

    def tearDown(self):
        self.z_patch.stop()
        app_module.dd_store = self.original_store
        if self.original_flag is None:
            os.environ.pop("VALUCAST_DYNASTY_PRESET_VALUE", None)
        else:
            os.environ["VALUCAST_DYNASTY_PRESET_VALUE"] = self.original_flag

    def _set_flag(self, enabled):
        os.environ["VALUCAST_DYNASTY_PRESET_VALUE"] = "1" if enabled else "0"

    def test_tolle_rank_uses_all_primary_starters_under_search_and_position_filter(self):
        rows = [
            _snapshot_row("skubal", "Tarik Skubal", 18, 92, ("SP",), value_by_preset={"sv_hld": 85}),
            _snapshot_row("swing", "Swing Arm", 25, 90, ("RP", "SP")),
            _snapshot_row("starter", "Third Starter", 70, 80, ("SP",), value_by_preset={"sv_hld": 60}),
            _snapshot_row("tolle", "Payton Tolle", 93, 70, ("SP",), value_by_preset={"sv_hld": 78}),
        ]
        source = _PresetValueStore(rows)
        source.generated_at = "rank-filter-fixture"
        client = flask_app.test_client()
        self._set_flag(True)
        with patch.object(app_module, "dd_store", source), patch.object(app_module.store, "get_all", return_value=[]), \
             patch("app._artifact_context_for_row", return_value={}), patch("app._dynasty_stats_map", return_value={}):
            for preset, expected in ((None, 3), ("sv_hld", 2)):
                query = dict(mode="dd_dynasty", pool="pitcher", position="SP", search="Tolle")
                if preset:
                    query["preset"] = preset
                full = self._context(*([("preset", preset)] if preset else []))["dd_rows"]
                self.assertEqual([p.id for p in full if p.positions[0] == "SP"].index("tolle") + 1, expected)
                board = client.get("/rankings", query_string=query).get_data(as_text=True)
                self.assertIn(f'SP<sub>{expected}</sub>', board)
                self.assertNotIn("Tarik Skubal", board)
                card = client.get("/player/tolle", query_string=query, headers={"HX-Request": "true"})
                self.assertIn(f'<dt>SP rank</dt><dd>#{expected}</dd>', card.get_data(as_text=True))
                with patch("app._player_value_card_png", return_value=b"png") as render:
                    response = client.get("/dynasty/player-card/tolle.png", query_string=query)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(render.call_args.args[1]["card_position_rank"], expected)

    def test_compare_uses_role_projections_board_tint_and_lower_era_winner(self):
        client = flask_app.test_client()
        stats = {"ace": {"ERA": 2.5}, "reliever": {"ERA": 3.2}, "bat": {"HR": 26}}
        scores = {"ace": {"ERA": -1.5}, "reliever": {"ERA": -.5}, "bat": {"HR": 2}}
        query = dict(mode="dd_dynasty", p1="ace", pcats="ERA", cats="HR", search="other")
        with patch("app._dynasty_vc_season", return_value=None), patch(
            "app._dynasty_stats_map", return_value=stats
        ), patch("app._dynasty_z_map", return_value=scores):
            paired = client.get("/compare", query_string={**query, "p2": "reliever"}).get_data(as_text=True)
            era = paired.split('<th scope="row">ERA</th>')[1].split('</tr>')[0]
            self.assertIn('class="compare-best"', era.split("</td>")[0])
            self.assertIn('--stat-tone:var(--hot);--tint:18.0%', era)
            self.assertNotIn('class="compare-best"', era.split("</td>")[1])
            mixed = client.get("/compare", query_string={**query, "p2": "bat"}).get_data(as_text=True)
            self.assertIn("Position rank", mixed)
            for label, value in (("HR", "26"), ("ERA", "2.50")):
                row = mixed.split(f'<th scope="row">{label}</th>')[1].split('</tr>')[0]
                self.assertIn(f'>{value}</span>', row)
                self.assertIn('>—</span>', row)
                self.assertNotIn('class="compare-best"', row)
            for preset, included, excluded in (("5x5", "AVG", "OBP"), ("obp", "OBP", "AVG")):
                args = dict(mode="dd_dynasty", p1="bat", p2="ace", preset=preset)
                html = client.get("/compare", query_string=args).get_data(as_text=True)
                self.assertIn(f'<th scope="row">{included}</th>', html)
                self.assertNotIn(f'<th scope="row">{excluded}</th>', html)
            args = dict(mode="dd_dynasty", p1="bat", p2="ace", preset="points")
            points = client.get("/compare", query_string=args).get_data(as_text=True)
            for label in ("HR", "OPS", "ERA", "K/BB"):
                self.assertIn(f'<th scope="row">{label}</th>', points)
            custom = client.get("/compare", query_string={**args, "cats": "HR", "pcats": "ERA"}).get_data(as_text=True)
            self.assertIn('<th scope="row">HR</th>', custom)
            self.assertIn('<th scope="row">ERA</th>', custom)
            self.assertNotIn('<th scope="row">OPS</th>', custom)
            self.assertNotIn('<th scope="row">K/BB</th>', custom)

    def _context(self, *pairs):
        args = MultiDict([
            ("teams", "2"),
            ("budget", "100"),
            ("roster", "2"),
            *pairs,
        ])
        return app_module._build_dynasty_context(args)

    def _ids(self, ctx):
        return [row.id for row in ctx["dd_rows"]]

    def _assert_same_board(self, left, right):
        self.assertEqual(left["dynasty_dollars"], right["dynasty_dollars"])
        self.assertEqual(left["tiers"], right["tiers"])
        self.assertEqual(self._ids(left), self._ids(right))

    def test_enabled_sv_hld_preset_moves_reliever_dollars_and_order(self):
        self._set_flag(True)
        default = self._context()
        sv_hld = self._context(("preset", "sv_hld"))

        self.assertEqual(sv_hld["active_preset"], "sv_hld")
        self.assertTrue(sv_hld["preset_value_enabled"])
        self.assertFalse(sv_hld["custom_cats_active"])
        self.assertEqual(sv_hld["dynasty_value_presets"],
                         ["5x5", "obp", "6x6", "sv_hld", "7x7", "7x7_ops", "points"])
        self.assertGreater(
            sv_hld["dynasty_dollars"]["reliever"],
            default["dynasty_dollars"]["reliever"],
        )
        self.assertGreater(
            self._ids(default).index("reliever"),
            self._ids(sv_hld).index("reliever"),
        )
        self.assertEqual(self._ids(sv_hld)[0], "reliever")
        self.assertEqual(sv_hld["preset_rank_by_id"]["reliever"], 1)

    def test_enabled_5x5_preset_matches_default_order_and_dollars(self):
        self._set_flag(True)
        default = self._context()
        five_by_five = self._context(("preset", "5x5"))

        self.assertEqual(five_by_five["active_preset"], "5x5")
        self._assert_same_board(five_by_five, default)

    def test_flag_off_sv_hld_preset_matches_default(self):
        self._set_flag(False)
        default = self._context()
        sv_hld = self._context(("preset", "sv_hld"))

        self.assertIsNone(sv_hld["active_preset"])
        self.assertFalse(sv_hld["preset_value_enabled"])
        self.assertEqual(sv_hld["preset_rank_by_id"], {})
        self._assert_same_board(sv_hld, default)

    def test_unknown_preset_with_flag_on_matches_default(self):
        self._set_flag(True)
        default = self._context()
        garbage = self._context(("preset", "garbage"))

        self.assertIsNone(garbage["active_preset"])
        self.assertTrue(garbage["preset_value_enabled"])
        self.assertEqual(garbage["preset_rank_by_id"], {})
        self._assert_same_board(garbage, default)

    def _detail(self, player_id, *pairs):
        with patch.object(app_module.store, "get_all", return_value=[]), \
             patch("app._artifact_context_for_row", return_value={}):
            return app_module._build_dynasty_player_detail_context(
                player_id, MultiDict(pairs),
            )

    def test_dynasty_detail_headline_uses_selected_preset_value_and_rank(self):
        self._set_flag(True)
        board = self._context(("preset", "sv_hld"))
        detail = self._detail("reliever", ("preset", "sv_hld"))

        self.assertEqual(detail["active_preset"], board["active_preset"])
        self.assertEqual(detail["headline_value"], 140.0)
        self.assertEqual(detail["headline_rank"], board["preset_rank_by_id"]["reliever"])
        self.assertEqual(detail["headline_rank"], 1)
        self.assertEqual(detail["preset_label"], "SV+HLD")

    def test_invalid_or_disabled_detail_preset_falls_back(self):
        for enabled, pairs in (
            (True, ()),
            (True, (("preset", "bogus"),)),
            (False, (("preset", "sv_hld"),)),
        ):
            with self.subTest(enabled=enabled, pairs=pairs):
                self._set_flag(enabled)
                detail = self._detail("reliever", *pairs)
                self.assertIsNone(detail["active_preset"])
                self.assertEqual(detail["headline_value"], 70.0)
                self.assertEqual(detail["headline_rank"], 4)
                self.assertIsNone(detail["preset_label"])

    def test_untuned_detail_value_uses_board_rank_and_no_tuned_value_label(self):
        self._set_flag(True)
        detail = self._detail("bat", ("preset", "7x7_ops"))

        self.assertEqual(detail["active_preset"], "7x7_ops")
        self.assertEqual(detail["headline_value"], 110.0)
        self.assertEqual(detail["headline_rank"], self._context(("preset", "7x7_ops"))["preset_rank_by_id"]["bat"])
        self.assertIsNone(detail["preset_label"])

    def test_legacy_detail_row_keeps_base_headline_with_a_selected_preset(self):
        self._set_flag(True)
        legacy = _row(1, 88.0)
        with patch.object(app_module, "dd_store", _PresetValueStore([legacy])):
            detail = self._detail(legacy.id, ("preset", "sv_hld"))

        self.assertEqual(detail["headline_value"], 88.0)
        self.assertEqual(detail["headline_rank"], 1)
        self.assertIsNone(detail["preset_label"])

    def test_preset_rank_cache_is_shared_and_refreshes_with_feed_generation(self):
        self._set_flag(True)
        with patch.object(app_module.dd_store, "generated_at", "rank-test-first"), \
             patch.object(app_module.dd_store, "get_all", wraps=app_module.dd_store.get_all) as get_all:
            ranks = app_module._preset_rank_by_id("sv_hld")
            self.assertEqual(ranks["reliever"], 1)
            self.assertIs(app_module._preset_rank_by_id("sv_hld"), ranks)
            self.assertEqual(get_all.call_count, 1)
            with patch.object(app_module.dd_store, "generated_at", "rank-test-next"):
                refreshed = app_module._preset_rank_by_id("sv_hld")
            self.assertEqual(refreshed, ranks)
            self.assertIsNot(refreshed, ranks)
            self.assertEqual(get_all.call_count, 2)

    def test_export_uses_the_selected_preset_rank_value_and_dollars(self):
        self._set_flag(True)
        context = self._context(("preset", "sv_hld"))
        with flask_app.test_request_context(
            "/export?mode=dd_dynasty&teams=2&budget=100&roster=2&preset=sv_hld"
        ):
            response = app_module.export_csv()
        rows = list(csv.DictReader(io.StringIO(response.get_data(as_text=True))))
        self.assertEqual([row["Player"] for row in rows],
                         [row.name for row in context["dd_rows"]])
        for exported, row in zip(rows, context["dd_rows"]):
            self.assertEqual(int(exported["Overall Dynasty Rank"]),
                             context["preset_rank_by_id"][row.id])
            self.assertEqual(float(exported["Dynasty Value"]), row.value_for("sv_hld"))
            self.assertEqual(float(exported["Dynasty $"]), context["dynasty_dollars"][row.id])


class TestProspectDynastyValueBoard(unittest.TestCase):
    def setUp(self):
        # AUDIT: scouting order bat/arm -> published P# arm/bat from 47.93 > 43.21.
        self.rows = [
            replace(_snapshot_row("arm", "Curve Arm", 1, 47.93,
                                  player_type="prospect", positions=("SP",),
                                  value_by_preset={"sv_hld": 45.0}),
                    prospect_rank=1, context={"prospect_model_score": 70.0, "prospect_model_rank": 2}),
            replace(_snapshot_row("bat", "Curve Bat", 2, 43.21,
                                  player_type="prospect",
                                  value_by_preset={"sv_hld": 40.0}),
                    prospect_rank=2, context={"prospect_model_score": 80.0, "prospect_model_rank": 1}),
        ]
        patcher = patch.object(app_module, "dd_store", _PresetValueStore(self.rows))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_combined_download_preserves_clean_format_rank_when_filtered(self):
        arm, bat = self.rows
        arm = replace(arm, value_by_preset={"sv_hld": 30.0},
                      context={"fantasy_prospect_rank_by_preset": {"5x5": 1, "sv_hld": 2}})
        with patch.object(app_module, "dd_store", _PresetValueStore([arm, bat])), \
             patch.object(_PresetValueStore, "generated_at", "clean-format-rank-fixture"), \
             patch.dict(os.environ, {"VALUCAST_DYNASTY_PRESET_VALUE": "1"}), \
             patch("app._dynasty_z_map", return_value={}), \
             flask_app.test_request_context("/export?mode=dd_dynasty&preset=sv_hld&search=Curve+Arm"):
            rows = list(csv.DictReader(io.StringIO(app_module.export_csv().get_data(as_text=True))))
        self.assertEqual([(r["Player"], r["Prospect Rank"]) for r in rows], [("Curve Arm", "2")])

    def test_prospect_score_keeps_model_zero_and_falls_back_for_legacy_snapshots(self):
        row = self.rows[0]
        self.assertEqual(row.prospect_score, 70.0)
        self.assertEqual(replace(row, context={"prospect_model_score": 0.0}).prospect_score, 0.0)
        self.assertIsNone(replace(row, context={}).prospect_score)
        legacy = replace(row, context={}, value_source="prospect_model_v0_6")
        self.assertEqual(legacy.prospect_score, legacy.value)

    def test_prospect_order_and_rank_band_tiers_use_published_value_order(self):
        # AUDIT: model order bat/arm -> published P# arm/bat (47.93 > 43.21).
        self.assertEqual([row.id for row in app_module._prospect_rows()], ["arm", "bat"])
        self.assertEqual(app_module._prospect_tiers(), {"bat": 1, "arm": 1})
        before = [replace(row, value=row.prospect_score) for row in self.rows]
        with patch.object(app_module, "dd_store", _PresetValueStore(before)):
            self.assertEqual([row.id for row in app_module._prospect_rows()], ["arm", "bat"])
            self.assertEqual(app_module._prospect_tiers(), {"bat": 1, "arm": 1})

    def test_prospect_tiles_only_reference_canonical_assets_and_published_rank_bands(self):
        primary = replace(self.rows[1], prospect_rank=15, mlbam_id="100", positions=("OF",))
        alias = replace(self.rows[0], prospect_rank=48, mlbam_id="100", positions=("SP",))
        unranked = replace(alias, id="unranked", name="Unranked", mlbam_id="101", prospect_rank=None)
        board = dict(pool="", position="SP", search="", row_limit=None)
        with patch.object(app_module, "dd_store", _PresetValueStore([primary, alias, unranked])), \
             patch("app._dynasty_metadata", return_value=({}, {})), patch("app._load_artifact", return_value={}):
            app_module._apply_prospect_board_context(board, MultiDict({"rank_by": "fantasy"}))
        self.assertEqual({r.id for r in board["dd_rows"]}, {alias.id, unranked.id})
        self.assertEqual(board["tiers"], {primary.id: 2})
        self.assertEqual(board["listed_position_ranks"], {primary.id: 1, unranked.id: 1})
        for row in (alias, unranked):
            metadata = app_module._card_board_metadata(board, row.id)
            self.assertIsNone(metadata["card_prospect_rank"])
            self.assertIsNone(metadata["card_tier"])

    def test_prospect_table_defaults_to_published_5x5_without_a_format_valuation(self):
        from flask import render_template

        with flask_app.test_request_context("/rankings?mode=prospects&preset=sv_hld"):
            body = render_template(
                "partials/rankings_table_dynasty.html", mode="prospects",
                dd_rows=app_module._prospect_rows(), tiers=app_module._prospect_tiers(),
                dd_schema_version="1.1", active_preset="sv_hld", dyn_z_map={},
                prospect_movers=[], dynasty_dollars={}, callups="",
            )
        # AUDIT: VC Scout grades 80/70 -> 5x5 dynasty values 47.93/43.21, rounded to one decimal.
        self.assertLess(body.index('data-player-id="arm"'), body.index('data-player-id="bat"'))
        self.assertIn('Dynasty value (5×5)', body)
        self.assertIn('<td class="col-value val-pos">47.9</td>', body)
        self.assertIn('<td class="col-value val-pos">43.2</td>', body)

    def test_score_range_renders_only_with_the_prospect_model_score(self):
        from flask import render_template

        row = replace(self.rows[0], context={
            "prospect_model_score": 75.88,
            "components": {"uncertainty": {
                "band": "moderate", "lower": 68.88, "upper": 82.88,
            }},
        })
        bodies = {}
        for mode in ("prospects", "dd_dynasty"):
            with flask_app.test_request_context(f"/rankings?mode={mode}"):
                bodies[mode] = render_template(
                    "partials/rankings_table_dynasty.html", mode=mode,
                    dd_rows=[row], tiers={}, dd_schema_version="1.1",
                    active_preset=None, dyn_z_map={}, prospect_movers=[],
                    dynasty_dollars={}, callups="",
                )
        # AUDIT: prospect-table model score 75.9 -> 5x5 dynasty value 47.9; intervals stay on cards.
        self.assertIn('>47.9</td>', bodies["prospects"])
        self.assertIn('>47.9</td>', bodies["dd_dynasty"])
        self.assertNotIn("68.9-82.9", bodies["dd_dynasty"])
        self.assertNotIn("VC Scout grade range", bodies["dd_dynasty"])

    def test_prospect_csv_keeps_5x5_values_and_separate_scouting_fields(self):
        context = {
            "dd_rows": app_module._prospect_rows(), "dynasty_dollars": {},
            "active_preset": "5x5", "preset_rank_by_id": {}, "prospect_valuation": app_module._prospect_valuation({}),
        }
        with flask_app.test_request_context("/export?mode=prospects&preset=5x5"), \
             patch("app.SCOUT_MANIFEST", None), \
             patch("app._build_dynasty_context", return_value=context), \
             patch("app._apply_prospect_board_context"):
            response = app_module.export_csv()
        rows = list(csv.DictReader(io.StringIO(response.get_data(as_text=True))))
        # AUDIT: model order/scores bat80/arm70 -> P# order arm47.93/bat43.21 with separate scouting fields.
        self.assertEqual([row["Player"] for row in rows], ["Curve Arm", "Curve Bat"])
        self.assertEqual([row["Dynasty Value"] for row in rows], ["47.93", "43.21"])
        self.assertEqual([row["VC Scout grade"] for row in rows], ["70.0", "80.0"])
        self.assertEqual([row["VC Scout rank"] for row in rows], ["2", "1"])

    def test_low_value_note_uses_model_score_instead_of_dynasty_curve(self):
        from web import prospect_percentiles

        row = replace(
            self.rows[0], age=25, level="AA", prospect_rank=100,
            peak_projection={"peak_role": "depth_arm", "risk_band": "medium"},
            context={"prospect_model_score": 3.0},
        )
        self.assertIsNotNone(prospect_percentiles.value_suppressor_note(
            row, {"k_bb_pct": 99, "bb_per_9": 95},
        ))
        self.assertIsNone(prospect_percentiles.value_suppressor_note(
            replace(row, value=3.0, context={"prospect_model_score": 70.0}),
            {"k_bb_pct": 99, "bb_per_9": 95},
        ))


class TestValuedAgeExport(unittest.TestCase):
    CARRIED = {"model_age": 26, "components": {
        "age_source": "valucast_identity_birth_date", "chain": {"seasonal_age": 27},
    }}

    def setUp(self):
        rows = [
            replace(_snapshot_row("a", "Carried Age", 1, 90.0), age=26, context=self.CARRIED),
            _snapshot_row("b", "No Context", 2, 80.0),
            replace(_snapshot_row("c", "Prospect", 3, 70.0, player_type="prospect"),
                    context=self.CARRIED),
        ]
        for patcher in (patch.object(app_module, "dd_store", _PresetValueStore(rows)),
                        patch("app._dynasty_z_map", return_value={})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_valued_age_is_the_last_column_and_blank_when_not_carried(self):
        with flask_app.test_request_context("/export?mode=dd_dynasty"):
            response = app_module.export_csv()
        reader = csv.reader(io.StringIO(response.get_data(as_text=True)))
        header = next(reader)
        self.assertEqual(header[-1], "Valued Age")
        self.assertEqual(header[header.index("Age")], "Age")
        rows = {row[header.index("Player")]: row for row in reader}
        # V9: Valued age is the June 30 chain age; displayed age remains the row age.
        self.assertEqual(rows["Carried Age"][-1], "27")
        self.assertEqual(rows["Carried Age"][header.index("Age")], "26")
        self.assertEqual(rows["No Context"][-1], "")
        self.assertEqual(rows["Prospect"][-1], "")

    def test_seasonal_age_overrides_row_and_model_age_in_export(self):
        row = app_module.dd_store.get_all()[0]
        self.assertEqual(row.age, 26)
        self.assertEqual(row.context["model_age"], 26)
        self.assertEqual(row.valued_age, 27)
        with flask_app.test_request_context("/export?mode=dd_dynasty"):
            response = app_module.export_csv()
        rows = list(csv.DictReader(io.StringIO(response.get_data(as_text=True))))
        self.assertEqual(rows[0]["Age"], "26")
        self.assertEqual(rows[0]["Valued Age"], "27")

    def test_noninteger_seasonal_age_keeps_legacy_model_age(self):
        row = app_module.dd_store.get_all()[0]
        for seasonal_age in (None, "27", 27.0, True, False):
            with self.subTest(seasonal_age=seasonal_age):
                carried = {"model_age": 26, "components": {
                    "age_source": "valucast_identity_birth_date",
                    "chain": {"seasonal_age": seasonal_age},
                }}
                self.assertEqual(replace(row, context=carried).valued_age, 26)

    def test_merged_two_way_row_reads_the_role_chain_age(self):
        row = app_module.dd_store.get_all()[0]
        merged = {"kind": "valucast_mlb_two_way_context",
                  "role_components": [{"role": "hitter", "context": self.CARRIED},
                                      {"role": "starter", "context": self.CARRIED}]}
        self.assertEqual(replace(row, context=merged).valued_age, 27)
        self.assertIsNone(replace(row, context={"role_components": []}).valued_age)


class TestProspectExportParity(unittest.TestCase):
    def setUp(self):
        rows = [
            replace(_snapshot_row(str(i), name, i, 100.0 - i, player_type="prospect"),
                    mlbam_id=str(i), role="hitter", prospect_rank=i)
            for i, name in enumerate(("Alpha", "Beta", "Gamma"), 1)
        ]
        patches = {
            "SCOUT_MANIFEST": None,  # This fixture supplies legacy snapshot rows and tests the legacy CSV contract.
            "dd_store": _PresetValueStore(rows),
            "_DYNASTY_METADATA_CACHE": {},
            "_UNIVERSAL_PROSPECT_AVAILABLE": True,
        }
        for name, value in patches.items():
            patcher = patch.object(app_module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for name, value in {
            "_dynasty_z_map": {}, "_dynasty_stats_map": {},
            "_debuted_prospect_ids": {"1": "2026-07-01"},
            "_call_up_pulse_keys": frozenset(),
            "_native_prospect_movers_strip": [], "_load_artifact": {},
            "_custom_prospect_ranks": {
                "role_status": {role: {"status": "ready"} for role in ("hitter", "pitcher")},
                "ranks": {(i, "hitter"): {"adapter_rank": 4 - i} for i in range(1, 4)},
            },
        }.items():
            patcher = patch.object(app_module, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_export_keeps_the_board_debut_filter(self):
        for debut_view, expected in (("debuted", ["Alpha"]),
                                     ("undebuted", ["Beta", "Gamma"]),
                                     ("milb", ["Beta", "Gamma"])):
            with self.subTest(debut_view=debut_view), flask_app.test_request_context(
                "/export?mode=prospects&callups=" + debut_view
            ):
                response = app_module.export_csv()
                rows = list(csv.DictReader(io.StringIO(response.get_data(as_text=True))))
                self.assertEqual([row["Player"] for row in rows], expected)

    def test_export_keeps_the_league_order_after_filtering(self):
        with flask_app.test_request_context(
            "/export?mode=prospects&callups=undebuted&rank_by=league"
            "&cats=HR,SB,OPS&pcats=K,ERA,WHIP"
        ):
            response = app_module.export_csv()
        rows = list(csv.DictReader(io.StringIO(response.get_data(as_text=True))))
        self.assertEqual([row["Player"] for row in rows], ["Gamma", "Beta"])
        self.assertEqual([row["Prospect Rank"] for row in rows], ["", ""])
        self.assertEqual([row["Dynasty Prospect Rank (Custom)"] for row in rows], ["", ""])
        self.assertEqual([row["Dynasty Value"] for row in rows], ["", ""])
        self.assertEqual([row["VC Scout rank"] for row in rows], ["", ""])
        self.assertEqual([row["League Rank"] for row in rows], ["1", "2"])


class TestDynastyRoutes(unittest.TestCase):
    def setUp(self):
        self.client = flask_app.test_client()
        flask_app.config["TESTING"] = True

    def test_dynasty_config_summary_reflects_params(self):
        r = self.client.get("/?mode=dd_dynasty&teams=10&budget=300&roster=20&pslots=4")
        self.assertEqual(r.status_code, 200)
        self.assertIn("10 teams · $300 · 20 roster spots · 4 prospect slots",
                      r.data.decode("utf-8"))

    def test_dynasty_default_summary(self):
        r = self.client.get("/?mode=dd_dynasty")
        self.assertIn("12 teams · $200 · 26 roster spots · 5 prospect slots",
                      r.data.decode("utf-8"))

    def test_dynasty_no_longer_promises_customization(self):
        r = self.client.get("/?mode=dd_dynasty")
        self.assertNotIn("customization is coming", r.data.decode("utf-8").lower())

    def test_rankings_partial_carries_settings(self):
        r = self.client.get("/rankings?mode=dd_dynasty&teams=8&budget=260&roster=25&pslots=3")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"col-dollar", r.data)

    def test_export_carries_settings(self):
        r = self.client.get("/export?mode=dd_dynasty&teams=8&budget=100&roster=12")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"valucast-dynasty-rankings.csv",
                      r.headers["Content-Disposition"].encode())
        # shallow league (96 rostered): below-cutoff players export $0 (rendered 0.0)
        body = r.data.decode("utf-8")
        self.assertIn(",0.0,", body)

    def test_cutoff_divider_renders_when_visible(self):
        # 4x10=40 slots: divider must appear inside the top-200 board.
        # Match the markup, not the bare string — sortTable JS also says "cutoff-row".
        r = self.client.get("/?mode=dd_dynasty&teams=4&roster=10")
        self.assertIn(b'class="cutoff-row"', r.data)

    def test_cutoff_divider_absent_when_beyond_display(self):
        r = self.client.get("/?mode=dd_dynasty")  # 312 > 200 shown
        self.assertNotIn(b'class="cutoff-row"', r.data)

    def test_dynasty_has_customize_button_and_panel(self):
        r = self.client.get("/?mode=dd_dynasty")
        self.assertIn(b"customize-toggle", r.data)
        self.assertIn(b"setup-panel collapsed", r.data)
        for name in (b'name="teams"', b'name="budget"', b'name="roster"', b'name="pslots"'):
            self.assertIn(name, r.data)

    def test_dynasty_panel_inputs_carry_current_values(self):
        r = self.client.get("/?mode=dd_dynasty&teams=14&budget=500")
        body = r.data.decode("utf-8")
        self.assertIn('name="teams" value="14"', body)
        self.assertIn('name="budget" value="500"', body)

    def test_league_url_survives_board_rerender(self):
        r = self.client.get("/rankings?mode=dd_dynasty&teams=10&league_url=https://www.fantrax.com/fantasy/league/abc/home")
        self.assertIn(b"fantrax.com/fantasy/league/abc", r.data)

    def test_dynasty_hidden_mode_input_still_present(self):
        # Guard against the 6/10 P0: form requests MUST carry mode on non-redraft
        r = self.client.get("/?mode=dd_dynasty")
        self.assertIn(b'<input type="hidden" name="mode" value="dd_dynasty">', r.data)

    def test_rankings_oob_swaps_dynasty_panel(self):
        r = self.client.get("/rankings?mode=dd_dynasty&teams=10")
        self.assertIn(b'hx-swap-oob="innerHTML:#setup-panel"', r.data)
        self.assertIn(b'id="board-league-summary" hx-swap-oob="outerHTML"', r.data)

    def test_persistence_script_renders_on_dynasty_only(self):
        dyn = self.client.get("/?mode=dd_dynasty")
        red = self.client.get("/redraft")
        self.assertIn(b"vc-league-settings", dyn.data)
        # Script ships on all pages but self-disables off-dynasty via isDynasty flag
        self.assertIn(b"var isDynasty = false", red.data)

    def test_prospects_has_no_customize_panel(self):
        r = self.client.get("/?mode=prospects")
        self.assertNotIn(b'class="customize-toggle"', r.data)
        r2 = self.client.get("/rankings?mode=prospects")
        self.assertNotIn(b'hx-swap-oob="innerHTML:#setup-panel"', r2.data)


class TestDynastyPresetValueTemplates(unittest.TestCase):
    def setUp(self):
        self.client = flask_app.test_client()
        flask_app.config["TESTING"] = True
        self.original_store = app_module.dd_store
        self.original_flag = os.environ.get("VALUCAST_DYNASTY_PRESET_VALUE")
        app_module.dd_store = _PresetValueStore([
            _snapshot_row("ace", "Default Ace", 1, 120.0, positions=("SP",),
                          value_by_preset={"5x5": 120.0, "sv_hld": 95.0}),
            _snapshot_row("bat", "Default Bat", 2, 110.0,
                          value_by_preset={"5x5": 110.0, "sv_hld": 100.0}),
            _snapshot_row("prospect", "Fallback Prospect", 3, 80.0,
                          player_type="prospect"),
            _snapshot_row("reliever", "Hold Reliever", 4, 70.0, positions=("RP",),
                          value_by_preset={"5x5": 70.0, "sv_hld": 140.0}),
        ])
        self.z_patch = patch("app._dynasty_z_map", return_value={})
        self.z_patch.start()

    def tearDown(self):
        self.z_patch.stop()
        app_module.dd_store = self.original_store
        if self.original_flag is None:
            os.environ.pop("VALUCAST_DYNASTY_PRESET_VALUE", None)
        else:
            os.environ["VALUCAST_DYNASTY_PRESET_VALUE"] = self.original_flag

    def _row_fragment(self, body, player_name):
        marker = f"<strong>{player_name}</strong>"
        name_at = body.index(marker)
        row_start = body.rfind('<tr class="player-row', 0, name_at)
        row_end = body.index("</tr>", name_at)
        return body[row_start:row_end]

    def _button_fragment(self, body, preset_id):
        marker = f'data-value-preset="{preset_id}"'
        start = body.index(marker)
        button_start = body.rfind("<button", 0, start)
        button_end = body.index("</button>", start)
        return body[button_start:button_end]

    def test_flag_on_sv_hld_renders_server_preset_selector(self):
        os.environ["VALUCAST_DYNASTY_PRESET_VALUE"] = "1"

        response = self.client.get("/?mode=dd_dynasty&preset=sv_hld")
        body = response.data.decode("utf-8")

        self.assertEqual(response.status_code, 200)
        self.assertIn('id="preset-value-panel"', body)
        self.assertIn("League scoring", body)
        self.assertRegex(body, r'id="board-league-summary"[^>]*>[^<]*SV\+HLD</span>')
        self.assertIn('<option value="sv_hld" selected>', body)
        self.assertIn('data-value-preset="sv_hld"', body)
        self.assertIn("active", self._button_fragment(body, "sv_hld"))
        self.assertNotIn('id="category-fit-panel"', body)
        self.assertNotIn('class="fit-category-grid"', body)
        self.assertNotIn("long-term ValuCast value does not change", body)

    def test_flag_on_hides_dead_category_fit_column_on_page_and_partial(self):
        os.environ["VALUCAST_DYNASTY_PRESET_VALUE"] = "1"

        for url in ("/?mode=dd_dynasty&preset=sv_hld",
                    "/rankings?mode=dd_dynasty&preset=sv_hld"):
            with self.subTest(url=url):
                response = self.client.get(url)
                body = response.data.decode("utf-8")

                self.assertEqual(response.status_code, 200)
                self.assertIn('game-board dynasty-rankings', body)
                self.assertNotIn('<th class="col-fit sortable"', body)
                self.assertNotIn('<td class="col-fit">', body)

    def test_flag_off_keeps_category_fit_column_visible_on_page_and_partial(self):
        os.environ["VALUCAST_DYNASTY_PRESET_VALUE"] = "0"

        for url in ("/?mode=dd_dynasty&preset=sv_hld",
                    "/rankings?mode=dd_dynasty&preset=sv_hld"):
            with self.subTest(url=url):
                response = self.client.get(url)
                body = response.data.decode("utf-8")

                self.assertEqual(response.status_code, 200)
                self.assertNotIn("preset-fit-hidden", body)
                self.assertIn('<th class="col-fit sortable"', body)
                self.assertIn('<td class="col-fit">', body)

    def test_flag_on_sv_hld_marks_only_untuned_prospect_values(self):
        os.environ["VALUCAST_DYNASTY_PRESET_VALUE"] = "1"

        response = self.client.get("/?mode=dd_dynasty&preset=sv_hld")
        body = response.data.decode("utf-8")
        prospect_row = self._row_fragment(body, "Fallback Prospect")
        mlb_row = self._row_fragment(body, "Hold Reliever")

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "Values marked + are ValuCast's standard prospect values. They are not adjusted for your scoring format yet.",
            body,
        )
        self.assertIn('class="val-untuned-mark"', prospect_row)
        self.assertIn(">+</sup>", prospect_row)
        self.assertNotIn('class="val-untuned-mark"', mlb_row)

        for pool, marked in (("mlb", False), ("prospect", True)):
            fragment = self.client.get(f"/rankings?mode=dd_dynasty&preset=sv_hld&pool={pool}").get_data(as_text=True)
            self.assertIn('id="prospect-value-note" class="profile-note" hx-swap-oob="outerHTML"', fragment)
            self.assertEqual('class="val-untuned-mark"' in fragment, marked)
            self.assertEqual("Values marked +" in fragment, marked)

    def test_default_scoring_does_not_mark_untuned_values(self):
        os.environ["VALUCAST_DYNASTY_PRESET_VALUE"] = "1"

        implicit_response = self.client.get("/?mode=dd_dynasty")
        explicit_response = self.client.get("/?mode=dd_dynasty&preset=5x5")
        implicit_body = implicit_response.data.decode("utf-8")
        explicit_body = explicit_response.data.decode("utf-8")

        self.assertEqual(implicit_response.status_code, 200)
        self.assertEqual(explicit_response.status_code, 200)
        self.assertNotIn("Values marked +", implicit_body)
        self.assertNotIn('class="val-untuned-mark"', self._row_fragment(implicit_body, "Fallback Prospect"))
        self.assertNotIn("Values marked +", explicit_body)
        self.assertNotIn('class="val-untuned-mark"', self._row_fragment(explicit_body, "Fallback Prospect"))

    def test_flag_on_sv_hld_value_column_uses_preset_value(self):
        os.environ["VALUCAST_DYNASTY_PRESET_VALUE"] = "1"

        response = self.client.get("/?mode=dd_dynasty&preset=sv_hld")
        body = response.data.decode("utf-8")
        row = self._row_fragment(body, "Hold Reliever")

        self.assertEqual(response.status_code, 200)
        self.assertIn('<td class="col-value val-pos">140.0</td>', row)
        self.assertNotIn('<td class="col-value val-pos">70.0</td>', row)

    def test_flag_off_renders_old_category_fit_and_default_value(self):
        os.environ["VALUCAST_DYNASTY_PRESET_VALUE"] = "0"

        response = self.client.get("/?mode=dd_dynasty&preset=sv_hld")
        body = response.data.decode("utf-8")
        row = self._row_fragment(body, "Hold Reliever")

        self.assertEqual(response.status_code, 200)
        self.assertIn('id="category-fit-panel"', body)
        self.assertIn('data-fit-preset="svh"', body)
        self.assertIn('class="fit-category-grid"', body)
        self.assertIn("long-term ValuCast value does not change", body)
        self.assertNotIn('id="preset-value-panel"', body)
        self.assertIn('<td class="col-value val-pos">70.0</td>', row)
        self.assertNotIn('<td class="col-value val-pos">140.0</td>', row)


class TestLeagueImportRoute(unittest.TestCase):
    def setUp(self):
        self.client = flask_app.test_client()
        flask_app.config["TESTING"] = True

    def test_import_success_fills_knobs(self):
        with patch("app.import_league", return_value=({"teams": 10, "roster": 30},
                                                      "Imported roster, teams from Fantrax.")):
            r = self.client.get("/league-import?league_url=https://www.fantrax.com/fantasy/league/abc/home&teams=12&budget=350&roster=26&pslots=5")
        self.assertEqual(r.status_code, 200)
        body = r.data.decode("utf-8")
        self.assertIn('name="teams" value="10"', body)      # imported
        self.assertIn('name="roster" value="30"', body)     # imported
        self.assertIn('name="budget" value="350"', body)    # NOT imported -> user's current value kept
        self.assertIn("Imported roster, teams", body)
        self.assertIn('hx-swap-oob="true"', body)  # notice lands in stable slot
        self.assertIn("league-setup-refresh", body)  # triggers board re-render

    def test_import_30_teams_renders_shared_bound(self):
        with patch("app.import_league", return_value=({"teams": 30}, "Imported.")):
            response = self.client.get("/league-import?teams=12")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'name="teams" value="30" min="4" max="30"', response.data)

    def test_prospect_slots_have_no_upper_limit(self):
        with patch("app.import_league", return_value=({"pslots": 30}, "Imported.")):
            response = self.client.get("/league-import?teams=15")
        self.assertIn(b'name="pslots" value="30" min="0" step="1"', response.data)
        page = self.client.get("/?mode=dd_dynasty&teams=15&pslots=30").data
        self.assertIn(b'name="pslots" type="number" value="30" min="0" step="1" required', page)

    def test_import_failure_keeps_knobs_and_notices(self):
        from web.league_import import ImportError_
        with patch("app.import_league", side_effect=ImportError_("This league is private — enter settings manually.")):
            r = self.client.get("/league-import?league_url=https://fantasy.espn.com/baseball/league?leagueId=1&teams=14")
        self.assertEqual(r.status_code, 200)
        body = r.data.decode("utf-8")
        self.assertIn('name="teams" value="14"', body)      # untouched
        self.assertIn("league is private", body)
        self.assertIn('hx-swap-oob="true"', body)  # notice lands in stable slot
        self.assertNotIn("league-setup-refresh", body)  # no refresh on failure

    def test_import_empty_url(self):
        r = self.client.get("/league-import?teams=12")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Unsupported URL", r.data)

    def test_import_browser_visit_redirects_to_dynasty_board(self):
        r = self.client.get(
            "/league-import?teams=12",
            headers={"Accept": "text/html"},
        )
        self.assertEqual(r.status_code, 302)
        self.assertIn("/?teams=12&mode=dd_dynasty", r.headers["Location"])

    def test_imported_values_are_clamped(self):
        with patch("app.import_league", return_value=({"teams": 99, "roster": 300}, "Imported.")):
            r = self.client.get("/league-import?budget=260")
        body = r.data.decode("utf-8")
        self.assertIn('name="teams" value="30"', body)   # clamped to max
        self.assertIn('name="roster" value="260"', body)

    def test_imported_budget_applies_to_entered_roster(self):
        with patch("app.import_league", return_value=({"budget": 260}, "Imported.")):
            response = self.client.get("/league-import?budget=200&roster=240")
        self.assertIn(b'name="roster" value="240" min="10" max="1000"', response.data)

    def test_roster_input_allows_budget_and_roster_to_rise_together(self):
        page = self.client.get("/?mode=dd_dynasty&budget=200&roster=48").data
        self.assertIn(b'name="roster" value="48" min="10" max="1000"', page)
        self.assertIn(b'name="roster" type="number" value="48" min="10" max="1000"', page)

    def test_rankings_oob_panel_does_not_wipe_notice_slot(self):
        # The board-refresh response must not contain an OOB swap for the
        # notice slot — otherwise it would wipe the import notice.
        r = self.client.get("/rankings?mode=dd_dynasty&teams=10")
        self.assertNotIn(b"import-notice-slot", r.data)


if __name__ == "__main__":
    unittest.main()


class TestLeagueImportRateLimit(unittest.TestCase):
    """The throttle is bypassed under TESTING; flip it off to exercise it."""

    def setUp(self):
        import app as app_module
        self.app_module = app_module
        self.client = flask_app.test_client()
        flask_app.config["TESTING"] = False
        app_module._IMPORT_HITS.clear()

    def tearDown(self):
        flask_app.config["TESTING"] = True
        self.app_module._IMPORT_HITS.clear()

    def test_sixth_attempt_within_window_is_throttled(self):
        from web.league_import import ImportError_
        with patch("app.import_league",
                   side_effect=ImportError_("Unsupported URL — nope.")) as mock_imp:
            for i in range(5):
                r = self.client.get("/league-import?league_url=x")
                self.assertEqual(r.status_code, 200, i)
                self.assertNotIn(b"Too many import attempts", r.data)
            r = self.client.get("/league-import?league_url=x")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Too many import attempts", r.data)
        self.assertEqual(mock_imp.call_count, 5)  # throttled call never fetches

    def test_throttle_notice_keeps_current_knobs(self):
        self.app_module._IMPORT_HITS["127.0.0.1"] = [
            __import__("time").monotonic()] * 5
        r = self.client.get("/league-import?league_url=x&teams=14")
        body = r.data.decode("utf-8")
        self.assertIn('name="teams" value="14"', body)
        self.assertIn("Too many import attempts", body)
