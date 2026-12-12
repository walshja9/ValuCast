"""Offline coverage for the explicit projection-season switch."""
import json
import os
from copy import deepcopy
from unittest.mock import patch

import pytest

import scraper.season as season
from league_values.models import PlayerPool, PlayerProjection
from scraper.combine import attach_actuals, combine_outlook
from scraper.fangraphs import fetch_all
from scraper.refresh import refresh
from web.projection_store import ProjectionStore


def test_season_ships_preseason_and_can_be_patched():
    assert getattr(season, "TARGET_SEASON", None) == 2027
    assert season.is_preseason() is True
    with patch.object(season, "TARGET_SEASON", 2027):
        assert season.is_preseason() is True
        with patch.object(season, "CONTEXT_SEASON", 2027):
            assert season.is_preseason() is False


@pytest.mark.parametrize("system", ["steamerr", "steamer"])
def test_fetch_all_passes_system_through(system):
    with patch("scraper.fangraphs.fetch_projections", return_value=[]) as fetch:
        assert fetch_all(delay=0, system=system) == {
            "steamer_hitters": [], "steamer_pitchers": [],
        }
    assert [call.args for call in fetch.call_args_list] == [
        (system, "bat"), (system, "pit"),
    ]


_ROS = [{
    "id": "test", "name": "Test Player", "pool": "hitter", "positions": ["SS"],
    "stats": {"PA": 600, "HR": 30}, "metadata": {"mlbam_id": "1"},
}]
_ACTUALS = [{
    "id": "test", "name": "Test Player", "pool": "hitter",
    "stats": {"PA": 200, "HR": 10}, "metadata": {"mlbam_id": "1"},
}]


@pytest.mark.parametrize("actual_as_of", [None, "2026-09-27"])
def test_attach_actuals_keeps_projection_stats_and_attaches_actual_metadata(actual_as_of):
    ros = deepcopy(_ROS)
    actuals = deepcopy(_ACTUALS)
    ros[0]["metadata"]["as_of"] = "2027-02-01"
    if actual_as_of is not None:
        actuals[0]["metadata"]["as_of"] = actual_as_of

    result = attach_actuals(ros, actuals)

    assert result[0]["stats"] == ros[0]["stats"]
    assert result[0]["metadata"]["stats_actual"] == actuals[0]["stats"]
    assert result[0]["metadata"]["as_of"] == (actual_as_of or "2027-02-01")
    assert result[0]["metadata"]["base_id"] == "mlbam_1"
    assert result[0]["metadata"]["has_ros"] is True
    assert "stats_ros" not in result[0]["metadata"]


@pytest.mark.parametrize("ros_pool,actual_pool", [
    ("starter", "reliever"), ("reliever", "starter"),
])
def test_attach_actuals_joins_two_way_players_by_pool_family(ros_pool, actual_pool):
    ros_pitcher = {
        "id": "test_pitcher", "pool": ros_pool,
        "stats": {"IP": 160, "ERA": 3.5}, "metadata": {"mlbam_id": "1"},
    }
    actual_pitcher = {
        "id": "test_pitcher", "pool": actual_pool,
        "stats": {"IP": 80, "ERA": 3.0}, "metadata": {"mlbam_id": "1"},
    }

    result = attach_actuals(_ROS + [ros_pitcher], [actual_pitcher] + _ACTUALS)

    assert result[0]["metadata"]["stats_actual"] == _ACTUALS[0]["stats"]
    assert result[1]["metadata"]["stats_actual"] == actual_pitcher["stats"]
    assert result[1]["stats"] == ros_pitcher["stats"]


def test_attach_actuals_drops_actuals_only_players():
    actuals_only = {
        "id": "actuals_only", "pool": "hitter",
        "stats": {"PA": 200}, "metadata": {"mlbam_id": "2"},
    }

    result = attach_actuals(_ROS, _ACTUALS + [actuals_only])

    assert [row["id"] for row in result] == ["test"]


def test_attach_actuals_passes_through_rows_without_mlbam_id():
    ros = {"id": "no_id", "pool": "hitter", "stats": {"PA": 500}}

    result = attach_actuals([ros], _ACTUALS)

    assert result == [{**ros, "metadata": {"has_ros": True}}]


