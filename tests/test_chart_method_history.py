"""Synthetic archive, row, and isolated app wiring tests for chart history."""

import ast
import json
from collections import Counter
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

import mlb.dynasty as dynasty
from scripts import build_public_dynasty_snapshot as snapshot
from web import buy_score
from web.public_snapshot_models import PublicSnapshotRow
from web.value_spark import build_spark, chart_value_history, movement_value_history


FULL_HISTORY = (("2026-12-01", 80.0), ("2026-12-03", 60.0), ("2026-12-05", 70.0))
CHART_HISTORY = FULL_HISTORY[1:]


def _write_archive(directory, day, method_id, players):
    path = directory / f"{day}.json"
    path.write_text(
        json.dumps({"method_id": method_id, "players": players}),
        encoding="utf-8",
    )
    return path


def test_full_history_keeps_all_methods_and_chart_keeps_latest_compatible_run(tmp_path, monkeypatch):
    paths = [
        _write_archive(tmp_path, "2026-12-01", "a", [{"mlbam_id": 99, "value": 40}]),
        _write_archive(tmp_path, "2026-12-02", "b", [
            {"mlbam_id": 99, "value": 75},
            {"mlbam_id": 7, "value": 30},
        ]),
        _write_archive(tmp_path, "2026-12-03", "a", [
            {"mlbam_id": 99, "value": 50},
            {"mlbam_id": 99, "value": 20},
        ]),
    ]
    read_counts = Counter()
    load_json = snapshot._load_json

    def count_read(path):
        read_counts[path] += 1
        return load_json(path)

    monkeypatch.setattr(snapshot, "_load_json", count_read)

    full, chart = snapshot._mlb_value_histories_from_archives(tmp_path, "a")

    assert read_counts == Counter(paths)
    assert full == {
        "99": [("2026-12-01", 40.0), ("2026-12-02", 75.0), ("2026-12-03", 63.0)],
        "7": [("2026-12-02", 30.0)],
    }
    assert chart == {"99": [("2026-12-03", 63.0)]}
    assert chart is not full
    assert chart["99"] is not full["99"]


def test_empty_mismatching_archive_clears_only_chart(tmp_path):
    _write_archive(tmp_path, "2026-12-01", "a", [{"mlbam_id": 99, "value": 40}])
    _write_archive(tmp_path, "2026-12-02", "b", [
        {"mlbam_id": 99, "value": "NaN"},
        {"value": 90},
    ])

    full, chart = snapshot._mlb_value_histories_from_archives(tmp_path, "a")

    assert full == {"99": [("2026-12-01", 40.0)]}
    assert chart == {}


def test_missing_current_method_id_keeps_independent_complete_histories(tmp_path):
    _write_archive(tmp_path, "2026-12-01", "a", [{"mlbam_id": 99, "value": 40}])
    _write_archive(tmp_path, "2026-12-02", "b", [{"mlbam_id": 99, "value": 75}])

    full, chart = snapshot._mlb_value_histories_from_archives(tmp_path)

    assert full == chart == {"99": [("2026-12-01", 40.0), ("2026-12-02", 75.0)]}
    assert chart is not full
    assert chart["99"] is not full["99"]


@pytest.mark.parametrize("archive_current", [False, True])
def test_a3_method_boundary_restarts_chart_and_preserves_full_history(tmp_path, monkeypatch, archive_current):
    monkeypatch.setattr(dynasty, "ESTABLISHED_PLAYERS", False)
    old_id = dynasty.value_method_id("preseason", "k")
    _write_archive(tmp_path, "2026-12-01", old_id, [{"mlbam_id": 99, "value": 70.0}])
    _write_archive(tmp_path, "2026-12-02", old_id, [{"mlbam_id": 99, "value": 71.0}])

    monkeypatch.setattr(dynasty, "ESTABLISHED_PLAYERS", True)
    layer = {
        "method_id": dynasty.value_method_id("preseason", "k"),
        "generated_at": "2026-12-03T12:00:00+00:00",
        "players": [{"mlbam_id": 99, "value": 67.0, "rank": 4, "context": {}}],
    }
    if archive_current:
        _write_archive(tmp_path, "2026-12-03", layer["method_id"], layer["players"])

    full, chart = snapshot._mlb_value_histories_from_archives(tmp_path, layer["method_id"])
    snapshot._attach_mlb_value_history(layer["players"], full, layer["generated_at"])
    snapshot._attach_mlb_value_history(
        layer["players"], chart, layer["generated_at"], context_key="chart_value_history",
    )

    row = layer["players"][0]
    assert row["context"]["value_history"] == [
        ("2026-12-01", 70.0), ("2026-12-02", 71.0), ("2026-12-03", 67.0),
    ]
    assert row["context"]["chart_value_history"] == [("2026-12-03", 67.0)]
    assert row["value"] == 67.0
    assert row["rank"] == 4


