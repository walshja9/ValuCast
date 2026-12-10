"""Offline tests for the prospect current-org refresh (pure resolution logic).

Network fetch itself is not tested; these lock the resolution map, the
off-ladder (foreign/winter league) guard, and merge-preserves-prior behavior.
"""
import pytest

from scripts.refresh_prospect_orgs import (
    build_team_org_map,
    merge_preserving_prior,
    resolve_orgs,
)


def _teams_payload():
    return {
        "teams": [
            {"id": 138, "abbreviation": "STL", "sport": {"id": 1}},
            {"id": 111, "abbreviation": "BOS", "sport": {"id": 1}},
            # AZ normalizes to house-style ARI via consensus_join_util
            {"id": 109, "abbreviation": "AZ", "sport": {"id": 1}},
            {"id": 5015, "abbreviation": "SPR", "sport": {"id": 12}, "parentOrgId": 138},
            {"id": 5030, "abbreviation": "GVL", "sport": {"id": 14}, "parentOrgId": 111},
            # affiliate pointing at a parent NOT in sport-1 (defensive): dropped
            {"id": 9001, "abbreviation": "XXX", "sport": {"id": 12}, "parentOrgId": 9999},
            {"id": 7777, "sport": {"id": 17}, "parentOrgId": 111},
        ]
    }


def test_team_org_map_resolves_parents_and_normalizes():
    org_map = build_team_org_map(_teams_payload())

    assert org_map[138] == "STL"  # sport-1 self
    assert org_map[109] == "ARI"  # AZ -> ARI normalization
    assert org_map[5015] == "STL"  # AA affiliate -> parent org
    assert org_map[5030] == "BOS"
    assert 9001 not in org_map  # orphan parent dropped
    assert 7777 not in org_map  # winter team, even when a parent is present


def test_resolve_orgs_skips_off_ladder_teams():
    org_map = build_team_org_map(_teams_payload())
    # 700251 traded to a STL affiliate; 999 plays winter ball (team not on ladder)
    resolved = resolve_orgs({700251: 5015, 999: 7777}, org_map)

    assert resolved == {"700251": "STL"}


def test_merge_preserves_prior_on_missing_and_overrides_on_fetch():
    prior = {"700251": "BOS", "999": "TBR"}
    fetched = {"700251": "STL"}

    merged = merge_preserving_prior(prior, fetched)

    assert merged == {"700251": "STL", "999": "TBR"}


def test_fetch_collects_birth_dates(monkeypatch):
    import scripts.refresh_prospect_orgs as orgs

    monkeypatch.setattr(
        orgs,
        "_get_json",
        lambda _path, _params: {
            "people": [
                {"id": 1, "birthDate": "2005-03-01", "currentTeam": {"id": 10}},
                {"id": 2, "birthDate": "2006-04-02"},
            ]
        },
    )
    teams, birth_dates, failed, active_teams = orgs._fetch_person_team_ids([1, 2])
    assert active_teams == {}
    assert teams == {1: 10}
    assert birth_dates == {"1": "2005-03-01", "2": "2006-04-02"}
    assert failed == 0


def test_refresh_includes_only_current_affiliated_scout_assignments(tmp_path, monkeypatch):
    import json
    from datetime import datetime, timezone
    import scripts.refresh_prospect_orgs as orgs

    board = tmp_path / "board.json"
    board.write_text(json.dumps({"players": [{"mlbam_id": pid} for pid in (1, 2, 3, 4, 5, 6, 7, 3)]}))
    cache = tmp_path / "cache.json"
    cache.write_text(json.dumps({
        "orgs": {"1": "BOS", "2": "STL"}, "birth_dates": {"2": "2004-01-01"},
        "scout_orgs": {"orgs": {"2": "STL", "6": "ARI", "9": "BOS"}},
    }))
    monkeypatch.setattr(orgs, "SCOUT_BOARD_PATH", board, raising=False)
    monkeypatch.setattr(orgs, "OUT_PATH", cache)
    monkeypatch.setattr(orgs, "_input_ids", lambda: [1, 2])
    monkeypatch.setattr(orgs, "BATCH_SIZE", 2)
    requests = []

    def fetch(path, params):
        if path == "teams":
            return _teams_payload()
        if path == "teams/7777":
            return {"teams": [{"id": 7777, "sport": {"id": 17}, "parentOrgId": 111}]}
        if path == "people/6":
            return {"people": [{"id": 6, "active": True}]}
        ids = [int(pid) for pid in params["personIds"].split(",")]
        requests.extend(ids)
        if ids == [7]:
            raise OSError("simulated extra batch failure")
        people = {
            1: {"active": True, "currentTeam": {"id": 5015}, "birthDate": "2005-02-03"},
            2: {"active": True, "currentTeam": {"id": 7777}},
            3: {"active": True, "currentTeam": {"id": 5030}},
            4: {"active": False, "currentTeam": {"id": 138}},
            5: {"currentTeam": {"id": 111}},
            6: {"active": True},
        }
        return {"people": [dict(people[pid], id=pid) for pid in ids]}

    monkeypatch.setattr(orgs, "_get_json", fetch)
    result = orgs.refresh(write=True)
    assert json.loads(cache.read_text()) == result
    assert result["orgs"] == {"1": "STL", "2": "STL"}
    assert result["birth_dates"] == {"1": "2005-02-03", "2": "2004-01-01"}
    assert result["counts"] == {"requested": 2, "resolved_this_run": 1,
                                "off_ladder_or_missing": 1, "failed_batches": 0, "total_cached": 2}
    assert result["scout_orgs"]["orgs"] == {"1": "STL", "3": "BOS"}
    assert datetime.fromisoformat(result["scout_orgs"]["fetched_at"]).utcoffset() == timezone.utc.utcoffset(None)
    assert sorted(requests) == list(range(1, 8))

    board.unlink()
    requests.clear()
    assert "scout_orgs" not in orgs.refresh(write=False)
    assert requests == [1, 2]


