import csv
import io
import re
from types import SimpleNamespace

from bs4 import BeautifulSoup
from flask import Flask
import pytest
from test_scout_list_restore import list_client

from web.scout_rehearsal_views import create_app, filtered, selected_format
from web.scout_release import scout_page


@pytest.mark.parametrize(("chances", "expected"), [
    ((.81, .52, .30), [30, 22, 29, 19]),
    ((.9945, .9368, .6789), [68, 26, 5, 1]),
    ((.75, .50, .125), [12, 38, 25, 25]),  # Round nested milestones to match the board first.
    ((.625, .375, .125), [12, 26, 24, 38]),
    ((1, 1, 1), [100, 0, 0, 0]),
    ((0, 0, 0), [0, 0, 0, 100]),
])
def test_best_season_outcomes_round_to_one_hundred(chances, expected):
    from web.scout_rehearsal_views import outcome_percentages
    bands = outcome_percentages(*chances)
    assert bands == expected
    assert sum(bands) == 100
    assert [sum(bands[:n]) for n in (3, 2, 1)] == [round(p * 100) for p in chances]


@pytest.mark.parametrize("preset", ["dd_7x7", "ops_7x7"])
def test_old_league_fit_presets_have_no_published_price(preset):
    data = SimpleNamespace(prices={"formats":["5x5","7x7","7x7_ops"]})
    app = Flask(__name__)
    with app.test_request_context("/prospects?preset="+preset):
        assert selected_format(data) == "custom"
    with app.test_request_context("/prospects?format=7x7_ops&preset="+preset):
        assert selected_format(data) == "7x7_ops"


@pytest.mark.parametrize(("view", "ids"), [("debuted",[12]),("undebuted",[14]),("milb",[14])])
def test_saved_callup_filter_uses_native_debut_map_with_global_order(view, ids):
    app = Flask(__name__)
    app.config["SCOUT_DEBUTED_IDS"] = lambda: {"12":"2 PA"}
    data = SimpleNamespace(board={"players":[{"mlbam_id":14},{"mlbam_id":12}]})
    with app.test_request_context("/prospects?callups="+view):
        assert [r["mlbam_id"] for r in filtered(data)] == ids


def test_filtered_scout_positions_skip_unranked_across_pages(list_client, monkeypatch):
    app = list_client.application
    edition = app.extensions["scout_rehearsal"].get()
    edition.board["players"] = [edition.by_id[pid] for pid in (11, 13, 12)]
    app.config["SCOUT_DEBUTED_IDS"] = lambda: set()
    query = "/?callups=undebuted"
    doc = BeautifulSoup(list_client.get(query).data, "html.parser")
    cells = doc.select(".rank-text")
    first, second = (edition.by_id[pid]["clean_rank"] for pid in (11, 12))
    assert [cell.get_text() for cell in cells] == [
        f"List position #1, Scout rank #{first}", "Unranked", f"List position #2, Scout rank #{second}"]
    assert [cell.parent.parent["data-scout-rank"] for cell in cells] == [str(first), "", str(second)]
    assert str(cells[1]) == '<span class="rank-text is-unranked">Unranked</span>'
    monkeypatch.setattr("web.scout_rehearsal_views.PAGE_SIZE", 2)
    page_two = BeautifulSoup(list_client.get(query + "&page=2").data, "html.parser")
    assert [cell.text for cell in page_two.select(".rank-text")] == [cells[2].text]


@pytest.mark.parametrize("query", ["", "?q=First", "?search=First"])
def test_scout_rank_cell_without_narrowing_filter(list_client, query):
    doc = BeautifulSoup(list_client.get("/" + query).data, "html.parser")
    assert str(doc.select_one(".rank-text")) == '<span class="rank-text"><span class="sr">Scout rank </span>#44</span>'
    assert not doc.select(".rank-overall")


def test_filtered_fantasy_position_uses_repriced_rank(list_client):
    edition = list_client.application.extensions["scout_rehearsal"].get()
    edition.by_id[11]["clean_rank"] = None
    doc = BeautifulSoup(list_client.get("/?callups=undebuted&rank_by=fantasy").data, "html.parser")
    cell, unpriced = doc.select(".rank-text")
    assert cell.text == "List position #1, Fantasy rank #2"
    cell.select_one("small .sr").decompose()
    assert cell.small.text == "Fantasy #2"
    assert unpriced.text == "Unranked"