def test_attach_actuals_passes_through_unmatched_projection():
    result = attach_actuals(_ROS, [])

    assert result == [{**_ROS[0], "metadata": {
        "mlbam_id": "1", "base_id": "mlbam_1", "has_ros": True,
    }}]


def test_attach_actuals_does_not_mutate_inputs():
    ros = deepcopy(_ROS)
    ros[0]["metadata"].update({"has_ros": False, "base_id": "source"})
    actuals = deepcopy(_ACTUALS)
    actuals[0]["metadata"]["as_of"] = "2026-09-27"
    before_ros = deepcopy(ros)
    before_actuals = deepcopy(actuals)

    result = attach_actuals(ros, actuals)

    assert ros == before_ros
    assert actuals == before_actuals
    assert result[0] is not ros[0]
    assert result[0]["metadata"] is not ros[0]["metadata"]


def _paths(tmp_path):
    return {name: str(tmp_path / filename) for name, filename in (
        ("output_path", "current.json"), ("ros_output_path", "ros.json"),
        ("actuals_output_path", "actuals.json"), ("metadata_path", "metadata.json"),
        ("raw_dir", "raw"),
    )}


@pytest.mark.parametrize("target,system,phase", [
    (2026, "steamerr", "in_season_outlook"),
    (2027, "steamer", "preseason_full_season"),
])
def test_refresh_phase_keeps_actuals_separate(tmp_path, target, system, phase):
    paths = _paths(tmp_path)
    with patch.object(season, "TARGET_SEASON", target), \
         patch.dict(os.environ, {"VALUCAST_ACTUALS_SEASON": "2026"}), \
         patch("scraper.refresh.fetch_all", return_value={"steamer_hitters": [{}]}) as fetch, \
         patch("scraper.refresh.save_raw"), \
         patch("scraper.refresh.blend_projections", return_value=_ROS), \
         patch("scraper.refresh.build_actuals", return_value=_ACTUALS) as actuals, \
         patch("scraper.refresh.combine_outlook", wraps=combine_outlook) as combine, \
         patch("scraper.refresh.attach_actuals", wraps=attach_actuals) as attach:
        result = refresh(**paths, delay=0)
    assert fetch.call_args.kwargs.get("system", "steamerr") == system
    actuals.assert_called_once()
    assert actuals.call_args.kwargs["season"] == 2026
    if target == 2027:
        attach.assert_called_once_with(_ROS, _ACTUALS)
        combine.assert_not_called()
    else:
        combine.assert_called_once_with(_ROS, _ACTUALS)
        attach.assert_not_called()
    assert json.loads((tmp_path / "actuals.json").read_text()) == _ACTUALS
    metadata = json.loads((tmp_path / "metadata.json").read_text())
    assert metadata["target_season"] == target
    assert metadata["season"] == 2026
    assert metadata["projection_phase"] == phase
    assert metadata["ros_source"] == (
        "fangraphs_steamer_full_season" if target == 2027 else "fangraphs_steamer_ros"
    )
    assert result[0]["stats"]["HR"] == (30 if target == 2027 else 40)
    assert result[0]["metadata"]["stats_actual"] == _ACTUALS[0]["stats"]
    if target == 2027:
        assert result[0]["stats"] == _ROS[0]["stats"]
        assert "stats_ros" not in result[0]["metadata"]


@pytest.mark.parametrize("prior_target", [None, 2026, 2027])
def test_preseason_retained_ros_requires_matching_target(tmp_path, prior_target):
    paths = _paths(tmp_path)
    prior_bytes = (json.dumps(_ROS) + "\n").encode("ascii")
    (tmp_path / "ros.json").write_bytes(prior_bytes)
    (tmp_path / "metadata.json").write_text(json.dumps(
        {} if prior_target is None else {"target_season": prior_target}
    ))
    with patch.object(season, "TARGET_SEASON", 2027), \
         patch("scraper.refresh.fetch_all", return_value={"steamer_hitters": []}), \
         patch("scraper.refresh.regular_season_games_final", return_value=0), \
         patch("scraper.refresh.build_actuals", return_value=_ACTUALS), \
         patch("scraper.refresh.save_raw") as save, \
         patch("scraper.refresh.blend_projections") as blend:
        if prior_target == 2027:
            refresh(**paths, delay=0, season=2026)
            metadata = json.loads((tmp_path / "metadata.json").read_text())
            assert metadata["ros_status"] == "retained"
        else:
            with pytest.raises(RuntimeError, match="target_season"):
                refresh(**paths, delay=0, season=2026)
            assert not (tmp_path / "current.json").exists()
    save.assert_not_called()
    blend.assert_not_called()
    assert (tmp_path / "ros.json").read_bytes() == prior_bytes


