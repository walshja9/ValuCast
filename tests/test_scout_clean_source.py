"""Building the season-line files the stint loader reads, from the saved pulls and the birth-date register."""
import csv
import json

import pytest

from prospects.scout_clean.source import build_source
from prospects.scout_clean.stints import load_stints


def raw_row(player_id, clubs=1, league="TEX", position="CF", **stat):
    base = dict(age=22, plateAppearances=400, atBats=350, runs=50, hits=95, doubles=20, triples=3, homeRuns=12,
                rbi=50, stolenBases=10, caughtStealing=4, baseOnBalls=40, strikeOuts=90, hitByPitch=5,
                sacFlies=4, sacBunts=1, gamesPlayed=100)
    stat = {k: v for k, v in {**base, **stat}.items() if v is not None}
    return {"season": "2026", "sport": {"id": 12}, "player": {"id": player_id}, "league": {"name": league},
            "team": {"id": 500 + player_id}, "numTeams": clubs, "position": {"abbreviation": position}, "stat": stat}


def legacy_row(player_id, level, league, year=2026):
    return dict(playerID=player_id, yearID=year, level=level, league=league, age=18, position="SS",
                plateAppearances=200, atBats=180, runs=20, hits=50, doubles=8, triples=1, homeRuns=2, rbi=20,
                stolenBases=5, caughtStealing=2, baseOnBalls=15, strikeOuts=40, hitByPitch=2, sacFlies=2,
                sacBunts=1, gamesPlayed=50)


