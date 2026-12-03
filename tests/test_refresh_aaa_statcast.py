"""Offline tests for scripts/refresh_aaa_statcast.py (no network)."""
import csv
import io
import json
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import scripts.refresh_aaa_statcast as r


# A tiny synthetic CSV mixing an AAA park (BUF) with two FSL Single-A parks (DUN, JUP).
_HEADER = ["game_pk", "home_team", "game_date", "pitcher", "batter", "pitch_type",
           "release_speed", "pfx_x", "pfx_z", "release_spin_rate", "release_extension",
           "spin_axis", "arm_angle", "plate_x", "plate_z", "sz_top", "sz_bot",
           "description", "type", "events", "bb_type", "launch_speed", "launch_angle",
           "bat_speed", "swing_length"]


def _row(**kw):
    base = {h: "" for h in _HEADER}
    base["game_date"] = "2026-07-10"
    base.update(kw)
    return base


def _csv(rows):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=_HEADER)
    w.writeheader()
    for row in rows:
        w.writerow(row)
    return buf.getvalue()


# --- AAA filtering vs FSL --------------------------------------------------
def test_fetch_day_rows_filters_fsl(monkeypatch):
    rows = [
        _row(game_pk="100", home_team="BUF", pitcher="1", batter="2"),   # AAA
        _row(game_pk="200", home_team="DUN", pitcher="3", batter="4"),   # FSL A
        _row(game_pk="300", home_team="JUP", pitcher="5", batter="6"),   # FSL A
        _row(game_pk="101", home_team="BUF", pitcher="7", batter="8"),   # AAA
    ]
    monkeypatch.setattr(r, "_read_with_retry", lambda url, attempts=3: _csv(rows))
    aaa = {"BUF", "CLT", "GWN"}   # DUN/JUP deliberately absent
    kept = r.fetch_day_rows("2026-07-10", aaa)
    assert len(kept) == 2
    assert {row["home_team"] for row in kept} == {"BUF"}


def test_day_chunk_request_is_single_date(monkeypatch):
    captured = {}

    def fake_read(url, attempts=3):
        captured["url"] = url
        return _csv([_row(game_pk="100", home_team="BUF", pitcher="1", batter="2")])

    monkeypatch.setattr(r, "_read_with_retry", fake_read)
    r.fetch_day_rows("2026-07-10", {"BUF"})
    url = captured["url"]
    # One game-date per request: gt == lt == the same day (the 25k-row-cap rule).
    assert "game_date_gt=2026-07-10" in url
    assert "game_date_lt=2026-07-10" in url
    assert "player_type=pitcher" in url



def _dated_csv(day, *, pk="100", team="BUF"):
    return _csv([_row(game_pk=pk, home_team=team, game_date=day, batter="1", pitcher="2")])


