"""Draft pedigree for the clean VC Scout model: pick, round, school type and age at the draft. Nothing else."""
import csv

import pytest

from prospects.scout_clean.pedigree import (COLUMNS, build_draft_picks, load_draft_picks, pedigree_for, strip_feed,
                                            write_year)


def pick(player_id, number, round_="1", school="Stanford", school_class=None, born="1990-01-15", **person):
    school_info = {"name": school, **({"schoolClass": school_class} if school_class else {})}
    return {"pickRound": round_, "pickNumber": number, "school": school_info, "isPass": False,
            "person": {"id": player_id, "fullName": "A Player", "birthDate": born, **person},
            "draftType": {"code": "JR"}}


def feed(year, *picks):
    return {"drafts": {"draftYear": year, "rounds": [{"round": "1", "picks": list(picks)}]}}


def combined(tmp_path, **by_year):
    """Strip each made-up feed to its year file, then build the combined file. Returns its path."""
    years = []
    for name, picks in by_year.items():
        year = int(name.lstrip("y"))
        write_year(strip_feed(feed(year, *picks), year)[0], tmp_path / "years", year)
        years.append(year)
    out = tmp_path / "draft_picks.csv"
    build_draft_picks(tmp_path / "years", out, years)
    return out


def test_stripping_keeps_seven_pedigree_fields_and_nothing_about_the_career():
    """The feed's person record carries the MLB debut date. It must not survive the intake."""
    rows, repeated = strip_feed(feed(2009, pick(1, 4, mlbDebutDate="2013-06-23", lastPlayedDate="2017-09-02",
                                                active=False)), 2009)
    assert rows == [{"playerID": 1, "draftYear": 2009, "pickNumber": 4, "round": "1", "school": "Stanford",
                     "schoolClass": "", "birthDate": "1990-01-15"}]
    assert list(rows[0]) == list(COLUMNS) and repeated == []


def test_the_year_file_and_the_combined_file_hold_only_those_seven_columns(tmp_path):
    out = combined(tmp_path, y2009=[pick(1, 4, mlbDebutDate="2013-06-23")])
    for path in (tmp_path / "years" / "draft_2009.csv", out):
        with path.open(encoding="utf8", newline="") as handle:
            assert next(csv.reader(handle)) == list(COLUMNS)
        assert "2013" not in path.read_text(encoding="utf8")


def test_a_pick_without_a_player_id_or_marked_as_a_pass_is_left_out():
    rows, _ = strip_feed(feed(2009, pick(1, 4), {**pick(2, 5), "isPass": True}, {**pick(3, 6), "person": {}}), 2009)
    assert [row["pickNumber"] for row in rows] == [4]


@pytest.mark.parametrize(("school", "school_class", "high_school"), [
    ("Centennial HS (Corona, CA)", None, True), ("Lakewood High School", None, True),
    ("Stanford", None, False), ("Chipola JC", None, False), ("Puerto Rico BB Academy", None, None),
    ("Somewhere", "HS", True), ("Cartersville HS", "JR", False), ("", None, None),
    ("Somewhere", "HS SR", True), ("Somewhere", "HS JR", True), ("Somewhere HS", "4YR JR", False),
    ("Somewhere", "JC J2", False), ("Somewhere HS", "NS", None)])  # NS: no school recorded
def test_school_type_comes_from_the_class_when_recorded_and_the_name_otherwise(tmp_path, school, school_class,
                                                                               high_school):
    out = combined(tmp_path, y2009=[pick(1, 4, school=school, school_class=school_class)])
    assert load_draft_picks(out)[1][0].high_school is high_school


def test_age_at_the_draft_is_measured_on_july_1_of_the_draft_year(tmp_path):
    picks = load_draft_picks(combined(tmp_path, y2009=[pick(1, 4, born="1991-07-01"), pick(2, 5, born="")]))
    assert picks[1][0].age == 18.0
    assert picks[2][0].age is None


def test_supplemental_rounds_keep_their_label_and_the_overall_pick_number(tmp_path):
    chosen = load_draft_picks(combined(tmp_path, y2009=[pick(1, 38, round_="C-A")]))[1][0]
    assert (chosen.year, chosen.number, chosen.round) == (2009, 38, "C-A")


