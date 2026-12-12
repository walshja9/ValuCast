"""Tests for ValuCast-owned prospect buy signals."""
import json
import shutil
from copy import deepcopy
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from prospects.buys import (
    PROSPECT_BUYS_EPOCH_DATE,
    build_buy_signals,
    buy_window_score,
)
from scripts.review_valucast_buys import build_review
from web import buy_score
from web.valucast_buy_store import (
    ValuCastBuyStore,
    validate_valucast_buy_payload,
)

# Epoch-relative fixture dates: buys momentum floors history at the scoring
# epoch (_score_history drops any point before PROSPECT_BUYS_EPOCH_DATE), so
# fixtures must sit on/after the epoch. Deriving offsets from the epoch keeps
# these tests correct across future epoch bumps. _d(0) == the epoch floor.
_EPOCH = date.fromisoformat(PROSPECT_BUYS_EPOCH_DATE)


def _d(offset):
    return (_EPOCH + timedelta(days=offset)).isoformat()


def _row(
    mlbam_id,
    name,
    rank,
    score,
    age=20,
    level="AA",
    source="prospect_model_v0_6",
    confidence="medium",
    role="hitter",
    source_ranks=None,
):
    return {
        "mlbam_id": mlbam_id,
        "name": name,
        "role": role,
        "positions": ["SP"] if role == "pitcher" else ["SS"],
        "mlb_team": "BOS",
        "age": age,
        "level": level,
        "eta": 2027,
        "rank": rank,
        "score": score,
        "score_source": source,
        "confidence": confidence,
        "components": {
            "sample_reliability": 60.0,
            "model_score": score,
            "universal_outcome_index": 45.0,
            "availability": {
                "status": "available",
                "risk_level": "clear",
                "risk_discount": 0.0,
                "level": level,
            },
        },
        "drivers": ["ops +0.10"],
        "context_only": {
            "dd_dynasty_rank": 1,
            "dd_dynasty_value": 99.0,
            "source_ranks": source_ranks
            if source_ranks is not None
            else {"pipeline": 1, "hkb": 1, "sts": 1},
        },
    }


def _rank_payload(rows=None):
    payload = {
        "status": "candidate_shadow",
        "rank_version": "0.1.0",
        "generated_at": f"{_d(1)}T12:00:00+00:00",
        "board": rows
        or [
            _row(1, "Window Sweet Spot", 80, 58.0, age=20, level="AA"),
            _row(2, "Obvious Elite", 4, 60.0, age=19, level="AA"),
            _row(3, "Older Low Signal", 500, 25.0, age=24, level="AAA"),
        ],
    }
    payload["ranked_count"] = len(payload["board"])
    return payload


def _history():
    return [
        {
            "date": _d(0),
            "rank_version": "0.1.0",
            "board": [
                {"mlbam_id": 1, "role": "hitter", "score": 53.0},
                {"mlbam_id": 2, "role": "hitter", "score": 60.0},
            ],
        }
    ]


def _mlb_roster_status(active_ids=None, ready=True):
    active_ids = active_ids or [999999]
    return {
        "artifact": "valucast_mlb_roster_status",
        "contract_version": "0.1.0",
        "validation": {"ready_for_public_snapshot": ready},
        "profiles": [
            {"mlbam_id": mlbam_id, "active_mlb_roster": True}
            for mlbam_id in active_ids
        ],
    }


def test_buy_window_curve_favors_sweet_spot_not_obvious_elite():
    assert buy_window_score(4) < buy_window_score(80)
    assert buy_window_score(80) == 1.0
    assert buy_window_score(500) < buy_window_score(80)


def test_buy_momentum_requires_the_current_uninterrupted_score_method():
    from prospects.buys import comparable_rank_history

    old = _rank_payload([_row(1, "Window", 80, 48.0)])
    old.update(scout_list_method="current_scout_positions_v1", candidate_count=1, validation={})
    current = {
        **old, "scout_list_method": "current_scout_positions_v2",
        "date": _d(3), "generated_at": _d(3) + "T12:00:00Z",
        "board": [_row(1, "Window", 80, 50.0)],
    }
    histories = [{**current, "date": _d(0)}, {**old, "date": _d(2)}, current]
    assert comparable_rank_history(current, histories, _d(3), score_history=True) == [current]
    neutral = build_buy_signals(current, [current])["board"][0]
    fixed = build_buy_signals(current, list(reversed(histories)))["board"][0]
    assert fixed["score_history"] == neutral["score_history"]
    assert fixed["terms"]["momentum"] == neutral["terms"]["momentum"]
    next_day = {**current, "date": _d(4), "generated_at": _d(4) + "T12:00:00Z"}
    assert comparable_rank_history(next_day, histories + [next_day], _d(4), score_history=True) == [current, next_day]


def test_archived_score_method_survives_list_changes_and_rejects_unknowns(tmp_path):
    from prospects.buys import comparable_rank_history
    from prospects.rank_v1 import archive_rank

    old = _rank_payload([_row(1, "Window", 80, 48.0)])
    old.update(date=_d(2), candidate_count=1, validation={})
    scored = {**old, "prospect_score_method": "score_a", "scout_list_method": "original_positions"}
    path, _ = archive_rank(scored, _d(3), tmp_path)
    archived = json.loads(path.read_text())
    assert archived["prospect_score_method"] == "score_a"
    changed_list = {**scored, "scout_list_method": "new_positions"}
    assert comparable_rank_history(changed_list, [archived], _d(4), score_history=True) == [archived]
    assert not comparable_rank_history(changed_list, [archived], _d(4), scout_positions=True, score_history=True)
    for bad in (old, {**scored, "rank_version": "other"}, {**scored, "prospect_score_method": None}):
        assert not comparable_rank_history(scored, [bad], _d(3), score_history=True)
    missing_version = {key: value for key, value in old.items() if key != "rank_version"}
    assert not comparable_rank_history(old, [missing_version], _d(3), score_history=True)
    assert not comparable_rank_history(missing_version, [missing_version], _d(3), score_history=True)
    unknown = {**scored, "prospect_score_method": ""}
    assert not comparable_rank_history(unknown, [unknown], _d(3), score_history=True)


