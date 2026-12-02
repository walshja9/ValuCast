import hashlib
from unittest.mock import patch

import pytest

from web.league_import import import_league, parse_espn, parse_fantrax


def fantrax(mode="HEAD_TO_HEAD_ROTI_MULTI_WIN", hitting=None, pitching=None):
    # Public getLeagueInfo supplies both a short summary and a detailed rule list.
    summary = {}
    details = []
    for role, rules in (
        ("HITTING", hitting if hitting is not None else {"HR": 1, "SO": 1}),
        ("PITCHING", pitching if pitching is not None else {"L": 1, "SVH": 1}),
    ):
        summary[role] = {key: {"Default": str(value)} for key, value in rules.items()}
        details.append({
            "group": {"code": "BASEBALL_" + role},
            "configs": [{
                "weight": weight, "position": {"code": "DEFAULT"},
                "scoringCategory": {"shortName": key, "name": key},
            } for key, weight in rules.items()],
        })
    return {"rosterInfo": {"maxTotalPlayers": 48}, "scoringSystem": {
        "type": mode, "scoringCategories": summary, "scoringCategorySettings": details,
    }}


def espn(mode, *items):
    return {"settings": {"size": 12, "scoringSettings": {
        "scoringType": mode, "scoringItems": list(items),
    }}}


def item(stat_id, points, reverse=False, **extra):
    return {"statId": stat_id, "points": points, "isReverseItem": reverse, **extra}


def test_fantrax_categories_with_role_and_combined_saves():
    result = parse_fantrax(fantrax())["scoring"]
    assert result["mode"] == "categories"
    assert set(result["cats"]) == {"HR", "SO"}
    assert set(result["pcats"]) == {"L", "SV_HLD"}


@pytest.mark.parametrize("case", ["confirmed", "other_league", "different_rule", "weighted", "unknown_stat"])
def test_owner_confirmation_applies_only_to_the_verified_k_bb_rule(case, monkeypatch):
    league = "confirmedFixture"
    monkeypatch.setattr("web.league_import._STANDARD_K_BB_LEAGUES", {hashlib.sha256(league.encode()).hexdigest()})
    pitching = {"K/BB": 2 if case == "weighted" else 1, "L": 1, "SVH": 1}
    if case == "unknown_stat":
        pitching["Other pitching event"] = 1
    data = fantrax(pitching=pitching)
    rule = data["scoringSystem"]["scoringCategorySettings"][1]["configs"][0]["scoringCategory"]
    rule.update(name="Strikeouts Pitched Per Walk Plus adjustment", id="0550",
                code="DIFFERENT_RULE" if case == "different_rule" else "INDIVIDUAL_STRIKE_OUTS_PITCHED_PER_WALK_ALLOWED")
    if case == "other_league":
        league = "otherFixture"
    with patch("web.league_import._fetch_json", return_value=data):
        parsed, _ = import_league("https://www.fantrax.com/fantasy/league/" + league)
    if case == "confirmed":
        assert set(parsed["scoring"]["pcats"]) == {"K_BB", "L", "SV_HLD"}
        assert "scoring_review" not in parsed
    else:
        assert "scoring" not in parsed


def test_fantrax_points_preserve_zero_negative_and_role():
    data = fantrax("POINTS_BASED", {"R": 0, "BB": 1}, {"K": 1, "BB": -0.5})
    assert parse_fantrax(data)["scoring"] == {"mode": "points", "points": {
        "HITTER:R": 0, "HITTER:BB": 1, "PITCHER:K": 1, "PITCHER:BB": -0.5,
    }}


