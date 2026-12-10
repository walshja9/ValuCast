"""List and export exercise the same active Scout rows with invented players."""
import csv
import io
from types import SimpleNamespace

from bs4 import BeautifulSoup
import pytest

from web import scout_rehearsal_views as views


@pytest.fixture
def list_client(monkeypatch):
    def player(pid, name, role, rank):
        return dict(mlbam_id=pid, name=name, forecast_role=role, listed_role=role,
                    clean_rank=rank, grade=60 if rank else None, p_established=None, p_regular=None,
                    p_star=None, listing_state="ranked" if rank else "signed_unranked")

    players = [player(11, "First Player", "hitter", 44), player(12, "Second Player", "pitcher", 76),
               player(13, "Unsigned Role", None, None)]
    prices = {"players": {"11": "a", "12": "b"}, "formats": ["5x5", "obp"],
              "snapshot_generated_at": "2026-12-08"}
    def role_prices(role, standard, obp):
        return {"role": role, "prices": {fmt: {"repriced": dict(prospect_rank=rank, dynasty_rank=rank+10,
                                                               value=10, source="Clean Scout rank", source_rank=rank)}
                                         for fmt, rank in (("5x5", standard), ("obp", obp))}}
    board = dict(grading_season=2026, forecast_window=[2027, 2032], counts={"ranked": 2}, players=players)
    ed = SimpleNamespace(board=board, prices=prices, details={}, by_id={r["mlbam_id"]: r for r in players},
                         dynasty_by_id={"a": role_prices("hitter", 2, 1), "b": role_prices("pitcher", 1, 2)})
    app = views.create_app(SimpleNamespace(get=lambda: ed))
    app.config.update(TESTING=True, SCOUT_DEBUTED_IDS=lambda: {"12"},
                      SCOUT_PUBLICATION=lambda: ("preliminary", "Preliminary — test blocker"))
    def facts(_, row, role=None):
        pid = row["mlbam_id"]
        return dict(positions={11: ("SS",), 12: ("P",), 13: ()}[pid], age={11: 18, 12: 22, 13: None}[pid],
                    level="AA" if pid < 13 else None, eta="2027" if pid == 11 else None,
                    team="BOS" if pid < 13 else None, young_for_level=pid == 11,
                    call_up_label="In MLB" if pid == 12 else "", call_up_note="On the MLB roster." if pid == 12 else "",
                    age_listed=pid == 12, pending_team_level=pid == 13, has_debuted=pid == 12, player_id=None)
    monkeypatch.setattr(views, "player_facts", facts, raising=False)
    return app.test_client()


def addresses(body):
    return [int(r["data-mlbam-id"]) for r in body.select("tr[data-mlbam-id]")]


@pytest.mark.parametrize("args, expected", [
    ("pool=pitcher", [12]), ("position=P", [12]), ("position=SP", [12]), ("position=RP", [12]), ("position=SS", [11]),
    ("role=bogus&state=bogus&format=bogus", [11, 12, 13]),
    ("rank_by=fantasy&format=5x5", [12, 11, 13]), ("rank_by=fantasy&format=obp", [11, 12, 13]),
    ("rank_by=league", [11, 12, 13]), ("callups=debuted", [12]), ("search=13", [13]),
])
def test_ranked_filter_order_and_download(list_client, args, expected):
    html = list_client.get("/?" + args)
    assert html.status_code == 200
    assert addresses(BeautifulSoup(html.data, "html.parser")) == expected
    response = list_client.get("/export.csv?" + args)
    assert response.status_code == 200
    rows = list(csv.DictReader(io.StringIO(response.get_data(as_text=True))))
    assert [int(row["mlbam_id"]) for row in rows] == expected
    for row in rows:
        assert row["scout_rank"] == {"11": "44", "12": "76", "13": ""}[row["mlbam_id"]]
        assert row["Publication Status"] == "preliminary"
        assert row["Publication Note"] == "Preliminary — test blocker"