@pytest.mark.parametrize("bad_day", [
    "<html>Maintenance</html>", "", "unrelated,header\n1,2\n",
    "game_pk,home_team,game_date\n100,BUF,2026-07-11\n",
    _dated_csv("2026-07-10", team="DUN"),
    _dated_csv("2026-07-11", pk=""), _dated_csv("2026-07-11", pk="0"),
    _dated_csv("2026-07-11", pk="unknown"), _dated_csv("2026-07-11", team=""),
    _csv([]) + "100,BUF,2026-07-11,1\n",
    _dated_csv("2026-07-11").rstrip() + ",unexpected\n",
    _csv([]) + '100,"unfinished quote\n',
    _dated_csv("2026-07-11").replace("game_pk,", "home_team,", 1),
])
def test_rejected_day_keeps_only_last_verified_checkpoint(monkeypatch, tmp_path, bad_day):
    # Exercise the normal incremental entry point and the actual CSV reader + cache writer.
    cache_file = tmp_path / "cache.json"
    marker = tmp_path / "ready"
    marker.touch()
    write = r.flush_cache
    read = r.load_cache
    write({"games": {}, "checked_through": "2026-07-09"}, cache_file)
    monkeypatch.setattr(r, "load_cache", lambda: read(cache_file))
    monkeypatch.setattr(r, "flush_cache", lambda c: write(c, cache_file))
    monkeypatch.setattr(r, "READY_MARKER_PATH", marker)
    monkeypatch.setattr(r.time, "sleep", lambda _: None)
    requests = []

    def reply(url):
        if url.startswith("https://statsapi.mlb.com/api/v1/teams?"):
            return '{"teams":[{"abbreviation":"BUF"}]}'
        requests.append(url)
        if "game_date_gt=2026-07-10&" in url:
            return _dated_csv("2026-07-10")
        if "game_date_gt=2026-07-11&" in url:
            return bad_day
        raise AssertionError("looked beyond the first bad response")

    monkeypatch.setattr(r, "_read_with_retry", reply)
    assert r.main(["--season", "2026", "--through", "2026-07-12"]) == 0
    cache = read(cache_file)
    assert cache["checked_through"] == "2026-07-10"
    assert set(cache["games"]) == {"100"}
    assert len(requests) == 2
    assert r.incremental_dates(cache, 2026, through=date(2026, 7, 12)) == ["2026-07-11", "2026-07-12"]


def test_day_reaching_source_cap_fails_before_level_filter(monkeypatch):
    day = "2026-07-10"
    body = _csv([]) + _dated_csv(day, team="DUN").splitlines(keepends=True)[1] * 25_000
    monkeypatch.setattr(r, "_read_with_retry", lambda url: body)
    with pytest.raises(ValueError, match="25,?000|row cap"):
        r.fetch_day_rows(day, {"BUF"})


def _schedule(day, statuses):
    games = [{"gamePk": i, "officialDate": day, "gameDate": "2026-07-11T01:00:00Z",
              "status": {"detailedState": status}} for i, status in enumerate(statuses, start=100)]
    return {"totalGames": len(games), "dates": [{"date": day, "games": games}] if games else []}


@pytest.mark.parametrize("change", ["duplicate game", "wrong sport", "contradictory count"])
def test_inconsistent_schedule_cannot_certify_a_date(monkeypatch, change):
    day = "2026-07-10"
    schedule = _schedule(day, ["Cancelled", "Postponed"])
    scheduled_day = schedule["dates"][0]
    if change == "duplicate game":
        scheduled_day["games"][1]["gamePk"] = 100
    elif change == "wrong sport":
        scheduled_day["games"][1]["sport"] = {"id": 12}
    else:
        scheduled_day["totalGames"] = 3

    def reply(url):
        if "statcast-search-minors" in url:
            return _csv([])
        if "/schedule?" in url:
            return json.dumps(schedule)
        pk = int(url.split("/game/")[1].split("/")[0])
        return json.dumps(_unplayed_game(pk, day, "Postponed"))

    monkeypatch.setattr(r, "_read_with_retry", reply)
    with pytest.raises(ValueError):
        r.fetch_day_rows(day, {"BUF"})


@pytest.mark.parametrize("body", [_csv([]), _dated_csv("2026-07-10", team="DUN")])
@pytest.mark.parametrize("status", [[], ["Postponed", "Cancelled"]])
def test_confirmed_empty_aaa_date_advances_coverage(monkeypatch, body, status):
    day = "2026-07-10"
    urls = []

    def reply(url):
        urls.append(url)
        if "statcast-search-minors" in url:
            return body
        if "/schedule?" in url:
            return json.dumps(_schedule(day, status))
        pk = int(url.split("/game/")[1].split("/")[0])
        return json.dumps(_unplayed_game(pk, day, status[pk - 100]))

    monkeypatch.setattr(r, "_read_with_retry", reply)
    monkeypatch.setattr(r.time, "sleep", lambda _: None)
    cache = {"games": {}, "checked_through": "2026-07-09"}
    assert r.gather_days([day], 2026, cache, {"BUF"}, advance_coverage=True)["days_empty"] == 1
    assert cache == {"games": {}, "checked_through": day}
    assert len(urls) == 2 + len(status)
    assert "/schedule?" in urls[1] and "sportId=11" in urls[1] and day in urls[1]


