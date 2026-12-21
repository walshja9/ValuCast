"""Display and search checks for the standalone Rookie Ball board."""
from collections import defaultdict
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from flask import Flask

from web.rookie_ball import _snapshot, rookie_ball


@pytest.fixture()
def client():
    root = Path(__file__).resolve().parents[1]
    app = Flask(__name__, template_folder=str(root / "templates"), static_folder=str(root / "static"))
    app.register_blueprint(rookie_ball)
    return app.test_client()


def test_board_and_search(client):
    page = client.get("/prospects/rookie-ball")
    assert page.status_code == 200
    assert b'rookie-season' in page.data and b'rookie-ball.js' in page.data
    url = "/prospects/rookie-ball/search"
    for q in ("", "a", "?!", "no_such_player_987654321"):
        assert client.get(url, query_string={"q": q}).json["total"] == 0
    _, index = _snapshot()
    example = next(p for _, _, p in index if len(p["leagues"]) > 1)
    for q in (str(example["id"]), example["name"].upper()):
        payload = client.get(url, query_string={"q": q}).json
        assert payload["total"] and any(p["id"] == example["id"] for p in payload["players"])
    short = client.get(url + "?q=an").json
    assert short["total"] > len(short["players"]) == 6
    two = client.get(url + "?q=" + str(example["id"])).json
    assert two["total"] == 1 and len(two["players"][0]["leagues"]) > 1


def test_snapshot_scope():
    data, index = _snapshot()
    rows = data["rows"]
    assert len(rows) == len({(r["id"], r["lg"], r["role"]) for r in rows}) > 0
    assert len(index) == len({r["id"] for r in rows}) > 0
    assert len(data["clubs"]) == 30
    assert {r["club"] for r in rows} == set(data["clubs"])
    assert {r["lg"] for r in rows} == {"DSL", "ACL", "FCL"}
    assert data["qual"] == {"H": 100, "P": 75}
    assert all(url.startswith(("https://www.mlb.com/", "https://www.thescore.com/"))
               for url in data["urls"].values())
    for r in rows:
        assert not {"grade", "rank", "dob", "value", "forecast"} & r.keys()
        if r["sig"]:
            assert all(str(i) in data["urls"] for i in r["sig"]["sources"])


def test_comparison_pool_places_and_tie_credit():
    data, index = _snapshot()
    groups = defaultdict(list)
    for r in data["rows"]:
        role = r["role"]
        groups[r["lg"], r["age"], role].append(r)
        for k in data["keys"][role]:
            q = r["pct"][k]
            if r["v"] < data["qual"][role] or r["peers"] < 20 or r["raw"][k] is None:
                assert q is None and k not in r["places"]
            else:
                place, tied = r["places"][k]
                assert 1 <= place <= place + tied - 1 <= r["peers"]
                assert q == pytest.approx(100 * (1 - (place - 1 + tied / 2) / r["peers"]))
    for (_, _, role), group in groups.items():
        assert len({r["peers"] for r in group}) == 1
        for k in data["keys"][role]:
            eligible = [r for r in group if r["pct"][k] is not None]
            ordered = sorted(eligible, key=lambda r: r["raw"][k], reverse=k in data["lower"][role])
            for a, b in zip(ordered, ordered[1:]):
                assert a["pct"][k] <= b["pct"][k]
                if a["raw"][k] == b["raw"][k]:
                    assert a["places"][k] == b["places"][k]


def test_gomez_and_cedeno():
    players = {r["id"]: r for r in _snapshot()[0]["rows"]}
    # The directory can lose a player on promotion or a roster change.
    if 825412 not in players or 829780 not in players:
        pytest.skip("Example no longer in the Rookie directory")
    gomez = players[825412]
    assert (gomez["peers"], gomez["places"]["OPS"], gomez["places"]["HR"]) == (256, [2, 1], [5, 3])
    pitcher = players[829780]
    assert (pitcher["gs"], pitcher["g"], pitcher["peers"]) == (1, 18, 192)
    assert pitcher["places"]["K−BB%"][0] == 1


# Serve only the dedicated Flask blueprint and local assets to a fresh browser.
BOARD = "http://127.0.0.1/prospects/rookie-ball"


@pytest.fixture(scope="module")
def browser():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as pw:
        channel = os.environ.get("ROOKIE_BROWSER")
        if not channel and not Path(pw.chromium.executable_path).exists():
            pytest.skip("Install Playwright Chromium or set ROOKIE_BROWSER=chrome")
        instance = pw.chromium.launch(channel=channel)
        yield instance
        instance.close()


