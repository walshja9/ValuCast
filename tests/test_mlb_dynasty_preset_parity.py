"""Tests for MLB dynasty preset value parity."""

from copy import deepcopy
from dataclasses import replace
from statistics import median

import mlb.dynasty as dynasty
from mlb.dynasty import build_mlb_dynasty_layer, identity_key
from test_mlb_dynasty_layer import _hitter, _pitcher, _reliever


PRESET_IDS = ["5x5", "obp", "6x6", "sv_hld", "7x7", "7x7_ops", "points"]


def test_new_presets_require_their_own_projection_inputs(monkeypatch):
    monkeypatch.setattr(dynasty, "ESTABLISHED_PLAYERS", False)
    monkeypatch.setattr(dynasty.season_config, "is_preseason", lambda: True)
    bats = [_hitter(), _hitter(player_id="h2", mlbam_id="7", avg=.260)]
    arms = [_pitcher(), _reliever()]
    all_new = {"5x5_obp_qs", "6x6_ops_qs", "7x7_hits_ops"}

    def offered(players):
        layer = build_mlb_dynasty_layer(players, "2026-12-02")
        declared = set(layer["value_by_preset_menu"])
        assert all(set(r["value_by_preset"]) == set(r["order_by_preset"]) == declared for r in layer["players"])
        return declared - set(PRESET_IDS)

    assert offered(bats + arms) == all_new  # the reliever's 0 QS is observed
    for dropped, expected in (("OPS", {"5x5_obp_qs"}), ("BB", {"6x6_ops_qs", "7x7_hits_ops"}), ("H", set())):
        altered = replace(bats[0], stats={k:v for k,v in bats[0].stats.items() if k != dropped})
        assert offered([altered, bats[1], *arms]) == expected
    for dropped, expected in (("W", {"5x5_obp_qs"}), ("QS", set()), ("HLD", {"5x5_obp_qs", "6x6_ops_qs"})):
        altered = replace(arms[1], stats={k:v for k,v in arms[1].stats.items() if k != dropped})
        assert offered([*bats, arms[0], altered]) == expected
    monkeypatch.setattr(dynasty.season_config, "is_preseason", lambda: False)
    rest = {k:v for k,v in bats[0].stats.items() if k != "OPS"}
    ros_bat = replace(bats[0], metadata={**bats[0].metadata, "stats_ros": rest})
    assert offered([ros_bat, bats[1], *arms]) == {"5x5_obp_qs"}


def test_losses_preset_reprices_pitchers_and_holds_incomplete_feeds(monkeypatch):
    monkeypatch.setattr(dynasty, "ESTABLISHED_PLAYERS", False)
    key = "7x7_losses_svhld"
    left = _pitcher(player_id="p1", mlbam_id="21", name="Few losses")
    right = _pitcher(player_id="p2", mlbam_id="22", name="Many losses")

    def build(losses):
        players = [replace(player, stats={**player.stats, **({"L": count} if count is not None else {})})
                   for player, count in zip([left, right], losses)]
        return build_mlb_dynasty_layer(players, "2026-12-02")

    eligible = build([0, 12])
    assert eligible["value_by_preset_menu"] == [*PRESET_IDS, key]
    assert eligible["loss_projection_coverage"]["season"] == {
        "pitchers": 2, "valid": 2, "positive": 1, "distinct": 2, "complete": True,
    }
    first, second = sorted(eligible["players"], key=lambda row: row["mlbam_id"])
    assert first["value_by_preset"]["7x7_ops"] == second["value_by_preset"]["7x7_ops"]
    assert first["order_by_preset"][key] > second["order_by_preset"][key]
    for counts in ([0, 0], [1, 1], [None, 12], [None, None], [-1, 12]):
        held = build(counts)
        assert held["value_by_preset_menu"] == PRESET_IDS
        for row, control in zip(held["players"], eligible["players"]):
            for field in ("value_by_preset", "order_by_preset"):
                assert row[field] == {p: control[field][p] for p in PRESET_IDS}
        assert held["loss_projection_coverage"]["season"]["complete"] is False


def test_losses_preset_requires_usable_losses_for_participating_in_season_ros_pitchers(monkeypatch):
    monkeypatch.setattr(dynasty, "ESTABLISHED_PLAYERS", False)
    monkeypatch.setattr(dynasty.season_config, "is_preseason", lambda: False)
    arms = [_pitcher(player_id="p1", mlbam_id="21"), _pitcher(player_id="p2", mlbam_id="22")]
    arms = [replace(p, stats={**p.stats, "L": i + 1}) for i, p in enumerate(arms)]
    for rest_losses, complete in (([None, 2], False), ([1, 1], False), ([1, 2], True)):
        players = []
        for i, arm in enumerate(arms):
            rest = dict(arm.stats)
            if rest_losses[i] is None:
                del rest["L"]
            else:
                rest["L"] = rest_losses[i]
            players.append(replace(arm, metadata={**arm.metadata, "stats_ros": rest}))
        result = build_mlb_dynasty_layer(players, "2026-07-01")
        assert result["loss_projection_coverage"]["ros"]["complete"] is complete
        assert ("7x7_losses_svhld" in result["value_by_preset_menu"]) is complete


