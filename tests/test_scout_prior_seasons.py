import json

from bs4 import BeautifulSoup
import pytest

import app as site
from web import scout_prior_seasons


def prior_section(pid, *, inline=False):
    headers = {"HX-Request": "true"} if inline else {}
    response = site.app.test_client().get(f"/scout/players/{pid}", headers=headers)
    assert response.status_code == 200
    return BeautifulSoup(response.data, "html.parser").select_one("details[data-prior-milb]")


@pytest.mark.parametrize("inline", [False, True])
def test_willits_card_has_historical_batting_line(inline):
    section = prior_section(816113, inline=inline)
    assert section is not None
    assert not section.has_attr("open")
    assert [cell.get_text(strip=True) for cell in section.select("thead th")] == ["Season", "Level", "PA", "AVG", "OBP", "SLG"]
    assert [[cell.get_text(strip=True) for cell in row.select("th,td")] for row in section.select("tbody tr")] == [
        ["2025", "A", "58", "0.300", "0.397", "0.360"]
    ]


def test_snelling_prior_pitching_workload_in_outs_and_unavailable_rate():
    section = prior_section(702281)
    assert section is not None
    assert [cell.get_text(strip=True) for cell in section.select("thead th")] == ["Season", "Level", "IP", "ERA", "WHIP", "K/9"]
    row = section.select_one("tbody tr")
    assert [c.get_text(strip=True) for c in row.select("th,td")] == ["2025", "AAA", "63⅔", "1.27", "0.99", "11.45"]
    assert not any(cell.get_text(strip=True) == "2026" for cell in section.select("tbody th"))
    missing = prior_section(806583)
    record = next(r for r in missing.select("tbody tr") if r.select_one("th").get_text(strip=True) == "2023" and r.select_one("td").get_text(strip=True) == "AAA")
    assert [c.get_text(strip=True) for c in record.select("td")][-3:] == ["—"] * 3


def test_kade_has_no_earlier_milb_line():
    assert prior_section(807739) is None


def test_id_role_and_grading_season_select_the_history(tmp_path, monkeypatch):
    path = tmp_path / "history.json"
    monkeypatch.setattr(scout_prior_seasons, "HISTORY", path)
    base = {"mlbam_id": 123, "role": "hitter", "season": 2025, "level": "A"}
    lines = [base, {**base, "role": "pitcher"}, {**base, "level": "AA"}, {**base, "mlbam_id": 456},
             {**base, "season": 2026}, {**base, "season": 2027}, {**base, "season": None}, {**base, "level": "MLB"}]
    path.write_text(json.dumps({"players": {"one normalized name": lines}}))
    assert scout_prior_seasons.for_card(123, "hitter", 2026) == [lines[2], base]
    assert scout_prior_seasons.for_card(123, "pitcher", 2026) == [lines[1]]
    assert not scout_prior_seasons.for_card(123, "hitter", 2025)


def test_unavailable_optional_history_leaves_card_usable(tmp_path, monkeypatch):
    monkeypatch.setattr(scout_prior_seasons, "HISTORY", tmp_path / "absent.json")
    assert prior_section(816113) is None