def test_card_shows_one_active_price_per_role_and_unpriced_stays_blank():
    row = dict(mlbam_id=101, name="Invented player", clean_rank=44, grade=31.0,
               p_established=.5, p_regular=.3, p_star=.13, forecast_role="hitter",
               listed_role="hitter", counted_stints="2026 AA TEX 200 PA", other_stints_2024_2026="",
               games_since_draft=None, draft_picks=None, forecast_source="clean", injury_note=None,
               listing_state="ranked")
    def price(value, source, rank):
        return dict(value=value, prospect_rank=17, dynasty_rank=42, source=source, source_rank=rank)
    old = price(111.11, "Legacy Scout pricing rank", 285)
    new = price(222.22, "Clean Scout rank", 44)
    carried = price(5.56, "Legacy Scout pricing rank", 1502)
    carried.update(prospect_rank=2205, dynasty_rank=4076)
    first = dict(mlbam_id=101, id="a", role="hitter", prices={"5x5":dict(current=old, repriced=new)})
    second = dict(mlbam_id=101, id="b", role="pitcher", prices={"5x5":dict(current=old, repriced=carried)})
    board = dict(counts={"ranked":1}, players=[row], grading_season=2026, forecast_window=[2027, 2032])
    edition = SimpleNamespace(board=board, by_id={101:row}, details={}, dynasty_by_id={"a":first},
                              prices=dict(players={"101":"a"}, dynasty=[first,second], formats=["5x5"],
                                          snapshot_generated_at="2026-12-06"))
    app = create_app(SimpleNamespace(get=lambda:edition))
    history = dict(public_start_date="2027-01-05", view_w=240, view_h=60, aria_label="Recorded Scout ranks",
                   segments=[], observations=[dict(date="2027-01-05", rank=44)])
    app.config["SCOUT_RANK_HISTORY"] = lambda pid: history
    prices = [("2027-01-05", 222.22)]
    app.config["DYNASTY_PRICE_HISTORIES"] = {("a", "5x5"): prices}
    client = app.test_client()
    def doc():
        response = client.get("/players/101")
        assert response.status_code == 200
        return BeautifulSoup(response.data, "html.parser")
    page = doc()
    assert page.select_one(".forecast .eyebrow").text == "2027–2032 forecast"
    assert [b.text for b in page.select(".odds li b")] == ["13%", "17%", "20%", "50%"]
    assert not re.search(r"\bstar\b", page.get_text(" ", strip=True), re.IGNORECASE)
    assert "Starting and relief" not in page.get_text()
    assert page.select(".odds li span")[0].text == "Impact season (450 or more PA with an OPS at least 10% above the MLB average)"
    assert "Best MLB season within six years" in page.get_text() and "31.00/100" in page.get_text()
    intro = "Every player falls into exactly one of these four outcomes. The percentages add to 100%."
    rounding_note = "Full-time odds on the Scout board · 30%. These include both of the first two outcomes."

    def check_outcome_copy(card, threshold, workload):
        assert "three MLB milestones" in card.select_one(".scout-outlook").get_text()
        assert card.select_one(".odds").find_previous_sibling("p").text == intro
        labels = [span.text for span in card.select(".odds li span")]
        assert labels[0].startswith("Impact season (")
        assert labels[1:] == [
            f"Full-time, no impact ({workload})",
            f"Part-time only (reaches {threshold} in a season but never reaches the full-time mark)",
            f"No part-time season (never reaches {threshold} in an MLB season)",
        ]
        assert [meter["aria-label"] for meter in card.select(".odds meter")] == labels
        assert card.select_one(".odds + p").text == rounding_note
        assert card.select_one(".odds + p + p.fine").text == (
            "From top to bottom, the outcomes count as 3, 2, 1 and 0 milestones. "
            "Multiply each unrounded percentage by its milestone count, add the results and divide by 3 to get the grade."
        )

    check_outcome_copy(page, "300 PA", "450 or more PA")
    assert [p.text.strip() for p in page.select('[data-active-value]')] == ["222.22", "5.56"]
    assert "111.11" not in page.get_text() and "Repriced" not in page.get_text()
    assert "Private preview" not in page.get_text() and "Current prices" not in page.get_text()
    assert "VC Scout rank #44" in page.get_text()
    assert "Fantasy pricing rank #1,502" in page.get_text()
    assert "#2,205" in page.get_text() and "#4,076" in page.get_text()
    assert "It stays at its Jan 5, 2027 value until he gets a VC Scout grade as a pitcher." in page.get_text()
    panel = page.select_one('section[aria-labelledby="history-title"]')
    assert panel["data-history-start"] == "2027-01-05"
    assert [(p["data-history-observation"], p["data-history-rank"]) for p in panel.select("[data-history-observation]")] == [("2027-01-05","44")]
    started = "Tracking started Jan 5, 2027. A chart appears after the next daily update."
    assert panel.select_one("[data-history-observation]").get_text() == started
    assert "#44" in panel.get_text()
    value_history = page.select_one('[data-value-observations="1"]')
    assert value_history.p.get_text() == started and not value_history.select("svg, details")
    prices.append(("2027-01-06", 222.23))
    updated = doc().select_one('[data-value-observations="2"]')
    assert updated.select_one("svg polyline")
    assert updated.select_one("[data-value-change]")["aria-label"] == "Value change since Jan 5, 2027"
    assert [day.text for day in updated.select("time")] == ["Jan 5, 2027", "Jan 6, 2027"]
    assert not panel.select("svg, details")
    row.update(forecast_source="pick, age and school type", forecast_role="pitcher", counted_stints="")
    board["forecast_window"] = [2028, 2033]
    draft_card = doc()
    assert draft_card.select_one(".forecast .eyebrow").text == "2028–2033 forecast"
    board["forecast_window"] = [2027, 2032]
    assert [m["value"] for m in draft_card.select(".odds meter")] == ["13", "17", "20", "50"]
    assert not re.search(r"\bstar\b", draft_card.get_text(" ", strip=True), re.IGNORECASE)
    check_outcome_copy(draft_card, "50 innings", "120 or more innings")
    assert "120 or more innings" in draft_card.select_one(".odds").get_text()
    assert "ERA at least 10% below" in draft_card.select_one(".odds").get_text()
    assert "Starting and relief innings both count" in draft_card.get_text()
    assert draft_card.select_one(".grade-source").get_text(" ", strip=True) == (
        "Graded on: draft pick, age, and whether he was drafted out of high school or college."
    )
    row.update(forecast_role=None, listed_role=None)
    edition.prices["players"].clear()
    check_outcome_copy(doc(), "300 PA or 50 innings", "at least 450 PA or 120 innings")
    edition.prices["players"]["101"] = "a"
    row.update(forecast_source="clean", forecast_role="hitter", listed_role="hitter", counted_stints="2026 AA TEX 200 PA")
    history["observations"] += [dict(date="2027-01-06", rank=None), dict(date="2027-01-07", rank=43)]
    history["segments"] = [dict(points="0,30",dot_x=0,dot_y=30), dict(points="240,10",dot_x=240,dot_y=10)]
    panel = doc().select_one('section[aria-labelledby="history-title"]')
    assert [p["points"] for p in panel.select("polyline")] == ["0,30","240,10"]
    assert [p["data-history-rank"] for p in panel.select("[data-history-observation]")] == ["44","","43"]
    assert "Unranked" in panel.get_text()
    row.update(clean_rank=None, grade=None, forecast_role=None, listing_state="missed_season")
    first["prices"]["5x5"]["repriced"] = None
    edition.prices["dynasty"] = [first]
    history.update(segments=[], observations=[dict(date="2027-01-05",rank=None)])
    page = doc()
    assert page.select_one("[data-scout-rank]")["data-scout-rank"] == ""
    assert not page.select(".odds")
    assert "Multiply each unrounded percentage" not in page.get_text()
    assert intro not in page.get_text()
    assert not page.select('[aria-label="Scout forecast"]')
    assert rounding_note not in page.get_text()
    assert "once he plays at Single‑A or above again" in page.get_text()
    assert not page.select("[data-active-value]")
    assert "No price listed" in page.get_text()
    panel = page.select_one('section[aria-labelledby="history-title"]')
    assert "No VC Scout rank recorded since launch." in panel.get_text() and "#" not in panel.get_text()
    assert not panel.select("svg,[data-history-observation]")
    first["prices"]["5x5"]["repriced"] = carried
    assert "It stays at its Jan 5, 2027 value until he gets a VC Scout grade for this role." in doc().get_text()

    row["name"] = "=invented"
    result, = csv.DictReader(io.StringIO(client.get("/export.csv").get_data(as_text=True)))
    assert result["name"] == "'=invented"
    assert result["listing_state"] == "No 2026 games recorded"
    assert result["price_source"] == "Fantasy pricing rank #1,502, from our previous prospect list"