@pytest.mark.parametrize(("old_method", "new_method"), [
    ({}, {"scout_list_method": "current_scout_positions_v2"}),
    ({"scout_list_method": "current_scout_positions_v1"}, {"scout_list_method": "current_scout_positions_v2"}),
    ({"scout_list_method": "current_scout_positions_v2"},
     {"prospect_score_method": "verified_pitcher_history_counts_v1", "rank_version": "0.2.12"}),
])
def test_daily_publication_persists_first_score_method_date_and_resumes_buys(tmp_path, old_method, new_method):
    from prospects.buys_monitor import build_buys_monitor
    from prospects.rank_v1 import archive_rank
    from quality.valucast_governor import _buy_promotion_check
    from scripts.review_valucast_buys import _load_prior_approval
    from scripts.validate_valucast_buys_monitor import validate_buys_monitor
    from scripts.validate_valucast_quality_governor import validate_governor

    rows = [_row(i, f"Player {i}", i, 60) for i in range(1, 51)]
    base = dict(_rank_payload(rows), rank_version="0.2.10", candidate_count=len(rows), validation={})
    published = tmp_path / "published"
    published.mkdir()
    approval = published / "review"
    approval.write_text(json.dumps({"review_status": "candidate_ready", "source_policy": {"manual_approval_recorded": True}}))
    archive_rank({**base, **old_method, "generated_at": _d(0)}, _d(0), published / "ranks")
    statuses = []
    for i in (1, 2):
        stage = tmp_path / f"attempt-{i}"
        shutil.copytree(published, stage)
        current = {**base, **new_method, "generated_at": _d(i) + "T12:00:00Z"}
        archive_rank(current, _d(i), stage / "ranks")
        history = [json.loads(p.read_text()) for p in (stage / "ranks").glob("*.json")]
        roster = _mlb_roster_status()
        raw = build_buy_signals(current, history, mlb_roster_status=roster)
        prior, neutral = _load_prior_approval(stage / "review")
        review = build_review([], raw["board"][:40], SimpleNamespace(validation=raw["validation"]),
                              prior_approval=prior, neutral_momentum_approval=neutral, generated_at=current["generated_at"])
        buys = build_buy_signals(current, history, review, mlb_roster_status=roster)
        check = _buy_promotion_check(buys, review, True)
        active = buys["promotion"]["feeds_live_buys"]
        governor = {"artifact":"valucast_quality_governor", "governor_version":"1", "status":"candidate_ready",
                    "generated_at":current["generated_at"], "checks":[check, {"id":"prospect_draft_estimate_evidence", "status":"passed"}],
                    "ready_for_buys_promotion":active, "surface_readiness":{"dynasty":True, "prospects":True, "buys":active, "movers":True}}
        gov_file, monitor_file = stage / "governor", stage / "monitor"
        gov_file.write_text(json.dumps(governor))
        monitor_file.write_text(json.dumps(build_buys_monitor(buys, {"status":"collecting"})))
        valid = not validate_governor(gov_file)[1] and not validate_buys_monitor(monitor_file)[1]
        statuses.append((valid, active, buys["validation"]["history_limited_count"]))
        if valid:  # The real workflow persists dated files only after its validators succeed.
            (stage / "review").write_text(json.dumps(review))
            shutil.copytree(stage, published, dirs_exist_ok=True)
    assert statuses == [(True, False, 50), (True, True, 0)]


@pytest.mark.parametrize("date_field", [{}, {"date": "not-a-date"}])
def test_score_method_hold_cannot_skip_the_most_recent_incomplete_archive(date_field):
    from prospects.buys import _score_transition, comparable_rank_history

    rows = [_row(1, "Window", 80, 50.0)]
    start = dict(_rank_payload(rows), date=_d(1), generated_at=_d(1), prospect_score_method="old")
    incomplete = dict(_rank_payload(rows), generated_at=_d(2), prospect_score_method=None, **date_field)
    current = dict(start, date=_d(3), generated_at=_d(3), prospect_score_method="new")
    history = [current, start, incomplete]
    comparable = comparable_rank_history(current, history, _d(3), score_history=True)
    assert comparable == [current]
    assert _score_transition(current, history, comparable, _d(3)) is None


@pytest.mark.parametrize("which", ["prior", "current"])
def test_score_method_receipt_requires_an_actual_publication_timestamp(which):
    from prospects.buys import _score_transition, comparable_rank_history
    from prospects.buy_history_hold import valid_score_transition

    base = _rank_payload([_row(1, "Window", 80, 50.0)])
    prior = dict(base, date=_d(1), generated_at=_d(1), prospect_score_method="old")
    current = dict(base, date=_d(2), generated_at=_d(2), prospect_score_method="new")
    history = [prior, current]
    comparable = comparable_rank_history(current, history, _d(2), score_history=True)
    receipt = _score_transition(current, history, comparable, _d(2))
    assert valid_score_transition(receipt, current["generated_at"])
    invalid_timestamp = current["date"] + "-X"
    assert not valid_score_transition(receipt, invalid_timestamp)
    archive = prior if which == "prior" else current
    archive["generated_at"] = archive["date"] + "-X"
    assert _score_transition(current, history, comparable, _d(2)) is None


