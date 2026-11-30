"""Finite-number boundaries for the V9 MLB dynasty build and writers."""

from types import SimpleNamespace

import pytest

import mlb.dynasty as dynasty
from league_values.models import ValuationResult
from mlb.value_table import EXPECTED_LEAGUE
from quality.finite import NonFiniteValueError
from test_mlb_dynasty_layer import _hitter, _pitcher, preseason_phase


def test_scale_value_refuses_non_finite_values():
    for bad in (float("nan"), float("inf"), float("-inf")):
        for args in ((bad, 0.0, 10.0), (5.0, bad, 10.0), (5.0, 0.0, bad)):
            with pytest.raises(NonFiniteValueError, match="non-finite"):
                dynasty._scale_value(*args)
    assert dynasty._scale_value(5.0, 0.0, 10.0) == 50.0
    assert dynasty._scale_value(11.0, 0.0, 10.0) == 100.0
    assert dynasty._scale_value(-1.0, 0.0, 10.0) == 0.0


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_percentile_refuses_non_finite_values(bad):
    with pytest.raises(NonFiniteValueError, match="non-finite"):
        dynasty._percentile([1.0, bad, 3.0], 0.05)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize("field", ["HR", "PA", "IP"])
def test_non_finite_projection_stat_aborts_before_playing_time_filter(monkeypatch, field, bad):
    player = _pitcher(ip=bad) if field == "IP" else _hitter(**{field.lower(): bad})

    def unexpected_filter(*args, **kwargs):
        pytest.fail("non-finite projection reached the playing-time filter")

    monkeypatch.setattr(dynasty, "filter_by_playing_time", unexpected_filter)
    with pytest.raises(NonFiniteValueError, match=rf"non-finite.*{player.id}\.{field}"):
        dynasty.build_mlb_dynasty_layer([_hitter(player_id="clean"), player], "2026-06-13")


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize("points", [False, True])
@pytest.mark.parametrize("role", ["hitter", "pitcher"])
def test_dollar_step_refuses_non_finite_total_values(bad, points, role):
    player = _hitter() if role == "hitter" else _pitcher()
    result = ValuationResult(player, bad, {}, {}, {})
    hitters, pitchers = ([result], []) if role == "hitter" else ([], [result])
    with pytest.raises(NonFiniteValueError, match=rf"{player.id}\.total_value.*non-finite"):
        dynasty._dollar_step(hitters, pitchers, points=points, league=EXPECTED_LEAGUE)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_scores_for_config_refuses_non_finite_engine_output(monkeypatch, preseason_phase, bad):
    player = _hitter()
    engine = SimpleNamespace(value_players=lambda players, league: [ValuationResult(player, bad, {}, {}, {})])

    def unexpected_stability(*args, **kwargs):
        pytest.fail("non-finite engine output reached stability adjustment")

    monkeypatch.setattr(dynasty, "_stability_adjusted_result", unexpected_stability)
    with pytest.raises(NonFiniteValueError, match=r"h1\.total_value.*non-finite"):
        dynasty._scores_for_config(
            engine, [player], dynasty._dynasty_preset_league("5x5"), 2027, preset_id="5x5"
        )


def test_ros_lookup_refuses_non_finite_engine_output():
    player = _hitter(metadata={"stats_ros": {"PA": 100.0, "HR": 5.0}})
    engine = SimpleNamespace(
        value_players=lambda players, league: [ValuationResult(player, float("nan"), {}, {}, {})]
    )
    with pytest.raises(NonFiniteValueError, match=r"h1\.total_value.*non-finite"):
        dynasty._ros_lookup(engine, [player])