@pytest.mark.parametrize("target,expected,source", [
    (2026, 20, "projection_metadata"),
    (2027, 26, "valucast_identity_birth_date"),
])
def test_dynasty_age_uses_target_birth_date_only_in_preseason(target, expected, source):
    from mlb.dynasty import _player_age

    player = PlayerProjection(
        id="test", name="Test", pool=PlayerPool.HITTER,
        stats={}, metadata={"mlbam_id": "1", "age": 20},
    )
    with patch.object(season, "TARGET_SEASON", target):
        assert _player_age(player, {"1": {"birth_date": "2000-04-02"}}, target) == (
            expected, source,
        )


@pytest.mark.parametrize("target", [2026, 2027])
def test_dynasty_horizon_starts_at_projection_season(target):
    from mlb.dynasty import build_mlb_dynasty_layer
    from test_mlb_dynasty_layer import _hitter, _pitcher

    with patch.object(season, "TARGET_SEASON", target), \
         patch("mlb.dynasty._ros_lookup", return_value={}) as ros:
        payload = build_mlb_dynasty_layer(
            [_hitter(metadata={"age": 25}), _pitcher(metadata={"age": 28})],
            "2026-11-02", identities={
                "1": {"birth_date": "2001-01-01"},
                "2": {"birth_date": "1998-01-01"},
            },
        )
    assert payload["players"]
    for row in payload["players"]:
        # V9: rows no longer list horizon seasons; season 0 of the ten-year table is the projection season,
        # so the table age must be the June 30 age in the target season.
        born = 2001 if row["role"] == "hitter" else 1998
        assert row["components"]["chain"]["seasonal_age"] == target - born
        stability = row["components"]["projection_stability"]
        assert stability["ros_category_value"] is None
        assert stability["ros_stability_weight"] == 0
    assert payload["value_contract"]["horizon_years"] == 10
    assert ros.call_count > 0 if target == 2026 else ros.call_count == 0


@pytest.mark.parametrize("metadata", [{}, {
    "target_season": 2027, "projection_phase": "preseason_full_season",
}])
def test_projection_store_exposes_phase_metadata(tmp_path, metadata):
    (tmp_path / "current.json").write_text("[]")
    (tmp_path / "metadata.json").write_text(json.dumps(metadata))
    store = ProjectionStore(tmp_path / "current.json")
    assert store.target_season == metadata.get("target_season")
    assert store.projection_phase == metadata.get("projection_phase")


def test_redraft_footer_uses_published_phase():
    import app as app_module

    with patch.object(app_module.store, "_projection_phase", "preseason_full_season"), \
         patch.object(app_module.store, "_target_season", 2027), \
         patch.object(app_module.store, "_ros_status", "retained"):
        response = app_module.app.test_client().get("/rankings?mode=categories&horizon=redraft")
    assert response.status_code == 200
    assert b"Redraft values use Steamer 2027 full-season projections, scored against your league's categories and weights." in response.data


def _redraft_page(phase, target, ros_status):
    import app as app_module

    with patch.object(app_module.store, "_projection_phase", phase), \
         patch.object(app_module.store, "_target_season", target), \
         patch.object(app_module.store, "_ros_status", ros_status):
        response = app_module.app.test_client().get("/rankings?mode=categories&horizon=redraft")
    assert response.status_code == 200
    return response.data.decode("utf-8")


def test_preseason_retained_feed_banner_agrees_with_footer():
    # refresh() only publishes a preseason "retained" state when the kept rows
    # are the target season's projections (see
    # test_preseason_retained_ros_requires_matching_target), so the board shows
    # 2027 projections kept from the last good fetch; the banner must say that.
    html = _redraft_page("preseason_full_season", 2027, "retained")

    assert "Redraft values use Steamer 2027 full-season projections" in html
    assert "The latest projection feed was empty." in html
    assert "most recent 2027 projections" in html
    assert "available yet" not in html
    assert "season final" not in html
    assert "2026 stats" not in html
    assert "<span>Projections</span>" in html