def test_a_player_drafted_twice_is_credited_with_the_latest_pick_by_his_first_pro_season(tmp_path):
    """Drafted from high school in 2006 and not signed, drafted again in 2009, first pro season 2009."""
    picks = load_draft_picks(combined(tmp_path, y2006=[pick(1, 700, school="Some HS")], y2009=[pick(1, 12)],
                                      y2011=[pick(1, 3)]))
    assert [p.year for p in picks[1]] == [2006, 2009, 2011]
    assert pedigree_for(picks, 1, first_pro_season=2009).year == 2009
    assert pedigree_for(picks, 1, first_pro_season=2010).year == 2009
    assert pedigree_for(picks, 1, first_pro_season=2006).year == 2006


def test_a_forecast_uses_only_picks_known_by_its_date(tmp_path):
    picks = load_draft_picks(combined(tmp_path, y2006=[pick(1, 700)], y2009=[pick(1, 12)]))
    assert pedigree_for(picks, 1, first_pro_season=2010, known_by=2008).year == 2006
    assert pedigree_for(picks, 1, first_pro_season=2010, known_by=2005) is None


def test_no_pick_on_file_by_the_first_pro_season_means_no_draft_record_found(tmp_path):
    picks = load_draft_picks(combined(tmp_path, y2009=[pick(1, 12)]))
    assert pedigree_for(picks, 1, first_pro_season=2008) is None
    assert pedigree_for(picks, 99, first_pro_season=2010) is None


def test_a_row_repeated_exactly_is_kept_once_and_listed():
    """The 2008 feed carries pick 127 twice, the same in every kept field."""
    rows, repeated = strip_feed(feed(2008, pick(1, 127), pick(1, 127)), 2008)
    assert (len(rows), repeated) == (1, [(2008, 127)])


@pytest.mark.parametrize(("year", "picks", "message"), [
    (2008, [pick(1, 4)], "feed is for 2008"),                                     # filed under the wrong year
    (2009, [pick(1, 4), pick(2, 4)], "pick 4 is given to two players"),
    (2009, [pick(1, 4), pick(1, 4, school="Rice")], "pick 4 is recorded twice with different details"),
    (2009, [pick(0, 4)], None),                                                    # no id: left out, not an error
    (2009, [pick(-7, 4)], "pick 4 has an invalid player id"),
    (2009, [pick(1, 0)], "pick 0 is not a positive whole number"),
    (2009, [pick(1, 4, born="1990-02-31")], "pick 4 has an invalid birth date"),
    (2009, [pick(1, 4, round_="")], "pick 4 has no round"),
])
def test_a_feed_that_is_wrong_stops_the_intake(year, picks, message):
    if message is None:
        assert strip_feed(feed(year, *picks), 2009)[0] == []
        return
    with pytest.raises(ValueError, match=message):
        strip_feed(feed(year, *picks), 2009)


def test_a_failed_build_leaves_the_last_good_file_exactly_as_it_was(tmp_path):
    out = combined(tmp_path, y2009=[pick(1, 4)])
    good = out.read_bytes()
    with pytest.raises(ValueError, match="2010"):  # a requested year has no file
        build_draft_picks(tmp_path / "years", out, [2009, 2010])
    assert out.read_bytes() == good
    (tmp_path / "years" / "draft_2010.csv").write_text("playerID,draftYear\n5,2010\n", encoding="utf8")
    with pytest.raises(ValueError, match="draft_2010.csv"):  # a year file with the wrong columns
        build_draft_picks(tmp_path / "years", out, [2009, 2010])
    assert out.read_bytes() == good and not list(tmp_path.glob("*.tmp"))


def test_an_empty_year_stops_the_build(tmp_path):
    write_year([], tmp_path / "years", 2010)
    with pytest.raises(ValueError, match="draft_2010.csv: no picks"):
        build_draft_picks(tmp_path / "years", tmp_path / "out.csv", [2010])
    assert not (tmp_path / "out.csv").exists()


def test_a_year_file_holding_another_years_rows_stops_the_build(tmp_path):
    write_year(strip_feed(feed(2009, pick(1, 4)), 2009)[0], tmp_path / "years", 2009)
    (tmp_path / "years" / "draft_2009.csv").rename(tmp_path / "years" / "draft_2010.csv")
    with pytest.raises(ValueError, match="draft_2010.csv"):
        build_draft_picks(tmp_path / "years", tmp_path / "out.csv", [2010])
    assert not (tmp_path / "out.csv").exists()


def test_only_the_requested_years_are_combined(tmp_path):
    combined(tmp_path, y2008=[pick(1, 4)], y2009=[pick(2, 4)])
    rows = build_draft_picks(tmp_path / "years", tmp_path / "some.csv", [2009])
    assert rows == {2009: 1} and list(load_draft_picks(tmp_path / "some.csv")) == [2]