def test_scores_for_config_refuses_non_finite_adjustment_before_dedupe(monkeypatch, preseason_phase):
    player = _hitter()
    result = ValuationResult(player, 1.0, {}, {}, {})
    engine = SimpleNamespace(value_players=lambda players, league: [result])
    monkeypatch.setattr(
        dynasty, "_stability_adjusted_result",
        lambda result, ros: (ValuationResult(player, float("nan"), {}, {}, {}), {}),
    )

    def unexpected_dedupe(*args, **kwargs):
        pytest.fail("non-finite adjusted output reached deduplication")

    monkeypatch.setattr(dynasty, "_dedupe_results", unexpected_dedupe)
    with pytest.raises(NonFiniteValueError, match=r"h1\.total_value.*non-finite"):
        dynasty._scores_for_config(
            engine, [player], dynasty._dynasty_preset_league("5x5"), 2027, preset_id="5x5"
        )


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize("field", ["seasonal_age", "dollars", "table_value", "order", "score"])
def test_scores_for_config_refuses_non_finite_chain_inputs(monkeypatch, preseason_phase, field, bad):
    player = _hitter(metadata={"seasonal_age": 27})
    engine = SimpleNamespace(value_players=lambda players, league: [ValuationResult(player, 1.0, {}, {}, {})])

    def unexpected_next_step(*args, **kwargs):
        pytest.fail(f"non-finite {field} reached the next table or curve step")

    if field == "seasonal_age":
        player.metadata["seasonal_age"] = bad
        monkeypatch.setattr(dynasty, "table_value", unexpected_next_step)
    elif field == "dollars":
        monkeypatch.setattr(dynasty, "_dollar_step", lambda *args, **kwargs: {
            "hitter_dollars": [bad], "pitcher_dollars": [],
        })
        monkeypatch.setattr(dynasty, "table_value", unexpected_next_step)
    elif field == "table_value":
        monkeypatch.setattr(dynasty, "table_value", lambda *args: bad)
        monkeypatch.setattr(dynasty, "order_value", unexpected_next_step)
    elif field == "order":
        monkeypatch.setattr(dynasty, "order_value", lambda *args: bad)
        monkeypatch.setattr(dynasty, "table_score", unexpected_next_step)
    else:
        monkeypatch.setattr(dynasty, "table_score", lambda *args: bad)

    with pytest.raises(NonFiniteValueError, match=rf"h1\.{field}.*non-finite"):
        dynasty._scores_for_config(
            engine, [player], dynasty._dynasty_preset_league("5x5"), 2027, preset_id="5x5"
        )


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_scores_for_config_refuses_non_finite_availability_baseline_order(monkeypatch, preseason_phase, bad):
    player = _hitter(metadata={"seasonal_age": 27})
    engine = SimpleNamespace(value_players=lambda players, league: [ValuationResult(player, 1.0, {}, {}, {})])
    orders = iter([1.0, bad])
    seen = []
    monkeypatch.setattr(dynasty, "order_value", lambda *args: next(orders))

    def finite_score(table, preset_id, order):
        assert order == 1.0
        seen.append(order)
        return 50.0

    monkeypatch.setattr(dynasty, "table_score", finite_score)
    with pytest.raises(NonFiniteValueError, match=r"h1\.order_before_availability.*non-finite"):
        dynasty._scores_for_config(
            engine, [player], dynasty._dynasty_preset_league("5x5"), 2027,
            availability_by_mlbam={"1": {"status": "injured"}}, preset_id="5x5",
        )
    assert seen == [1.0]


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize("writer", ["artifact", "archive"])
def test_mlb_writers_refuse_non_finite_values_without_touching_existing_output(monkeypatch, tmp_path, bad, writer):
    payload = {
        "layer_version": dynasty.LAYER_VERSION,
        "generated_at": "2026-11-29",
        "validation": {},
        "players": [{"id": "h1", "value": bad}],
    }
    path = tmp_path / ("2026-11-29.json" if writer == "archive" else "layer.json")
    path.write_text("previous output", encoding="utf-8")
    if writer == "artifact":
        monkeypatch.setattr(dynasty, "ProjectionStore", lambda path: SimpleNamespace(get_all=lambda: [], as_of="2026-11-29"))
        monkeypatch.setattr(dynasty, "load_identity_store", lambda path: {})
        monkeypatch.setattr(dynasty, "load_missing_mlbam_exceptions", lambda path: ({}, None))
        monkeypatch.setattr(dynasty, "build_mlb_dynasty_layer", lambda *args, **kwargs: payload)

    with pytest.raises(NonFiniteValueError, match="non-finite"):
        if writer == "archive":
            dynasty.archive_layer(payload, "2026-11-29", archive_dir=tmp_path)
        else:
            dynasty.run_mlb_dynasty_layer(
                projection_path=tmp_path / "projection.json",
                artifact_path=path,
                track_record_path=tmp_path / "track.json",
                availability_path=tmp_path / "availability.json",
                archive_dir=tmp_path / "archive",
                identity_data_dir=tmp_path,
                missing_mlbam_exceptions_path=tmp_path / "exceptions.json",
            )
    assert path.read_text(encoding="utf-8") == "previous output"
    assert not path.with_suffix(".json.tmp").exists()
    assert not (tmp_path / "archive").exists()