def test_list_facts_and_actions(list_client):
    response = list_client.get("/")
    body = BeautifulSoup(response.data, "html.parser")
    assert body.select_one('select[name="callups"]')
    assert not body.select_one('#toolbar-secondary select[name="callups"]')
    assert body.select_one('button[aria-controls="toolbar-secondary"][aria-expanded="false"]')
    assert body.select_one('#search-input')
    guide = body.select_one("details.scout-rank-guide")
    assert guide and not guide.has_attr("open") and guide.summary.get_text(strip=True) == "What these ranks mean"
    assert "your league" not in guide.get_text().lower()
    choices = {option["value"]: option.get_text(strip=True) for option in body.select("select[name=position] option")}
    assert choices["P"] == "Pitcher" and not {"SP", "RP"} & choices.keys()
    second = body.select_one('tr[data-mlbam-id="12"]').get_text(" ", strip=True)
    assert "Age 22 (listed)" in second and "On the MLB roster." in second
    assert "Team not yet assigned. Level appears once he plays." in body.select_one('tr[data-mlbam-id="13"]').get_text()
    assert body.select_one("a[href*='rank_by=fantasy']")
    assert body.select_one("a[href*='/prospects/share-card']")
    assert "Preliminary" in body.get_text()
    first = body.select_one('tr[data-mlbam-id="11"]')
    for fact in ("Young for AA", "BOS", "SS", "18", "2027"):
        assert fact in first.get_text(" ", strip=True)
    assert body.select_one('tr[data-mlbam-id="12"]').find(string="In MLB")
    assert first.select_one('button[data-watch-key="11_hitter"]')
    assert first.select_one('button[data-compare-id="11"]')
    assert body.select_one('button[data-watch-key="13_scout"]')
    assert not body.select_one('tr[data-mlbam-id="13"]').get("data-scout-rank")
    fragment = BeautifulSoup(list_client.get("/?q=First", headers={"HX-Request": "true",
                              "HX-Target": "rankings-container"}).data, "html.parser")
    assert addresses(fragment) == [11]
    assert not fragment.find("html")
    csv_rows = list(csv.DictReader(io.StringIO(list_client.get("/export.csv").get_data(as_text=True))))
    first = csv_rows[0]
    for field, value in (("Age", "18"), ("Level", "AA"), ("Team", "BOS"), ("ETA", "2027"), ("Positions", "SS")):
        assert first[field] == value
    assert csv_rows[2]["Age"] == ""


@pytest.mark.parametrize("position, expected", [("OF", [11, 12]), ("CF", [11]), ("LF", [12]), ("DH", [])])
def test_scout_outfield_filter_matches_real_position_tokens(list_client, monkeypatch, position, expected):
    original = views.player_facts
    positions = {11: ("CF", "RF"), 12: ("OF", "LF"), 13: ()}

    def facts(data, row, role=None):
        return {**original(data, row, role), "positions": positions[row["mlbam_id"]]}

    monkeypatch.setattr(views, "player_facts", facts)
    query = "?position=" + position
    assert addresses(BeautifulSoup(list_client.get("/" + query).data, "html.parser")) == expected
    rows = csv.DictReader(io.StringIO(list_client.get("/export.csv" + query).get_data(as_text=True)))
    assert [int(row["mlbam_id"]) for row in rows] == expected


def test_unpriced_format_and_stale_page_use_available_scout_order(list_client, monkeypatch):
    monkeypatch.setattr(views, "PAGE_SIZE", 1)
    response = list_client.get("/?format=custom&rank_by=fantasy&page=99",
                               headers={"HX-Request": "true", "HX-Target": "rankings-container"})
    assert response.status_code == 200
    doc = BeautifulSoup(response.data, "html.parser")
    assert addresses(doc) == [13]
    assert doc.select_one('[data-scout-order="default"]')
    assert not doc.select_one('.scout-order a[href*="rank_by=fantasy"]')
    assert "rank_by=fantasy" not in response.headers["HX-Replace-Url"] and "page=3" in response.headers["HX-Replace-Url"]
    assert addresses(BeautifulSoup(list_client.get("/?page=-1").data, "html.parser")) == [11]
    assert addresses(BeautifulSoup(list_client.get("/?search=nobody&page=99").data, "html.parser")) == []