def _hold_reliever():
    player = _reliever(
        player_id="rp_hold",
        mlbam_id="4",
        name="Holds Monster",
        metadata={"age": 27},
    )
    stats = dict(player.stats)
    stats.update(
        {
            "SV": 2,
            "HLD": 38,
            "SV_HLD": 40,
            "K": 110,
            "K_BB": 5.5,
        }
    )
    return replace(player, stats=stats)


def _closer():
    player = _reliever(
        player_id="rp_save",
        mlbam_id="5",
        name="Save Monster",
        metadata={"age": 29},
    )
    stats = dict(player.stats)
    stats.update(
        {
            "SV": 36,
            "HLD": 1,
            "SV_HLD": 37,
            "K_BB": 6.0,
        }
    )
    return replace(player, stats=stats)


def test_mlb_dynasty_rows_carry_all_preset_values_with_5x5_parity():
    payload = build_mlb_dynasty_layer(
        [
            _hitter(
                player_id="h_power",
                mlbam_id="1",
                name="Power Bat",
                hr=42,
                sb=3,
                avg=.270,
                metadata={"age": 26},
            ),
            _hitter(
                player_id="h_speed",
                mlbam_id="2",
                name="Speed Bat",
                hr=12,
                sb=38,
                avg=.285,
                metadata={"age": 24},
            ),
            _pitcher(
                player_id="sp_anchor",
                mlbam_id="3",
                name="Starter Anchor",
                metadata={"age": 28},
            ),
            _hold_reliever(),
            _closer(),
        ],
        "2026-06-13",
    )

    # This fixture has complete inputs for the three new formats and no pitcher losses.
    expected = [*PRESET_IDS, "5x5_obp_qs", "6x6_ops_qs", "7x7_hits_ops"]
    assert payload["value_by_preset_menu"] == expected
    for row in payload["players"]:
        assert set(row["value_by_preset"]) == set(expected)
        assert row["value_by_preset"]["5x5"] == row["value"]


def test_mlb_dynasty_preset_values_are_settings_aware(monkeypatch):
    table = deepcopy(dynasty.cached_value_table())
    # V9: Shared 5x5 display knots isolate scoring settings from display curves.
    table["display_knots"] = {
        preset_id: deepcopy(table["display_knots"]["5x5"])
        for preset_id in PRESET_IDS
    }
    monkeypatch.setattr(dynasty, "cached_value_table", lambda: table)

    payload = build_mlb_dynasty_layer(
        [
            _hitter(
                player_id="h_power",
                mlbam_id="1",
                name="Power Bat",
                hr=48,
                sb=2,
                avg=.265,
                metadata={"age": 26},
            ),
            _hitter(
                player_id="h_contact",
                mlbam_id="2",
                name="Contact Bat",
                hr=18,
                sb=12,
                avg=.310,
                metadata={"age": 25},
            ),
            _pitcher(
                player_id="sp_anchor",
                mlbam_id="3",
                name="Starter Anchor",
                metadata={"age": 28},
            ),
            _hold_reliever(),
            _closer(),
        ],
        "2026-06-13",
    )

    hold_reliever = next(row for row in payload["players"] if row["name"] == "Holds Monster")
    assert hold_reliever["value_by_preset"]["sv_hld"] != hold_reliever["value_by_preset"]["5x5"]

    assert any(
        row["value_by_preset"][preset_id] != row["value_by_preset"]["5x5"]
        for row in payload["players"]
        for preset_id in PRESET_IDS
        if preset_id != "5x5"
    )


