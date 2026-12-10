"""Tests for web/statcast_store.py — the committed Savant percentile snapshot
that drives the player-card percentile sliders. (Distinct from
tests/test_statcast_store.py, which covers the projection engine's
xBA/xSLG season data in projections/data/statcast.py.)"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from web.statcast_store import (
    StatcastStore,
    percentile_color,
    BATTER_METRICS,
    PITCHER_METRICS,
)

from scripts import fetch_statcast_percentiles as fetch_mod


def _write(tmpdir: str, payload) -> Path:
    path = Path(tmpdir) / "percentiles.json"
    path.write_text(
        payload if isinstance(payload, str) else json.dumps(payload), encoding="utf-8"
    )
    return path


class TestStoreFailSoft(unittest.TestCase):
    def test_missing_file_yields_no_groups(self):
        store = StatcastStore(Path(tempfile.gettempdir()) / "nope" / "missing.json")
        self.assertEqual(store.display_groups("592450"), [])
        self.assertIsNone(store.as_of)

    def test_malformed_json_yields_no_groups(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StatcastStore(_write(tmp, "{not json"))
            self.assertEqual(store.display_groups("592450"), [])

    def test_wrong_shape_yields_no_groups(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StatcastStore(_write(tmp, {"batters": [1, 2], "pitchers": None}))
            self.assertEqual(store.display_groups("592450"), [])

    def test_no_mlbam_id_yields_no_groups(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StatcastStore(
                _write(tmp, {"batters": {"1": {"xwoba": 50}}, "pitchers": {}}))
            self.assertEqual(store.display_groups(None), [])
            self.assertEqual(store.display_groups(""), [])


class TestDisplayGroups(unittest.TestCase):
    def _store(self, tmp):
        return StatcastStore(_write(tmp, {
            "as_of": "2026-06-10",
            "batters": {"100": {"xwoba": 98, "xba": 76, "k_percent": 18,
                                "bogus_metric": 50, "sprint_speed": "fast"}},
            "pitchers": {"100": {"xwoba": 60, "xera": 81},
                         "200": {"k_percent": 140, "bb_percent": -5}},
        }))

    def test_batter_group_curated_and_ordered(self):
        with tempfile.TemporaryDirectory() as tmp:
            groups = self._store(tmp).display_groups("100")
            # two-way: both groups, batting first by default
            self.assertEqual([g["label"] for g in groups], ["Batting", "Pitching"])
            labels = [m["label"] for m in groups[0]["metrics"]]
            # curated order; unknown keys and non-numeric values skipped
            self.assertEqual(labels, ["xwOBA", "xBA", "K %"])

    def test_prefer_pitching_reorders(self):
        with tempfile.TemporaryDirectory() as tmp:
            groups = self._store(tmp).display_groups("100", prefer_pitching=True)
            self.assertEqual([g["label"] for g in groups], ["Pitching", "Batting"])

    def test_single_side_player_gets_one_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            groups = self._store(tmp).display_groups("200", prefer_pitching=True)
            self.assertEqual(len(groups), 1)
            self.assertEqual(groups[0]["label"], "Pitching")

    def test_percentiles_clamped_to_0_100(self):
        with tempfile.TemporaryDirectory() as tmp:
            metrics = self._store(tmp).display_groups("200")[0]["metrics"]
            by_label = {m["label"]: m["pct"] for m in metrics}
            self.assertEqual(by_label["K %"], 100)
            self.assertEqual(by_label["BB %"], 0)

    def test_as_of_exposed(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self._store(tmp).as_of, "2026-06-10")

    def test_int_mlbam_id_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(self._store(tmp).display_groups(100))

    def test_spin_percentile_describes_rate_and_chase_counts_are_unavailable(self):
        rows = StatcastStore._rows({
            "fb_spin": {"pct": 98, "raw": 2431},
            "chase_percent": {"pct": 98, "raw": 35.1},
        }, PITCHER_METRICS)
        chase, spin = rows
        self.assertTrue(spin["positional"])
        self.assertEqual(spin["color"], percentile_color(50))
        self.assertEqual(spin["pct"], 98)
        self.assertTrue(chase["sample_unavailable"])
        self.assertFalse(chase["positional"])
        self.assertEqual(chase["color"], percentile_color(98))

    def test_metric_rows_carry_valid_colors(self):
        with tempfile.TemporaryDirectory() as tmp:
            for group in self._store(tmp).display_groups("100"):
                for m in group["metrics"]:
                    self.assertRegex(m["color"], r"^#[0-9a-f]{6}$")


class TestPercentileColor(unittest.TestCase):
    def test_endpoints_and_midpoint(self):
        self.assertEqual(percentile_color(0), "#79b2e7")
        self.assertEqual(percentile_color(50), "#a2adb0")
        self.assertEqual(percentile_color(100), "#f28a4a")

    def test_out_of_range_clamps(self):
        self.assertEqual(percentile_color(-10), percentile_color(0))
        self.assertEqual(percentile_color(140), percentile_color(100))

    def test_high_percentiles_move_toward_rust(self):
        reds = [int(percentile_color(p)[1:3], 16) for p in (50, 60, 70, 80, 90, 100)]
        self.assertEqual(reds, sorted(reds))


def test_fielding_requires_measured_oaa_and_keeps_zero():
    for missing in (1, {"pct": 1}, {"pct": 1, "raw": None}):
        assert StatcastStore._rows({"oaa": missing}, BATTER_METRICS) == []
    row, = StatcastStore._rows({"oaa": {"pct": 42, "raw": 0}}, BATTER_METRICS)
    assert row["display"] == "+0" and row["pct"] == 42


class TestCuratedSpecs(unittest.TestCase):
    def test_specs_reference_real_savant_columns(self):
        savant_batter = {
            "xwoba", "xba", "xslg", "xiso", "xobp", "brl", "brl_percent",
            "exit_velocity", "max_ev", "hard_hit_percent", "k_percent", "bb_percent",
            "whiff_percent", "chase_percent", "arm_strength", "sprint_speed", "oaa",
            "bat_speed", "squared_up_rate", "swing_length",
        }
        savant_pitcher = {
            "xwoba", "xba", "xslg", "xiso", "xobp", "brl", "brl_percent",
            "exit_velocity", "max_ev", "hard_hit_percent", "k_percent", "bb_percent",
            "whiff_percent", "chase_percent", "arm_strength", "xera", "fb_velocity",
            "fb_spin", "curve_spin",
        }
        self.assertTrue({k for k, _ in BATTER_METRICS} <= savant_batter)
        self.assertTrue({k for k, _ in PITCHER_METRICS} <= savant_pitcher)


class TestCommittedArtifact(unittest.TestCase):
    """The real committed snapshot must stay loadable and usefully populated."""

    def test_artifact_loads_with_real_players(self):
        store = StatcastStore()  # default committed path
        self.assertIsNotNone(store.as_of)
        judge = store.display_groups("592450")
        self.assertTrue(judge, "Aaron Judge should have batter percentiles")
        self.assertEqual(judge[0]["label"], "Batting")


def _fake_pool(n: int) -> dict:
    return {str(i): {"xwoba": 50} for i in range(n)}


def test_main_refuses_sub_floor_pool(tmp_path, monkeypatch, capsys):
    """F8: a half-loaded feed (e.g. 50/585 batters) must be refused, not
    silently overwrite the committed artifact."""
    out_path = tmp_path / "percentiles.json"
    out_path.write_text('{"batters": {}, "pitchers": {}}', encoding="utf-8")
    monkeypatch.setattr(fetch_mod, "OUT_PATH", out_path)
    monkeypatch.setattr(sys, "argv", ["fetch_statcast_percentiles.py", "2026"])
    # _fetch_csv("batter", ...) / _fetch_csv("pitcher", ...) return a body
    # tagged with the kind so the stubbed _parse can size each pool.
    monkeypatch.setattr(fetch_mod, "_fetch_csv", lambda kind, year: kind)
    monkeypatch.setattr(fetch_mod, "_fetch_custom_csv", lambda kind, year: kind)
    monkeypatch.setattr(
        fetch_mod, "_parse",
        lambda body: _fake_pool(50) if body == "batter" else _fake_pool(585),
    )
    monkeypatch.setattr(fetch_mod, "_parse_raw", lambda body: {})

    rc = fetch_mod.main()

    captured = capsys.readouterr()
    assert rc == 1
    assert "refusing to write" in captured.out
    assert "batters=50" in captured.out
    assert "pitchers=585" in captured.out
    assert str(fetch_mod.STATCAST_POOL_FLOOR) in captured.out
    # Existing artifact must be untouched.
    assert json.loads(out_path.read_text(encoding="utf-8")) == {
        "batters": {}, "pitchers": {}
    }


def test_main_writes_when_both_pools_meet_floor(tmp_path, monkeypatch):
    out_path = tmp_path / "percentiles.json"
    monkeypatch.setattr(fetch_mod, "OUT_PATH", out_path)
    monkeypatch.setattr(sys, "argv", ["fetch_statcast_percentiles.py", "2026"])
    monkeypatch.setattr(fetch_mod, "_fetch_csv", lambda kind, year: "")
    monkeypatch.setattr(fetch_mod, "_fetch_custom_csv", lambda kind, year: "")
    monkeypatch.setattr(fetch_mod, "_parse", lambda body: _fake_pool(544))
    monkeypatch.setattr(fetch_mod, "_parse_raw", lambda body: {})

    rc = fetch_mod.main()

    assert rc == 0
    written = json.loads(out_path.read_text(encoding="utf-8"))
    assert len(written["batters"]) == 544
    assert len(written["pitchers"]) == 544


if __name__ == "__main__":
    unittest.main()