def test_reserved_query_keys_cannot_override_scout_links():
    from web.scout_rehearsal_views import query_link
    app = create_app(None)
    @app.route("/prospects")
    def prospects():
        return scout_page("scout_list")
    app.view_functions["scout_release.scout_list"] = lambda: query_link("download", page=None)
    params = {"q": "Player", "page": 1, "mode": "prospects", "endpoint": "missing",
              "_scheme": "https", "_external": "1", "_anchor": "poison", "_method": "POST"}
    response = app.test_client().get("/prospects", query_string=params, headers={"HX-Request": "true"})
    assert response.status_code == 200
    assert response.headers["HX-Redirect"] == "/?q=Player&page=1"
    assert "q=Player" in response.text and "missing" not in response.text and "poison" not in response.text


def test_unusual_stints_keep_record_visible_without_fabricating_totals():
    from web.scout_rehearsal_views import stint_records, stint_lines, record_summary
    normal = stint_records("2026 AA TEX 400 PA; 2026 AAA Pacific Coast 20 PA")
    assert stint_lines(normal) == ["2026 · AA · 400 PA", "2026 · AAA · 20 PA"]
    assert record_summary(normal) == "2026 · AA to AAA · 420 PA"
    assert record_summary(stint_records("2021 A CAL 10 PA") + normal) == "2021–2026 · A to AAA · 430 PA"
    for extra in ["unexpected stint", "2026 XYZ LEAGUE 10 PA", "2026 AAA PCL n/a PA"]:
        records = normal + stint_records(extra)
        assert len(stint_lines(records)) == 3
        assert record_summary(records) == "See the playing record below."


