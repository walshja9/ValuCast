import json

from bs4 import BeautifulSoup
from flask import render_template

from web import value_spark
from web.scout_rehearsal_views import create_app
from scripts import build_public_dynasty_snapshot as snapshot


def edition(day, method, prices):
    rows = [dict(id=key, player_type=kind, prices={"5x5": {"used": {"value": value}}})
            for key, kind, value in prices if value is not None]
    return day, method, "used", rows


def test_final_price_history_fences_method_and_missing_roles_and_preserves_mlb():
    days = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05"]
    editions = [
        edition(day, method, [("p", "prospect", price), ("m", "mlb", mlb)])
        for day, method, price, mlb in zip(
            days, [None, "clean", "clean", "clean", None],
            [15.45, 6.51, None, 6.52, 15.45], [7, 7, 7, 7, 7.01], strict=True,
        )
    ]
    for count, opening_value in [(2, 6.51), (4, 6.52), (5, 15.45)]:
        points = value_spark.price_histories(editions[:count])["p", "5x5"]
        assert points == [(days[count - 1], opening_value)]
    mlb_history = value_spark.price_histories(editions)["m", "5x5"]
    assert mlb_history == list(zip(days, [7, 7, 7, 7, 7.01]))
    spark = value_spark.build_spark(mlb_history, precision=2)
    assert (spark["delta"], spark["direction"]) == (.01, "up")


def test_curve_archive_never_joins_old_and_repriced_periods(tmp_path, monkeypatch):
    monkeypatch.setattr(snapshot, "_prospect_curve_scores", lambda rank, role, table: {"5x5": float(rank)})
    last = {}
    for day, method, rank in [(1,None,12),(2,"clean",44),(3,None,13)]:
        last = {"pricing_rank_method": method, "board":[{"mlbam_id":42,"role":"hitter","rank":rank}]}
        (tmp_path / f"2026-12-{day:02}.json").write_text(json.dumps(last))
    history = snapshot._prospect_value_history_from_archives(tmp_path, {}, last)
    assert list(history.values()) == [[("2026-12-03",13.)]]


def test_same_day_edition_replaces_earlier_observation_and_still_breaks_on_switch():
    def board(day, method, value):
        return edition(day, method, [("h", "prospect", value), ("m", "mlb", 7)])
    editions = [board("2026-12-15", None, 10), board("2026-12-16", None, 11),
                board("2026-12-16", "clean", 25), board("2026-12-16", "clean", 26)]
    got = value_spark.price_histories(editions)
    assert got["h","5x5"] == [("2026-12-16",26)]
    assert got["m","5x5"] == [("2026-12-15",7),("2026-12-16",7)]


def test_price_chart_returns_after_seven_comparable_observations():
    editions = [edition("2026-12-01", None, [("p", "prospect", 50)])]
    for day in range(2, 9):
        editions.append(edition(f"2026-12-{day:02}", "clean", [("p", "prospect", day + .09)]))
    points = value_spark.price_histories(editions)["p","5x5"]
    with create_app(None).test_request_context("/players/1"):
        markup = render_template("scout_value_history.html", fmt="5x5",
                                 item={"points":points, "spark":value_spark.build_spark(points, precision=2)})
    section = BeautifulSoup(markup, "html.parser")
    assert section.select_one("[data-value-observations]")["data-value-observations"] == "7"
    assert section.select_one("polyline") and "50.00" not in section.get_text()
    assert section.select_one("[data-value-change]")["data-value-change"] == "+1.00"
