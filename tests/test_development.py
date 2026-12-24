"""Public comparison contract. No live requests or private database needed."""
from pathlib import Path
from zipfile import ZipFile

from flask import Flask
import pytest

from scripts.refresh_development import PUBLIC, directory
from web.development import configure, development
from web.prospect_display_rates import corrected, display_row


@pytest.fixture
def client():
    root = Path(__file__).resolve().parents[1]
    app = Flask(__name__, template_folder=str(root / "templates"))
    app.register_blueprint(development)
    configure(app)
    return app.test_client()


def test_approved_display_only_and_roles(client):
    base = "/prospects/development"
    page = client.get(base)
    assert page.status_code == 200
    assert b"Private preview" not in page.data and b"127.0.0.1" not in page.data
    players = client.get(base + "/players").get_json()["index"]
    assert len(players) == len({p["key"] for p in players})
    with ZipFile(PUBLIC) as archive:
        assert set(archive.namelist()) == {"directory", "batting"} | {p["key"] for p in players if p["n"]}
    for key in ("803285PS", "815888HS", "825412HR"):
        p = next(p for p in players if p["key"] == key)
        games = client.get(base + "/games/" + key).get_json()
        assert len(games) == p["n"] == len({g["id"] for g in games})
        assert all(not ({"team", "source", "count_evidence"} & g.keys()) for g in games)
    for bad in ("directory", "batting", "803285HS", "history.sqlite3", "development_2026.zip"):
        assert client.get(base + "/games/" + bad).status_code == 404


@pytest.mark.parametrize("path", ["/redraft", "/dynasty", "/prospects"])
def test_comparison_menu_on_each_board(path):
    # Redraft provides its own league config in the template context.
    from app import app

    response = app.test_client().get(path)
    assert response.status_code == 200
    assert b'<a href="/prospects/development">Compare prospects</a>' in response.data


def test_comparison_starts_unselected_and_preserves_direct_routes(client):
    for query in ("", "?a=815888HS", "?a=815888HS&b=811965HS"):
        response = client.get("/prospects/development" + query)
        assert response.status_code == 200
        assert b'id="startTitle">Compare prospects' in response.data
        assert b'id="first"' in response.data and b'id="second"' in response.data
        assert b'hidden disabled id="share"' in response.data
        assert b'href="/prospects/development" class="new-pair"' in response.data


def test_appearance_counts_and_notices(client):
    # Scoring edits are allowed to close a discrepancy or change a total.
    players = client.get("/prospects/development/players").get_json()["index"]
    for p in players:
        assert isinstance(p["counts"], list) and isinstance(p["flags"], list)
        assert p["n"] >= 0
    for key in ("703610PS", "683235PS", "815755HS", "836594HR", "825237PR"):
        p = next((p for p in players if p["key"] == key), None)
        if p:
            rows = client.get("/prospects/development/games/" + key).get_json()
            assert len(rows) == p["n"]
            assert rows == sorted(rows, key=lambda g: (g["day"], g["id"]))


def test_rookie_role_updates_are_separate_from_the_scout_edition():
    scout = dict(id=44, key="44HS", rook=False, rank=1, grade=52, odds=[80, 50, 26])
    line = dict(mlbam_id=44, listed_role="hitter", forecast_role="hitter", grade=52,
                clean_rank=1, p_established=.8, p_regular=.5, p_star=.26)
    rookie = dict(id=44, role="P", name="Sample", pos="P", age=18, club="SEA", lg="ACL")
    rows = directory([scout], {"players": [line]}, {"rows": [rookie]})
    assert rows[0] == scout
    assert rows[1]["key"] == "44PR" and rows[1]["grade"] is None
    with pytest.raises(ValueError, match="edition changed"):
        directory([scout], {"players": [dict(line, grade=53)]}, {"rows": []})


def test_legacy_prospects_without_a_role_keep_their_own_numbers():
    from types import SimpleNamespace
    legacy = SimpleNamespace(mlbam_id=23, is_prospect=True)
    assert display_row(legacy, {("23", "hitter"): (2026, {})}) is legacy


def test_rendered_stats_do_not_replace_the_record_used_to_verify_written_reports():
    from web import scout_facts
    original, rounded = object(), object()
    app = Flask(__name__)
    app.config["SCOUT_FACT_SOURCES"] = lambda: ({("23", "pitcher"): original}, {})
    app.config["SCOUT_DISPLAY_ROW"] = lambda row: rounded
    with app.test_request_context():
        assert scout_facts.display_row(23, "pitcher") is rounded
        assert scout_facts.native_row(23, "pitcher") is original
        assert scout_facts.display_row(23, "hitter") is None


def test_card_rounding_uses_outs_and_matching_sample():
    line = dict(ip=39.7, k_per_9=12.0, bb_per_9=3.2, batters_faced=152)
    counts = dict(innings_pitched=39.7, strikeouts=53, walks=14, batters_faced=152,
                  hits=30, earned_runs=11)
    result = corrected(line, [counts], True)
    assert (result["k_per_9"], result["bb_per_9"]) == (12.03, 3.18)
    assert line["ip"] == 39.7
    assert corrected(line, [dict(counts, batters_faced=151)], True) is line


def test_comparison_uses_the_shared_shell_and_theme(client):
    page = client.get("/prospects/development").get_data(as_text=True)
    assert 'aria-label="Primary navigation"' in page and 'id="vc-theme-toggle"' in page
    css = Path(__file__).resolve().parents[1].joinpath("static/development/style.css").read_text(encoding="utf-8")
    assert "color-scheme" not in css and "var(--accent-green)" in css


def test_team_logos_follow_the_theme():
    from app import app

    page = app.test_client().get("/dynasty").get_data(as_text=True)
    assert page.count("team-cap-on-light/") == page.count("team-cap-on-dark/") > 0


@pytest.mark.parametrize("order, name", [("default", "VC Scout"), ("fantasy", "Fantasy")])
def test_prospect_heading_names_the_selected_ranking(order, name):
    from app import app

    page = app.test_client().get("/prospects?rank_by=" + order).get_data(as_text=True)
    assert f">{name} Prospect Rankings</h1>" in page
