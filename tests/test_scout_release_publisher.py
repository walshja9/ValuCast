from copy import deepcopy
from datetime import datetime
import inspect
import json

import pytest

from scripts import build_prospect_rank_history as rank_history_builder
from scripts import build_scout_release as release


def test_rank_history_bytes_do_not_depend_on_when_the_build_runs(tmp_path, monkeypatch):
    board = {
        "scout_list_method": "clean_2026_season_end",
        "players": [
            {
                "mlbam_id": 7,
                "name": "Example Player",
                "clean_rank": 1,
                "grade": 60,
                "forecast_role": "hitter",
                "listed_role": None,
            }
        ],
    }
    stamp = "2026-12-09T12:20:19.436294+00:00"

    def build(label, hour, **stamped):
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, 10, hour, tzinfo=tz)

        monkeypatch.setattr(rank_history_builder, "datetime", Clock)
        scratch = tmp_path / label
        scratch.mkdir()
        out = scratch / "rank-history.json"
        release.write_json(
            out, release.rank_history(board, {}, {}, "2026-12-10", scratch, **stamped)
        )
        return out.read_bytes()

    sealed = build("sealed", 20, generated_at=stamp)
    assert build("opening", 10, generated_at=stamp) == sealed
    assert json.loads(sealed)["generated_at"] == stamp
    # Control: without the edition stamp the build time leaks into the bytes.
    assert build("clock-a", 20) != build("clock-b", 10)


def test_release_build_stamps_rank_history_with_the_snapshot_time():
    # Source check: stage() needs the private approved inputs to run end to end. The
    # build itself refuses any other stamp, and the two-build comparison at seal time
    # is the full proof of reproducibility.
    source = inspect.getsource(release.stage)
    assert 'generated_at=legacy["generated_at"]' in source
    assert 'history["generated_at"] != legacy["generated_at"]' in source


def test_before_refresh_opening_and_same_day_refresh_share_one_history_day():
    launch = "2027-01-01"
    assert release.edition_history_day(launch, "2026-12-31", opening=True) == launch
    assert release.edition_history_day(launch, launch, opening=True) == launch
    assert release.edition_history_day(launch, launch, opening=False) == launch
    assert release.edition_history_day(launch, "2027-01-02", opening=False) == "2027-01-02"
    for stale in ("2026-12-30", "2026-11-01"):
        for opening in (True, False):
            with pytest.raises(ValueError, match="snapshot"):
                release.edition_history_day(launch, stale, opening=opening)
    with pytest.raises(ValueError, match="snapshot"):
        release.edition_history_day(launch, "2027-01-02", opening=True)


def example_rows():
    def role(identity, player_type, amount):
        return {
            "id": identity,
            "player_type": player_type,
            "prices": {
                fmt: {
                    "current": {"value": amount},
                    "repriced": {
                        "value": amount,
                        "source": "Legacy Scout pricing rank",
                        "source_rank": 7,
                    },
                }
                for fmt in release.PRESETS
            },
        }

    return [
        role("a_hitter", "prospect", 10),
        role("a_pitcher", "prospect", 4),
        role("b_pitcher", "prospect", 8),
        role("c_hitter", "mlb", 27),
    ]


def test_prices_frozen_by_role_with_separate_release_and_no_reactivation():
    rows = example_rows()
    frozen = release.opening_freeze(rows, {"a_hitter"})
    assert set(frozen) == {"a_pitcher", "b_pitcher"}
    live = deepcopy(rows)
    for row in live:
        for pair in row["prices"].values():
            pair["repriced"]["value"] += 10
    remaining = release.apply_role_freeze(live, frozen, {"a_hitter", "b_pitcher"})
    assert set(remaining) == {"a_pitcher"}
    for fmt in release.PRESETS:
        assert [r["prices"][fmt]["repriced"]["value"] for r in live] == [20, 4, 18, 37]
        assert live[1]["prices"][fmt]["repriced"]["source_rank"] == 7
    assert (
        release.apply_role_freeze(live, remaining, {"a_hitter", "b_pitcher"})
        == remaining
    )


def test_price_history_same_day_retry_separate_roles_formats_and_gaps():
    rows = example_rows()
    first = release.price_history(rows, "2026-12-08", {})
    assert first["a_pitcher"]["5x5"] == [["2026-12-08", 4]]
    rows[1]["prices"]["5x5"]["repriced"]["value"] = 5
    rerun = release.price_history(rows, "2026-12-08", first)
    assert rerun["a_pitcher"]["5x5"] == [["2026-12-08", 5]]
    assert rerun["a_pitcher"]["obp"] == [["2026-12-08", 4]]
    rows[1]["prices"]["5x5"]["repriced"] = None
    second = release.price_history(rows, "2026-12-09", rerun)
    assert "5x5" not in second["a_pitcher"]
    assert second["a_hitter"]["5x5"] == [["2026-12-08", 10], ["2026-12-09", 10]]
    with pytest.raises(ValueError):
        release.price_history(rows, "2026-12-07", second)


def test_missing_carried_role_blocks_new_edition():
    rows = example_rows()
    frozen = release.opening_freeze(rows, {"a_hitter"})
    with pytest.raises(ValueError, match="carried role"):
        release.apply_role_freeze(rows[:-2], frozen, {"a_hitter"})


def test_new_legacy_only_role_cannot_get_a_fresh_price_midseason():
    rows = example_rows()
    reviewed_at_launch = release.opening_freeze(rows, {"a_hitter", "a_pitcher"})
    with pytest.raises(ValueError, match="ungraded"):
        release.apply_role_freeze(rows, reviewed_at_launch, {"a_hitter"})


def test_legacy_chart_seeds_only_mlb_five_by_five_before_launch():
    history = [["2026-12-06", 24], ["2026-12-07", 27]]
    legacy = [
        {
            "id": "mlb1",
            "player_type": "mlb",
            "context": {"chart_value_history": history},
        },
        {
            "id": "prospect1",
            "player_type": "prospect",
            "context": {"chart_value_history": history},
        },
    ]
    assert release.opening_mlb_history(legacy, "2026-12-07") == {
        "mlb1": {"5x5": [["2026-12-06", 24]]}
    }


def test_daily_rejects_changed_frozen_value_and_keeps_live_rank_free_to_move():
    roles = example_rows()
    frozen = release.opening_freeze(roles, {"a_hitter", "a_pitcher"})
    last = {r["id"]: r for r in roles}
    last["b_pitcher"]["prices"]["obp"]["repriced"]["prospect_rank"] = 41
    release.check_previous_freeze(frozen, last)
    last["b_pitcher"]["prices"]["obp"]["repriced"]["value"] += 0.01
    with pytest.raises(ValueError, match="frozen"):
        release.check_previous_freeze(frozen, last)
