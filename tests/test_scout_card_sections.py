from bs4 import BeautifulSoup
import pytest

import app as site


@pytest.mark.parametrize("inline", [False, True])
@pytest.mark.parametrize("pid", [807739, 815873, 837060])
def test_disclosures_keep_populated_destinations_on_their_own_card(pid, inline):
    client = site.app.test_client()
    path = f"/player/{pid}" if inline else f"/scout/players/{pid}"
    response = client.get(path, headers={"HX-Request": "true"} if inline else {})
    assert response.status_code == 200
    card = BeautifulSoup(response.data, "html.parser").select_one("[data-scout-player]")
    # Each disclosure opens its own section, including when several cards are inline.
    assert card.select_one(".scout-card-sections") is None
    for group in card.select("details.vc-fold"):
        assert not group.has_attr("open")
        assert group.summary.get_text(strip=True)
        assert group.summary.find_next_sibling() is not None
    for target in card.select("[id][tabindex='-1']"):
        assert not inline or str(pid) in target["id"]
        assert len(card.find_all(id=target["id"])) == 1
        assert target.get_text(strip=True)
    for selector in ("[data-card-stats]", ".aaa-statcast-card", ".prospect-statcast", ".outside-median", ".rank-history"):
        for child in card.select(selector):
            assert child.find_parent("details") is not None
    for child in card.select(".odds, .vc-at-glance, .scouting-card-read"):
        assert child.find_parent("details") is None
