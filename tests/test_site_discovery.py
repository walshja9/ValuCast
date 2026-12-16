"""Public discovery contract, with fabricated player identities and no feed reads."""
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree as ET

from bs4 import BeautifulSoup
from flask import Flask, render_template
from jinja2 import ChoiceLoader, DictLoader, FileSystemLoader
import pytest

from web.site_discovery import metadata, player_path, register


ROOT = Path(__file__).resolve().parents[1]


def fixture():
    app = Flask("discovery", root_path=str(ROOT))
    app.jinja_loader = ChoiceLoader([
        DictLoader({"empty.html": "", "partials/_footer_provenance.html": "",
                    "scout_card_body.html": ""}),
        FileSystemLoader(str(ROOT / "templates")),
        FileSystemLoader(str(ROOT / "web" / "scout_rehearsal_templates")),
    ])
    app.add_url_rule("/scout/static/<path:filename>", "scout_release.static", lambda filename: "")
    app.add_url_rule("/player/<player_id>", "player_detail", lambda player_id: "")
    app.extensions["public_scout"] = SimpleNamespace(by_id={123: {}})
    dynasty = SimpleNamespace(is_available=True, generated_at="today", get_all=lambda: [
        SimpleNamespace(id="vc_prospect_123_pitcher"), SimpleNamespace(id="mlb#4")])
    redraft = SimpleNamespace(as_of="now", get_all=lambda: [SimpleNamespace(id="S1")])
    register(app, dynasty, redraft)
    return app


def test_sitemap_public_origins_only():
    client = fixture().test_client()
    res = client.get("/sitemap.xml?search=private", base_url="https://example.org")
    assert res.mimetype == "application/xml"
    urls = [n.text for n in ET.fromstring(res.data).iterfind(".//{*}loc")]
    assert len(urls) == len(set(urls))
    assert all(s.startswith("https://valucast.app/") for s in urls)
    assert "https://valucast.app/player/mlb%234?mode=dd_dynasty" in urls
    assert "https://valucast.app/player/S1?mode=categories" in urls
    assert "https://valucast.app/scout/players/123" in urls
    assert all(not any(k in s for k in ("vc_prospect_", "private", "share", "/league", "export")) for s in urls)
    assert client.get("/sitemap.xml", headers={"If-None-Match": res.headers["ETag"]}).status_code == 304


@pytest.mark.parametrize("path,horizon,mode,expected", [
    ("/", "dynasty", "dd_dynasty", "/dynasty"),
    ("/", "redraft", "points", "/redraft?mode=points"),
    ("/", "prospects", "prospects", "/prospects"),
    ("/scout/", "prospects", "", "/prospects"),
    ("/redraft", "redraft", "roto", "/redraft?mode=roto"),
    ("/league", "", "", None),
    ("/share-card", "", "", None),
])
def test_aliases(path, horizon, mode, expected):
    assert metadata(path, horizon, mode=mode)[0] == expected


@pytest.mark.parametrize("path,template,horizon,mode,canonical", [
    ("/player/S1?mode=categories", "player_page.html", "redraft", "categories", "/player/S1?mode=categories"),
    ("/player/S1?mode=roto", "player_page.html", "redraft", "roto", "/player/S1?mode=roto"),
    ("/player/S1?mode=dd_dynasty", "player_page.html", "dynasty", "dd_dynasty", "/player/S1?mode=dd_dynasty"),
    ("/scout/players/123?org=AAA", "scout_card.html", "prospects", "prospects", "/scout/players/123"),
])
def test_card_metadata(path, template, horizon, mode, canonical):
    app = fixture()
    with app.test_request_context(path + "&search=personal", base_url="https://example.org"):
        name = 'Example "Player" & Co.'
        doc = BeautifulSoup(render_template(
            template, player_name=name, row={"mlbam_id": 123}, display_name=lambda row: name,
            mode=mode, horizon=horizon, card_template="empty.html"), "html.parser")
        assert [el["href"] for el in doc.select("link[rel=canonical]")] == ["https://valucast.app" + canonical]
        desc = doc.select_one('meta[name="description"]')["content"]
        assert name in desc and "personal" not in desc
        assert doc.select_one('meta[property="og:description"]')["content"] == desc
        assert doc.select_one('meta[name="twitter:description"]')["content"] == desc


def test_malformed_ids_are_never_paths():
    assert player_path("../leagues", "dynasty") is None
    assert player_path("abc", "prospects") is None