@pytest.mark.parametrize("fmt, rank_label, rank", [("5x5", "Fantasy prospect rank (5×5)", 1), ("custom", "VC Scout rank", 44)])
def test_clean_graphic_uses_available_order_name_and_global_rank(list_client, monkeypatch, fmt, rank_label, rank):
    import app as site
    from flask import request

    edition = list_client.application.extensions["scout_rehearsal"].get()
    monkeypatch.setattr(site, "SCOUT_MANIFEST", {"active": "clean"})
    monkeypatch.setitem(site.app.extensions, "public_scout", edition)
    with site.app.test_request_context("/prospects/share-card?rank_by=fantasy&format=" + fmt):
        rows, name, valuation = site._prospect_share_rows(request.args, 10, None, None, None)
        assert name == rows[0].share_rank_name == rank_label
        assert rows[0].share_rank == rank
        assert site._prospect_share_heading(None, name, valuation) == f"Prospects · {rank_label}"
    with site.app.test_request_context("/prospects/share-card?position=SP"):
        assert site._prospect_share_position() == "P"


def test_native_compare_and_watchlist_include_role_pending_and_keep_grade_blank(list_client, monkeypatch):
    import app as site
    monkeypatch.setattr(site, "SCOUT_MANIFEST", {"active": "clean"})
    monkeypatch.setattr(site, "_my_players_fallbacks", lambda store: {})
    app = list_client.application
    app.add_url_rule("/compare", view_func=site.compare)
    app.add_url_rule("/my-players", view_func=site.my_players)
    compare = list_client.get("/compare?mode=prospects&p1=13&p2=11&search=First")
    assert compare.status_code == 200
    soup = BeautifulSoup(compare.data, "html.parser")
    assert [a.get_text(strip=True) for a in soup.select(".compare-player a")] == ["Unsigned Role", "First Player"]
    lines = {r.td.get_text(strip=True): [c.get_text(strip=True) for c in r.select("td")[1:]]
             for r in soup.select(".compare-table tbody tr") if r.td}
    assert lines["VC Scout rank"] == ["—", "#44"]
    assert lines["Fantasy prospect rank (5×5)"] == ["—", "#2"]
    saved = list_client.get("/my-players?mode=prospects&watch=13_scout&watch=11_hitter", headers={"HX-Request":"true"})
    assert saved.status_code == 200
    soup = BeautifulSoup(saved.data, "html.parser")
    rows = soup.select(".my-player-row")
    assert [r.strong.get_text(strip=True) for r in rows] == ["First Player", "Unsigned Role"]
    assert "#44" in rows[0].get_text()
    assert "#44" not in rows[1].get_text()
    assert rows[1].select_one('a[href*="/players/13"]')
    monkeypatch.setattr(site, "_build_dynasty_context", lambda *args, **kwargs: {"dd_rows": []})
    elsewhere = list_client.get("/my-players?mode=dd_dynasty&watch=13_scout", headers={"HX-Request":"true"})
    link = BeautifulSoup(elsewhere.data, "html.parser").select_one('.my-player-row a[href*="/players/13"]')
    assert link and link.get_text(strip=True) == "Unsigned Role"
    assert not site._parse_watch_keys(["13_unknown", "13_pitcher_extra", "0_scout"])