@pytest.mark.parametrize("damage", [
    "truncated", "encoding", "nonobject", "wrong_day", "conflicting_timestamp", "invalid_timestamp",
    "short_board", "duplicate", "bad_count", "missing_board", "empty_board", "nonlist_board", "invalid_row", "no_identity", "invalid_contract", "invalid_validation",
])
def test_unreadable_dated_archive_breaks_score_continuity(tmp_path, damage):
    from prospects.buys import _load_history_payloads, _score_transition, comparable_rank_history

    def day(index, method):
        return dict(_rank_payload(), date=_d(index), generated_at=_d(index), prospect_score_method=method)

    def publish(row):
        (tmp_path / (row["date"] + ".json")).write_text(json.dumps(row), encoding="utf-8")

    prior = day(0, "old")
    publish(prior)
    damaged_day = day(1, "old")
    broken = {
        "truncated": b"{", "encoding": bytes([255]), "nonobject": b"null",
        "wrong_day": json.dumps(prior).encode(),
        "conflicting_timestamp": json.dumps(dict(prior, date=_d(1))).encode(),
        "invalid_timestamp": json.dumps(dict(prior, date=_d(1), generated_at="unknown")).encode(),
        "short_board": json.dumps(dict(damaged_day, board=damaged_day["board"][:1])).encode(),
        "bad_count": json.dumps(dict(damaged_day, ranked_count=3.0)).encode(),
        "duplicate": json.dumps(dict(damaged_day, board=[
            *damaged_day["board"][:2], dict(damaged_day["board"][0], mlbam_id="1", score=10)
        ])).encode(),
        "missing_board": json.dumps({k: v for k, v in damaged_day.items() if k != "board"}).encode(),
        "empty_board": json.dumps(dict(damaged_day, board=[])).encode(),
        "nonlist_board": json.dumps(dict(damaged_day, board={"invalid": True})).encode(),
        "invalid_row": json.dumps(dict(damaged_day, board=[None])).encode(),
        "no_identity": json.dumps(dict(damaged_day, board=[{}])).encode(),
        "invalid_contract": json.dumps(dict(damaged_day, rank_contract="unknown")).encode(),
        "invalid_validation": json.dumps(dict(damaged_day, validation=42)).encode(),
    }
    (tmp_path / (_d(1) + ".json")).write_bytes(broken[damage])
    current = day(2, "new")
    publish(current)
    history = _load_history_payloads(tmp_path)
    assert history[1] == {"date": _d(1), "archive_unreadable": True}
    comparable = comparable_rank_history(current, history, _d(2), score_history=True)
    assert _score_transition(current, history, comparable, _d(2)) is None

    # Rolling back also needs fresh observations after the unreadable day.
    publish(day(2, "old"))
    publish(day(3, "old"))
    history = _load_history_payloads(tmp_path)
    comparable = comparable_rank_history(day(3, "old"), history, _d(3), score_history=True)
    assert [row["date"] for row in comparable] == [_d(2), _d(3)]


def test_archive_identity_includes_role_and_allows_older_boards_without_a_count():
    from prospects.buy_history_hold import valid_rank_archive

    row = _rank_payload()["board"][0]
    payload = dict(_rank_payload([row, dict(row, role="pitcher")]), date=_d(1))
    assert valid_rank_archive(payload, _d(1))
    del payload["ranked_count"]
    assert valid_rank_archive(payload, _d(1))


def test_first_draft_rule_cannot_be_attested_across_an_older_unreadable_day(tmp_path):
    from prospects.buys import _draft_baseline_date, _load_history_payloads

    legacy = dict(_rank_payload(), date=_d(1), generated_at=_d(1))
    current = dict(legacy, date=_d(2), generated_at=_d(2), rank_contract={"slot_start": {"draft_class": 2026}})
    for row in (legacy, current):
        (tmp_path / (row["date"] + ".json")).write_text(json.dumps(row))
    history = _load_history_payloads(tmp_path)
    assert _draft_baseline_date(current, history, [current], _d(2)) == _d(2)
    (tmp_path / (_d(0) + ".json")).write_bytes(b"{")
    history = _load_history_payloads(tmp_path)
    assert _draft_baseline_date(current, history, [current], _d(2)) is None


def test_score_method_hold_rejects_ambiguous_history_and_unrelated_failures(tmp_path):
    from prospects.buys_monitor import build_buys_monitor
    from quality.valucast_governor import _buy_promotion_check
    from scripts.validate_valucast_quality_governor import validate_governor

    rows = [_row(i, f"Player {i}", i, 60) for i in range(1, 51)]
    base = _rank_payload(rows)
    old = {**base, "date": _d(0), "generated_at": _d(0), "scout_list_method": "positions_before"}
    current = {**base, "date": _d(1), "scout_list_method": "positions_after"}

    def check(history, *, manual=True, roster_ready=True):
        roster = _mlb_roster_status(ready=roster_ready)
        raw = build_buy_signals(current, history, mlb_roster_status=roster)
        review = build_review([], raw["board"][:40], SimpleNamespace(validation=raw["validation"]),
                              manual_approval=manual, neutral_momentum_approval=True, generated_at=current["generated_at"])
        return build_buy_signals(current, history, review, mlb_roster_status=roster), review

    for histories in ([old], [current], [old, old, current], [old, {**current, "board": rows[:-1]}],
                      [old, {**current, "generated_at": _d(0)}], [{**old, "scout_list_method": ""}, current],
                      [{**old, "rank_version": None}, current], [{**old, "board": []}, current],
                      [{**old, "scout_list_method": "positions_after", "rank_version": "other"}, current]):
        buys, review = check(histories)
        assert not buys["promotion"]["feeds_live_buys"]
        assert "verified_score_method_hold" not in _buy_promotion_check(buys, review, True)["metrics"]
    for opts in ({"manual": False}, {"roster_ready": False}):
        buys, review = check([old, current], **opts)
        assert "verified_score_method_hold" not in _buy_promotion_check(buys, review, True)["metrics"]
    buys, review = check([old, current])
    passing = _buy_promotion_check(buys, review, True)
    assert "verified_score_method_hold" in passing["metrics"]
    assert "verified_score_method_hold" not in _buy_promotion_check(buys, review, False)["metrics"]
    corrupt = deepcopy(review)
    corrupt["source_policy"]["score_method_transition"]["current"]["rank_version"] = "wrong"
    assert "verified_score_method_hold" not in _buy_promotion_check(buys, corrupt, True)["metrics"]
    assert "verified_score_method_hold" not in _buy_promotion_check(buys, {**review, "blockers":["unrelated"]}, True)["metrics"]
    bad = deepcopy(buys)
    bad["validation"]["blockers"].append("unrelated")
    assert build_buys_monitor(bad, {})["status"] == "blocked"
    assert "verified_score_method_hold" not in _buy_promotion_check(bad, review, True)["metrics"]
    path = tmp_path / "governor"
    governor = {"artifact": "valucast_quality_governor", "governor_version": "1", "status": "candidate_ready",
                "generated_at": current["generated_at"], "checks": [passing, {"id": "prospect_draft_estimate_evidence", "status": "passed"},
                {"id": "unrelated", "status": "blocked"}], "ready_for_buys_promotion": False,
                "surface_readiness": {"dynasty": True, "prospects": True, "movers": True, "buys": False}}
    path.write_text(json.dumps(governor))
    assert validate_governor(path)[1]