@pytest.mark.parametrize("schedule", [
    None, {}, {"dates": []}, {"totalGames": False, "dates": []},
    {"totalGames": 1, "dates": []}, {"totalGames": 0, "dates": [{}]},
    {"totalGames": 1, "dates": [{"date": "2026-07-10", "games": [{}]}]},
    _schedule("2026-07-11", ["Postponed"]), _schedule("2026-07-10", ["Final"]),
    _schedule("2026-07-10", ["In Progress"]), _schedule("2026-07-10", ["Scheduled"]),
    _schedule("2026-07-10", ["Suspended"]),
])
def test_header_only_cannot_certify_coverage_without_complete_no_game_receipt(monkeypatch, schedule):
    def reply(url):
        return _csv([]) if "statcast-search-minors" in url else json.dumps(schedule)

    monkeypatch.setattr(r, "_read_with_retry", reply)
    cache = {"games": {}, "checked_through": "2026-07-09"}
    with pytest.raises(ValueError):
        r.gather_days(["2026-07-10"], 2026, cache, {"BUF"}, advance_coverage=True)
    assert cache == {"games": {}, "checked_through": "2026-07-09"}


def _unplayed_game(pk, day, status):
    return {
        "gamePk": pk, "gameData": {"datetime": {"officialDate": day}, "status": {"detailedState": status}},
        "liveData": {"plays": {"allPlays": [], "currentPlay": {}}},
    }


@pytest.mark.parametrize("overrides", [
    {"gamePk": 123}, {"gameData": {"datetime": {"officialDate": "2026-07-09"}}},
    {"liveData": {}}, {"liveData": {"plays": {"allPlays": [{}]}}},
    {"liveData": {"plays": {"allPlays": [], "currentPlay": {"playEvents": [{"isPitch": True}]}}}},
])
def test_postponed_game_needs_identified_feed_with_explicit_no_plays(monkeypatch, overrides):
    day = "2026-07-10"
    schedule = _schedule(day, ["Postponed"])
    game = dict(_unplayed_game(100, day, "Postponed"), **overrides)
    replies = iter([_csv([]), json.dumps(schedule), json.dumps(game)])
    monkeypatch.setattr(r, "_read_with_retry", lambda url: next(replies))
    with pytest.raises(ValueError):
        r.fetch_day_rows(day, {"BUF"})


def test_no_aaa_pitches_with_unavailable_schedule_preserves_coverage(monkeypatch):
    day = "2026-07-10"
    cache = {"games": {}, "checked_through": "2026-07-09"}

    def reply(url):
        if "statcast-search-minors" in url:
            return _csv([])
        raise OSError("schedule unavailable")

    monkeypatch.setattr(r, "_read_with_retry", reply)
    with pytest.raises(OSError):
        r.gather_days([day], 2026, cache, {"BUF"}, advance_coverage=True)
    assert cache == {"games": {}, "checked_through": "2026-07-09"}


def test_valid_rows_accept_extra_columns_and_bom_without_a_schedule_lookup(monkeypatch):
    body = "\ufeff" + _dated_csv("2026-07-10")
    urls = []

    def reply(url):
        urls.append(url)
        return body

    monkeypatch.setattr(r, "_read_with_retry", reply)
    assert [row["game_pk"] for row in r.fetch_day_rows("2026-07-10", {"BUF"})] == ["100"]
    assert len(urls) == 1


# --- compact slice ---------------------------------------------------------
def test_compact_pitch_types_and_drops():
    row = _row(pitcher="803349", batter="699024", pitch_type="FF",
               release_speed="95.2", pfx_z="1.41", bb_type="ground_ball",
               launch_speed="", bat_speed="72.0", swing_length="6.9")
    c = r._compact_pitch(row)
    assert c["pitcher"] == "803349"          # id kept as str
    assert c["release_speed"] == 95.2        # numeric coerced
    assert c["launch_speed"] is None         # blank -> None
    assert c["bb_type"] == "ground_ball"
    # MLB-only fields are never carried in the compact slice.
    assert "bat_speed" not in c
    assert "swing_length" not in c


