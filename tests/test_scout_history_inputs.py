from prospects.scout_history import clean_history_inputs
from scripts.build_prospect_rank_history import _iter_ranked_rows
from prospects.movers import build_movers_board


def board(grade, rank):
    return {
        "scout_list_method": "clean_2026_season_end",
        "players": [
            dict(mlbam_id=9, name="Held", forecast_role="pitcher", listed_role="pitcher",
                 grade=grade, clean_rank=rank, internal_rank=391),
            dict(mlbam_id=10, name="Waiting", forecast_role=None, listed_role="hitter",
                 grade=None, clean_rank=None, internal_rank=7),
        ],
    }


def test_clean_archives_use_the_selected_rank_and_grade_even_if_legacy_withheld_it():
    rank, peak = clean_history_inputs(board(54, 44), "2026-12-17")
    earlier, _ = clean_history_inputs(board(50, 55), "2026-12-16")
    assert list(_iter_ranked_rows(peak, "2026-12-17")) == [("9", "Held", 44)]
    assert peak["projections"][1]["scout_list_rank"] is None
    movers = build_movers_board(rank, [earlier], scout_history_start="2026-12-16")
    assert [(m["current_rank"], m["rank_delta"], m["score_delta"]) for m in movers["rising"]] == [(44, 11, 4)]


def test_legacy_view_hides_the_private_clean_period(tmp_path):
    import json
    from web.rank_history_store import RankHistoryStore

    dates = ["2026-12-15", "2026-12-16", "2026-12-17"]
    payload = {
        "schema_version": 2, "archive_dates": dates,
        "players": {"9": {"series": list(zip(dates, [99, 44, 99]))}},
        "method_periods": [
            {"start": day, "method": method}
            for day, method in zip(dates, ["current_scout_positions_v2", "clean_2026_season_end", "current_scout_positions_v2"])
        ],
    }
    path = tmp_path / "history.json"
    path.write_text(json.dumps(payload))
    trend = RankHistoryStore(path).trend_for(9)
    assert trend["breaks"] == []
    assert [p["date"] for p in trend["observations"]] == [dates[0], dates[2]]
    assert len(trend["segments"]) == 2
