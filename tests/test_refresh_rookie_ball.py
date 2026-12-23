"""Daily Rookie Ball refresh boundaries. All network responses are local fixtures."""
from datetime import date, datetime, timezone
import json
from pathlib import Path

import pytest
from flask import Flask

from scripts import refresh_rookie_ball as job
import web.rookie_ball as web


def test_daily_order_and_staging():
    workflow = (job.ROOT / ".github/workflows/daily-public-data.yml").read_text(encoding="utf-8")
    stages = [
        "Validate and stage the active Scout release",
        'python scripts/refresh_rookie_ball.py --date "$VALUCAST_REFRESH_DATE"',
        'if [ "${{ steps.rookie_ball.outcome }}" = "success" ]; then',
        "git add -- web/rookie_ball_2026.json",
        "Validate public artifacts",
        "Commit and publish refreshed data",
    ]
    positions = [workflow.index(step) for step in stages]
    assert positions == sorted(positions)
    assert "continue-on-error: true" in workflow[workflow.index("id: rookie_ball"):positions[1]]


def fixture(tmp_path):
    day = date(2026, 12, 20)
    teams = {str(i): f"ORG{i}" for i in range(1, 31)}
    context = dict(season=2026, clubs={name: name for name in teams.values()}, teams=teams,
                   eligible={str(i): 17 for i in range(1, 36)}, signings={}, urls={})
    board = dict(grading_season=2026, players=[dict(mlbam_id=31, grade=0)])
    higher = [dict(sport_id=level, mlbam_id=32, games_played=1) for level in range(11, 15)]
    milb = dict(season=2026, fetched_date=day.isoformat(), hitters=higher, pitchers=higher)
    paths = {}
    for name, payload in (("context", context), ("board", board), ("milb", milb),
                          ("selector", {"active": "clean"}), ("manifest", {"release_date": day.isoformat()})):
        path = tmp_path / (name + ".json")
        path.write_text(json.dumps(payload))
        paths[name + "_path"] = path
    return day, paths


def upstream(path, **params):
    if path == "stats":
        role = params["group"]
        splits = []
        for pid in range(1, 37):
            stat = dict(gamesPlayed=35, strikeOuts=20, baseOnBalls=5, hits=25, homeRuns=4)
            if role == "hitting":
                stat.update(plateAppearances=100, atBats=95, totalBases=40, hitByPitch=0, sacFlies=0, stolenBases=5)
            else:
                stat.update(battersFaced=75, outs=45, inningsPitched="15.0", earnedRuns=6, gamesStarted=0)
            splits.append(dict(season="2026", sport={"id": 16}, player={"id": pid},
                               league={"id": params["leagueId"]}, stat=stat))
        return {"stats": [dict(group={"displayName": role}, totalSplits=len(splits), splits=splits)]}
    if path == "people":
        return {"people": [dict(id=i, active=i != 33, fullName=f"Player {i}", birthDate="2009-03-01")
                           for i in map(int, params["personIds"].split(","))]}
    org = int(path.split("/")[1])
    ids = [org, *range(1001, 1201)]
    if org == 1:
        ids.extend(range(31, 37))
    if org == 2:
        ids.append(34)
    return {"roster": [dict(person={"id": i}, parentTeamId=org, position={"abbreviation": "IF"}) for i in ids]}


@pytest.mark.parametrize("case", ["split", "club", "partial", "batch", "timeout", "malformed",
                                  "rename", "date", "inactive", "stale_scout"])
def test_failure_retains_last_good_file(tmp_path, monkeypatch, case):
    day, paths = fixture(tmp_path)
    output = tmp_path / "current.json"
    job.refresh(day, output, upstream, **paths)
    before = output.read_bytes()

    def faulty(path, **params):
        data = upstream(path, **params)
        if case == "split" and path == "stats" and params["leagueId"] == 130:
            data["stats"][0]["splits"].pop()
        if case == "club" and path == "teams/30/roster":
            data["roster"] = []
        if case == "partial" and path == "teams/30/roster":
            data["roster"] = data["roster"][:150]
        if case == "batch" and path == "people":
            data["people"].pop()
        if case == "timeout":
            raise TimeoutError
        if case == "malformed":
            return {}
        return data

    if case == "rename":
        def fail(*args):
            raise PermissionError
        monkeypatch.setattr(Path, "replace", fail)
    if case == "date":
        day = date(2026, 12, 21)
        paths["manifest_path"].write_text(json.dumps({"release_date": day.isoformat()}))
    if case == "inactive":
        paths["selector_path"].write_text(json.dumps({"active": "legacy"}))
    if case == "stale_scout":
        paths["manifest_path"].write_text(json.dumps({"release_date": "2026-12-19"}))
    with pytest.raises((ValueError, KeyError, OSError)):
        job.refresh(day, output, faulty, **paths)
    assert output.read_bytes() == before


def test_membership_peer_counts_and_cache_rollover(tmp_path, monkeypatch):
    # The two snapshots should be two days old and one day old respectively.
    class FixtureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 22, 12, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(web, "datetime", FixtureClock)
    day, paths = fixture(tmp_path)
    target = tmp_path / "current.json"
    monkeypatch.setattr(web, "SNAPSHOT", target)
    monkeypatch.setattr(web, "MANIFEST", tmp_path / "web_manifest.json")
    web.MANIFEST.write_text(json.dumps({"release_date": "2026-12-21"}))
    app = Flask(__name__, template_folder=str(job.ROOT / "templates"), static_folder=str(job.ROOT / "static"))
    app.register_blueprint(web.rookie_ball)
    client = app.test_client()
    url = "/prospects/rookie-ball"
    lookup = url + "/search?q=Player%2035"
    assert client.get(url).status_code == 503
    assert client.get(lookup).json["total"] == 0
    data = job.refresh(day, target, upstream, **paths)
    assert {p["id"] for p in data["rows"]} == set(range(1, 31)) | {35}
    assert {p["peers"] for p in data["rows"]} == {36}
    assert client.get(lookup).json["players"][0]["club"] == "ORG1"
    assert b"overdue" in client.get(url).data

    def traded(path, **params):
        data = upstream(path, **params)
        if path == "teams/1/roster":
            data["roster"] = [r for r in data["roster"] if r["person"]["id"] != 35]
        if path == "teams/2/roster":
            data["roster"].append(dict(person={"id": 35}, parentTeamId=2, position={"abbreviation": "OF"}))
        return data

    milb = json.loads(paths["milb_path"].read_bytes())
    milb["fetched_date"] = "2026-12-21"
    paths["milb_path"].write_text(json.dumps(milb))
    paths["manifest_path"].write_text(json.dumps({"release_date": "2026-12-21"}))
    job.refresh(date(2026, 12, 21), target, traded, **paths)
    assert client.get(lookup).json["players"][0]["club"] == "ORG2"
    assert client.get(lookup).json["as_of"] == "2026-12-21"
    assert b"Dec 21, 2026" in client.get(url).data
    assert b"overdue" not in client.get(url).data