def test_draft_release_waits_for_real_history_and_allows_only_this_daily_hold(tmp_path):
    from prospects.buys_monitor import build_buys_monitor
    from quality.valucast_governor import _buy_promotion_check
    from scripts.review_valucast_buys import _load_prior_approval
    from scripts.validate_valucast_buys_monitor import validate_buys_monitor
    from scripts.validate_valucast_quality_governor import validate_governor

    current = _rank_payload([_row(i, f"Player {i}", i, 60) for i in range(1, 51)])
    current["rank_contract"] = {"slot_start": {"draft_class": 2026}, "slot_pool": {
        "class_year": 2026, "max_pick": 75, "score_source": "draft_slot_only",
    }}
    earlier = {**current, "rank_contract": {}, "generated_at": _d(0)}
    def two_pass(rank, history, roster_ready=True, manual=True):
        roster = _mlb_roster_status(ready=roster_ready)
        raw = build_buy_signals(rank, history, mlb_roster_status=roster)
        review = build_review([], raw["board"][:40], SimpleNamespace(validation=raw["validation"]),
                              manual_approval=manual, neutral_momentum_approval=True, generated_at=rank["generated_at"])
        buys = build_buy_signals(rank, history, review, mlb_roster_status=roster)
        return review, buys

    review, buys = two_pass(current, [earlier,current])
    assert review["review_status"] == "blocked" and not review["source_policy"]["history_launch_approved"]
    assert not buys["promotion"]["feeds_live_buys"]
    assert buys["validation"]["verified_draft_history_hold"] == _d(1)
    path = tmp_path / "check.json"
    path.write_text(json.dumps(review))
    assert _load_prior_approval(path) == (True, False)
    buy_check = _buy_promotion_check(buys, review, True)
    assert buy_check["status"] == "blocked"
    governor = {"artifact":"valucast_quality_governor","governor_version":"1","status":"candidate_ready",
                "generated_at":current["generated_at"],"checks":[buy_check, {"id":"prospect_draft_estimate_evidence","status":"passed"}],
                "ready_for_buys_promotion":False,"surface_readiness":{"dynasty":True,"prospects":True,"buys":False,"movers":True}}
    path.write_text(json.dumps(governor))
    assert not validate_governor(path)[1]
    path.write_text(json.dumps({**governor, "checks":[*governor["checks"], {"id":"other","status":"blocked"}]}))
    assert validate_governor(path)[1]
    monitor = build_buys_monitor(buys, {"status":"collecting"})
    assert not monitor["monitoring"]["feeds_live_buys"] and monitor["status"] == "collecting"
    path.write_text(json.dumps(monitor))
    assert not validate_buys_monitor(path)[1]
    # Lack of approvals, missing source data, or a missing current archive still veto the release.
    for opts, history in (({"manual":False},[earlier,current]),({"roster_ready":False},[earlier,current]),({},[earlier])):
        bad_review, bad = two_pass(current, history, **opts)
        assert "verified_draft_history_hold" not in _buy_promotion_check(bad, bad_review, True)["metrics"]
        path.write_text(json.dumps(build_buys_monitor(bad, {})))
        assert validate_buys_monitor(path)[1]
    later = {**current, "generated_at":_d(2)+"T12:00:00Z"}
    review2, day2 = two_pass(later, [earlier,current,later])
    assert review2["review_status"] == "candidate_ready" and day2["promotion"]["feeds_live_buys"]
    assert "verified_draft_history_hold" not in day2["validation"]


def test_build_buy_signals_is_shadow_only_and_valucast_owned():
    payload = build_buy_signals(_rank_payload(), _history())

    assert payload["status"] == "shadow_only"
    assert payload["signal_version"] == "1.0.0"
    assert payload["source_policy"]["dd_values_used"] is False
    assert payload["source_policy"]["dd_context_used"] is False
    assert payload["source_policy"]["public_source_ranks_used"] is True
    assert payload["validation"]["row_count"] == 3
    assert payload["validation"]["ready_for_live_consumers"] is False
    assert payload["validation"]["buy_review_ready"] is False
    assert payload["validation"]["mlb_roster_status_required"] is True
    assert payload["score_contract"]["contract_status"] == "blocked"
    assert payload["release_contract"]["release_status"] == "blocked"
    assert payload["release_contract"]["frozen_score_contract"] is False
    assert payload["promotion"]["feeds_live_buys"] is False
    assert validate_valucast_buy_payload(payload) == []


def test_buy_board_requires_three_public_board_ranks_and_reports_count():
    rows = [
        _row(
            1,
            "Corroborated Buy",
            80,
            58.0,
            source_ranks={
                "pipeline": 120,
                "hkb": 180,
                "sts": 220,
                "milb_perf": 1,
                "cfr": 2,
            },
        ),
        _row(
            2,
            "Thin Buy",
            81,
            57.0,
            source_ranks={
                "pipeline": 120,
                "hkb": 180,
                "sts": 800,
                "milb_breakout": 1,
            },
        ),
    ]

    payload = build_buy_signals(_rank_payload(rows), _history())

    assert [row["name"] for row in payload["board"]] == ["Corroborated Buy"]
    assert payload["board"][0]["board_count"] == 3
    assert payload["validation"]["row_count"] == 1


