import json

import pytest

from scripts import refresh_milb_season_stats as refresh


def _hitter_split():
    return {
        "season": "2026",
        "stat": {
            "age": 20,
            "gamesPlayed": 50,
            "runs": 44,
            "doubles": 14,
            "triples": 1,
            "homeRuns": 12,
            "strikeOuts": 32,
            "baseOnBalls": 18,
            "hits": 61,
            "avg": ".318",
            "atBats": 192,
            "obp": ".397",
            "slg": ".579",
            "ops": ".976",
            "stolenBases": 8,
            "plateAppearances": 224,
            "rbi": 48,
            "sacFlies": 2,
            "babip": ".349",
        },
        "team": {"id": 506, "name": "Portland Sea Dogs"},
        "player": {"id": 800001, "fullName": "Franklin Arias"},
        "sport": {"id": 12, "abbreviation": "AA"},
        "position": {"abbreviation": "SS"},
    }


def _pitcher_split():
    return {
        "season": "2026",
        "stat": {
            "age": 22,
            "gamesPlayed": 12,
            "gamesStarted": 11,
            "runs": 29,
            "homeRuns": 6,
            "strikeOuts": 77,
            "baseOnBalls": 36,
            "hits": 52,
            "era": "4.67",
            "inningsPitched": "52.0",
            "wins": 3,
            "losses": 4,
            "earnedRuns": 27,
            "whip": "1.40",
            "battersFaced": 226,
            "gamesPitched": 12,
            "strikeoutsPer9Inn": "13.33",
            "walksPer9Inn": "6.23",
            "numberOfPitches": 913,
            "strikes": 601,
        },
        "team": {"id": 494, "name": "Charlotte Knights"},
        "player": {"id": 800002, "fullName": "Hagen Smith"},
        "sport": {"id": 11, "abbreviation": "AAA"},
        "position": {"abbreviation": "P"},
    }


def test_verified_counts_stay_on_the_observed_pitching_line_and_outside_grading():
    from prospects.raw_input_builder import _sanitize_current_row
    from scripts.refresh_milb_card_history import _slim_row

    split = _pitcher_split()
    split["stat"]["homeRuns"] = 0
    row = refresh._pitcher_row(split, 11, "2026-12-10")
    expected = {"batters_faced": 226, "strikeouts": 77, "walks": 36, "hits": 52,
                "home_runs": 0, "games_played": 12}
    assert row["verified_pitcher_counts"] == expected
    history = _slim_row(row, 2026)
    assert history["verified_pitcher_counts"] == expected
    for source, artifact, kind in [(row, "milb_season_stats", "current_season"),
                                   (history, "milb_card_history", "latest_milb_history")]:
        without = {k: v for k, v in source.items() if k != "verified_pitcher_counts"}
        inputs = ("pitcher", {}, 2026, "2026-12-10", artifact, kind)
        assert _sanitize_current_row(source, *inputs) == _sanitize_current_row(without, *inputs)
    assert "verified_pitcher_counts" not in _slim_row({**row, "role": "hitter"}, 2026)
    assert "verified_pitcher_counts" not in _slim_row({**row, "verified_pitcher_counts": {"hits": 0}}, 2026)


@pytest.mark.parametrize("bad_value", [None, -1, True, 4.5, "0"])
def test_missing_or_invalid_source_count_cannot_be_reconstructed_from_normalized_values(bad_value):
    from scripts.refresh_milb_card_history import _slim_row

    split = _pitcher_split()
    if bad_value is None:
        del split["stat"]["gamesPlayed"]
    else:
        split["stat"]["gamesPlayed"] = bad_value
    row = refresh._pitcher_row(split, 11, "2026-12-10")
    assert "verified_pitcher_counts" not in row
    assert "verified_pitcher_counts" not in _slim_row(row, 2026)


def test_card_history_keeps_verified_counts_on_their_original_stint():
    from scripts.refresh_milb_card_history import build_card_history

    aaa_split = _pitcher_split()
    aa_split = _pitcher_split()
    aa_split["team"] = {"id": 247, "name": "Birmingham Barons"}
    aa_split["sport"] = {"id": 12, "abbreviation": "AA"}
    del aa_split["stat"]["homeRuns"]
    aaa_split["stat"]["homeRuns"] = 0
    aaa = refresh._pitcher_row(aaa_split, 11, "2026-12-11")
    aa = refresh._pitcher_row(aa_split, 12, "2026-12-11")
    universe = {"players": [{"name": aaa_split["player"]["fullName"]}]}
    history = build_card_history([{"season": 2026, "pitchers": [aa, aaa]}], universe)
    first, second = history["players"][aaa["normalized_name"]]
    assert (first["level"], first["team"]) == ("AAA", "Charlotte Knights")
    assert (second["level"], second["team"]) == ("AA", "Birmingham Barons")
    assert first["verified_pitcher_counts"]["home_runs"] == 0
    assert "verified_pitcher_counts" not in second