@pytest.fixture()
def page(browser, client):
    tab = browser.new_page(permissions=["clipboard-read", "clipboard-write"])
    tab.set_default_timeout(6000)

    def serve(route):
        url = urlsplit(route.request.url)
        if url.hostname != "127.0.0.1" or not (
            url.path == "/prospects/rookie-ball" or url.path.startswith("/static/")
        ):
            return route.abort()
        with client.get(url.path) as response:
            route.fulfill(body=response.data, status=response.status_code, content_type=response.content_type)

    tab.route("**/*", serve)
    yield tab
    tab.close()


def test_unavailable_link_never_shares_another_player(page):
    page.goto(BOARD + "#player=825412")
    page.locator("#card h2", has_text="Angeibel Gomez").wait_for()
    for fragment in ("player=99999999", "player=", "lg=DSL", "player=825412&player=821607",
                     "player=825412&role=P", "player=825412&metric=ERA", "player=825412&lg=FCL"):
        page.goto(BOARD + "#" + fragment)
        page.locator("#missing").wait_for()
        assert page.locator("#copy,#export,#table button,#card h2").count() == 0
    page.locator("#missing button", has_text="Angeibel Gomez").click()
    page.locator("#card h2", has_text="Angeibel Gomez").wait_for()
    assert "lg=DSL" in page.url


def test_address_and_copy_follow_player_line_and_metric(page):
    page.goto(BOARD + "#player=825412")
    page.click("#reset")
    assert not urlsplit(page.url).fragment
    page.locator("#table button", has_text="Juan Torres").first.click()
    page.select_option("#metric", "K%")
    page.click("#copy")
    page.locator("#copy", has_text="Copied").wait_for()
    assert page.evaluate("navigator.clipboard.readText()") == page.url
    assert parse_qs(urlsplit(page.url).fragment) == {
        "player": ["825153"], "role": ["H"], "lg": ["DSL"], "metric": ["K%"]
    }
    page.reload()
    assert page.locator("#card h2").inner_text() == "Juan Torres"
    assert page.input_value("#metric") == "K%"
    page.goto(BOARD + "#player=824007&lg=DSL&role=H")
    page.locator("#card [data-alt]", has_text="ACL").click()
    assert "lg=ACL" in page.url
    page.reload()
    assert "29 PA" in page.locator("#card").inner_text()


def test_lookup_preserves_filters_and_can_restore_another_club(page):
    page.goto(BOARD)
    page.fill("#find", "Gomez")
    choices = {"club": "KC", "age": "17", "lg": "DSL", "pos": "OF", "cut": "150", "metric": "HR"}
    for control, value in choices.items():
        page.select_option("#" + control, value)
    page.click("#raw")
    page.locator("#lookup button", has_text="Angeibel").click()
    assert "Tied for #5 in HR" in page.locator("#card").inner_text()
    assert all(page.input_value("#" + k) == v for k, v in choices.items())
    assert page.input_value("#find") == "Gomez"
    assert page.get_attribute("#raw", "aria-pressed") == "true"
    page.locator("#lookup button", has_text="Geowin").first.click()
    assert page.locator("#card h2").inner_text() == "Geowin Gomez"
    page.click("#back")
    assert page.locator("#card h2").inner_text() == "Angeibel Gomez"
    assert all(page.input_value("#" + k) == v for k, v in choices.items())
    assert page.get_attribute("#raw", "aria-pressed") == "true"
    assert "player=825412" in page.url


def test_graphic_labels_the_actual_line_on_phone(page):
    page.set_viewport_size({"width": 390, "height": 844})
    page.add_init_script('''window.drawn = [];
        const original = CanvasRenderingContext2D.prototype.fillText;
        CanvasRenderingContext2D.prototype.fillText = function(...args) {
            window.drawn.push(args[0]);
            return original.apply(this, args);
        };''')
    for pid, name, label in (("842588", "Christian Polanco", "Pitching"), ("825412", "Angeibel Gomez", "Hitting")):
        page.goto(BOARD + "#player=" + pid)
        page.locator("#card h2", has_text=name).wait_for()
        page.evaluate("window.drawn = []")
        page.click("#export")
        page.locator("#save[href]").wait_for()
        text = page.evaluate("window.drawn")
        assert name in text
        subtitle = next(t for t in text if "Age " in t)
        assert label in subtitle and "DSL" in subtitle and " IF " not in subtitle
        page.click("#cancel")