def test_rows_to_games_groups_by_game_pk():
    rows = [
        _row(game_pk="100", home_team="BUF", game_date="2026-07-10", pitcher="1"),
        _row(game_pk="100", home_team="BUF", game_date="2026-07-10", pitcher="1"),
        _row(game_pk="101", home_team="CLT", game_date="2026-07-10", pitcher="2"),
    ]
    games = r.rows_to_games(rows)
    assert set(games) == {"100", "101"}
    assert len(games["100"]["pitches"]) == 2
    assert games["101"]["home_team"] == "CLT"


# --- cache immutability -----------------------------------------------------
def test_cached_game_pk_not_refetched(monkeypatch):
    # Cache already has game 100. A fetch returning games 100 (changed) + 101 must
    # NOT overwrite 100 and must add 101.
    cache = {"games": {"100": {"home_team": "BUF", "game_date": "2026-07-10",
                               "season": 2026, "pitches": [{"pitcher": "orig"}]}}}
    day_rows = [
        _row(game_pk="100", home_team="BUF", game_date="2026-07-10", pitcher="CHANGED"),
        _row(game_pk="101", home_team="CLT", game_date="2026-07-10", pitcher="new"),
    ]
    monkeypatch.setattr(r, "fetch_day_rows", lambda day, abbrevs: day_rows)
    monkeypatch.setattr(r, "flush_cache", lambda *a, **k: None)
    stats = r.gather_days(["2026-07-10"], 2026, cache, {"BUF", "CLT"})
    assert stats["new_games"] == 1
    assert stats["skipped_games"] == 1
    # Original slice preserved (immutable finished game).
    assert cache["games"]["100"]["pitches"] == [{"pitcher": "orig"}]
    assert "101" in cache["games"]


# --- date planning ----------------------------------------------------------
def test_incremental_dates_after_cache_max():
    cache = {"games": {
        "1": {"game_date": "2026-07-09"},
        "2": {"game_date": "2026-07-11"},
    }}
    days = r.incremental_dates(cache, 2026, through=date(2026, 7, 13))
    assert days == ["2026-07-12", "2026-07-13"]   # strictly after the max (07-11)


def test_incremental_dates_empty_cache_is_empty():
    # Cold cache -> no dates (caller no-ops rather than backfilling in the daily job).
    assert r.incremental_dates({"games": {}}, 2026, through=date(2026, 7, 13)) == []


def test_cache_max_date():
    cache = {"games": {"1": {"game_date": "2026-05-01"}, "2": {"game_date": "2026-07-04"}}}
    assert r.cache_max_date(cache) == "2026-07-04"
    assert r.cache_max_date({"games": {}}) is None


def test_season_dates_bounds():
    days = r.season_dates(2026, through=date(2026, 3, 22))
    assert days[0] == "2026-03-20"        # season-start anchor
    assert days[-1] == "2026-03-22"


# --- load_cache fail-soft ---------------------------------------------------
def test_load_cache_missing(tmp_path):
    assert r.load_cache(tmp_path / "nope.json") == {"games": {}}


