"""Private history only. Every network response is synthetic."""
from datetime import date, timedelta
import json
import sqlite3

import pytest

from scripts import refresh_prospect_games as logs
from scripts import refresh_rookie_ball as daily

DAY = date(2026, 9, 20)
KEY = (11, "H", "FCL")


def game(gid=1, team=3, **extra):
    row = dict(day="2026-07-01", level="FCL", id=gid, team=team, pa=1, ab=1,
               h=0, k=0, bb=0, hbp=0, sf=0, sb=0, hr=0, r=0, rbi=0, tb=0)
    row.update(extra)
    return row


def summary(*rows):
    return dict(games=len(rows), **{k: sum(r[k] for r in rows) for k in game()
                                  if k not in ("id", "team", "day", "level")})


@pytest.fixture
def fake(tmp_path, monkeypatch):
    season = {KEY: summary(game())}
    records = {KEY: {1: game()}}
    monkeypatch.setattr(logs, "discover", lambda *_: season)
    monkeypatch.setattr(logs, "fetch_batch", lambda *_: None)
    monkeypatch.setattr(logs, "parse_people", lambda *_: records)
    return tmp_path, season, records


def refresh(path, offset=0, **kw):
    def offline(*args, **kwargs):
        raise AssertionError("Unexpected network call")
    return logs.refresh(path, DAY + timedelta(days=offset), 2026, offline, **kw)


def read(path):
    return {k: (rows, flags) for k, rows, flags in logs.comparison_rows(path, 2026)}


def test_no_directory_no_network_and_hook_ignores_eligibility(fake):
    path, _, _ = fake
    assert daily.private_history(DAY, None) is None
    context = path / "dummy.json"
    context.write_text(json.dumps(dict(season=2026, eligible={}, teams={})))
    daily.private_history(DAY, path, context_path=context, milb_path=path/"missing")
    assert read(path)[KEY][0] == [game()]


def test_rerun_and_late_scoring_edit(fake):
    path, season, rows = fake
    assert refresh(path)["new"] == 1
    assert refresh(path)["fetched"] == 0
    rows[KEY][1]["k"] = 1
    season[KEY]["k"] = 1
    assert refresh(path, 1)["revised"] == 1
    assert refresh(path, 8)["fetched"] == 1
    with sqlite3.connect(path/"history.sqlite3") as db:
        assert db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0] == 2
    assert read(path)[KEY][0][0]["k"] == 1
    with pytest.raises(ValueError, match="stale"):
        refresh(path)


def test_removed_source_row_keeps_history_and_retries(fake):
    path, season, _ = fake
    refresh(path)
    season.clear()
    assert refresh(path, 1)["retained"] == 1
    games, notices = read(path)[KEY]
    assert games == [game()] and "last verified" in notices[0]
    season[KEY] = summary(game())
    assert refresh(path, 2)["fetched"] == 1
    assert read(path)[KEY][1] == []


def test_missing_game_or_unexplained_delta_keeps_last_good(fake):
    path, season, rows = fake
    refresh(path)
    rows[KEY] = {2: game(2)}
    assert refresh(path, force=True)["retained"] == 1
    rows[KEY] = {1: game(k=1)}
    assert refresh(path)["retained"] == 1
    assert read(path)[KEY][0] == [game()]


def test_failed_batch_cant_change_snapshot(fake, monkeypatch):
    path, season, _ = fake
    refresh(path)
    season[KEY]["k"] = 1
    def fail(*args):
        raise TimeoutError
    monkeypatch.setattr(logs, "fetch_batch", fail)
    with pytest.raises(TimeoutError):
        refresh(path, 1)
    assert read(path)[KEY] == ([game()], [])


def test_doubleheader_same_day_and_zero_pa_after_trade(fake):
    path, season, rows = fake
    second = game(2, team=7, ab=0, pa=0, r=1)
    rows[KEY][2] = second
    season[KEY] = summary(game(), second)
    assert refresh(path)["recorded_games"] == 2
    assert read(path)[KEY][0] == [game(), second]


