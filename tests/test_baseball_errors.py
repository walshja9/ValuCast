import pytest
from bs4 import BeautifulSoup
from flask import abort
from types import SimpleNamespace

import app as site


@pytest.mark.parametrize("code,heading", [
    (404, "Foul ball."),
    (500, "Error on the play."),
    (503, "Rain delay."),
])
def test_error_page_names_the_problem_and_links_back(monkeypatch, code, heading):
    def fail():
        abort(code, description="The board is waiting for its data.")

    monkeypatch.setitem(site.app.view_functions, "robots_txt", fail)
    response = site.app.test_client().get("/robots.txt")
    assert response.status_code == code
    page = BeautifulSoup(response.data, "html.parser")
    assert page.select_one("main h1").get_text(strip=True) == heading
    assert str(code) in page.title.get_text()
    assert str(code) in page.select_one("main").get_text()
    assert page.select_one('main a[href="/"]').get_text(strip=True) == "Back to the rankings"
    if code == 503:
        assert "The board is waiting for its data." in page.select_one("main").get_text()
        fragment = site.app.test_client().get("/robots.txt", headers={"HX-Request": "true"})
        assert fragment.status_code == 503 and b'role="alert"' in fragment.data
        assert b"<html" not in fragment.data


@pytest.mark.parametrize("status", [404, 503])
def test_failed_redraft_share_page_keeps_its_status_and_recovery_link(monkeypatch, status):
    monkeypatch.setattr(site, "_build_redraft_player_card_context", lambda *_: (None, status))
    response = site.app.test_client().get("/redraft/player-card/missing")
    assert response.status_code == status
    assert b"Back to the rankings" in response.data
    assert site.app.test_client().get("/redraft/player-card/missing.png").data == b""


@pytest.mark.parametrize("board", ["prospects", "dynasty"])
def test_missing_share_data_explains_the_delay(monkeypatch, board):
    monkeypatch.setattr(site, "dd_store", SimpleNamespace(is_available=False))
    response = site.app.test_client().get(f"/{board}/share-card")
    assert response.status_code == 503
    assert b"Rain delay." in response.data and b"share graphic is temporarily unavailable" in response.data
