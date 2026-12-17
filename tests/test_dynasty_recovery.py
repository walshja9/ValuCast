"""Synthetic daily roster checks. No history archive or network calls."""
import json

import pytest

from league_values.models import PlayerProjection
from web.projection_store import ProjectionStore

from mlb.dynasty_recovery import load_gate, recovery_role, split_history
from scripts import run_daily_public_build
from scripts.refresh_dynasty_eligibility import candidate_birth_dates, refresh


DAY = "2026-12-17"
PID = "123"
HISTORY = {"latest_completed_season": 2026, "players": {PID: {"RP": {"2026": 50}}}}
SIGNINGS = {PID: {"signed": "2026-12-11", "through": "2027-01-10", "club": "T1",
                  "source": "https://example.org/deal"}}


def api(*, assignment=None, partial=False, later=False):
    def get(path, **params):
        if path == "teams":
            return {"teams": [{"id": i, "abbreviation": f"T{i}"} for i in range(1, 31)]}
        if path == "transactions":
            return {"transactions": [{"person": {"id": int(PID)}}] if later else []}
        team = int(path.split("/")[1])
        full = params["rosterType"] == "fullRoster"
        def row(pid, state="A"):
            return {"person": {"id": pid}, "status": {"code": state}, "parentTeamId": team}
        rows = [row(team * 1000 + i) for i in range(230 if full else 40)]
        for tid, status, major in assignment or []:
            if tid == team and (major or full):
                rows.append(row(int(PID), status))
        return {"roster": rows[:6] if partial and team == 30 else rows}
    return get


def test_club_changes_and_departures(tmp_path):
    path = tmp_path / "roster.json"
    # Keep a second pitcher to make an empty match distinguishable from a release.
    history = {**HISTORY, "players": {**HISTORY["players"], "1000": {"SP": {"2026": 31}}}}
    def run(items):
        return refresh(DAY, history, {}, path, api(assignment=items))["clubs"].get(PID)
    assert run([(1, "A", False)]) == "T1"
    assert run([(2, "A", True)]) == "T2"
    assert run([(2, "DES", False)]) is None
    assert run([]) is None
    assert run([(2, "A", False), (3, "A", False)]) is None
    assert run([(2, "A", False), (3, "A", True)]) == "T3"


def test_contract_expires_and_cannot_resurrect(tmp_path):
    history = {**HISTORY, "players": {**HISTORY["players"], "1000": {"SP": {"2026": 31}}}}
    def apply(name, get, day=DAY):
        return refresh(day, history, SIGNINGS, tmp_path / name, get)["clubs"].get(PID)
    assert apply("move", api()) == "T1"
    assert apply("move", api(later=True)) is None
    assert apply("move", api()) is None
    assert apply("gone", api(assignment=[(3, "A", False)])) == "T3"
    assert apply("gone", api()) is None
    assert apply("expired", api(), "2027-01-11") is None
    assert apply("dfa", api(assignment=[(1, "DES", False)])) is None


def test_bad_input_never_replaces_good_roster(tmp_path):
    path = tmp_path / "roster.json"
    refresh(DAY, HISTORY, SIGNINGS, path, api())
    good = path.read_bytes()
    for get in [api(partial=True), lambda *a, **kw: {"teams": []},
                api(assignment=[(1, "A", True), (2, "A", True)])]:
        with pytest.raises(ValueError):
            refresh("2026-12-18", HISTORY, SIGNINGS, path, get)
        assert path.read_bytes() == good
    with pytest.raises(ValueError, match="same-day"):
        load_gate("2026-12-18", path, tmp_path)


def test_split_conserves_outs_and_rejects_drift():
    data = {"latest": 2026, "players": {PID: {"2026": [5, 145]}}}
    result = split_history(HISTORY, data)
    assert result["players"][PID] == {"SP": {"2026": 5/3}, "RP": {"2026": 145/3}}
    assert "SP" not in HISTORY["players"][PID]
    for bad in [[4, 145], [5.5, 144.5], [-1, 151]]:
        with pytest.raises(ValueError):
            split_history(HISTORY, {"latest": 2026, "players": {PID: {"2026": bad}}})