@pytest.mark.parametrize("chart_has_today", [False, True])
def test_attaching_history_replaces_or_appends_todays_point_without_changing_value_or_rank(chart_has_today):
    past = [(f"2026-12-{day:02}", float(day)) for day in range(1, 31)]
    today = "2026-12-31"
    full = {"99": past + [(today, 15.0)]}
    chart_points = past[-2:] + ([(today, 15.0)] if chart_has_today else [])
    chart = {"99": chart_points.copy()}
    row = {"mlbam_id": 99, "value": 70.0, "rank": 4, "context": {"other": "kept"}}

    snapshot._attach_mlb_value_history([row], full, today)
    snapshot._attach_mlb_value_history([row], chart, today, context_key="chart_value_history")

    assert row == {
        "mlbam_id": 99,
        "value": 70.0,
        "rank": 4,
        "context": {
            "other": "kept",
            "value_history": past[1:] + [(today, 70.0)],
            "chart_value_history": past[-2:] + [(today, 70.0)],
        },
    }
    assert full["99"][-1] == (today, 15.0)
    assert chart["99"] == chart_points


def _row_from_snapshot(context, value=70.0):
    return PublicSnapshotRow.from_snapshot({
        "id": "example",
        "name": "Example Player",
        "player_type": "mlb",
        "rank": 4,
        "value": value,
        "value_scale": "test",
        "value_source": "test",
        "updated_at": "2026-12-05",
        "context": context,
    })


def test_old_snapshot_and_stub_rows_fall_back_to_full_history():
    row = _row_from_snapshot({"value_history": FULL_HISTORY})
    assert row.chart_value_history == row.value_history == FULL_HISTORY
    assert chart_value_history(row) == FULL_HISTORY
    assert chart_value_history(SimpleNamespace(value_history=FULL_HISTORY)) == FULL_HISTORY
    assert chart_value_history(SimpleNamespace(value_history=FULL_HISTORY, chart_value_history=None)) == FULL_HISTORY


def test_explicit_empty_chart_history_never_uses_the_full_history():
    row = _row_from_snapshot({"value_history": FULL_HISTORY, "chart_value_history": []})
    assert chart_value_history(row) == ()
    assert chart_value_history(SimpleNamespace(value_history=FULL_HISTORY, chart_value_history=[])) == []


def test_chart_history_coerces_pairs_and_a_single_valid_point_produces_no_line():
    row = _row_from_snapshot({
        "value_history": FULL_HISTORY,
        "chart_value_history": [["2026-12-05", "70.0"], [None, 80], [], ["", 70], ["bad", "bad"]],
    })
    assert chart_value_history(row) == (("2026-12-05", 70.0),)
    assert build_spark(chart_value_history(row)) is None
    assert row.value_history == FULL_HISTORY


@pytest.fixture
def app_functions():
    """Parse exact definitions with no module, route, or image execution."""
    path = Path(__file__).resolve().parents[1] / "app.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}


def _run_functions(*nodes, **namespace):
    code = ast.Module(body=list(nodes), type_ignores=[])
    exec(compile(code, "<isolated app function>", "exec"), namespace)
    return namespace


def _evaluate(node, **namespace):
    return eval(compile(ast.Expression(node), "<isolated app expression>", "eval"), namespace)


def _dict_value(function, key):
    return next(
        value for node in ast.walk(function) if isinstance(node, ast.Dict)
        for item, value in zip(node.keys, node.values)
        if isinstance(item, ast.Constant) and item.value == key
    )


