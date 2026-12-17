import pytest
from bs4 import BeautifulSoup

import app as site
from web.scout_rehearsal_views import card_explanation, stint_records


@pytest.mark.parametrize("inline", [False, True])
@pytest.mark.parametrize("role", ["hitter", "pitcher"])
def test_card_reports_the_stored_outlook(role, inline):
    edition = site.app.extensions["public_scout"]
    row = next(r for r in edition.board["players"] if r["forecast_role"] == role and r["forecast_source"] == "clean")
    headers = {"HX-Request": "true"} if inline else {}
    response = site.app.test_client().get(f"/scout/players/{row['mlbam_id']}", headers=headers)
    assert response.status_code == 200
    paragraph = BeautifulSoup(response.data, "html.parser").select_one("[data-scout-explanation]")
    assert "three MLB milestones" in paragraph.parent.select_one("details.vc-note").get_text()
    sentence = paragraph.get_text(strip=True)
    odds = "under 5%" if row["p_regular"] < .05 else f"{row['p_regular']:.0%} chance"
    assert odds in sentence and ("450 PA" if role == "hitter" else "120 innings") in sentence


def test_short_record_and_low_odds_use_the_unrounded_probability():
    row = dict(name="Example Hitter", grade=6, forecast_source="clean", p_regular=.0499)
    board = dict(grading_season=2028, forecast_window=[2029, 2034])
    counted = stint_records("2028 AA EAS 25 PA; 2028 MLB AL 3 PA")
    line = dict(role="hitter", season=2028, levels=["AA"], home_runs=1, pa=25)
    sentence = card_explanation(board, row, "hitter", counted, line)
    assert "1 home run in 25 plate appearances at Double-A" in sentence
    assert "(a short sample)" in sentence and "under 5%" in sentence and "2029–34" in sentence
    for change in [dict(season=2027), dict(role="pitcher"), dict(pa=28), dict(levels=["AAA"])]:
        text = card_explanation(board, row, "hitter", counted, {**line, **change})
        assert "home run" not in text and "28 plate appearances" in text
    assert card_explanation(board, {**row, "grade": None}, "hitter", counted, line) is None
    assert card_explanation(board, {**row, "p_regular": None}, "hitter", counted, line) is None


def test_pitcher_combined_levels_use_batters_faced_with_their_own_workload():
    board = dict(forecast_window=[2029, 2034])
    row = dict(name="Example Pitcher", grade=20, p_regular=.18, forecast_source="clean")
    counted = stint_records("2028 AA EAS 20 BF; 2028 AAA INT 49 BF; 2028 MLB NL 7 BF")
    line = dict(role="pitcher", season=2028, levels=["AAA", "AA"], strikeouts=18, ip=17.4, batters_faced=69)
    words = card_explanation(board, row, "pitcher", counted, line)
    assert "struck out 18 of 69 batters across Double-A and Triple-A in 2028 (a short sample)" in words
    assert "an 18% chance of reaching 120 innings" in words


@pytest.mark.parametrize("ip, so, bf", [(107, 126, 467), (93.3, 135, 333), (0, 0, 6)])
def test_one_pitcher_wording_including_a_zero_out_season(monkeypatch, ip, so, bf):
    record = dict(season=2026, role="pitcher", level="AAA", strikeouts=so, innings_pitched=ip, batters_faced=bf)
    monkeypatch.setattr(site, "MILB_SEASON_STATS_BY_MLBAM", {"19": [record, {**record, "season": 2025}]})
    line = site._scout_pitching_line(19, 2026)
    row = dict(name="Example Pitcher", grade=36, p_regular=.6, forecast_source="clean")
    words = card_explanation(dict(forecast_window=[2027, 2032]), row, "pitcher",
                             stint_records(f"2026 AAA INT {bf} BF"), line)
    assert f"struck out {so} of {bf} batters at Triple-A in 2026" in words
    assert ("a short sample" in words) == (ip < 30)
    assert site._scout_pitching_line(19, 2027) is None
    assert site._scout_pitching_line(20, 2026) is None


def test_draft_record_uses_signed_year_and_does_not_assume_a_role():
    board = dict(forecast_window=[2029, 2034])
    row = dict(grade=24, p_regular=.25, forecast_source="pick, age and school type",
               draft_picks="2025 #88 3; 2028 #17 1", games_since_draft="rookie ball only since the 2028 draft")
    words = card_explanation(board, row, None, [], None)
    assert words == (
        "Scout grades the 2028 No. 17 pick on draft position, age, and whether he was drafted out of high school or college. "
        "It gives him a 25% chance of reaching 450 PA or 120 innings in an MLB season during 2029–34."
    )