def test_buy_promotion_blocks_pitcher_heavy_corroborated_top25():
    review = {
        "review_status": "candidate_ready",
        "source_policy": {"history_launch_approved": True},
    }
    rows = [
        _row(
            index,
            f"Buy {index}",
            index + 30,
            55.0,
            role="pitcher" if index <= 11 else "hitter",
        )
        for index in range(1, 45)
    ]

    payload = build_buy_signals(
        _rank_payload(rows),
        history_payloads=[],
        promotion_review=review,
        mlb_roster_status=_mlb_roster_status(),
        require_mlb_roster_status=True,
    )

    assert payload["validation"]["ready_for_live_consumers"] is False
    assert payload["validation"]["top_board_quality"]["top25_pitcher_count"] == 11
    assert payload["validation"]["top_board_quality"]["top25_pitcher_rate"] == 0.44
    assert payload["validation"]["top_board_quality"]["max_top25_pitcher_rate"] == 0.40
    assert any(
        "pitcher-heavy" in blocker for blocker in payload["validation"]["blockers"]
    )


def test_build_buy_signals_can_be_candidate_ready_after_review():
    review = {"review_status": "candidate_ready"}
    rows = [_row(index, f"Buy {index}", index + 30, 55.0) for index in range(1, 45)]
    history = [
        {
            "date": _d(0),
            "rank_version": "0.1.0",
            "board": [
                {"mlbam_id": index, "role": "hitter", "score": 53.0}
                for index in range(1, 45)
            ],
        }
    ]

    payload = build_buy_signals(
        _rank_payload(rows),
        history,
        promotion_review=review,
        mlb_roster_status=_mlb_roster_status(),
        require_mlb_roster_status=True,
    )

    assert payload["validation"]["ready_for_live_consumers"] is True
    assert payload["validation"]["history_limited_rate"] <= 0.5
    assert payload["score_contract"]["contract_status"] == "v1_locked"
    assert payload["release_contract"]["release"] == "valucast_prospect_buys_v1"
    assert payload["release_contract"]["release_status"] == "locked"
    assert payload["release_contract"]["frozen_score_contract"] is True
    assert payload["promotion"]["live_consumer"] == "candidate_ready"
    assert payload["promotion"]["feeds_live_buys"] is True
    assert payload["promotion"]["next_allowed_step"] == (
        "monitor_forward_results_and_recalibrate_by_bucket"
    )
    assert validate_valucast_buy_payload(payload) == []


def test_context_only_and_public_ranks_do_not_change_scores():
    base = _rank_payload()
    changed = deepcopy(base)
    changed["board"][0]["context_only"] = {
        "dd_dynasty_rank": 999,
        "dd_dynasty_value": 1.0,
        "source_ranks": {"pipeline": 500, "hkb": 550, "sts": 590},
    }

    original = build_buy_signals(base, _history())
    mutated = build_buy_signals(changed, _history())

    assert original["board"][0]["score"] == mutated["board"][0]["score"]
    assert original["board"][0]["terms"] == mutated["board"][0]["terms"]


def test_raw_fallback_rows_are_excluded_from_promotable_buy_board():
    rows = [
        _row(1, "Model Buy", 80, 58.0),
        _row(2, "Pedigree Buy", 90, 48.0, source="prospect_pedigree_v0_7"),
        _row(3, "Raw Fallback", 85, 45.0, source="universal_fallback"),
    ]

    payload = build_buy_signals(_rank_payload(rows), _history())

    assert [row["name"] for row in payload["board"]] == ["Model Buy", "Pedigree Buy"]
    assert payload["validation"]["eligible_count"] == 2
    assert payload["validation"]["excluded_score_source_count"] == 1
    assert payload["validation"]["top_board_quality"]["raw_fallback_count"] == 0


def test_history_drives_momentum_from_valucast_scores():
    payload = build_buy_signals(_rank_payload(), _history())
    row = next(item for item in payload["board"] if item["mlbam_id"] == 1)

    assert row["terms"]["momentum"] > 0.4
    assert row["score_history"] == [(_d(0), 53.0), (_d(1), 58.0)]


def test_pricing_histories_do_not_jump_over_an_intervening_price_method(tmp_path):
    from prospects.buys import comparable_rank_history
    from prospects.rank_v1 import archive_rank

    def snapshot(day, price_method, scout_method):
        return {"date": day, "generated_at": day+"T12:00:00Z", "rank_version": "v1",
                "candidate_count": 0, "ranked_count": 0, "board": [], "validation": {},
                "pricing_rank_method": price_method, "scout_list_method": scout_method}
    days = [snapshot(_d(1), "old", "old"), snapshot(_d(2), "new", "clean"),
            snapshot(_d(3), "old", "clean"), snapshot(_d(4), "old", "old")]
    archived = []
    for item in days:
        path, _ = archive_rank(item, item["date"], tmp_path)
        archived.append(json.loads(path.read_text()))
    def dates(rows):
        return [row["date"] for row in rows]
    assert dates(comparable_rank_history(days[-1], archived, _d(4))) == [_d(3), _d(4)]
    assert dates(comparable_rank_history(days[-1], archived, _d(4), scout_positions=True)) == [_d(4)]


def test_score_change_resets_buy_momentum_and_preserves_comparable_rank_positions():
    from prospects.buys import comparable_rank_history

    snapshot = _rank_payload([_row(1, "Window", 80, 48.0)])
    original = dict(snapshot, date=_d(1), pricing_rank_method="price_v1",
                    scout_list_method="scout_v1", prospect_score_method="score_v1")
    revised = dict(original, date=_d(2), prospect_score_method="score_v2")
    history = [original, revised]

    assert comparable_rank_history(revised, history, _d(2)) == history
    assert comparable_rank_history(revised, history, _d(2), scout_positions=True) == history
    assert comparable_rank_history(revised, history, _d(2), score_history=True) == [revised]

    repriced = dict(revised, date=_d(3), pricing_rank_method="price_v2")
    history.append(repriced)
    assert comparable_rank_history(repriced, history, _d(3)) == [repriced]
    assert comparable_rank_history(repriced, history, _d(3), scout_positions=True) == history
    assert comparable_rank_history(repriced, history, _d(3), score_history=True) == [revised, repriced]