def _call(function, name):
    return next(
        node for node in ast.walk(function)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == name
    )


def test_watchlist_delta_and_dynasty_png_chip_use_current_method_history(app_functions, monkeypatch):
    import app as site
    from dataclasses import replace
    from werkzeug.datastructures import MultiDict

    functions = _run_functions(
        app_functions["_buy_spark_label"],
        app_functions["_value_momentum_label"],
        app_functions["_card_value_fields"],
        build_spark=build_spark,
        chart_value_history=chart_value_history,
        movement_value_history=movement_value_history,
        date=date,
        dd_store=SimpleNamespace(generated_at=None),
        _editorial_date=lambda _, **kwargs: None,
        _dynasty_confidence_lines=lambda row, *, include_range: [],
        _dynasty_card_read=lambda *_: "",
    )
    row = _row_from_snapshot({"value_history": FULL_HISTORY, "chart_value_history": CHART_HISTORY})
    row = replace(row, mlbam_id="11", role="hitter")
    monkeypatch.setattr(site, "dd_store", SimpleNamespace(is_available=True, generated_at=None))
    monkeypatch.setattr(site, "_build_dynasty_context", lambda *args, **kwargs: {"dd_rows": [row]})
    panel = site._my_players_context(MultiDict([("mode", "dd_dynasty")]), ["11_hitter"])
    # V9: the actual MLB watchlist row must use the same method revision as the chart.
    assert panel["watch_rows"][0]["resolved"]
    assert panel["watch_rows"][0]["movement_label"] == "UP +10.0 OVER 2D"
    assert functions["_card_value_fields"]("dynasty", row, {})["momentum_label"] == "UP +10.0 OVER 2D"


def test_detail_spark_uses_chart_history(app_functions):
    spark = _dict_value(app_functions["_build_dynasty_player_detail_context"], "spark")
    row = SimpleNamespace(value_history=FULL_HISTORY, chart_value_history=CHART_HISTORY)

    inputs = dict(dd_row=row, build_spark=build_spark, chart_value_history=chart_value_history)
    result = _evaluate(spark, prospect_score_mode=False, active_preset=None, **inputs)

    assert result["delta"] == 10.0
    assert result["first_date"] == "2026-12-03"
    assert _evaluate(spark, prospect_score_mode=False, active_preset="7x7_ops", **inputs) is None
    assert _evaluate(spark, prospect_score_mode=True, active_preset=None, **inputs) is None


@pytest.mark.parametrize("is_prospect", [False, True])
def test_redraft_png_header_masks_mlb_history_and_keeps_prospect_history(app_functions, is_prospect):
    png = app_functions["_player_value_card_png"]
    header_call = _call(png, "_graphic_header")
    series = next(keyword.value for keyword in header_call.keywords if keyword.arg == "value_history")
    assignment = next(stmt for stmt in png.body if isinstance(stmt, ast.Assign)
                      and any(isinstance(target, ast.Name) and target.id == series.id for target in stmt.targets))
    row = SimpleNamespace(is_prospect=is_prospect, value_history=FULL_HISTORY, chart_value_history=CHART_HISTORY)
    locals_used_by_header = _run_functions(assignment, row=row, movement_value_history=movement_value_history)
    assert _evaluate(series, **locals_used_by_header) == (FULL_HISTORY if is_prospect else CHART_HISTORY)

    header = app_functions["_graphic_header"]
    line_input = next(keyword.value for keyword in _call(header, "_graphic_brand_curve").keywords
                      if keyword.arg == "value_history")
    caption_input, = _call(header, "build_spark").args
    assert ast.unparse(line_input) == ast.unparse(caption_input) == "value_history"


