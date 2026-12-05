import json
from datetime import date, timedelta

from prospects.buys import build_buy_signals
from prospects.movers import EPOCH_DATE, build_movers_board
from prospects.rank_v1 import archive_rank
from prospects.recent_signal import build_recent_signal_report
from scripts.build_public_dynasty_snapshot import _prospect_value_history_from_archives


def _rank(day, score, *, slot=False, pool=False, estimate=False):
    rules = {}
    if slot:
        rules["slot_start"] = {"version": "first", "fade_pa": 200, "draft_class": 2026}
    if pool:
        rules["slot_pool"] = {"class_year": 2026, "max_pick": 75}
    player = {
        "mlbam_id": "123", "name": "Hitter", "role": "hitter", "age": 20, "level": "AA",
        "score_source": "draft_slot_only" if estimate else "prospect_model_v0_6",
        "score": score, "rank": 60, "confidence": "medium",
        "context_only": {"source_ranks": {"a": 1, "b": 1, "c": 1}},
    }
    day = (date.fromisoformat(EPOCH_DATE) + timedelta(days=day)).isoformat()
    return {
        "generated_at": day + "T12:00:00Z", "rank_version": "same", "candidate_count": 1,
        "ranked_count": 1, "rank_contract": rules, "validation": {k: {"rows": 1} for k in rules},
        "board": [player],
    }


def _all_windows(payload):
    return [payload["board"], *(w[side] for w in payload["windows"].values() for side in ("rising", "cooling"))]


def test_existing_only_pool_and_rollback_start_new_signal_histories(tmp_path):
    history = []
    old = _rank(0, 31)
    first = _rank(1, 34, slot=True)
    pool = _rank(2, 37, slot=True, pool=True)
    rollback = _rank(3, 40)
    for rank in (old, first, pool, rollback):
        assert not any(_all_windows(build_movers_board(rank, history)))
        assert len(build_buy_signals(rank, history)["board"][0]["score_history"]) == 1
        saved, _ = archive_rank(rank, rank["generated_at"][:10], tmp_path)
        saved = json.loads(saved.read_text())
        if rank["rank_contract"]:
            assert saved["rank_contract"] == rank["rank_contract"]
        else:
            assert "rank_contract" not in saved
        history.append(saved)
    for rank, previous in ((_rank(2, 37, slot=True), first), (_rank(3, 40, slot=True, pool=True), pool),
                           (_rank(4, 43), rollback)):
        movers = build_movers_board(rank, [history[0], previous])
        assert movers["rising"][0]["score_delta"] == 3
        assert len(build_buy_signals(rank, [previous])["board"][0]["score_history"]) == 2


def test_draft_estimate_is_never_a_mover_or_a_modeled_baseline():
    previous = _rank(1, 35, slot=True, pool=True, estimate=True)
    current = _rank(2, 38, slot=True, pool=True, estimate=True)
    assert not any(_all_windows(build_movers_board(current, [previous])))
    assert build_buy_signals(current, [previous])["board"] == []
    first_model = _rank(3, 41, slot=True, pool=True)
    before_estimate = _rank(0, 37, slot=True, pool=True)
    unordered = [previous, current, before_estimate]
    assert not any(_all_windows(build_movers_board(first_model, unordered)))
    assert len(build_buy_signals(first_model, unordered)["board"][0]["score_history"]) == 1
    next_model = _rank(4, 44, slot=True, pool=True)
    assert build_movers_board(next_model, [previous, current, first_model])["rising"][0]["score_delta"] == 3