def test_in_season_retained_banner_and_toggle_are_unchanged():
    html = _redraft_page("in_season_outlook", 2026, "retained")

    assert "2026 season final." in html
    assert "2027 projections aren't available yet." in html
    assert "<span>2026 stats</span>" in html
    assert "The latest projection feed was empty." not in html


_IN_SEASON = ("in_season_outlook", 2026)
_PRESEASON = ("preseason_full_season", 2027)
_CUSTOM_CATS = "cats=R,HR,RBI,SB,OBP&pcats=W,SV,K,ERA,WHIP"


def _page(path, phase, target):
    """A page rendered from the given PUBLISHED phase metadata, whitespace-flattened."""
    import app as app_module

    with patch.object(app_module.store, "_projection_phase", phase), \
         patch.object(app_module.store, "_target_season", target), \
         patch.object(app_module.store, "_ros_status", "fetched"):
        response = app_module.app.test_client().get(path)
    assert response.status_code == 200
    return " ".join(response.get_data(as_text=True).split())


def test_dynasty_footer_data_line_follows_published_phase():
    html = _page("/?mode=dd_dynasty", *_PRESEASON)
    assert ("Compare 2027 projections from Steamer and ValuCast H+P. MLB Dynasty Value uses Steamer projections.") in html
    assert "Steamer rest-of-season + MLB Stats API" not in html

    html = _page("/?mode=dd_dynasty", *_IN_SEASON)
    assert ("Data: Dynasty model + prospect feed - MLB stats from FanGraphs Steamer "
            "rest-of-season + MLB Stats API") in html
    assert "full-season projections + MLB Stats API" not in html


def test_redraft_footer_data_line_follows_published_phase():
    html = _page("/redraft", *_PRESEASON)
    assert "Redraft values use Steamer 2027 full-season projections" in html
    assert "Switching the projected stats leaves Redraft rankings and auction prices unchanged." in html
    assert "Actual statistics come from the MLB Stats API." in html
    assert "Steamer rest-of-season + MLB Stats API" not in html

    html = _page("/redraft", *_IN_SEASON)
    assert "Data: FanGraphs Steamer rest-of-season + MLB Stats API" in html
    assert "full-season projections + MLB Stats API" not in html


def test_methodology_default_board_sentence_follows_published_phase():
    html = _page("/methodology", *_PRESEASON)
    assert "Steamer" in html.split("Redraft projection sources</h2>")[1].split("</p>")[0]
    assert ("Before the season starts, we use the full-season forecast for 2027 "
            "without adjustments for current-season results.") in html
    assert "the default board combines results to date" not in html
    assert "Measuring accuracy requires comparing each forecast with what the player actually did." in html

    html = _page("/methodology", *_IN_SEASON)
    assert ("During the season, the default board combines results to date with "
            "Steamer’s rest-of-season projections.") in html
    assert "Before the season starts" not in html
    assert "Measuring accuracy requires comparing each forecast with what the player actually did." in html


def test_now_dollar_wording_follows_published_phase():
    path = "/?mode=dd_dynasty&" + _CUSTOM_CATS

    html = _page(path, *_PRESEASON)
    assert 'title="The upcoming 2027 season only, in your categories — Steamer"' in html
    assert 'title="Upcoming-season auction value."' in html
    assert ("Now $ is auction value for the upcoming 2027 season only, in your "
            "categories, using Steamer.") in html
    assert "This season only" not in html
    assert "this-season auction value" not in html

    html = _page(path, *_IN_SEASON)
    assert 'title="This season only, in your categories — Steamer"' in html
    assert 'title="Current-season auction value."' in html
    assert "Now $ is this-season auction value in your categories, using Steamer." in html
    assert "upcoming 2027 season" not in html


@pytest.mark.parametrize("count,expected", [(250, "live"), (249, "not_live"), (0, "unknown")])
def test_feed_verdict_thresholds(count, expected):
    from scripts.check_steamer_season import verdict

    rows = [{"xMLBAMID": i} for i in range(count)]
    assert verdict(rows, set(range(250))) == expected


def test_feed_verdict_counts_both_id_keys():
    from scripts.check_steamer_season import verdict

    rows = [{"xMLBAMID": str(i)} for i in range(125)]
    rows += [{"MLBAMID": str(i)} for i in range(125, 250)]
    assert verdict(rows, set(range(250))) == "live"
    assert verdict([{"xMLBAMID": 999}], set(range(250))) == "not_live"
