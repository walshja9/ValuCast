"""Scout debut context stays separate from projection and minor-league lines."""
import json
from types import SimpleNamespace

import pytest

from web import scout_debut as debut


class Store:
    projection_phase = "preseason_full_season"
    target_season = 2027
    as_of = "2026-12-14"

    def __init__(self, *rows):
        self.rows = rows

    def get_all(self):
        return self.rows


def player(pid, pool, actual):
    return SimpleNamespace(pool=SimpleNamespace(value=pool), stats={"IP": 136.3, "K": 147},
                           metadata={"mlbam_id": pid, "stats_actual": actual})


def note(store, role="pitcher", when="2026-08-22"):
    return debut.debut_note(1, role, 2026, {"mlb_debut_date": when}, store, 2026)


def test_actuals_only_and_two_way_role_split():
    store = Store(player(1, "starter", {"IP": 35.6667, "K": 32, "BB": 9, "ERA": 3.79}),
                  player(1, "hitter", {"PA": 3, "AVG": 0, "HR": 0}),
                  player(2, "starter", {"IP": 9, "K": 19}))
    assert note(store)["lines"] == [(2026, ["35⅔ IP", "32 K", "9 BB", "3.79 ERA"])]
    assert note(store, "hitter")["lines"] == [(2026, ["3 PA", ".000 AVG", "0 HR"])]


def test_no_date_no_debut_even_with_playing_time():
    store = Store(player(1, "starter", {"IP": 35.6667}))
    assert debut.debut_note(1, "pitcher", 2026, None, store, 2026) is None
    assert note(store, when="2027-01-01") is None
    assert note(store, when="invalid") is None


def test_date_only_on_missing_conflicting_or_wrong_season():
    assert note(Store(player(1, "starter", {})))["lines"] == []
    assert note(Store(player(1, "starter", {"IP": 2}), player(1, "reliever", {"IP": 3})))["lines"] == []
    store = Store(player(1, "starter", {"IP": 2}))
    store.target_season = 2028
    assert note(store)["lines"] == []


def test_earlier_year_stays_distinct(tmp_path, monkeypatch):
    monkeypatch.setattr(debut, "HISTORY", tmp_path)
    (tmp_path / "mlb_history_pitching_seasons.json").write_text(json.dumps({
        "source": "mlb_statsapi_season_pitching", "rows": [
            {"id": 1, "season": 2024, "ip": 12}, {"id": 1, "season": 2025, "ip": 1.3333, "k": 2},
            {"id": 1, "season": 2026, "ip": 8}]}))
    assert note(Store(player(1, "starter", {"IP": 2})), when="2025-09-30")["lines"] == [
        (2025, ["1⅓ IP", "2 K"]), (2026, ["2 IP"])]


def test_zero_out_appearance_and_invalid_innings():
    assert debut.stat_line({"G": 1, "IP": 0, "ERA": 0, "BB": 1}, "pitcher") == ["1 G", "0 IP", "1 BB"]
    assert not debut.stat_line({"IP": 3.7}, "pitcher")
    assert not debut.stat_line({"PA": True}, "hitter")


@pytest.mark.parametrize("url,headers", [
    ("/scout/players/807739", {}), ("/player/807739", {"HX-Request": "true"}),
])
def test_debut_next_to_report_for_both_routes(url, headers, monkeypatch):
    from app import app
    from bs4 import BeautifulSoup
    def lookup(pid, role, year):
        assert (int(pid), role, year) == (807739, "pitcher", 2026)
        return note(Store(player(1, "starter", {"IP": 35.6667, "K": 32})))
    monkeypatch.setitem(app.config, "SCOUT_DEBUT_NOTE", lookup)
    client = app.test_client()
    result = client.get(url, headers=headers)
    assert result.status_code == 200
    section = BeautifulSoup(result.data, "html.parser").select_one('[id^="scout-report"] .scout-debut')
    assert section.time["datetime"] == "2026-08-22"
    assert "35⅔ IP 32 K" in section.get_text(" ", strip=True)
    monkeypatch.setitem(app.config, "SCOUT_DEBUT_NOTE", lambda *args: None)
    assert not BeautifulSoup(client.get(url, headers=headers).data, "html.parser").select_one(".scout-debut")