def test_changed_stint_method_restarts_movement_and_card_chart_even_on_rollback(tmp_path):
    from prospects.peak_projection import build_peak_projection, archive_peak_projection
    from scripts.build_prospect_rank_history import build_history

    previous = []
    for i, pooled in enumerate([False, True, True, False]):
        rank = _rank(i, 40 + i * 3)
        if pooled:
            rank["rank_contract"]["performance_sample_method"] = "hitter_all_stints_primary_level_v1"
        day = rank["generated_at"][:10]
        movers = build_movers_board(rank, previous)
        if i in (1, 3):
            assert not any(_all_windows(movers))
        if i == 2:
            assert movers["rising"][0]["score_delta"] == 3
        projection = build_peak_projection(rank)
        archive_peak_projection(projection, day, tmp_path)
        chart = build_history(tmp_path)
        expected_days = [previous[-1]["generated_at"][:10], day] if i == 2 else [day]
        assert chart["archive_dates"] == expected_days
        assert [d for d, _ in chart["players"]["123"]["series"]] == expected_days
        previous.append(rank)


def test_incomplete_old_private_archive_never_counts_as_a_legacy_or_candidate_day():
    unknown = _rank(1, 30, slot=True)
    del unknown["rank_contract"]
    for current in (_rank(2, 34), _rank(2, 34, slot=True)):
        assert not any(_all_windows(build_movers_board(current, [unknown])))
        assert len(build_buy_signals(current, [unknown])["board"][0]["score_history"]) == 1


def test_watchlist_history_and_recent_signals_restart_together(tmp_path, monkeypatch):
    monkeypatch.setattr("scripts.build_public_dynasty_snapshot._prospect_curve_scores",
                        lambda rank, role, table: {"5x5": 100.0 - rank})
    history = tmp_path / "ranks"
    history.mkdir()
    buys = tmp_path / "buys.json"
    buys.write_text('{"board":[]}')
    current = tmp_path / "rank.json"
    old = _rank(0, 30)
    draft_day = _rank(3, 34, slot=True, pool=True, estimate=True)
    model_day = _rank(4, 36, slot=True, pool=True)
    next_day = _rank(7, 39, slot=True, pool=True)
    for rank in (old, draft_day, model_day, next_day):
        day = rank["generated_at"][:10]
        archive_rank(rank, day, history)
        current.write_text(json.dumps(rank))
        sig = build_recent_signal_report(rank_path=current, buy_path=buys, rank_archive_dir=history,
                                         buy_archive_dir=tmp_path / "empty", generated_at=rank["generated_at"])
        chart = _prospect_value_history_from_archives(history, {}, rank)
        if rank is draft_day:
            assert chart == {}
            assert sig["signals"] == [] and sig["top_movers"] == []
        elif rank is model_day:
            assert chart[("123", "hitter")] == [(day, 40.0)]
            assert sig["signals"][0]["score_delta_3d"] is None and not sig["top_movers"]
        elif rank is next_day:
            assert len(chart[("123", "hitter")]) == 2
            assert sig["top_movers"][0]["score_delta_3d"] == 3


def test_recent_signals_accept_observed_empty_baseline_but_still_require_two_real_input_days(tmp_path):
    args = dict(rank_path=tmp_path / "rank.json", buy_path=tmp_path / "buys.json",
                rank_archive_dir=tmp_path / "ranks", buy_archive_dir=tmp_path / "buy_days")
    old = _rank(0, 40)
    switched = _rank(3, 44, slot=True, pool=True)
    switch_date = switched["generated_at"][:10]
    args["rank_path"].write_text(json.dumps(switched))
    archive_rank(switched, switch_date, args["rank_archive_dir"])
    lone = build_recent_signal_report(**args, generated_at=switched["generated_at"])
    assert lone["status"] == "blocked" and lone["summary"]["archive_day_span"] == 1
    archive_rank(old, old["generated_at"][:10], args["rank_archive_dir"])
    baseline = build_recent_signal_report(**args, generated_at=switched["generated_at"])
    assert baseline["status"] == "candidate_ready" and baseline["summary"]["archive_day_span"] == 2
    assert baseline["input_artifacts"]["comparable_rank_dates"] == [switch_date]
    assert baseline["top_movers"] == [] and baseline["signals"][0]["movement_label"] == "New ranking baseline"
    args["rank_path"].write_text(json.dumps(_rank(4, 44, slot=True, pool=True)))
    missing = build_recent_signal_report(**args, generated_at=_rank(4, 44)["generated_at"])
    assert missing["status"] == "blocked"