@pytest.mark.parametrize("stats,expected", [
    ({"IP": 1, "G": 1, "GS": .025}, "RP"),
    ({"IP": 1, "G": 1, "GS": .5}, None),
    ({"IP": 1, "G": 1, "GS": 0}, None),
    ({"IP": 1, "G": 5, "GS": 1}, None),
    ({"IP": 2, "G": 1, "GS": .01}, None),
])
def test_recovery_is_narrow(stats, expected):
    gate = {"clubs": {PID: "T1"}, "prospects": set(), "excluded": set()}
    def check(g):
        return recovery_role(PID, stats, "SP", HISTORY, HISTORY, g)
    assert check(gate) == expected
    assert check(dict(gate, clubs={})) is None
    assert check(dict(gate, prospects={PID})) is None
    assert check(dict(gate, excluded={PID})) is None
    assert recovery_role(PID, stats, "RP", HISTORY, HISTORY, dict(gate, clubs={})) == "RP"


def test_split_addition_requires_a_club_and_role_loss_stays_lost():
    original = {"players": {PID: {"SP": {"2026": 70}}}, "latest_completed_season": 2026}
    split = split_history(original, {"latest": 2026, "players": {PID: {"2026": [30, 180]}}})
    gate = {"clubs": {PID: "T1"}, "prospects": set(), "excluded": set()}
    assert recovery_role(PID, {"IP": 8}, "RP", original, split, gate) == "RP"
    assert recovery_role(PID, {"IP": 8}, "RP", original, split, dict(gate, clubs={})) is None
    assert recovery_role(PID, {"IP": 1, "G": 1, "GS": .1}, "SP", original, split, gate) is None


def test_recovered_ages_are_verified():
    gate = {"clubs": {PID: "T1"}, "prospects": set(), "excluded": set()}
    rows = [PlayerProjection("p", "Test", "starter", {"IP": 1, "GS": .01, "G": 1},
                             metadata={"mlbam_id": PID})]
    def dates(ids):
        return candidate_birth_dates(gate, HISTORY, HISTORY, rows, lambda *a, **k: {"people": ids})
    assert dates([{"id": 123, "birthDate": "1999-01-01"}]) == {PID: "1999-01-01"}
    with pytest.raises(ValueError):
        dates([])
    with pytest.raises(ValueError):
        dates([{"id": 124, "birthDate": "1999-01-01"}])


def test_daily_order():
    run_daily_public_build.validate_steps()
    steps = run_daily_public_build.BUILD_STEPS
    idx = steps.index(("scripts/build_mlb_dynasty_layer.py",))
    assert steps[idx - 2:idx] == [("scripts/build_mlb_roster_status.py",),
                                ("scripts/refresh_dynasty_eligibility.py",)]



@pytest.mark.parametrize("kind,limit", [("fullRoster", 160), ("40Man", 30)])
def test_above_floor_truncation_retries_and_preserves_previous(tmp_path, kind, limit):
    path = tmp_path / "roster.json"
    history = {**HISTORY, "players": {**HISTORY["players"], "1000": {"SP": {"2026": 45}}}}
    good = api(assignment=[(1, "A", kind == "40Man")])
    refresh(DAY, history, {}, path, good)
    previous = path.read_bytes()
    calls = 0

    def truncated(route, **params):
        nonlocal calls
        data = good(route, **params)
        if route == "teams/1/roster" and params["rosterType"] == kind:
            calls += 1
            if calls <= 3:
                data["roster"] = data["roster"][:limit]
        return data

    with pytest.raises(ValueError, match="Incomplete roster"):
        refresh("2026-12-18", history, {}, path, truncated)
    assert calls == 2 and path.read_bytes() == previous
    assert refresh("2026-12-18", history, {}, path, truncated)["clubs"][PID] == "T1"
    assert calls == 4