@pytest.mark.parametrize("is_prospect", [False, True])
def test_compact_png_masks_mlb_history_without_switching_prospect_history(app_functions, is_prospect):
    dynasty_route = _call(app_functions["dynasty_share_card_png"], "_prospect_graphic_png")
    assert any(keyword.arg == "use_chart_history" and keyword.value.value is True
               for keyword in dynasty_route.keywords)
    for name in ("prospects_share_card_png", "redraft_share_card_png"):
        call = _call(app_functions[name], "_prospect_graphic_png")
        assert all(keyword.arg != "use_chart_history" for keyword in call.keywords)

    spark_points = next(node for node in app_functions["_prospect_graphic_png"].body
                        if isinstance(node, ast.FunctionDef) and node.name == "spark_points")
    row = SimpleNamespace(is_prospect=is_prospect, value_history=FULL_HISTORY, chart_value_history=CHART_HISTORY)
    # V9: the default graphic path must mask MLB history, while prospects keep their history.
    default_direction = "down" if is_prospect else "up"
    for use_chart_history, expected in ((True, "up"), (False, default_direction)):
        isolated = _run_functions(
            spark_points,
            build_spark=build_spark,
            chart_value_history=chart_value_history,
            movement_value_history=movement_value_history,
            use_chart_history=use_chart_history,
        )
        assert isolated["spark_points"](row, 0, 0, 120, 30)[1] == expected


@pytest.mark.parametrize("chart_history", [[], [("2026-12-03", 40.0)]])
def test_mlb_old_method_history_has_no_movement_buy_signal_or_spark(app_functions, chart_history):
    row = _row_from_snapshot({
        "value_history": [("2026-12-01", 70.0), ("2026-12-02", 71.0)],
        "chart_value_history": chart_history,
    }, value=40.0)
    functions = _run_functions(
        app_functions["_buy_spark_label"],
        app_functions["_value_momentum_label"],
        build_spark=build_spark,
        chart_value_history=chart_value_history,
        movement_value_history=movement_value_history,
        date=date,
    )

    assert functions["_value_momentum_label"](row) == ""
    assert functions["_value_momentum_label"](row, for_chart=True) == ""
    assert build_spark(movement_value_history(row)) is None
    assert len(movement_value_history(row)) <= 1
    assert buy_score.score_row(row)[1]["momentum"] == buy_score.NEUTRAL_MOMENTUM
    assert buy_score.build_board([row]) == []
    assert row.value_history == (("2026-12-01", 70.0), ("2026-12-02", 71.0))


def test_mlb_new_method_history_preserves_four_point_movement(tmp_path, app_functions):
    for day, method_id, value in (
        ("2026-12-01", "mlb-5x5-r1-test", 70.0),
        ("2026-12-02", "mlb-5x5-r1-test", 71.0),
        ("2026-12-03", "mlb-5x5-r2-test", 40.0),
        ("2026-12-04", "mlb-5x5-r2-test", 44.0),
    ):
        _write_archive(tmp_path, day, method_id, [{"mlbam_id": 99, "value": value}])
    full, chart = snapshot._mlb_value_histories_from_archives(tmp_path, "mlb-5x5-r2-test")
    record = {"mlbam_id": 99, "value": 44.0, "context": {}}
    snapshot._attach_mlb_value_history([record], full, "2026-12-04")
    snapshot._attach_mlb_value_history([record], chart, "2026-12-04", context_key="chart_value_history")
    row = _row_from_snapshot(record["context"], value=44.0)
    functions = _run_functions(
        app_functions["_buy_spark_label"],
        app_functions["_value_momentum_label"],
        build_spark=build_spark,
        chart_value_history=chart_value_history,
        movement_value_history=movement_value_history,
        date=date,
    )

    assert movement_value_history(row) == (("2026-12-03", 40.0), ("2026-12-04", 44.0))
    assert functions["_value_momentum_label"](row) == "UP +4.0 OVER 1D"
    assert build_spark(movement_value_history(row))["delta"] == 4.0
    assert buy_score.score_row(row)[1]["momentum"] == pytest.approx(0.8)
    assert len(row.value_history) == 4


def test_prospect_movement_and_buy_momentum_keep_existing_history():
    row = SimpleNamespace(
        is_prospect=True,
        value_history=(("2026-12-01", 40.0), ("2026-12-02", 44.0)),
        chart_value_history=(),
        source_ranks={},
        age=22,
        level="AA",
    )

    assert movement_value_history(row) == row.value_history
    assert build_spark(movement_value_history(row))["delta"] == 4.0
    assert buy_score.score_row(row)[1]["momentum"] == pytest.approx(0.8)