def test_neutral_momentum_does_not_become_the_headline_reason():
    rows = [_row(9, "Neutral Momentum", 700, 20.0, age=24, level="AAA", confidence="low")]
    rows[0]["components"]["sample_reliability"] = 0.0

    payload = build_buy_signals(_rank_payload(rows), [])
    row = payload["board"][0]

    assert row["terms"]["momentum"] == 0.4
    assert row["reason"] != "ValuCast score momentum"


def test_buy_signals_carry_availability_disclosure():
    rows = [_row(1, "Injury Buy", 80, 58.0)]
    rows[0]["components"]["availability"] = {
        "status": "injured",
        "risk_level": "high",
        "risk_discount": 0.1,
        "level": "AA",
    }

    payload = build_buy_signals(_rank_payload(rows), _history())
    row = payload["board"][0]

    assert row["availability_status"] == "injured"
    assert row["availability_risk_level"] == "high"
    assert row["availability_risk_discount"] == 0.1
    assert row["availability_level"] == "AA"
    assert validate_valucast_buy_payload(payload) == []


def test_valucast_buy_graphic_surfaces_availability_risk():
    rows = [_row(1, "Injury Buy", 80, 58.0)]
    rows[0]["components"]["availability"] = {
        "status": "injured",
        "risk_level": "high",
        "risk_discount": 0.1,
        "level": "AA",
    }

    payload = build_buy_signals(_rank_payload(rows), _history())
    board = buy_score.build_valucast_board(payload["board"], n=1)

    assert board[0]["reason"] == "Injury risk priced"
    assert board[0]["label"] == "Injury risk priced"


def test_excludes_mlb_level_and_duplicate_identities():
    rows = [
        _row(1, "Kept", 80, 58.0),
        _row(2, "MLB Debut", 20, 60.0, level="MLB"),
        _row(1, "Duplicate", 81, 57.0),
    ]
    payload = build_buy_signals(_rank_payload(rows), [])

    assert payload["validation"]["row_count"] == 1
    assert payload["validation"]["duplicate_identity_count"] == 1
    assert payload["board"][0]["name"] == "Kept"


def test_excludes_active_mlb_roster_identities_from_buy_board():
    rows = [
        _row(1, "Kept", 80, 58.0),
        _row(2, "Active MLB Graduate", 20, 60.0, level="AAA"),
    ]

    payload = build_buy_signals(
        _rank_payload(rows),
        [],
        mlb_roster_status=_mlb_roster_status([2]),
        require_mlb_roster_status=True,
    )

    assert payload["validation"]["active_mlb_roster_excluded_count"] == 1
    assert payload["validation"]["active_mlb_roster_overlap_count"] == 0
    assert payload["validation"]["mlb_roster_status_ready"] is True
    assert payload["validation"]["row_count"] == 1
    assert payload["board"][0]["name"] == "Kept"


def test_validator_rejects_dd_usage_flag():
    payload = build_buy_signals(_rank_payload(), _history())
    payload["source_policy"]["dd_values_used"] = True

    assert "source_policy.dd_values_used must be false" in validate_valucast_buy_payload(payload)


def test_validator_rejects_ready_board_with_active_mlb_roster_overlap():
    review = {"review_status": "candidate_ready"}
    payload = build_buy_signals(
        _rank_payload([_row(index, f"Buy {index}", index + 30, 55.0) for index in range(1, 45)]),
        _history(),
        promotion_review=review,
        mlb_roster_status=_mlb_roster_status(),
        require_mlb_roster_status=True,
    )
    payload["validation"]["ready_for_live_consumers"] = True
    payload["validation"]["active_mlb_roster_overlap_count"] = 1

    assert (
        "validation reports active MLB roster overlap"
        in validate_valucast_buy_payload(payload)
    )


def test_validator_rejects_ready_v1_payload_without_locked_release_contract():
    review = {"review_status": "candidate_ready"}
    rows = [_row(index, f"Buy {index}", index + 30, 55.0) for index in range(1, 45)]
    history = [
        {
            "date": _d(0),
            "rank_version": "0.1.0",
            "board": [
                {"mlbam_id": index, "role": "hitter", "score": 53.0}
                for index in range(1, 45)
            ],
        }
    ]
    payload = build_buy_signals(
        _rank_payload(rows),
        history,
        promotion_review=review,
        mlb_roster_status=_mlb_roster_status(),
        require_mlb_roster_status=True,
    )
    payload["release_contract"] = {
        "release": "draft_buy_signal",
        "release_status": "blocked",
        "frozen_score_contract": False,
    }

    problems = validate_valucast_buy_payload(payload)

    assert "ready v1 buy signals must declare the locked release" in problems
    assert "ready v1 buy signals must have release_status=locked" in problems
    assert "ready v1 buy signals must freeze the score contract" in problems


def test_validator_rejects_ready_legacy_signal_version_even_with_ready_flags():
    review = {"review_status": "candidate_ready"}
    rows = [_row(index, f"Buy {index}", index + 30, 55.0) for index in range(1, 45)]
    history = [
        {
            "date": _d(0),
            "rank_version": "0.1.0",
            "board": [
                {"mlbam_id": index, "role": "hitter", "score": 53.0}
                for index in range(1, 45)
            ],
        }
    ]
    payload = build_buy_signals(
        _rank_payload(rows),
        history,
        promotion_review=review,
        mlb_roster_status=_mlb_roster_status(),
        require_mlb_roster_status=True,
    )
    payload["signal_version"] = "0.2.2"

    problems = validate_valucast_buy_payload(payload)

    assert "ready buy signals must use locked v1 signal_version" in problems


