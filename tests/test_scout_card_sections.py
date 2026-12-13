from bs4 import BeautifulSoup
import pytest

import app as site


@pytest.mark.parametrize("inline", [False, True])
@pytest.mark.parametrize("pid", [807739, 815873, 837060])
def test_section_links_focus_populated_destinations_on_their_own_card(pid, inline):
    client = site.app.test_client()
    path = f"/player/{pid}" if inline else f"/scout/players/{pid}"
    response = client.get(path, headers={"HX-Request": "true"} if inline else {})
    assert response.status_code == 200
    card = BeautifulSoup(response.data, "html.parser").select_one("[data-scout-player]")
    links = card.select(".scout-card-sections nav a")
    assert links
    assert not card.select_one(".scout-card-sections").has_attr("open")
    names = {link.text.strip() for link in links}
    assert ("Scout forecast" in names) == bool(card.select_one(".odds"))
    assert ("Playing record" in names) == bool(card.select_one("[data-card-stats]"))
    assert ("Statcast" in names) == bool(card.select_one(".prospect-statcast, .aaa-statcast-card"))
    assert ("Track record" in names) == bool(card.select_one("[data-track-record]"))
    assert ("Rank history" in names) == bool(card.select_one("[data-history-rank]:not([data-history-rank=''])"))
    assert len({link["href"] for link in links}) == len(links)
    for link in links:
        fragment = link["href"]
        assert fragment.startswith("#")
        assert not inline or str(pid) in fragment
        targets = card.find_all(id=fragment[1:])
        assert len(targets) == 1
        assert targets[0].get("tabindex") == "-1"
        assert targets[0].get_text(strip=True)