def test_two_roles_allowed_not_two_levels_for_same_game(fake):
    path, season, rows = fake
    pitching = (11, "P", "FCL")
    rows[pitching] = {1: dict(day=game()["day"], id=1, level="FCL", team=3, out=1)}
    season[pitching] = dict(games=1, out=1)
    assert refresh(path)["recorded_games"] == 2
    other = (11, "H", "A")
    rows[other] = {1: game(level="A")}
    season[other] = summary(game())
    with pytest.raises(ValueError, match="Duplicate"):
        refresh(path, force=True)
    assert len(read(path)) == 2


def test_missing_on_first_pass_is_pending_not_zero(fake):
    path, _, rows = fake
    rows.clear()
    assert refresh(path)["withheld"] == 1
    assert not read(path)
    rows[KEY] = {1: game()}
    assert refresh(path)["new"] == 1


@pytest.mark.parametrize("runner,ambiguous,verified", [
    (False,False,True), (True,False,True), (False,True,True), (False,False,False)])
def test_missing_appearance_needs_unique_box_and_play(fake, monkeypatch, runner, ambiguous, verified):
    path, season, _ = fake
    added = game(2, pa=0, ab=0, r=1) if runner else game(2)
    season[KEY] = dict(summary(game(), added), games=1)
    dates = {1: game()["day"], 2: added["day"]}
    if ambiguous:
        dates[3] = dates[2]
    monkeypatch.setattr(logs, "final_games", lambda *_: dates)
    monkeypatch.setattr(logs, "batting_box", lambda *_: {k:v for k,v in added.items()
                                             if k not in ("team","id","level","day")})
    monkeypatch.setattr(logs, "corroborate", lambda *_: verified)
    out = refresh(path)
    if ambiguous or not verified:
        assert out["withheld"] == 1 and read(path) == {}
    else:
        assert out["count_warnings"] == 1 and out["box_additions"] == 1
        assert read(path)[KEY][0][1]["source"] == "box+plays"
        assert refresh(path, force=True)["recorded_games"] == 2


def test_snapshot_alert_does_not_change_counts(fake):
    path, _, _ = fake
    data = {KEY: ("earlier", {"k": 1})}
    assert refresh(path, reference=data)["snapshot_differences"] == 1
    rows, flags = read(path)[KEY]
    assert rows[0]["k"] == 0 and "snapshot 1" in flags[0]


def test_wrong_scope_and_partial_batches():
    with pytest.raises(ValueError, match="Incomplete"):
        logs.fetch_batch(2026, 16, [11], lambda *a, **k: {"people":[]})
    split = dict(league={"id":124}, game={"gamePk":1}, team={"id":5},
                 date="2026-07-01", sport={"id":16}, gameType="S")
    block = dict(type={"displayName":"gameLog"}, group={"displayName":"hitting"}, splits=[split])
    with pytest.raises(ValueError, match="scope"):
        logs.parse_people(2026,16,[dict(id=11,stats=[block])])


def test_cannot_write_inside_checkout():
    with pytest.raises(ValueError, match="outside"):
        refresh(logs.ROOT / "web")





def credit_source(role, count, entries, extras=(), action=False, unavailable=False):
    def split(stat, gid=None, team=3):
        row = dict(league=dict(id=124), sport=dict(id=16), season="2026", team=dict(id=team), stat=stat)
        if gid:
            row.update(game=dict(gamePk=gid), date=game()["day"], gameType="R")
        return row

    def block(group, kind, rows):
        return dict(group=dict(displayName=group), type=dict(displayName=kind), splits=rows)

    def get(path, **kw):
        if path == "people":
            if unavailable:
                raise OSError("Credit check unavailable")
            blocks = [block(role, "season", [split(dict(gamesPlayed=count))]),
                      block(role, "gameLog", [split(dict(gamesPlayed=c, gamesPitched=c,
                                                         battersFaced=0, inningsPitched="0.0"), gid)
                                              for gid, c in entries])]
            if extras:
                blocks.extend([block("pitching", "gameLog", [
                    split(dict(gamesPlayed=1, gamesPitched=1), gid, team) for gid, team in extras]),
                    block("fielding", "gameLog", [
                        dict(split(dict(gamesPlayed=1), gid, team), position=dict(abbreviation="P"))
                        for gid, team in extras])])
            return dict(people=[dict(id=11, stats=blocks)])
        if path == "game/2/boxscore":
            pitching = dict(gamesPlayed=0, gamesPitched=0, battersFaced=0, inningsPitched="0.0", runs=0)
            return dict(teams=dict(home=dict(team=dict(id=3), players=dict(ID11=dict(stats=dict(pitching=pitching))))))
        assert path == "game/2/playByPlay"
        return dict(allPlays=[dict(about=dict(isComplete=False), matchup=dict(pitcher=dict(id=11)),
                                   playEvents=[dict(details=dict(eventType="pickoff" if action else "mound_visit"))])])
    return get