def test_first_run_rejects_outlier_even_without_prior_counts(tmp_path):
    good = api(assignment=[(1, "A", False)])

    def truncated(route, **params):
        data = good(route, **params)
        if route == "teams/2/roster" and params["rosterType"] == "fullRoster":
            data["roster"] = data["roster"][:160]
        return data

    path = tmp_path / "first.json"
    with pytest.raises(ValueError, match="Incomplete roster"):
        refresh(DAY, HISTORY, {}, path, truncated)
    assert not path.exists()


def test_deal_confirmation_is_not_a_release(tmp_path):
    history = {**HISTORY, "players": {**HISTORY["players"], "1000": {"SP": {"2026": 31}}}}
    signing = {"person": {"id": 123}, "date": "2026-12-11", "toTeam": {"id": 1},
               "typeCode": "SFA", "typeDesc": "Signed as Free Agent"}
    base = api()

    def apply(name, moves):
        def get(route, **params):
            if route == "transactions":
                return {"transactions": moves}
            return base(route, **params)
        return refresh(DAY, history, SIGNINGS, tmp_path / name, get)

    for event in (signing, {"person": {"id": 123}, "date": "2026-12-11",
                            "toTeam": {"id": 1}, "typeDesc": "Signed"}):
        gate = apply("confirmed", [event, event])
        assert gate["clubs"][PID] == "T1" and gate["superseded"] == []
    for i, change in enumerate(({"typeCode": "REL", "typeDesc": "Released"},
                                {"typeCode": "TR", "typeDesc": "Trade"},
                                {"toTeam": {"id": 2}}, {"date": "2026-12-12"})):
        name = f"ended-{i}"
        assert PID not in apply(name, [signing, dict(signing, **change)])["clubs"]
        assert PID not in apply(name, [signing])["clubs"]


@pytest.mark.parametrize("pool,positions,ip,needs_date", [
    ("pitcher", ["SP"], 1, True), ("pitcher", [], 1, True),
    ("pitcher", ["RP"], 1, False), ("pitcher", ["SP", "RP"], 1, True),
    ("pitcher", ["RP"], 19, True), ("pitcher", ["RP"], 20, False),
    ("reliever", [], 19, True), ("reliever", [], 20, False),
    ("starter", [], 39, True), ("starter", [], 40, False),
])
def test_identity_selection_uses_projected_role_and_volume(tmp_path, pool, positions, ip, needs_date):
    path = tmp_path / "current.json"
    path.write_text(json.dumps([{"id": "p", "name": "Test", "metadata": {"mlbam_id": PID},
                                 "pool": pool, "positions": positions,
                                 "stats": {"G": 1, "GS": .1, "IP": ip}}]))
    players = ProjectionStore(path).get_all()
    gate = {"clubs": {PID: "T1"}, "prospects": set(), "excluded": set()}
    before = HISTORY if ip == 1 else {"latest_completed_season": 2026, "players": {}}
    role = "SP" if pool == "starter" else "RP"
    after = {"latest_completed_season": 2026, "players": {PID: {role: {"2026": 50}}}}

    def people(route, **params):
        assert route == "people" and params["personIds"] == PID
        return {"people": [{"id": 123, "birthDate": "1999-01-01"}]}

    assert candidate_birth_dates(gate, before, after, players, people) == (
        {PID: "1999-01-01"} if needs_date else {}
    )


def test_single_omission_with_unchanged_count_must_repeat(tmp_path):
    path = tmp_path / "roster.json"
    history = {**HISTORY, "players": {**HISTORY["players"], "1000": {"SP": {"2026": 45}}}}
    good = api(assignment=[(1, "A", False)])
    refresh(DAY, history, {}, path, good)
    saved = path.read_bytes()
    calls = 0

    def inconsistent(route, **params):
        nonlocal calls
        data = good(route, **params)
        if route == "teams/1/roster" and params["rosterType"] == "fullRoster":
            calls += 1
            if calls == 1:
                data["roster"][-1]["person"]["id"] = 99999
        return data

    with pytest.raises(ValueError, match="Inconsistent roster departures"):
        refresh("2026-12-18", history, {}, path, inconsistent)
    assert calls == 2 and path.read_bytes() == saved
    assert PID not in refresh("2026-12-18", history, {}, path, api())["clubs"]