def test_missing_preset_key_is_omitted_not_defaulted(monkeypatch):
    """A preset missing a player's score must omit that preset (hide the chip),
    NOT silently fall back to the default 5x5 value."""
    speed_bat = _hitter(
        player_id="h_speed",
        mlbam_id="2",
        name="Speed Bat",
        hr=12,
        sb=38,
        avg=.285,
        metadata={"age": 24},
    )
    drop_key = identity_key(speed_bat)

    real_scores_for_config = dynasty._scores_for_config

    # Category ids that uniquely identify the 7x7 preset (HLD + OBP + SO, no OPS).
    seven_by_seven_cats = {"R", "HR", "RBI", "SB", "AVG", "OBP", "SO",
                           "W", "QS", "SV", "HLD", "K", "ERA", "WHIP"}

    def _patched_scores_for_config(engine, eligible, league, *args, **kwargs):
        eligible = list(eligible)
        scores = real_scores_for_config(engine, eligible, league, *args, **kwargs)
        # Simulate the 7x7 preset lacking a score for Speed Bat only.
        league_cats = {getattr(c, "id", None) for c in getattr(league, "categories", ())}
        if league_cats == seven_by_seven_cats and drop_key in scores:
            scores = {k: v for k, v in scores.items() if k != drop_key}
        return scores

    monkeypatch.setattr(dynasty, "_scores_for_config", _patched_scores_for_config)

    payload = build_mlb_dynasty_layer(
        [
            _hitter(
                player_id="h_power",
                mlbam_id="1",
                name="Power Bat",
                hr=42,
                sb=3,
                avg=.270,
                metadata={"age": 26},
            ),
            speed_bat,
        ],
        "2026-06-13",
    )

    speed_row = next(row for row in payload["players"] if row["name"] == "Speed Bat")
    # The preset whose score map dropped the key must be omitted entirely...
    assert "7x7" not in speed_row["value_by_preset"]
    assert speed_row["order_by_preset"].keys() == speed_row["value_by_preset"].keys()
    # ...and crucially must NOT have been defaulted to the 5x5 value.
    assert speed_row["value_by_preset"].get("7x7") != speed_row["value_by_preset"]["5x5"]
    # Other presets are unaffected and remain present.
    assert "5x5" in speed_row["value_by_preset"]


def test_points_preset_scores_pitchers_and_hitters():
    """Pitchers and hitters both carry non-zero points preset values."""
    payload = build_mlb_dynasty_layer(
        [
            _hitter(
                player_id="h_power",
                mlbam_id="1",
                name="Power Bat",
                hr=42,
                sb=3,
                avg=.270,
                metadata={"age": 26},
            ),
            _pitcher(
                player_id="sp_anchor",
                mlbam_id="3",
                name="Starter Anchor",
                metadata={"age": 28},
            ),
            _closer(),
        ],
        "2026-06-13",
    )

    for row in payload["players"]:
        assert "points" in row["value_by_preset"]
        assert row["value_by_preset"]["points"] > 0


def test_points_preset_keeps_elite_pitcher_at_least_median_hitter():
    def with_stats(player, **stats):
        merged = dict(player.stats)
        merged.update(stats)
        return replace(player, stats=merged)

    players = [
        with_stats(
            _pitcher(
                player_id="sp_elite",
                mlbam_id="101",
                name="Elite Pitcher",
                ip=190,
                strikeouts=260,
                era=2.60,
                metadata={"age": 27},
            ),
            W=18,
            ER=55,
            BB=45,
            H_ALLOWED=135,
        ),
        with_stats(
            _pitcher(
                player_id="sp_depth",
                mlbam_id="102",
                name="Depth Pitcher",
                ip=80,
                strikeouts=60,
                era=5.20,
                metadata={"age": 30},
            ),
            W=3,
            ER=50,
            BB=45,
            H_ALLOWED=100,
        ),
    ]
    for index, target_points in enumerate((760, 750, 740, 730, 720), start=1):
        hitter = _hitter(
            player_id=f"h_mid_{index}",
            mlbam_id=str(200 + index),
            name=f"Mid Hitter {index}",
            hr=28,
            sb=8,
            avg=.275,
            metadata={"age": 27},
        )
        stats = dict(hitter.stats)
        base_points = (
            stats["R"]
            + stats["RBI"]
            + stats["1B"]
            + 2 * stats["2B"]
            + 3 * stats["3B"]
            + 4 * stats["HR"]
            + stats["BB"]
            + 2 * stats["SB"]
            - stats["CS"]
        )
        bump = (target_points - base_points) / 3
        players.append(
            replace(
                hitter,
                stats={
                    **stats,
                    "R": stats["R"] + bump,
                    "RBI": stats["RBI"] + bump,
                    "BB": stats["BB"] + bump,
                },
            )
        )

    payload = build_mlb_dynasty_layer(players, "2026-06-13")
    elite_pitcher = next(row for row in payload["players"] if row["name"] == "Elite Pitcher")
    hitter_points = [
        row["value_by_preset"]["points"]
        for row in payload["players"]
        if row["role"] == "hitter"
    ]

    assert elite_pitcher["value_by_preset"]["points"] >= median(hitter_points)