def test_build_milb_season_stats_converts_official_rows(monkeypatch):
    def fake_fetch(group, sport_id, season):
        if group == "hitting" and sport_id == 12:
            return [_hitter_split()]
        if group == "pitching" and sport_id == 11:
            return [_pitcher_split()]
        return []

    monkeypatch.setattr(refresh, "_fetch_splits", fake_fetch)

    payload = refresh.build_milb_season_stats(
        season=2026,
        fetched_date="2026-06-15",
    )

    assert payload["season"] == 2026
    assert payload["fetched_date"] == "2026-06-15"

    hitter = payload["hitters"][0]
    assert hitter["mlbam_id"] == 800001
    assert hitter["normalized_name"] == "franklin arias"
    assert hitter["level"] == "AA"
    assert hitter["sport_id"] == 12
    assert hitter["sample_fetched_date"] == "2026-06-15"
    assert hitter["plate_appearances"] == 224
    assert hitter["iso"] == 0.261
    assert hitter["k_pct"] == 14.3
    assert hitter["bb_pct"] == 8.0

    pitcher = payload["pitchers"][0]
    assert pitcher["mlbam_id"] == 800002
    assert pitcher["level"] == "AAA"
    assert pitcher["sample_fetched_date"] == "2026-06-15"
    assert pitcher["innings_pitched"] == 52.0
    assert pitcher["k_per_9"] == 13.33
    assert pitcher["bb_per_9"] == 6.23
    assert pitcher["k_bb_pct"] == 18.1
    assert pitcher["is_starter"] is True
    assert pitcher["pitches"] == 913
    assert pitcher["strikes"] == 601


def test_pitcher_pitch_counts_absent_when_api_omits_them(monkeypatch):
    def fake_fetch(group, sport_id, season):
        if group == "pitching" and sport_id == 11:
            split = _pitcher_split()
            split["stat"].pop("numberOfPitches")
            split["stat"].pop("strikes")
            return [split]
        return []

    monkeypatch.setattr(refresh, "_fetch_splits", fake_fetch)

    payload = refresh.build_milb_season_stats(season=2026, fetched_date="2026-06-15")
    pitcher = payload["pitchers"][0]
    # Never zero-fill a missing count: absent upstream stays explicitly None.
    assert pitcher["pitches"] is None
    assert pitcher["strikes"] is None


def test_write_refuses_tiny_refresh_against_existing_file(tmp_path):
    path = tmp_path / "milb_season_stats.json"
    existing = {
        "hitters": [{"mlbam_id": i} for i in range(800)],
        "pitchers": [{"mlbam_id": 1000 + i} for i in range(800)],
    }
    path.write_text(json.dumps(existing), encoding="utf-8")

    with pytest.raises(ValueError, match="refusing to write tiny MiLB stats refresh"):
        refresh.write_milb_season_stats({"hitters": [], "pitchers": []}, path)

    assert json.loads(path.read_text(encoding="utf-8")) == existing


def test_write_allows_tiny_refresh_when_skip_flag_set(tmp_path, monkeypatch):
    path = tmp_path / "milb_season_stats.json"
    existing = {
        "hitters": [{"mlbam_id": i} for i in range(800)],
        "pitchers": [{"mlbam_id": 1000 + i} for i in range(800)],
    }
    path.write_text(json.dumps(existing), encoding="utf-8")

    monkeypatch.setenv("VALUCAST_SKIP_MILB_TINY_GUARD", "1")
    tiny = {"hitters": [{"mlbam_id": 42}], "pitchers": []}
    refresh.write_milb_season_stats(tiny, path)

    assert json.loads(path.read_text(encoding="utf-8")) == tiny


def test_window_refresh_may_write_empty_but_not_partial(tmp_path):
    # Offseason reality (Oct 2026 outage): the 30-day byDateRange window has no
    # games, so zero rows is a true state, not a failed fetch — and raising on
    # it killed every daily refresh for eight days. A PARTIAL window fetch
    # (some rows, below floor) must still be refused even with the flag.
    path = tmp_path / "milb_recent_stats.json"
    existing = {
        "hitters": [{"mlbam_id": i} for i in range(400)],
        "pitchers": [{"mlbam_id": 1000 + i} for i in range(400)],
    }
    path.write_text(json.dumps(existing), encoding="utf-8")

    partial = {"hitters": [{"mlbam_id": 42}], "pitchers": []}
    with pytest.raises(ValueError, match="refusing to write tiny MiLB stats refresh"):
        refresh.write_milb_season_stats(partial, path, empty_window_ok=True)
    assert json.loads(path.read_text(encoding="utf-8")) == existing

    empty = {"hitters": [], "pitchers": []}
    refresh.write_milb_season_stats(empty, path, empty_window_ok=True)
    assert json.loads(path.read_text(encoding="utf-8")) == empty


def test_season_refresh_still_refuses_empty_write(tmp_path):
    # The season-aggregate file never legitimately shrinks to zero mid-cycle;
    # only the explicit env escape may bypass its guard.
    path = tmp_path / "milb_season_stats.json"
    existing = {
        "hitters": [{"mlbam_id": i} for i in range(400)],
        "pitchers": [{"mlbam_id": 1000 + i} for i in range(400)],
    }
    path.write_text(json.dumps(existing), encoding="utf-8")

    with pytest.raises(ValueError, match="refusing to write tiny MiLB stats refresh"):
        refresh.write_milb_season_stats({"hitters": [], "pitchers": []}, path)
    assert json.loads(path.read_text(encoding="utf-8")) == existing