@pytest.mark.parametrize("case", [
    "unknown", "weighted", "multi_position", "bonus", "inconsistent", "missing_group",
    "adjusted_k_bb", "extra_group", "wrong_direction", "unknown_mode",
])
def test_fantrax_reviews_incomplete_or_unrepresentable_scoring(case):
    data = fantrax()
    system = data["scoringSystem"]
    configs = system["scoringCategorySettings"][0]["configs"]
    compact = system["scoringCategories"]
    if case == "unknown":
        data = fantrax(hitting={"Cycle": 1})
    if case == "weighted":
        data = fantrax(hitting={"HR": 1.5})
    if case == "multi_position":
        compact["HITTING"]["HR"]["C"] = "2"
    if case == "bonus":
        configs[0]["bonus"] = 3
    if case == "inconsistent":
        configs.pop()
    if case == "missing_group":
        system["scoringCategorySettings"].pop()
    if case == "adjusted_k_bb":
        data = fantrax(pitching={"K/BB": 1})
        info = data["scoringSystem"]["scoringCategorySettings"][1]["configs"][0]["scoringCategory"]
        info["name"] = "Strikeouts Pitched Per Walk Plus adjustment"
    if case == "extra_group":
        compact["FIELDING"] = {"E": {"Default": "1.0"}}
    if case == "wrong_direction":
        configs[1]["lowerIsBetter"] = False
    if case == "unknown_mode":
        system["type"] = "BRACKET"
    with patch("web.league_import._fetch_json", return_value=data) as fetch:
        result, notice = import_league("https://www.fantrax.com/fantasy/league/abc")
    expected = {"roster": 48}
    if case == "adjusted_k_bb":
        expected["scoring_review"] = "adjusted-k-bb"
    assert result == expected
    assert "review" in notice.lower() and "scoring" in notice.lower()
    assert fetch.call_args.kwargs["params"] == {"leagueId": "abc", "excludePlayerInfo": "true"}
    if case == "adjusted_k_bb":
        assert "K/BB" in notice


def test_espn_roto_requires_matching_category_direction():
    rules = [item(5, 1), item(27, 1, True), item(47, 1, True), item(57, 1)]
    scoring = parse_espn(espn("ROTO", *rules))["scoring"]
    assert set(scoring["cats"]) == {"HR", "SO"}
    assert set(scoring["pcats"]) == {"ERA", "SV"}
    assert "scoring" not in parse_espn(espn("ROTO", item(27, 1), item(57, 1)))


def test_espn_points_use_signed_weight_only_and_convert_outs_to_innings():
    data = espn("H2H_POINTS", item(20, 0), item(10, 1), item(39, -0.5, True), item(34, 2))
    assert parse_espn(data)["scoring"] == {"mode": "points", "points": {
        "HITTER:R": 0, "HITTER:BB": 1, "PITCHER:BB": -0.5, "PITCHER:IP": 6,
    }}


@pytest.mark.parametrize("bad", [
    item(66, 10), item(20, float("nan")), item(39, float("inf")),
    item(20, 101), item(34, 34), item(20, True), item(20, None),
    item(20, 1, pointsOverrides={"2": 3}), item(20, 1, bonusAt=3),
    item(20, 1, pointsOverrides=[]), {"statId": 20}, item(True, 1), item(20, 1, "no"),
])
def test_espn_bad_rule_keeps_numeric_settings_and_requires_scoring_review(bad):
    with patch("web.league_import._fetch_espn", return_value=espn("H2H_POINTS", item(48, 1), bad)):
        result, notice = import_league("https://fantasy.espn.com/baseball/league?leagueId=123")
    assert result == {"teams": 12}
    assert "review" in notice.lower() and "scoring" in notice.lower()


@pytest.mark.parametrize("data", [
    espn("ROTO", item(5, 2), item(57, 1)), espn("ROTO", item(5, 1)),
    espn("ROTO", item(5, 1), item(57, 1), item(57, 1)),
    espn("H2H_POINTS", item(20, 0), item(48, 0)),
    espn("UNKNOWN", item(20, 1), item(48, 1)),
])
def test_empty_duplicate_weighted_or_unknown_scoring_never_looks_exact(data):
    assert parse_espn(data) == {"teams": 12}


@pytest.mark.parametrize("extra", [{"homeTeamBonus": 2}, {"playoffHomeTeamBonus": 1}, {"bonusSettings": {}}])
def test_unrepresented_league_bonus_requires_review(extra):
    data = espn("H2H_POINTS", item(5, 1), item(48, 1))
    data["settings"]["scoringSettings"].update(extra)
    assert parse_espn(data) == {"teams": 12}
