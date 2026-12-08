import json

from scripts.build_prospect_rank_history import build_history
from web.rank_history_store import RankHistoryStore
from prospects.movers import build_movers_board
from prospects.scout_history import clean_history_inputs


def fixture(tmp_path, chain):
    archive = tmp_path / "archive"
    archive.mkdir()
    for day, method, rank in chain:
        row = dict(mlbam_id=41, name="Pitcher", role="pitcher", scout_list_rank=rank)
        data = {"scout_list_method":method, "projections":[row]}
        (archive / f"{day}.json").write_text(json.dumps(data))
    artifact = build_history(archive)
    path = tmp_path / "history.json"
    path.write_text(json.dumps(artifact))
    return artifact, path


LEGACY = "current_scout_positions_v2"
CLEAN = "clean_2026_season_end"


def test_clean_view_begins_at_explicit_publication_even_when_prior_method_and_rank_match(tmp_path):
    chain = [("2026-12-02",LEGACY,80),("2026-12-03",CLEAN,80),("2027-01-05",CLEAN,80)]
    raw, path = fixture(tmp_path, chain)
    assert raw["players"]["41"]["series"] == [[x[0], x[2]] for x in chain]
    assert RankHistoryStore(path).trend_for(41) == {}
    assert RankHistoryStore(path, scout_history_start="2027-01-06").trend_for(41) == {}
    trend = RankHistoryStore(path, scout_history_start="2027-01-05").trend_for(41)
    assert trend["observations"] == [{"date":"2027-01-05","rank":80}]
    assert trend["breaks"] == [] and len(trend["segments"]) == 1
    assert "Best" not in trend["caption"]


def test_unranked_day_keeps_only_earlier_published_clean_points_and_legacy_rollback_recovers_its_points(tmp_path):
    chain = [("2026-12-07",LEGACY,40),("2027-01-05",CLEAN,500),("2027-01-06",CLEAN,None)]
    raw, path = fixture(tmp_path, chain)
    trend = RankHistoryStore(path, scout_history_start="2027-01-05").trend_for(41)
    assert trend["observations"] == [{"date":"2027-01-05","rank":500}]
    assert "Last recorded #500 on Jan 5, 2027" == trend["caption"]
    assert raw["players"]["41"]["series"] == [["2026-12-07",40],["2027-01-05",500]]
    folder = tmp_path/"rollback"
    folder.mkdir()
    _, back = fixture(folder, [*chain,("2027-01-07",LEGACY,41)])
    trend = RankHistoryStore(back).trend_for(41)
    assert [v["rank"] for v in trend["observations"]] == [40,41]
    assert len(trend["segments"]) == 2
    assert all("2027-01-05" != obs["date"] for obs in trend["observations"])


def test_captures_deep_clean_ranks_and_preserves_separate_clean_periods_after_publication(tmp_path):
    chain = [("2026-12-07",LEGACY,700),("2027-01-05",CLEAN,3194),("2027-01-06",CLEAN,3123),
             ("2027-01-07",LEGACY,400),("2027-01-08",CLEAN,3170)]
    raw, path = fixture(tmp_path, chain)
    assert raw["players"]["41"]["series"] == [[d,r] for d,m,r in chain[1:]]
    trend = RankHistoryStore(path, scout_history_start="2027-01-05").trend_for(41)
    assert [v["rank"] for v in trend["observations"]] == [3194,3123,3170]
    assert [len(s["points"].split()) for s in trend["segments"]] == [2,1]
    assert trend["best_rank"] == 3170


def test_first_rank_after_launch_starts_its_own_chart_and_cannot_reuse_private_high(tmp_path):
    chain = [("2026-12-07",CLEAN,1),("2027-01-05",CLEAN,None),("2027-01-06",CLEAN,2901)]
    _, path = fixture(tmp_path, chain)
    trend = RankHistoryStore(path, scout_history_start="2027-01-05").trend_for(41)
    assert trend["observations"] == [{"date":"2027-01-06","rank":2901}]
    assert trend["best_rank"] == 2901 and len(trend["segments"]) == 1
    assert "Best" not in trend["caption"]


def test_clean_selector_cannot_show_a_stale_legacy_artifact(tmp_path):
    _, path = fixture(tmp_path, [("2027-01-05", LEGACY, 12)])
    assert RankHistoryStore(path, scout_history_start="2027-01-05").trend_for(41) == {}


def test_movers_use_the_public_launch_boundary_even_when_the_private_method_matches():
    def snap(day, rank, score):
        player = dict(mlbam_id=41, name="Pitcher", forecast_role="pitcher", listed_role="pitcher",
                      clean_rank=rank, grade=score)
        return clean_history_inputs({"scout_list_method":CLEAN, "players":[player]}, day)[0]
    private = snap("2027-01-04", 80, 55)
    launch = snap("2027-01-05", 50, 60)
    refresh = snap("2027-01-06", 45, 63)
    def rises(current, earlier, start=None):
        return build_movers_board(current, earlier, scout_history_start=start)["rising"]
    assert rises(launch, [private]) == []
    assert rises(launch, [private], "0000-00-00") == []
    assert rises(launch, [private], "2027-01-05") == []
    rising = rises(refresh, [private,launch], "2027-01-05")
    assert [(m["rank_delta"],m["score_delta"]) for m in rising] == [(5,3)]