@pytest.mark.parametrize("known_id", [2, 3])
@pytest.mark.parametrize("failure", ["transport", "missing_player", "missing_active"])
def test_incomplete_refresh_preserves_confirmed_scout_club(tmp_path, monkeypatch, known_id, failure):
    import json
    import scripts.refresh_prospect_orgs as orgs

    board = tmp_path / "board.json"
    board.write_text(json.dumps({"players": [{"mlbam_id": known_id}]}))
    cache = tmp_path / "cache.json"
    cache.write_text(json.dumps({"scout_orgs": {"orgs": {str(known_id): "BOS"}}}))
    before = cache.read_bytes()
    monkeypatch.setattr(orgs, "SCOUT_BOARD_PATH", board)
    monkeypatch.setattr(orgs, "OUT_PATH", cache)
    monkeypatch.setattr(orgs, "_input_ids", lambda: [1, 2])
    monkeypatch.setattr(orgs, "BATCH_SIZE", 1)

    def fetch(path, params):
        if path == "teams":
            return _teams_payload()
        pid = int(params["personIds"])
        if pid != known_id:
            return {"people": [{"id": pid, "active": True, "currentTeam": {"id": 111}}]}
        if failure == "transport":
            raise OSError("batch unavailable")
        if failure == "missing_player":
            return {"people": []}
        return {"people": [{"id": pid, "currentTeam": {"id": 111}}]}

    monkeypatch.setattr(orgs, "_get_json", fetch)
    with pytest.raises(SystemExit, match="previously confirmed Scout"):
        orgs.refresh(write=True)
    assert cache.read_bytes() == before


def test_scout_success_cannot_mask_a_failed_legacy_refresh(tmp_path, monkeypatch):
    import pytest
    import scripts.refresh_prospect_orgs as orgs

    board = tmp_path / "board.json"
    board.write_text('{"players":[{"mlbam_id":3},{"mlbam_id":4}]}')
    cache = tmp_path / "cache.json"
    cache.write_text('{"orgs":{"1":"BOS"}}')
    monkeypatch.setattr(orgs, "SCOUT_BOARD_PATH", board, raising=False)
    monkeypatch.setattr(orgs, "OUT_PATH", cache)
    monkeypatch.setattr(orgs, "_input_ids", lambda: [1, 2])
    monkeypatch.setattr(orgs, "_get_json", lambda path, _: _teams_payload() if path == "teams" else
                        {"people": [{"id": i, "active": True, "currentTeam": {"id": 111}} for i in (3, 4)]})
    with pytest.raises(SystemExit, match="resolved 0/2"):
        orgs.refresh(write=True)
    assert cache.read_text() == '{"orgs":{"1":"BOS"}}'