def write_csv(path, rows):
    with path.open("w", newline="", encoding="utf8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def build(tmp_path):
    raw, legacy, register, out = (tmp_path / name for name in ("raw", "legacy", "register", "out"))
    for folder in (raw, legacy, register):
        folder.mkdir()
    (raw / "2026_12_hitting.json").write_text(json.dumps([
        raw_row(1), raw_row(2, clubs=2), raw_row(3, strikeOuts=None)]))
    (raw / "2026_12_pitching.json").write_text("[]")
    write_csv(legacy / "hitting.csv", [legacy_row(1, "AA", "TEX"), legacy_row(4, "R", "DSL"),
                                       legacy_row(5, "R", "DSL", year=2004), legacy_row(6, "AA", "TEX")])
    write_csv(legacy / "pitching.csv", [dict(playerID=9, yearID=2004, level="R", league="DSL", age=18,
                                             position="P", outs=0, battersFaced=0, wins=0, losses=0, saves=0,
                                             holds=0, strikeOuts=0, baseOnBalls=0, hits=0, homeRuns=0,
                                             earnedRuns=0, runs=0, hitBatsmen=0, gamesPlayed=0, gamesStarted=0)])
    write_csv(register / "people-0.csv", [
        dict(key_mlbam=1, birth_year=2004, birth_month=1, birth_day=9),
        dict(key_mlbam=2, birth_year=2003, birth_month="", birth_day=""),
        dict(key_mlbam="", birth_year=1990, birth_month=1, birth_day=1)])
    summary = build_source(raw, legacy, register, out)
    with (out / "hitting.csv").open(encoding="utf8", newline="") as handle:
        return summary, {int(row["playerID"]): row for row in csv.DictReader(handle)}, out


def test_saved_pull_rows_carry_the_club_count_and_are_marked_verified(tmp_path):
    _, rows, _ = build(tmp_path)
    assert (rows[1]["level"], rows[1]["league"], rows[1]["clubs"], rows[1]["verified"]) == ("AA", "TEX", "1", "1")
    assert rows[2]["clubs"] == "2"


def test_a_count_missing_from_the_pull_stays_blank(tmp_path):
    _, rows, out = build(tmp_path)
    assert rows[3]["strikeOuts"] == ""
    assert [r["reason"] for r in load_stints(out)[1]] == ["missing count strikeOuts"]


def test_the_older_file_fills_only_lines_the_pull_does_not_have_and_is_marked_unverified(tmp_path):
    summary, rows, _ = build(tmp_path)
    assert sorted(rows) == [1, 2, 3, 4, 6]
    assert (rows[4]["level"], rows[4]["clubs"], rows[4]["verified"]) == ("R", "", "0")
    assert rows[1]["plateAppearances"] == "400"


def test_a_pull_that_misses_a_player_does_not_erase_his_line_from_the_older_file(tmp_path):
    summary, rows, _ = build(tmp_path)
    assert (rows[6]["level"], rows[6]["clubs"], rows[6]["verified"]) == ("AA", "", "0")
    assert summary == {"hitting": {"pull": 3, "older file": 2, "older file, inside a pulled season-level": 1},
                       "pitching": {"pull": 0, "older file": 0, "older file, inside a pulled season-level": 0}}


def test_a_pulled_row_filed_under_the_wrong_season_or_level_stops_the_build(tmp_path):
    raw, legacy, register = (tmp_path / name for name in ("raw", "legacy", "register"))
    for folder in (raw, legacy, register):
        folder.mkdir()
    (raw / "2025_12_hitting.json").write_text(json.dumps([raw_row(1)]))
    with pytest.raises(ValueError, match="2025_12_hitting.json"):
        build_source(raw, legacy, register, tmp_path / "out")


def test_a_pulled_one_club_line_without_a_team_stops_the_build(tmp_path):
    """The interim formula names a line's league only for one club with a team on record; this keeps that true."""
    raw, legacy, register = (tmp_path / name for name in ("raw", "legacy", "register"))
    for folder in (raw, legacy, register):
        folder.mkdir()
    traded, alone = raw_row(1, clubs=2), raw_row(2)
    del traded["team"], alone["team"]
    (raw / "2026_12_hitting.json").write_text(json.dumps([traded]))
    write_csv(legacy / "hitting.csv", [legacy_row(9, "AA", "TEX")])
    write_csv(legacy / "pitching.csv", [dict(playerID=9, yearID=2004, level="R", league="DSL", age=18,
                                             position="P", outs=0, battersFaced=0, wins=0, losses=0, saves=0,
                                             holds=0, strikeOuts=0, baseOnBalls=0, hits=0, homeRuns=0,
                                             earnedRuns=0, runs=0, hitBatsmen=0, gamesPlayed=0, gamesStarted=0)])
    build_source(raw, legacy, register, tmp_path / "out")      # two clubs: the league is not named anyway
    (raw / "2026_12_hitting.json").write_text(json.dumps([alone]))
    with pytest.raises(ValueError, match="no team"):
        build_source(raw, legacy, register, tmp_path / "out")


def test_birth_date_is_written_only_when_the_register_has_the_full_date(tmp_path):
    _, rows, _ = build(tmp_path)
    assert (rows[1]["birthDate"], rows[2]["birthDate"], rows[4]["birthDate"]) == ("2004-01-09", "", "")


def test_a_bounded_build_opens_no_later_season_file_and_writes_no_later_line(tmp_path):
    raw, legacy, register, out = (tmp_path / name for name in ("raw", "legacy", "register", "out"))
    for folder in (raw, legacy, register):
        folder.mkdir()
    (raw / "2022_12_hitting.json").write_text(json.dumps([{**raw_row(1), "season": "2022"}]))
    (raw / "2023_12_hitting.json").write_text("this file must not be decoded")
    write_csv(legacy / "hitting.csv", [legacy_row(4, "R", "DSL", year=2022), legacy_row(5, "R", "DSL", year=2023)])
    write_csv(legacy / "pitching.csv", [dict(playerID=9, yearID=2023, level="R", league="DSL", age=18,
                                             position="P", outs=3, battersFaced=4, wins=0, losses=0, saves=0,
                                             holds=0, strikeOuts=1, baseOnBalls=0, hits=1, homeRuns=0,
                                             earnedRuns=0, runs=0, hitBatsmen=0, gamesPlayed=1, gamesStarted=0)])
    summary = build_source(raw, legacy, register, out, through_season=2022)
    with (out / "hitting.csv").open(encoding="utf8", newline="") as handle:
        assert sorted((row["playerID"], row["yearID"]) for row in csv.DictReader(handle)) == [("1", "2022"), ("4", "2022")]
    assert summary["pitching"]["older file"] == 0


def test_the_built_files_load_as_stints(tmp_path):
    _, _, out = build(tmp_path)
    stints, _, _ = load_stints(out)
    assert sorted((s.player_id, s.level, s.clubs, s.verified) for s in stints) == [
        (1, "AA", 1, True), (2, "AA", 2, True), (4, "DSL", None, False), (6, "AA", None, False)]