def test_name_search_keeps_the_filtered_list_position(list_client):
    app = list_client.application
    edition = app.extensions["scout_rehearsal"].get()
    edition.board["players"] = [edition.by_id[pid] for pid in (11, 13, 12)]
    app.config["SCOUT_DEBUTED_IDS"] = lambda: set()
    whole = BeautifulSoup(list_client.get("/?callups=undebuted").data, "html.parser")
    last = whole.select("li[data-mlbam-id]")[-1]
    name = last.select_one(".player-text").text
    found = BeautifulSoup(list_client.get("/", query_string={"callups": "undebuted", "search": name}).data, "html.parser")
    assert [cell.text for cell in found.select(".rank-text")] == [last.select_one(".rank-text").text]
    assert "List position #2" in found.select_one(".rank-text").text


@pytest.mark.parametrize(("probability", "whole", "label"), [
    (.004, 0, "<1%"), (0, 0, "0%"), (.996, 100, "100%"), (1, 100, "100%"), (.5, 50, "50%")])
def test_odds_label_never_rounds_a_real_chance_to_certainty(probability, whole, label):
    from web.scout_rehearsal_views import odds_label
    assert odds_label(probability, whole) == label


def test_board_odds_match_the_card_and_fantasy_order_has_none(list_client):
    from web.scout_rehearsal_views import outcome_percentages
    edition = list_client.application.extensions["scout_rehearsal"].get()
    doc = BeautifulSoup(list_client.get("/").data, "html.parser")
    graded = 0
    for item in doc.select("li[data-mlbam-id]"):
        row = edition.by_id[int(item["data-mlbam-id"])]
        shown = [cell.b.text for cell in item.select(".row-odds > span")]
        if row["grade"] is None:
            assert shown == ["—", "—"]
            continue
        graded += 1
        impact = outcome_percentages(row["p_established"], row["p_regular"], row["p_star"])[0]
        assert shown == [f"{row['p_regular']:.0%}", f"{impact}%"]
        card = list_client.get(f"/players/{row['mlbam_id']}").get_data(as_text=True)
        assert f"<b>{impact}%</b>" in card
        explanation = BeautifulSoup(card, "html.parser").select_one("[data-scout-explanation]")
        assert f"{shown[0]} chance" in explanation.text
    assert graded
    assert [label.text for label in doc.select(".rank-head :is(.odds-full, .odds-impact)")] == ["Full-time odds", "Impact odds"]
    fantasy = BeautifulSoup(list_client.get("/?rank_by=fantasy").data, "html.parser")
    assert not fantasy.select(".row-odds, .has-odds, .rank-head .odds-full")


def test_card_opened_from_a_filtered_list_names_the_place_in_that_list(list_client):
    app = list_client.application
    edition = app.extensions["scout_rehearsal"].get()
    edition.board["players"] = [edition.by_id[pid] for pid in (11, 13, 12)]
    app.config["SCOUT_DEBUTED_IDS"] = lambda: set()
    board = BeautifulSoup(list_client.get("/?callups=undebuted").data, "html.parser")
    link = board.select("a[data-player-card]")[-1]["href"]
    assert "callups=undebuted" in link
    card = BeautifulSoup(list_client.get(link).data, "html.parser")
    assert card.select_one("[data-list-place]").text == "#2 among non-debuted prospects"
    assert f"#{edition.by_id[12]['clean_rank']}" in card.select_one(".rank-tile strong").text
    plain = BeautifulSoup(list_client.get("/").data, "html.parser").select_one("a[data-player-card]")["href"]
    assert "callups" not in plain and not BeautifulSoup(list_client.get(plain).data, "html.parser").select("[data-list-place]")


def test_listing_state_alone_keeps_overall_ranks(list_client):
    list_client.application.config["SCOUT_DEBUTED_IDS"] = lambda: set()
    assert b"List position" not in list_client.get("/?state=ranked").data
    assert b"List position" in list_client.get("/?state=ranked&callups=undebuted").data
