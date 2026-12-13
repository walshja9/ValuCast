from urllib.parse import parse_qs, urlsplit

import pytest
from bs4 import BeautifulSoup

import app as site


@pytest.mark.parametrize("board", ["prospects", "dynasty", "redraft"])
def test_list_builder_preserves_board_context(board):
    url = f"/{board}/share-card?limit=20&position=OF"
    if board == "prospects":
        url += "&callups=debuted&rank_by=scout"
    if board == "redraft":
        url += "&cats=R&cats=HR&pcats=K&pcats=SV"
    response = site.app.test_client().get(url)
    assert response.status_code == 200
    document = BeautifulSoup(response.data, "html.parser")
    form = document.select_one("form.share-builder, .share-builder form")
    assert form["action"] == f"/{board}/share-card"
    assert form.select_one("[name=limit] option[selected]")["value"] == "20"
    assert form.select_one("[name=position] option[selected]").text == "OF"
    assert document.select_one(".share-builder [aria-current=page]").text.lower() == board
    png = document.select_one("a[download]")["href"]
    assert document.select_one("main img")["src"] == png
    assert document.select_one(".share-copy[hidden]")
    filters = parse_qs(urlsplit(png).query)
    for key, expected in parse_qs(urlsplit(url).query).items():
        assert filters[key] == expected
        if key not in {"limit", "position"}:
            assert [item["value"] for item in form.select(f"input[name={key}]")] == expected