@pytest.mark.parametrize(
    ("detail", "expected", "team_calls"),
    [
        ({"id": 5039, "sport": {"id": 12}, "parentOrgId": 138}, "STL", ["teams/5039", "teams/138"]),
        ({"id": 5039, "sport": {"id": 17}, "parentOrgId": 111}, None, ["teams/5039"]),
        ({"id": 99, "sport": {"id": 17}}, "stop", ["teams/5039"]),
        ({"id": 5039}, "stop", ["teams/5039"]),
        ({"id": 5039, "sport": {"id": 12}}, "stop", ["teams/5039"]),
        ({"id": 5039, "sport": {"id": 12}, "parentOrgId": 999}, "stop", ["teams/5039", "teams/999"]),
        ({"id": 5039, "sport": {"id": 1}, "abbreviation": "BOS"}, "stop", ["teams/5039"]),
        (None, "stop", ["teams/5039"]),
    ],
)
def test_missing_bulk_affiliate_is_verified_once(tmp_path, monkeypatch, detail, expected, team_calls):
    import json
    import scripts.refresh_prospect_orgs as orgs

    board = tmp_path / "board.json"
    board.write_text('{"players":[{"mlbam_id":10},{"mlbam_id":11}]}')
    cache = tmp_path / "cache.json"
    cache.write_text('{"scout_orgs":{"orgs":{"10":"BOS","11":"BOS"}}}')
    before = cache.read_bytes()
    monkeypatch.setattr(orgs, "SCOUT_BOARD_PATH", board)
    monkeypatch.setattr(orgs, "OUT_PATH", cache)
    monkeypatch.setattr(orgs, "_input_ids", lambda: [1, 2])
    calls = []

    def fetch(path, params):
        if path == "teams":
            return {"teams": [{"id": 111, "sport": {"id": 1}, "abbreviation": "BOS"}]}
        if path == "people":
            return {
                "people": [
                    {"id": int(pid), "active": True, "currentTeam": {"id": 111 if int(pid) < 10 else 5039}}
                    for pid in params["personIds"].split(",")
                ]
            }
        calls.append(path)
        if path == "teams/5039":
            if detail is None:
                raise OSError("missing team detail")
            return {"teams": [detail]}
        if path == "teams/138":
            return {"teams": [{"id": 138, "sport": {"id": 1}, "abbreviation": "STL"}]}
        if path == "teams/999":
            return {"teams": [{"id": 999, "sport": {"id": 12}, "parentOrgId": 111}]}
        pytest.fail(path)

    monkeypatch.setattr(orgs, "_get_json", fetch)
    if expected == "stop":
        with pytest.raises((SystemExit, OSError, ValueError)):
            orgs.refresh(write=True)
        assert cache.read_bytes() == before
    else:
        result = orgs.refresh(write=True)
        assert result["scout_orgs"]["orgs"] == ({"10": expected, "11": expected} if expected else {})
        assert json.loads(cache.read_bytes()) == result
        if not expected:
            calls_before = list(calls)
            assert orgs.refresh(write=True)["scout_orgs"]["orgs"] == {}
            assert calls == calls_before
    assert calls == team_calls


@pytest.mark.parametrize(
    ("individual", "expected"),
    [
        ({"id": 10, "active": True, "currentTeam": {"id": 5015}}, "STL"),
        ({"id": 10, "active": True}, None),
        ({"id": 10, "active": True, "currentTeam": None}, None),
        ({"id": 10, "active": False}, None),
        ({"id": 10, "active": True, "currentTeam": {}}, "stop"),
        ({"id": 99, "active": False}, "stop"),
        ({"id": 10, "currentTeam": None}, "stop"),
        (None, "stop"),
    ],
)
def test_incomplete_person_team_requires_individual_confirmation(tmp_path, monkeypatch, individual, expected):
    import scripts.refresh_prospect_orgs as orgs

    board = tmp_path / "board.json"
    board.write_text('{"players":[{"mlbam_id":10}]}')
    cache = tmp_path / "cache.json"
    cache.write_text('{"scout_orgs":{"orgs":{"10":"BOS"}}}')
    before = cache.read_bytes()
    monkeypatch.setattr(orgs, "SCOUT_BOARD_PATH", board)
    monkeypatch.setattr(orgs, "OUT_PATH", cache)
    monkeypatch.setattr(orgs, "_input_ids", lambda: [1, 2])
    calls = []

    def fetch(path, params):
        if path == "teams":
            return _teams_payload()
        if path == "people":
            if params["personIds"] == "10":
                return {"people": [{"id": 10, "active": True, "currentTeam": {}}]}
            return {"people": [{"id": pid, "active": True, "currentTeam": {"id": 111}} for pid in (1, 2)]}
        assert path == "people/10" and params["hydrate"] == "currentTeam"
        calls.append(path)
        return {"people": [individual] if individual else []}

    monkeypatch.setattr(orgs, "_get_json", fetch)
    if expected == "stop":
        with pytest.raises((SystemExit, ValueError)):
            orgs.refresh(write=True)
        assert cache.read_bytes() == before
    else:
        result = orgs.refresh(write=True)
        assert result["scout_orgs"]["orgs"] == ({"10": expected} if expected else {})
    assert calls == ["people/10"]


def test_previously_known_player_at_mlb_club_omitted_from_directory(monkeypatch):
    import scripts.refresh_prospect_orgs as orgs

    def fetch(path, params):
        assert path == "teams/145"
        return {"teams": [{"id": 145, "sport": {"id": 1}, "abbreviation": "CWS"}]}

    monkeypatch.setattr(orgs, "_get_json", fetch)
    assert orgs._scout_orgs({10}, {10: (True, 145)}, {}, {"10": "BOS"}) == {"10": "CHW"}