def test_load_cache_malformed(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text("{ not json", encoding="utf-8")
    assert r.load_cache(p) == {"games": {}}


def test_load_cache_wrong_shape(tmp_path):
    p = tmp_path / "list.json"
    p.write_text(json.dumps([1, 2, 3]), encoding="utf-8")
    assert r.load_cache(p) == {"games": {}}


# --- readiness-marker guard (mirrors test_build_pitch_discipline's guard tests) ---
def test_incremental_without_ready_marker_keeps_prior_artifact(tmp_path, monkeypatch, capsys):
    # Readiness guard: a missing marker means the cache is absent or a partial
    # bootstrap checkpoint; an incremental run must keep the prior artifact
    # (exit 0, no network, no cache write) rather than let downstream build a
    # deceptively fresh artifact from incomplete data.
    monkeypatch.setattr(r, "READY_MARKER_PATH", tmp_path / ".ready-missing")
    monkeypatch.setattr(r, "load_cache", lambda *a, **k: {"games": {"1": {"game_date": "2026-07-10"}}})

    def _boom(*a, **k):  # any network or cache-write attempt is a guard failure
        raise AssertionError("guard must prevent any fetch/write without marker")

    monkeypatch.setattr(r, "fetch_aaa_abbreviations", _boom)
    monkeypatch.setattr(r, "gather_days", _boom)
    monkeypatch.setattr(r, "flush_cache", _boom)

    assert r.main([]) == 0
    out = capsys.readouterr().out
    assert "not marked ready" in out
    assert "keeping prior artifact" in out


def test_incremental_with_ready_marker_proceeds(tmp_path, monkeypatch):
    marker = tmp_path / ".ready"
    marker.write_text("", encoding="utf-8")
    monkeypatch.setattr(r, "READY_MARKER_PATH", marker)
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    monkeypatch.setattr(
        r, "load_cache", lambda *a, **k: {"games": {"1": {"game_date": yesterday}}}
    )
    monkeypatch.setattr(r, "fetch_aaa_abbreviations", lambda season: {"BUF"})
    monkeypatch.setattr(r, "flush_cache", lambda *a, **k: None)

    calls = {}

    def _gather(*a, **k):
        calls["gather"] = True
        raise RuntimeError("stop after reaching the fetch stage")

    monkeypatch.setattr(r, "gather_days", _gather)

    # The incremental error backstop keeps the prior artifact and exits 0 —
    # what matters here is the guard let execution REACH the fetch stage.
    assert r.main([]) == 0
    assert calls.get("gather") is True


def test_incremental_over_budget_catches_up_oldest_first(tmp_path, monkeypatch):
    # A gap past the budget used to abort with no fetch, so coverage never moved
    # and a long outage could not recover without a manual backfill.
    marker = tmp_path / ".ready"
    marker.write_text("", encoding="utf-8")
    monkeypatch.setattr(r, "READY_MARKER_PATH", marker)
    budget = r._INCREMENTAL_NEW_DATE_BUDGET
    covered = date.today() - timedelta(days=budget + 5)
    monkeypatch.setattr(
        r, "load_cache",
        lambda *a, **k: {"games": {}, "checked_through": covered.isoformat()},
    )
    monkeypatch.setattr(r, "fetch_aaa_abbreviations", lambda season: {"BUF"})
    monkeypatch.setattr(r, "flush_cache", lambda *a, **k: None)

    seen = {}

    def _gather(days, *a, **k):
        seen["days"] = days
        return {
            "days_fetched": len(days), "days_empty": 0, "new_games": 0,
            "skipped_games": 0, "pitches_added": 0, "cached_total": 0,
        }

    monkeypatch.setattr(r, "gather_days", _gather)

    assert r.main([]) == 0
    assert len(seen["days"]) == budget
    assert seen["days"][0] == (covered + timedelta(days=1)).isoformat()
    assert seen["days"] == sorted(seen["days"])


def test_backfill_ignores_ready_marker(tmp_path, monkeypatch):
    # --backfill is the bootstrap's own entry point: it must run WITHOUT the
    # marker (it is what creates the conditions for the marker to be written).
    monkeypatch.setattr(r, "READY_MARKER_PATH", tmp_path / ".ready-missing")
    monkeypatch.setattr(r, "load_cache", lambda *a, **k: {"games": {}})
    monkeypatch.setattr(r, "fetch_aaa_abbreviations", lambda season: {"BUF"})
    monkeypatch.setattr(r, "flush_cache", lambda *a, **k: None)

    calls = {}

    def _gather(days, season, cache, abbrevs, **k):
        calls["days"] = days
        return {"days_fetched": 0, "days_empty": 0, "new_games": 0,
                "skipped_games": 0, "pitches_added": 0, "cached_total": 0}

    monkeypatch.setattr(r, "gather_days", _gather)
    assert r.main(["--backfill", "--through", "2026-03-22", "--season", "2026"]) == 0
    assert calls["days"] == ["2026-03-20", "2026-03-21", "2026-03-22"]


def test_fetch_aaa_abbreviations_parses(monkeypatch):
    payload = {"teams": [
        {"abbreviation": "BUF"}, {"abbreviation": "CLT"}, {"abbreviation": ""},
        {"abbreviation": None},
    ]}
    monkeypatch.setattr(r, "_read_with_retry", lambda url, attempts=3: json.dumps(payload))
    abbrevs = r.fetch_aaa_abbreviations(2026)
    assert abbrevs == {"BUF", "CLT"}


# ---------------------------------------------------------------------------
# checked_through coverage tracking (freshness-bypass fix, 2026-07-30 review)
# ---------------------------------------------------------------------------
def _fake_day_rows(day, abbrevs):
    return [{
        "game_pk": f"pk-{day}", "game_date": day, "home_team": "LHV",
        "batter": "1", "pitcher": "2", "description": "foul",
        "plate_x": "0.1", "plate_z": "2.5", "sz_top": "3.4", "sz_bot": "1.6",
    }]


def test_gather_days_advances_checked_through_per_completed_day(monkeypatch):
    monkeypatch.setattr(r, "fetch_day_rows", _fake_day_rows)
    monkeypatch.setattr(r.time, "sleep", lambda *_: None)
    cache = {"games": {}}
    r.gather_days(["2026-07-01", "2026-07-02"], 2026, cache, {"LHV"},
                  advance_coverage=True)
    assert cache["checked_through"] == "2026-07-02"


def test_gather_days_empty_day_still_counts_as_checked(monkeypatch):
    monkeypatch.setattr(r, "fetch_day_rows", lambda d, a: [])
    monkeypatch.setattr(r.time, "sleep", lambda *_: None)
    cache = {"games": {}}
    r.gather_days(["2026-07-01"], 2026, cache, {"LHV"}, advance_coverage=True)
    assert cache["checked_through"] == "2026-07-01"


def test_gather_days_stops_coverage_at_first_failed_day(monkeypatch):
    def _flaky(day, abbrevs):
        if day == "2026-07-02":
            raise RuntimeError("savant 500")
        return _fake_day_rows(day, abbrevs)

    monkeypatch.setattr(r, "fetch_day_rows", _flaky)
    monkeypatch.setattr(r.time, "sleep", lambda *_: None)
    cache = {"games": {}}
    try:
        r.gather_days(["2026-07-01", "2026-07-02", "2026-07-03"], 2026, cache,
                      {"LHV"}, advance_coverage=True)
    except RuntimeError:
        pass
    # Gap safety: coverage must not jump past the failed day.
    assert cache["checked_through"] == "2026-07-01"


def test_gather_days_dev_date_mode_never_advances_coverage(monkeypatch):
    monkeypatch.setattr(r, "fetch_day_rows", _fake_day_rows)
    monkeypatch.setattr(r.time, "sleep", lambda *_: None)
    cache = {"games": {}, "checked_through": "2026-07-01"}
    r.gather_days(["2026-07-20"], 2026, cache, {"LHV"}, advance_coverage=False)
    assert cache["checked_through"] == "2026-07-01"


def test_incremental_dates_resume_from_checked_through():
    cache = {
        "games": {"pk": {"game_date": "2026-07-10"}},
        "checked_through": "2026-07-05",
    }
    days = r.incremental_dates(cache, 2026, through=date(2026, 7, 8))
    # Resumes from coverage (07-05), not the max cached game date (07-10):
    # a failed day after a cached later game must be re-checked.
    assert days == ["2026-07-06", "2026-07-07", "2026-07-08"]