def test_disabled_formats_do_not_show_a_fantasy_price(list_client, monkeypatch):
    monkeypatch.setenv("VALUCAST_DYNASTY_PRESET_VALUE", "0")
    def board(query):
        return BeautifulSoup(list_client.get("/?" + query).data, "html.parser")
    assert [o["value"] for o in board("").select('select[name=format] option')] == ["5x5"]
    obp = board("format=obp")
    assert obp.select_one('select[name=format] option[value=obp][selected]')
    assert "Fantasy ranks are unavailable for this scoring format." in obp.get_text()
    for fmt, want in (("obp", ""), ("5x5", "2")):
        rows = list(csv.DictReader(io.StringIO(list_client.get("/export.csv?format="+fmt).get_data(as_text=True))))
        assert rows[0]["fantasy_prospect_rank"] == want
        assert rows[0]["scout_rank"] == "44"


def test_replacement_divider_uses_global_fantasy_rank_and_survives_filter(list_client):
    edition = list_client.application.extensions["scout_rehearsal"].get()
    for key,new_rank in [("a", 4), ("b", 7)]:
        edition.dynasty_by_id[key]["prices"]["5x5"]["repriced"]["prospect_rank"] = new_rank
    qs = "?rank_by=fantasy&teams=4&pslots=1&budget=260&roster=48"
    soup = BeautifulSoup(list_client.get("/" + qs).data, "html.parser")
    divider = soup.select_one("tr.cutoff-row")
    assert divider and "4 prospect slots" in divider.get_text()
    assert divider.find_next_sibling("tr")["data-mlbam-id"] == "12"
    for field, value in (("pslots", "1"), ("teams", "4"), ("roster", "48"), ("budget", "260")):
        assert soup.select_one(f"#league-setup input[name={field}]")["value"] == value
    assert not BeautifulSoup(list_client.get("/?teams=4&pslots=1").data, "html.parser").select_one("tr.cutoff-row")
    assert not BeautifulSoup(list_client.get("/" + qs + "&search=Second").data, "html.parser").select_one("tr.cutoff-row")


@pytest.mark.parametrize("rank,tier", [(1, 1), (10, 1), (11, 2), (25, 2), (26, 3),
                                      (50, 3), (51, 4), (100, 4), (101, 5), (200, 5), (201, None)])
def test_fantasy_tiers_keep_global_rank_after_filtering_or_paging(list_client, monkeypatch, rank, tier):
    edition = list_client.application.extensions["scout_rehearsal"].get()
    edition.dynasty_by_id["a"]["prices"]["5x5"]["repriced"]["prospect_rank"] = rank
    other_rank = edition.dynasty_by_id["b"]["prices"]["5x5"]["repriced"]["prospect_rank"]
    target_page = 1 if rank <= other_rank else 2
    monkeypatch.setattr(views, "PAGE_SIZE", 1)
    for query in ("search=First+Player", f"page={target_page}"):
        doc = BeautifulSoup(list_client.get("/?rank_by=fantasy&" + query).data, "html.parser")
        target = doc.select_one('tr[data-mlbam-id="11"]')
        assert target is not None
        badge = target.select_one("[data-fantasy-tier]")
        assert (badge.get_text(strip=True) if badge else None) == (f"Tier {tier}" if tier else None)


def test_fantasy_tiers_only_on_standard_fantasy_order(list_client):
    edition = list_client.application.extensions["scout_rehearsal"].get()
    other_formats = ("obp", "points", "6x6", "7x7", "7x7_ops", "sv_hld")
    edition.prices["formats"] = ["5x5", *other_formats]
    for fmt in other_formats:
        for player in edition.dynasty_by_id.values():
            player["prices"][fmt] = player["prices"]["5x5"]
    queries = ["rank_by=default&format=5x5", *(f"rank_by=fantasy&format={fmt}" for fmt in other_formats)]
    for query in queries:
        response = list_client.get("/?search=First&" + query)
        target = BeautifulSoup(response.data, "html.parser").select_one('tr[data-mlbam-id="11"]')
        assert target is not None
        assert not target.select_one("[data-fantasy-tier]")