def test_valucast_buy_store_loads_shadow_artifact(tmp_path):
    payload = build_buy_signals(_rank_payload(), _history())
    path = tmp_path / "buys.json"
    path.write_text(json.dumps(payload), encoding="utf-8")

    store = ValuCastBuyStore(path)

    assert store.is_available is True
    assert store.ready_for_live_consumers is False
    assert store.generated_at == payload["generated_at"]
    assert len(store.get_all()) == 3


def test_build_valucast_board_formats_existing_template_shape():
    payload = build_buy_signals(_rank_payload(), _history())
    board = buy_score.build_valucast_board(payload["board"], n=1)

    assert len(board) == 1
    assert board[0]["id"].startswith("vc_prospect_")
    assert board[0]["headshot_url"].endswith("/headshot/milb/current")
    assert "momentum" in board[0]["terms"]
    assert "valucast_terms" in board[0]
    assert board[0]["value_history"] == ()


def test_build_valucast_board_exposes_spark_history_after_real_history_accumulates():
    payload = build_buy_signals(_rank_payload(), _history())
    payload["board"][0]["score_history"] = [
        ("2026-06-11", 52.0),
        ("2026-06-12", 53.0),
        ("2026-06-13", 55.0),
        ("2026-06-14", 58.0),
    ]

    board = buy_score.build_valucast_board(payload["board"], n=1)

    assert board[0]["value_history"] == payload["board"][0]["score_history"]


def test_build_valucast_board_window_days_widens_displayed_curve():
    # Plan 013: the /buys window pills were inert — build_valucast_board never
    # passed window_days to clean_tail, capping every curve at 14 days. A wider
    # window must now re-span the displayed history.
    payload = build_buy_signals(_rank_payload(), _history())
    long_history = [
        (f"2026-05-{day:02d}", 50.0 + (day - 24) * 0.1)
        for day in range(24, 32)
    ] + [
        (f"2026-06-{day:02d}", 50.8 + day * 0.1)
        for day in range(1, 17)
    ]
    payload["board"][0]["score_history"] = long_history

    default_board = buy_score.build_valucast_board(payload["board"], n=1)
    wide_board = buy_score.build_valucast_board(
        payload["board"], n=1, window_days=30)

    assert len(wide_board[0]["value_history"]) > len(
        default_board[0]["value_history"])
    assert default_board[0]["value_history"][0][0] == "2026-06-02"
    assert wide_board[0]["value_history"][0][0] == "2026-05-24"


def test_build_valucast_board_spark_history_excludes_epoch_steps():
    # 7/3 review: the sparkline must show the SAME cleaned series the momentum
    # term scores — a 14-pt re-baseline step was rendering as a fake green
    # "UP +15" surge on the public share graphic while momentum read neutral.
    payload = build_buy_signals(_rank_payload(), _history())
    payload["board"][0]["score_history"] = [
        ("2026-06-11", 40.0),
        ("2026-06-12", 41.0),
        ("2026-06-13", 55.0),  # epoch step > STEP_THRESHOLD
        ("2026-06-14", 55.5),
        ("2026-06-15", 56.0),
        ("2026-06-16", 56.5),
    ]

    board = buy_score.build_valucast_board(payload["board"], n=1)

    dates = [d for d, _ in board[0]["value_history"]]
    assert dates == ["2026-06-13", "2026-06-14", "2026-06-15", "2026-06-16"]


def test_buy_selector_serves_valucast_buys_or_unavailable_never_dd(monkeypatch):
    import app as app_module

    blocked = SimpleNamespace(is_available=True, ready_for_live_consumers=False)
    ready = SimpleNamespace(is_available=True, ready_for_live_consumers=True)
    monkeypatch.delenv("VALUCAST_USE_VALUCAST_BUYS", raising=False)
    monkeypatch.setattr(app_module, "AHEAD_OF_THE_CURVE_HOLD", False)
    _select_buy_source = app_module._select_buy_source

    # Buys not ready -> unavailable, never DD.
    selected, source = _select_buy_source(
        blocked, use_valucast_buys=True, public_snapshot_active=True
    )
    assert source == "unavailable"
    assert selected.is_available is False

    # Dynasty board not on the ValuCast snapshot -> unavailable, never DD.
    selected, source = _select_buy_source(
        ready, use_valucast_buys=True, public_snapshot_active=False
    )
    assert source == "unavailable"

    # Ready + snapshot active -> ValuCast buys.
    selected, source = _select_buy_source(
        ready, use_valucast_buys=True, public_snapshot_active=True
    )
    assert selected is ready
    assert source == "valucast_buys"

    # Default (env unset) + snapshot active -> ValuCast buys.
    selected, source = _select_buy_source(ready, public_snapshot_active=True)
    assert selected is ready
    assert source == "valucast_buys"

    # Rollout disabled -> unavailable, never DD.
    monkeypatch.setenv("VALUCAST_USE_VALUCAST_BUYS", "0")
    selected, source = _select_buy_source(ready, public_snapshot_active=True)
    assert source == "unavailable"
    assert selected.is_available is False

    # Public AOTC hold overrides ready data and keeps the public surface dark.
    monkeypatch.setattr(app_module, "AHEAD_OF_THE_CURVE_HOLD", True)
    selected, source = _select_buy_source(
        ready, use_valucast_buys=True, public_snapshot_active=True
    )
    assert source == "unavailable"
    assert selected.is_available is False


def test_review_artifact_reports_low_overlap_but_blocks_only_history_and_approval():
    payload = build_buy_signals(_rank_payload(), _history())
    valucast = buy_score.build_valucast_board(payload["board"])
    dd = [
        {"rank": 1, "name": "Different One", "score": 80.0, "level": "AA", "age": 22, "reason": "Breakout"},
        {"rank": 2, "name": "Different Two", "score": 79.0, "level": "A+", "age": 21, "reason": "Rank gap"},
    ]
    store = SimpleNamespace(validation={"history_limited_count": 40, "row_count": 40})

    review = build_review(dd, valucast, store)

    assert review["review_status"] == "blocked"
    assert review["metrics"]["top40_name_overlap_count"] == 0
    assert review["metrics"]["dd_overlap_context_only"] is True
    assert review["metrics"]["history_limited_rate"] == 1.0
    assert not any("overlap" in blocker for blocker in review["blockers"])
    assert any("history-limited" in blocker for blocker in review["blockers"])
    assert any("Human review" in blocker for blocker in review["blockers"])


