import json
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
import app as app_module
from app import app

ROOT = Path(__file__).parent.parent
ART = ROOT / "data" / "validation" / "methodology_scorecard.json"


class TestMethodologyValidation(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        self.art = json.loads(ART.read_text(encoding="utf-8"))
        # The in-house source is paused between seasons, which changes the promotion
        # sentence; make it current explicitly (paused wording: test_inhouse_source_pause.py).
        with patch.object(app_module, "_inhouse_source_current", return_value=True):
            self.html = self.client.get("/methodology").data.decode("utf-8")

    # E2/E6: page renders the artifact's numbers verbatim (page <-> artifact drift-lock)
    def test_renders_artifact_aggregate_numbers(self):
        self.assertEqual(self.client.get("/methodology").status_code, 200)
        self.assertIn(str(self.art["pitching"]["aggregate_mae_ratio"]), self.html)
        self.assertIn(str(self.art["hitting"]["aggregate_mae_ratio"]), self.html)
        self.assertIn(str(self.art["pitching"]["sample_size"]), self.html)
        self.assertIn(str(self.art["hitting"]["sample_size"]), self.html)

    # E3: layout + progressive disclosure
    def test_layout_and_disclosure(self):
        self.assertIn('href="/dynasty" class="site-nav-link"', self.html)
        generated = date.fromisoformat(self.art["generated_at"][:10])
        self.assertIn(f"Scorecard generated {generated:%b} {generated.day}, {generated.year}", self.html)
        self.assertIn("At a glance", self.html)
        self.assertIn("How VC Scout grades prospects", self.html)
        self.assertIn("<details", self.html)
        self.assertIn("Under the hood", self.html)
        self.assertIn("Model equations", self.html)
        self.assertIn("Validation details", self.html)

    def test_prospect_value_order_and_tail_copy(self):
        flat = " ".join(self.html.split())
        if app_module.SCOUT_MANIFEST is None:
            self.assertIn("The Prospects board opens in <strong>VC Scout rank</strong> order", flat)
            self.assertIn("The VC Scout grade is a 0–100 statistical assessment of MLB potential", flat)
            self.assertIn("Dynasty Prospect Rank (5×5)", flat)
        else:
            self.assertIn("The Prospects board opens in VC Scout rank order", flat)
            self.assertIn("Prospects ranked by VC Scout grade, highest first.", flat)
            self.assertIn('id="fantasy-pricing-rank"', flat)
            self.assertIn("Fantasy prospect rank (5×5)", flat)
        self.assertIn("His fantasy rank among all players, majors and minors.", flat)
        self.assertIn("steeper slope measured on organization lists from 2010-2017", flat)
        self.assertIn("checked to about rank 900", flat)
        self.assertIn("Deeper ranks continue that slope.", flat)
        self.assertNotIn("The prospect board keeps its own order and score", flat)
        self.assertNotIn("marked extrapolated", flat)
        self.assertNotIn("organisation", flat)
        glossary = json.loads(
            (ROOT / "data" / "manual" / "valucast_glossary.json").read_text(encoding="utf-8")
        )
        entry = next(c for c in glossary["changelog"] if c["title"] == "Prospect board ranked by dynasty value")
        self.assertEqual(entry["date"], "2026-11-30")
        self.assertIn("5x5 dynasty value", entry["detail"])
        self.assertIn("scouting score and rank stay on each card", entry["detail"])
        self.assertIn("2010-2017", entry["detail"])
        self.assertIn("rank 900", entry["detail"])
        # AUDIT: The changelog uses "organization lists" and no longer claims ranks are marked extrapolated.
        self.assertNotIn("marked extrapolated", entry["detail"])
        self.assertIn("organization lists", entry["detail"])

    # E3/E6: equations render the real params (page <-> params drift-lock)
    def test_equations_locked_to_params(self):
        from projections.models.marcel_params import MarcelParams
        from projections.models.pitcher_params import PitcherMarcelParams
        weights = ",".join(str(w) for w in MarcelParams().season_weights)
        self.assertIn(weights, self.html.replace(" ", ""))
        self.assertIn(str(int(PitcherMarcelParams().n_reg)), self.html)

    # E4: per-stat caveats from the artifact
    def test_per_stat_caveats(self):
        for stat in ("K", "IP"):
            self.assertIn(f"{stat} {self.art['pitching']['per_stat_mae_ratio'][stat]}", self.html)
        self.assertNotIn("Innings and strikeouts were roughly neutral", self.html)
        self.assertIn("excluded from this comparison", self.html)
        self.assertIn("AVG/OBP/SLG/OPS", self.html)
        self.assertIn("not shipped", self.html.lower())

    # E5: honesty reframe — Steamer supplies the default projections, benchmark pending
    def test_honesty_reframe(self):
        low = " ".join(self.html.lower().replace("’", "'").split())
        self.assertIn("whether h+p beats steamer or zips over a full season remains open", low)
        self.assertIn("forecasts saved at the same preseason date", low)
        self.assertIn("available as an opt-in", low)
        self.assertIn("will not become the default", low)
        self.assertNotIn("external benchmark", low)

    def test_labels_published_in_house_season_independently_of_target(self):
        for target in (2026, 2027):
            with self.subTest(target=target), patch("scraper.season.TARGET_SEASON", target):
                html = self.client.get("/methodology").data.decode("utf-8")
                self.assertIn("The latest H+P run available to the Redraft engine covers 2026.", html)

    # The changelog says what a reader will notice, without announcing the season.
    def test_changelog_records_age_basis_and_phase_wording(self):
        glossary = json.loads(
            (ROOT / "data" / "manual" / "valucast_glossary.json").read_text(encoding="utf-8")
        )
        entries = [c for c in glossary["changelog"] if c["date"] == "2026-11-17"]
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertIn(entry["title"], self.html)
        # V9: The glossary age basis follows the June 30 seasonal value chain.
        self.assertIn("age on June 30 of a named season", entry["detail"])
        self.assertIn("published projection data", entry["detail"])
        self.assertIn("reworded to hold in every phase", entry["detail"])
        for text in (entry["title"], entry["detail"]):
            self.assertNotIn("2027", text)
            self.assertNotIn("preseason", text.lower())

    def test_changelog_records_seasonal_valued_age(self):
        glossary = json.loads(
            (ROOT / "data" / "manual" / "valucast_glossary.json").read_text(encoding="utf-8")
        )
        # AUDIT: one 2026-11-29 entry -> the age entry among that date's entries (redraft dollars shares the date).
        entries = [
            c for c in glossary["changelog"]
            if c["date"] == "2026-11-29" and "valued age" in c["title"]
        ]
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertIn(entry["title"], self.html)
        self.assertIn("completed years on June 30", entry["detail"])
        self.assertIn("July 1 birthday counts from the next season", entry["detail"])
        self.assertIn("prospect age behavior is unchanged", entry["detail"])

    # The glossary is static, so it says "the season the board covers", never a phase.
    def test_now_dollar_definition_holds_in_every_phase(self):
        glossary = json.loads(
            (ROOT / "data" / "manual" / "valucast_glossary.json").read_text(encoding="utf-8")
        )
        entry = next(t for t in glossary["terms"] if t["id"] == "auction-value")
        self.assertIn(
            "Now $ isolates one season's production, the season the board covers, "
            "not the multi-year dynasty horizon.",
            entry["definition"],
        )
        self.assertNotIn("single season the board is projecting", entry["definition"])

    # public page must not leak the internal own-xBA correlation figure
    def test_no_internal_corr_leak(self):
        self.assertNotIn("0.87", self.html)

    # 014: methodology honesty polish — win-rate interpreted, MAE headlines banded
    # with sample size + a noise caveat, and the live Steamer forward loss surfaced.
    def test_honesty_polish_present(self):
        flat = " ".join(self.html.split())
        low = flat.lower()
        # The denominator is stat-season comparisons, never individual player ranks.
        self.assertIn("Pearson correlation", flat)
        self.assertIn("For each stat in each season", flat)
        for role in ("hitting", "pitching"):
            self.assertIn(f"{self.art[role]['correlation_win_rate']:.1%}", flat)
        self.assertNotIn("ranking comparisons H+P won", flat)
        self.assertNotIn("re-ordering players", flat)
        self.assertIn("Anyone who missed the entire season was excluded", flat)
        self.assertIn("retrospective check", flat)
        # gap (b): sample size on the aggregate ledger rows + 2020 noise caveat
        self.assertIn(str(self.art["hitting"]["sample_size"]), self.html)
        self.assertIn(str(self.art["pitching"]["sample_size"]), self.html)
        self.assertIn("2020", flat)
        self.assertIn("the size of the difference is approximate", flat)
        # gap (c): the page must follow the committed evaluator contract. The
        # daily artifact switched from the excluded cumulative-rate readout to
        # corrected post-freeze component deltas on 7/19.
        forward = json.loads(
            (ROOT / "data" / "models" /
             "valucast_mlb_projection_source_comparison.json").read_text(
                encoding="utf-8"
            )
        )
        if (forward.get("comparison_basis") or {}).get(
            "rate_actuals_method"
        ) == "post_freeze_component_deltas":
            self.assertIn("forward rate check", low)
            self.assertIn("events recorded after the forecasts were frozen", low)
            self.assertIn("it does not measure playing time or full-season totals", low)
            frozen = forward["comparison_basis"].get("frozen_as_of")
            if frozen:
                day = date.fromisoformat(frozen[:10])
                self.assertIn(f"We saved the forecasts on {day:%b} {day.day}, {day.year}", flat)
            self.assertIn("two groups must qualify independently", low)
            if forward.get("publication_veto", {}).get("status") == "held":
                self.assertIn("publication check is still on hold", low)
            else:
                self.assertIn("publication check is clear", low)
                self.assertIn("a change to the default source requires a separate review", low)
            self.assertNotIn("excluded from publication decisions", low)
        else:
            self.assertIn("includes games played before the forecasts were saved", low)
            self.assertIn("excluded from publication decisions", low)
            self.assertIn("steamer remains the default source", low)
        self.assertNotIn("currently losing", low)

    def test_corrected_forward_readout_separates_hitters_and_pitchers(self):
        corrected = {
            "comparison_basis": {
                "rate_actuals_method": "post_freeze_component_deltas",
                "horizon_days": 30,
            },
            "role_scores": {
                "hitters": {"marcel_mean_ratio_vs_steamer": 1.03},
                "pitchers": {"marcel_mean_ratio_vs_steamer": 1.10},
            },
            "role_gates": {
                "hitters": {"status": "fallback"},
                "pitchers": {"status": "fallback"},
            },
            "publication_veto": {"status": "held"},
            "gate": {"validated_through": "2026-07-18"},
        }
        original_read_text = Path.read_text

        def read_text(path, *args, **kwargs):
            if path.name == "valucast_mlb_projection_source_comparison.json":
                return json.dumps(corrected)
            return original_read_text(path, *args, **kwargs)

        with patch.object(Path, "read_text", read_text):
            html = " ".join(self.client.get("/methodology").data.decode("utf-8").split())

        self.assertIn("<strong>Hitter rates</strong> · Steamer was closer on average (1.03).", html)
        self.assertIn("<strong>Pitcher rates</strong> · Steamer was closer on average (1.1).", html)
        self.assertIn("two groups must qualify independently", html)
        self.assertIn("publication check is still on hold", html)

    def test_prospect_rank_v1_explains_scoring_boundary(self):
        flat = " ".join(self.html.split())
        if app_module.SCOUT_MANIFEST is not None:
            self.assertIn("four outcomes that add up to 100%", flat)
            self.assertIn("2.22 out of 3 gives a grade of 74/100", flat)
            self.assertIn("Starting and relief innings both count", flat)
            self.assertIn("Injury status shows on the card as dated information only", flat)
            self.assertNotIn("each format's league-fit rank compares players", flat)
            self.assertNotIn("availability/sample risk", flat)
            return
        self.assertIn("The VC Scout grade is a 0–100 statistical assessment of MLB potential", flat)
        self.assertIn("eligible prospect universe", flat)
        self.assertIn("assign VC Scout ranks", flat)
        self.assertIn("current performance", flat)
        self.assertIn("age/level context", flat)
        self.assertIn("draft/signing investment", flat)
        self.assertIn("availability/sample risk", flat)
        self.assertIn("historical outcome", flat)
        self.assertIn("not by name", flat)
        self.assertIn("Category Fit", flat)
        self.assertIn("each format's league-fit rank compares players within their hitter or pitcher group", flat)
        self.assertIn("Outside dynasty rankings, values and prospect rankings provide comparison context", flat)
        self.assertIn("applied by rule, not by name", self.html)

    # P1 repair: the worked example is COMPUTED from the real params (drift-proof),
    # using the implementation's weighted-opportunity denominator + PA projection.
    def test_worked_example_matches_params(self):
        from projections.models.marcel_params import MarcelParams
        p = MarcelParams()
        ex = [(30, 600), (26, 580), (20, 520)]
        w = p.season_weights
        w_ev = sum(wi * e for wi, (e, _) in zip(w, ex))     # weighted events
        w_pa = sum(wi * pa for wi, (_, pa) in zip(w, ex))   # weighted OPPORTUNITIES
        reg = (w_ev + 0.033 * p.n_reg) / (w_pa + p.n_reg)
        proj_pa = p.pa_w1 * ex[0][1] + p.pa_w2 * ex[1][1] + p.pa_base
        proj_hr = round(reg * proj_pa, 1)
        self.assertIn(str(int(w_pa)), self.html)            # 6880, the real denominator
        self.assertIn(str(int(round(proj_pa))), self.html)  # 558 projected PA
        self.assertIn(str(proj_hr), self.html)              # ~24.4, not 22
        self.assertNotIn("22 projected HR", self.html)      # the old wrong number is gone

    # 7/7 (revised): the sensitivity section is now rendered from a committed,
    # reproducible artifact (data/validation/sensitivity_scorecard.json, built by
    # scripts/build_sensitivity_scorecard.py), NOT hardcoded prose. This test
    # drift-locks the page to that artifact the same way test_renders_artifact_*
    # locks the held-out scorecard: every published movement number must match a
    # number the script actually produced against the real board.
    def test_sensitivity_section_drift_locks_to_the_committed_artifact(self):
        sens = json.loads(
            (ROOT / "data" / "validation" / "sensitivity_scorecard.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertIn('id="sensitivity"', self.html)
        # board size rendered from the artifact (comma-formatted, as the page shows it)
        self.assertIn("{:,}".format(sens["board_size"]), self.html)
        self.assertTrue(sens["levers"], "artifact must carry at least one lever")
        for lever in sens["levers"]:
            self.assertIn(lever["label"], self.html)
            for variant in lever["variants"]:
                # the load-bearing measured numbers must appear verbatim on the page
                self.assertIn("{:,}".format(variant["moved_25plus"]), self.html)
                self.assertIn("{:,}".format(variant["moved_10plus"]), self.html)
        # The dated rescore explains how the counts were produced.
        flat = " ".join(self.html.split())
        generated = date.fromisoformat(sens["generated_at"][:10])
        date_label = f"{generated:%b} {generated.day}, {generated.year}"
        self.assertIn(
            f"On {date_label}, ValuCast rescored {sens['board_size']:,} prospects, "
            "changing one assumption at a time.", flat,
        )
        self.assertNotIn("build_sensitivity_scorecard.py", self.html)
        # dated, and must still decline to claim any setting predicts outcomes better
        self.assertIn(date_label, self.html)
        self.assertIn("does <strong>not</strong> tell you", self.html)


class TestBuilderGuard(unittest.TestCase):
    def test_requires_full_pitching_history(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "bvs", ROOT / "scripts" / "build_validation_scorecard.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertEqual(mod.PIT_HISTORY, list(range(2010, 2026)))  # 2010..2025, role factors


class TestReframeRipples(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_caption_reframed(self):
        # The in-house source is paused between seasons; make it current explicitly.
        with patch.object(app_module, "_inhouse_source_current", return_value=True):
            html = self.client.get("/rankings?source=valucast").data.decode("utf-8")
        self.assertIn("Steamer is the default Redraft projection source.", html)
        self.assertIn("H+P stays opt-in.", html)
        self.assertNotIn("default comparison board", html.lower())
        self.assertNotIn("external benchmark", html.lower())

    def test_footer_reframed(self):
        with patch.object(app_module, "_inhouse_source_current", return_value=True):
            html = self.client.get("/?source=valucast").data.decode("utf-8")
        self.assertNotIn("external benchmark", html.lower())


if __name__ == "__main__":
    unittest.main()