def test_only_uncredited_blank_outing_excluded_and_proof_rechecked(fake):
    path, season, records = fake
    key = (11, "P", "FCL")
    season.clear()
    season[key] = dict(games=1, out=0, bf=0)
    records[key] = {i: dict(day=game()["day"], id=i, level="FCL", team=3, out=0, bf=0) for i in (1, 2)}

    def run(**kwargs):
        return logs.refresh(path, DAY, 2026, credit_source("pitching", 1, [(1, 1), (2, 0)], **kwargs))

    assert run()["uncredited_pitching"] == 1
    assert [g["id"] for g in read(path)[key][0]] == [1]
    assert not run().get("revised")
    with pytest.raises(OSError):
        run(unavailable=True)
    assert read(path)[key][1] == []
    assert run(action=True)["retained"] == 1
    assert "last verified" in read(path)[key][1][0]
    assert [g["id"] for g in read(path)[key][0]] == [1]
    assert run()["fetched"] == 1
    assert not read(path)[key][1]
    with sqlite3.connect(path / "history.sqlite3") as db:
        assert len(logs.load_rows(db, 2026)[key][2]["games"]) == 2
        assert db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0] == 1

    # If MLB subsequently removes the placeholder, stop showing the note.
    del records[key][2]
    assert refresh(path, force=True)["revised"] == 1
    assert next(logs.comparison_rows(path, 2026, include_context=True))[3] == ""
    assert [g["id"] for g in read(path)[key][0]] == [1]


@pytest.mark.parametrize("extra,ok", [([(2, 3)], True), ([(2, 4)], False), ([(1, 3)], False)])
def test_pitching_only_credit_must_match_team_and_be_a_distinct_game(fake, extra, ok):
    path, season, _ = fake
    season[KEY]["games"] = 2
    src = credit_source("hitting", 2, [(1, 1)], extras=extra)
    result = logs.refresh(path, DAY, 2026, src)
    assert result["count_explained"] == int(ok)
    assert result["count_warnings"] == int(not ok)
    _, games, flags, context = next(logs.comparison_rows(path, 2026, include_context=True))
    assert games == [game()]
    assert bool(flags) != ok
    assert ("pitching only" in context) == ok


def test_private_daily_export_is_season_specific_and_replaces_stale_counts(fake):
    import gzip

    path, season, _ = fake
    season[KEY]["games"] = 2
    src = credit_source("hitting", 2, [(1, 1)], extras=[(2, 3)])
    context = path / "season.json"
    context.write_text(json.dumps(dict(season=2026)))
    roster = [dict(key="11HR", flags=["obsolete"], n=7, levels=["DSL"])]
    (path / "comparison-roster-2026.json").write_text(json.dumps(roster))
    dest = path / "comparison-2026.json.gz"
    for games in (2, 1):
        season[KEY]["games"] = games
        daily.private_history(DAY, path, context_path=context, milb_path=path / "missing", get=src)
        export = json.loads(gzip.decompress(dest.read_bytes()))
        p = export["index"][0]
        assert p["n"] == len(export["games"]["11HR"]) == 1
        assert bool(p["counts"]) == (games == 2)
        assert p["levels"] == ["FCL"] and not p["flags"]