def test_review_artifact_can_be_candidate_ready_with_manual_approval():
    rows = [_row(index, f"Match {index}", index, 55.0) for index in range(1, 7)]
    payload = build_buy_signals(_rank_payload(rows), _history())
    valucast = buy_score.build_valucast_board(payload["board"])
    dd = [
        {
            "rank": index,
            "name": f"Match {index}",
            "score": 80.0 - index,
            "level": "AA",
            "age": 21,
            "reason": "Review match",
        }
        for index in range(1, 7)
    ]
    store = SimpleNamespace(validation={"history_limited_count": 0, "row_count": 40})

    review = build_review(dd, valucast, store, manual_approval=True)

    assert review["review_status"] == "candidate_ready"
    assert review["blockers"] == []
    assert review["source_policy"]["manual_approval_recorded"] is True
    assert review["source_policy"]["approval_kind"] == "human_review"
    assert review["promotion_decision"]["neutral_momentum_launch_approved"] is False


def test_review_manual_approval_can_launch_with_neutral_momentum_history():
    payload = build_buy_signals(_rank_payload(), _history())
    valucast = buy_score.build_valucast_board(payload["board"])
    store = SimpleNamespace(validation={"history_limited_count": 40, "row_count": 40})

    review = build_review([], valucast, store, manual_approval=True)

    assert review["review_status"] == "candidate_ready"
    assert review["source_policy"]["history_launch_approved"] is True
    assert review["source_policy"]["approval_kind"] == "neutral_momentum_launch"
    assert review["promotion_decision"]["neutral_momentum_launch_approved"] is True
    assert review["promotion_decision"]["requires_route_gate"] is True
    assert review["blockers"] == []


def test_review_can_reuse_prior_human_approval_after_buys_are_promoted():
    payload = build_buy_signals(_rank_payload(), _history())
    valucast = buy_score.build_valucast_board(payload["board"])
    store = SimpleNamespace(validation={"history_limited_count": 0, "row_count": 40})

    review = build_review([], valucast, store, prior_approval=True)

    assert review["review_status"] == "candidate_ready"
    assert review["source_policy"]["manual_approval_recorded"] is True
    assert review["source_policy"]["prior_approval_reused"] is True
    assert review["source_policy"]["approval_kind"] == "human_review"
    assert review["blockers"] == []


def test_ready_buy_payload_can_use_reviewed_neutral_momentum_launch():
    review = {
        "review_status": "candidate_ready",
        "source_policy": {"history_launch_approved": True},
    }
    payload = build_buy_signals(
        _rank_payload([_row(index, f"Buy {index}", index + 30, 55.0) for index in range(1, 45)]),
        history_payloads=[],
        promotion_review=review,
        mlb_roster_status=_mlb_roster_status(),
        require_mlb_roster_status=True,
    )

    assert payload["validation"]["ready_for_live_consumers"] is True
    assert payload["validation"]["history_ready"] is False
    assert payload["validation"]["history_launch_approved"] is True
    assert validate_valucast_buy_payload(payload) == []


def test_ready_buy_payload_rejects_top_board_raw_fallback():
    review = {"review_status": "candidate_ready"}
    payload = build_buy_signals(_rank_payload(), _history(), promotion_review=review)
    payload["validation"]["ready_for_live_consumers"] = True
    payload["validation"]["top_board_quality"]["raw_fallback_count"] = 1

    assert (
        "ready buy signals must not include raw fallback rows in the top board"
        in validate_valucast_buy_payload(payload)
    )


def test_buy_promotion_blocks_low_confidence_top_board_crowding():
    review = {"review_status": "candidate_ready"}
    rows = [
        _row(index, f"Buy {index}", index + 30, 55.0, confidence="low")
        for index in range(1, 45)
    ]
    history = [
        {
            "date": "2026-06-12",
            "board": [
                {"mlbam_id": index, "role": "hitter", "score": 53.0}
                for index in range(1, 45)
            ],
        }
    ]

    payload = build_buy_signals(
        _rank_payload(rows),
        history,
        promotion_review=review,
    )

    assert payload["validation"]["ready_for_live_consumers"] is False
    assert payload["validation"]["top_board_quality"]["low_confidence_rate"] == 1.0
    assert any("low-confidence" in blocker for blocker in payload["validation"]["blockers"])

    payload["validation"]["ready_for_live_consumers"] = True
    assert (
        "ready buy signals exceed low-confidence threshold"
        in validate_valucast_buy_payload(payload)
    )


def test_buy_promotion_blocks_pedigree_only_top_board_crowding():
    review = {"review_status": "candidate_ready"}
    rows = [
        _row(index, f"Buy {index}", index + 30, 55.0, source="prospect_pedigree_v0_7")
        for index in range(1, 45)
    ]
    history = [
        {
            "date": "2026-06-12",
            "board": [
                {"mlbam_id": index, "role": "hitter", "score": 53.0}
                for index in range(1, 45)
            ],
        }
    ]

    payload = build_buy_signals(
        _rank_payload(rows),
        history,
        promotion_review=review,
    )

    assert payload["validation"]["ready_for_live_consumers"] is False
    assert payload["validation"]["top_board_quality"]["pedigree_rate"] == 1.0
    assert any("pedigree-only" in blocker for blocker in payload["validation"]["blockers"])

    payload["validation"]["ready_for_live_consumers"] = True
    assert (
        "ready buy signals exceed pedigree-only threshold"
        in validate_valucast_buy_payload(payload)
    )
