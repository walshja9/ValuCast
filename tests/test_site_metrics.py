"""First-party site-metrics tests: the narrow, owner-scoped analytics layer.

Scope is the contract (owner decision, 2026-07-30): pageviews by ROUTE
PATTERN, anonymous unique/returning visitors via the first-party vc_vid
cookie, referrer domain + UTM fields, X-visit classification, the five
named click events and four private engagement counters. NO raw IP, NO stored user agent, NO
fingerprinting; the public summary endpoint serves aggregates only. These
tests lock both what is collected and what is refused.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

import app as app_module
from app import app
from web.site_metrics import SiteMetricsStore


# ---------------------------------------------------------------------------
# Store unit tests
# ---------------------------------------------------------------------------
def _store(tmp_path):
    return SiteMetricsStore(str(tmp_path / "metrics.sqlite3"))


def test_disabled_store_is_a_silent_noop(tmp_path):
    store = SiteMetricsStore(None)
    assert store.enabled is False
    store.record_pageview(route="/", vid="a" * 32, is_new_visitor=True)
    store.record_click(metric="share_card")
    assert store.summary(days=7) == {"enabled": False}
    assert list(tmp_path.iterdir()) == []   # nothing written anywhere


def test_pageviews_aggregate_by_route(tmp_path):
    store = _store(tmp_path)
    for _ in range(3):
        store.record_pageview(route="/", vid="a" * 32, is_new_visitor=False)
    store.record_pageview(route="/player/<player_id>", vid="a" * 32,
                          is_new_visitor=False)
    s = store.summary(days=7)
    assert s["enabled"] is True
    assert s["pageviews"]["total"] == 4
    by_route = {r["route"]: r["n"] for r in s["pageviews"]["by_route"]}
    assert by_route == {"/": 3, "/player/<player_id>": 1}


def test_unique_and_returning_visitors(tmp_path):
    # Review F2: "returning" = the visitor's EARLIEST stored pageview predates
    # the reporting window. A second view five seconds later is the same
    # visit, not a return.
    store = _store(tmp_path)
    store.record_pageview(route="/", vid="a" * 32, is_new_visitor=True)
    store.record_pageview(route="/", vid="a" * 32, is_new_visitor=False)
    store.record_pageview(route="/", vid="b" * 32, is_new_visitor=True)
    # vid c first appeared long before the window and came back inside it.
    store.record_pageview(route="/", vid="c" * 32, is_new_visitor=True,
                          ts="2020-01-01T00:00:00Z")
    store.record_pageview(route="/", vid="c" * 32, is_new_visitor=False)
    s = store.summary(days=7)
    assert s["visitors"]["unique"] == 3
    assert s["visitors"]["returning"] == 1   # only c predates the window


def test_referrer_utm_and_x_classification(tmp_path):
    store = _store(tmp_path)
    store.record_pageview(route="/", vid="a" * 32, is_new_visitor=True,
                          referrer_domain="t.co", utm_source="x",
                          utm_campaign="launch", from_x=True)
    store.record_pageview(route="/", vid="b" * 32, is_new_visitor=True,
                          referrer_domain="news.ycombinator.com")
    s = store.summary(days=7)
    referrers = {r["domain"]: r["n"] for r in s["referrers"]}
    assert referrers == {"t.co": 1, "news.ycombinator.com": 1}
    assert s["x_visits"] == 1
    campaigns = s["utm_campaigns"]
    assert campaigns == [{"source": "x", "campaign": "launch", "n": 1}]


def test_clicks_counted_by_metric(tmp_path):
    store = _store(tmp_path)
    store.record_click(metric="share_card", vid="a" * 32)
    store.record_click(metric="share_card")
    store.record_click(metric="trade_analyzer")
    store.record_click(metric="outbound", target_domain="fangraphs.com")
    s = store.summary(days=7)
    assert s["clicks"] == {"share_card": 2, "trade_analyzer": 1, "outbound": 1}


def test_summary_window_excludes_old_events(tmp_path):
    store = _store(tmp_path)
    store.record_pageview(route="/", vid="a" * 32, is_new_visitor=True,
                          ts="2020-01-01T00:00:00Z")
    store.record_pageview(route="/", vid="b" * 32, is_new_visitor=True)
    s = store.summary(days=7)
    assert s["pageviews"]["total"] == 1
    assert s["visitors"]["unique"] == 1


def test_schema_stores_no_ip_or_user_agent_and_summary_leaks_no_vid(tmp_path):
    store = _store(tmp_path)
    store.record_pageview(route="/", vid="a" * 32, is_new_visitor=True)
    import sqlite3
    with sqlite3.connect(store.db_path) as con:
        columns = {row[1] for row in con.execute("PRAGMA table_info(events)")}
    assert not columns & {"ip", "remote_addr", "user_agent", "fingerprint"}
    # The public summary must be aggregates only — no visitor id anywhere.
    assert "a" * 32 not in json.dumps(store.summary(days=7))


def test_locked_database_never_delays_a_page(tmp_path):
    # Review F3: the recorder runs synchronously inside after_request, so a
    # locked database must drop the event near-instantly — lost analytics are
    # preferable to a delayed page.
    store = _store(tmp_path)
    store.record_pageview(route="/", vid="a" * 32, is_new_visitor=True)
    import sqlite3
    import time
    blocker = sqlite3.connect(store.db_path)
    try:
        blocker.execute("BEGIN EXCLUSIVE")
        start = time.monotonic()
        store.record_pageview(route="/", vid="b" * 32, is_new_visitor=True)
        elapsed = time.monotonic() - start
    finally:
        blocker.rollback()
        blocker.close()
    assert elapsed < 1.0


def test_prune_drops_only_expired_events(tmp_path):
    store = _store(tmp_path)
    store.record_pageview(route="/", vid="a" * 32, is_new_visitor=True,
                          ts="2020-01-01T00:00:00Z")
    store.record_pageview(route="/", vid="b" * 32, is_new_visitor=True)
    store.prune(keep_days=400)
    import sqlite3
    with sqlite3.connect(store.db_path) as con:
        remaining = con.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    assert remaining == 1


# ---------------------------------------------------------------------------
# App integration
# ---------------------------------------------------------------------------
@pytest.fixture
def metrics_client(tmp_path, monkeypatch):
    store = SiteMetricsStore(str(tmp_path / "metrics.sqlite3"))
    monkeypatch.setattr(app_module, "site_metrics", store)
    app.config["TESTING"] = True
    with app.test_client() as client:
        yield client, store


def test_html_pageview_sets_anonymous_cookie_and_records(metrics_client):
    client, store = metrics_client
    resp = client.get("/methodology")
    assert resp.status_code == 200
    cookie = next(
        (c for c in resp.headers.getlist("Set-Cookie") if c.startswith("vc_vid=")),
        None,
    )
    assert cookie is not None
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie
    s = store.summary(days=1)
    assert s["pageviews"]["total"] == 1
    assert s["visitors"]["unique"] == 1
    assert s["visitors"]["returning"] == 0


def test_same_window_revisit_is_not_returning(metrics_client):
    # Review F2 reversal: two views moments apart are one visitor, zero
    # returns. Backdating the earliest event before the window is what makes
    # the visitor "returning".
    client, store = metrics_client
    client.get("/methodology")
    client.get("/methodology")   # test client persists the cookie jar
    s = store.summary(days=1)
    assert s["pageviews"]["total"] == 2
    assert s["visitors"]["unique"] == 1
    assert s["visitors"]["returning"] == 0
    import sqlite3
    with sqlite3.connect(store.db_path) as con:
        con.execute(
            "UPDATE events SET ts='2020-01-01T00:00:00Z'"
            " WHERE id=(SELECT MIN(id) FROM events)"
        )
    assert store.summary(days=1)["visitors"]["returning"] == 1


def test_htmx_fragment_requests_are_not_pageviews(metrics_client):
    # Review F1 reversal: board filtering/search/detail fragments arrive with
    # HX-Request and must NOT inflate pageviews.
    client, store = metrics_client
    row = app_module.store.get_all()[0]
    resp = client.get(f"/player/{row.id}", headers={"HX-Request": "true"})
    assert resp.status_code == 200
    resp = client.get("/methodology", headers={"HX-Request": "true"})
    assert resp.status_code == 200
    assert store.summary(days=1)["pageviews"]["total"] == 0


def test_pageview_stores_route_pattern_not_raw_path(metrics_client, monkeypatch):
    client, store = metrics_client
    # Exercise the real Flask URL rule and metrics hook with an invented private
    # identifier. Rendering a valuation card is unrelated to this privacy check.
    monkeypatch.setitem(client.application.view_functions, "player_detail",
                        lambda player_id: "<html>Player</html>")
    response = client.get("/player/example-private-id?mode=dd_dynasty")
    assert response.status_code == 200
    routes = [r["route"] for r in store.summary(days=1)["pageviews"]["by_route"]]
    assert "/player/<player_id>" in routes
    assert all("example-private-id" not in route for route in routes)


def test_static_health_bots_and_404s_not_recorded(metrics_client):
    client, store = metrics_client
    client.get("/static/style.css")
    client.get("/health/ready")
    client.get("/methodology", headers={"User-Agent": "Examplebot/1.0 crawler"})
    client.get("/definitely-not-a-page-404")
    assert store.summary(days=1)["pageviews"]["total"] == 0


def test_x_visit_classified_from_referrer(metrics_client):
    client, store = metrics_client
    client.get("/methodology", headers={"Referer": "https://t.co/abc123"})
    s = store.summary(days=1)
    assert s["x_visits"] == 1
    assert {r["domain"] for r in s["referrers"]} == {"t.co"}


def test_utm_recorded_from_query(metrics_client):
    client, store = metrics_client
    client.get("/methodology?utm_source=x&utm_medium=social&utm_campaign=launch")
    s = store.summary(days=1)
    assert s["utm_campaigns"] == [{"source": "x", "campaign": "launch", "n": 1}]
    assert s["x_visits"] == 1   # utm_source=x classifies even without referrer


def test_click_event_endpoint_records_allowlisted_metric(metrics_client):
    client, store = metrics_client
    resp = client.post("/metrics/event", json={"metric": "share_card"})
    assert resp.status_code == 204
    resp = client.post(
        "/metrics/event", json={"metric": "outbound", "target": "fangraphs.com"}
    )
    assert resp.status_code == 204
    assert store.summary(days=1)["clicks"] == {"share_card": 1, "outbound": 1}


def test_click_event_endpoint_ignores_unknown_metric(metrics_client):
    client, store = metrics_client
    resp = client.post("/metrics/event", json={"metric": "evil_probe_xyz"})
    assert resp.status_code == 204   # no oracle for probing the allowlist
    assert store.summary(days=1)["clicks"] == {}


def test_watch_events_are_aggregate_only_and_discard_targets(metrics_client):
    client, store = metrics_client
    for metric in ("watch_player", "unwatch_player"):
        response = client.post(
            "/metrics/event",
            json={"metric": metric, "target": "682634_hitter"},
        )
        assert response.status_code == 204

    assert store.summary(days=1)["clicks"] == {
        "watch_player": 1,
        "unwatch_player": 1,
    }
    import sqlite3
    with sqlite3.connect(store.db_path) as con:
        targets = con.execute(
            "SELECT target_domain FROM events WHERE metric IN (?, ?)",
            ("watch_player", "unwatch_player"),
        ).fetchall()
    assert targets == [(None,), (None,)]


def test_my_players_fragment_does_not_inflate_pageviews(metrics_client):
    client, store = metrics_client
    response = client.get("/my-players", headers={"HX-Request": "true"})

    assert response.status_code == 200
    assert store.summary(days=1)["pageviews"]["total"] == 0


def test_summary_endpoint_serves_aggregates_only(metrics_client):
    client, store = metrics_client
    client.get("/methodology")
    resp = client.get("/metrics/summary?days=7")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["enabled"] is True
    assert data["pageviews"]["total"] == 1
    text = resp.get_data(as_text=True)
    # No 32-hex visitor id may appear anywhere in the public payload.
    import re
    assert not re.search(r"\b[0-9a-f]{32}\b", text)


def test_csp_and_security_headers_unchanged(metrics_client):
    client, _ = metrics_client
    resp = client.get("/methodology")
    assert resp.headers["Content-Security-Policy"] == app_module._CSP_POLICY
    assert resp.headers["X-Content-Type-Options"] == "nosniff"


def test_metrics_js_served_and_included_in_base(metrics_client):
    client, _ = metrics_client
    assert b"metrics.js" in client.get("/methodology").data
    resp = client.get("/static/metrics.js")
    assert resp.status_code == 200
    assert b"data-metric" in resp.data


def test_metrics_js_recognizes_share_surfaces_centrally(metrics_client):
    # Review F4: internal share-card / player-card / share-PNG links are
    # recognized centrally in metrics.js, not only via per-template tags.
    client, _ = metrics_client
    js = client.get("/static/metrics.js").data
    for marker in (b"share-card", b"player-card", b"/share/"):
        assert marker in js


def test_retired_trade_links_record_no_usage(metrics_client):
    client, store = metrics_client
    assert client.get("/trade?give=example&get=other").status_code == 404
    summary = store.summary(days=1)
    assert summary["clicks"] == {}
    assert summary["pageviews"]["total"] == 0


def test_disabled_store_sets_no_cookie(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "site_metrics", SiteMetricsStore(None))
    app.config["TESTING"] = True
    with app.test_client() as client:
        resp = client.get("/methodology")
        assert not any(
            c.startswith("vc_vid=") for c in resp.headers.getlist("Set-Cookie")
        )
        assert client.get("/metrics/summary").get_json() == {"enabled": False}


def test_monitor_exempts_home_and_keeps_serving_requests(metrics_client, monkeypatch):
    from contextlib import closing
    import sqlite3
    from types import SimpleNamespace
    from web import traffic_monitor

    client, store = metrics_client
    mon = traffic_monitor.Monitor.configured(
        {"VALUCAST_TRAFFIC_MODE": "monitor", "VALUCAST_HOME_NETWORKS": "8.8.8.8",
         "RENDER": "true"}, store)
    assert mon is not None
    monkeypatch.setattr(app_module, "traffic_monitor", mon)
    monkeypatch.setattr(traffic_monitor, "time", SimpleNamespace(monotonic=lambda: 1))
    home = {"CF-Connecting-IP": "8.8.8.8"}
    remote = {"CF-Connecting-IP": "1.1.1.1", "X-Forwarded-For": "8.8.8.8",
              "User-Agent": "Example client private marker"}
    assert "vc_vid" not in client.get("/methodology", headers=home).headers.get("Set-Cookie", "")
    assert client.post("/metrics/event", json={"metric": "outbound"}, headers=home).status_code == 204
    assert not mon._recent
    with closing(sqlite3.connect(store.db_path)) as con:
        assert con.execute("SELECT count(*) FROM traffic_counts").fetchone()[0] == 0
    responses = [client.get("/methodology", headers=remote) for _ in range(42)]
    assert all(r.status_code == 200 and "Retry-After" not in r.headers for r in responses)
    assert "vc_vid" in responses[0].headers.get("Set-Cookie", "")
    assert client.get("/methodology", headers=home).status_code == 200
    for ua in ("Googlebot", "Twitterbot", "GPTBot"):
        assert client.get("/methodology", headers={**remote, "User-Agent": ua}).status_code == 200
    client.get("/methodology", headers={**remote, "HX-Request": "true"})
    client.get("/methodology")  # missing ingress, no client bucket
    assert client.post("/metrics/event", json={"metric": "share_card"}, headers=remote).status_code == 204
    public = client.get("/metrics/summary?days=7", headers=remote).get_json()
    assert public["visitors"]["unique"] == 1
    assert public["pageviews"]["total"] == 42
    assert public["clicks"] == {"share_card": 1}
    assert "traffic" not in json.dumps(public)
    with closing(sqlite3.connect(store.db_path)) as con:
        assert con.execute("SELECT sum(over_limit) FROM traffic_tags").fetchone()[0] == 2
        assert con.execute("SELECT sum(hits) FROM traffic_counts").fetchone()[0] == 49
        dump = " ".join(con.iterdump())
        for secret in ("8.8.8.8", "1.1.1.1", "private marker", "Googlebot"):
            assert secret not in dump
        assert "unresolved" in dump


def test_monitor_failures_do_not_interrupt_requests(metrics_client, monkeypatch):
    from types import SimpleNamespace

    def broken(*args):
        raise RuntimeError("simulated failure")

    client, store = metrics_client
    monkeypatch.setattr(app_module, "traffic_monitor", SimpleNamespace(observe=broken))
    assert client.get("/methodology").status_code == 200
    assert client.post("/metrics/event", json={"metric": "share_card"}).status_code == 204
    assert store.summary()["pageviews"]["total"] == 1
    monitor = app_module.Monitor(render=False)
    monkeypatch.setattr(app_module, "traffic_monitor", monitor)
    monkeypatch.setattr(store, "record_observation", broken)
    assert client.get("/methodology", headers={"HX-Request": "true"},
                      environ_overrides={"REMOTE_ADDR": "1.1.1.1"}).status_code == 200


def test_bulk_rejection_precedes_cache_and_stays_out_of_visitors(metrics_client, monkeypatch):
    from contextlib import closing
    import sqlite3
    from web.traffic_monitor import Monitor

    client, store = metrics_client
    env = {"RENDER": "true", "VALUCAST_TRAFFIC_MODE": "block_bulk",
           "VALUCAST_HOME_NETWORKS": "8.8.8.8"}
    mon = Monitor.configured(env, store)
    assert mon is not None
    monkeypatch.setattr(app_module, "traffic_monitor", mon)
    external = {"CF-Connecting-IP": "1.1.1.1", "X-Forwarded-For": "8.8.8.8",
                "User-Agent": "Amazonbot/0.1"}
    home = {**external, "CF-Connecting-IP": "8.8.8.8"}
    robots = client.get("/robots.txt", headers=external)
    assert robots.status_code == 200
    assert b"User-agent: Amazonbot" in robots.data
    assert b"User-agent: meta-externalagent" in robots.data
    assert b"Disallow: /" in robots.data and b"User-agent: *\nAllow: /" in robots.data
    assert client.get("/methodology", headers=home).status_code == 200
    assert client.get("/methodology", headers={**external, "User-Agent": "Twitterbot"}).status_code == 200
    for method in ("GET", "HEAD"):
        response = client.open("/methodology", headers=external, method=method)
        assert response.status_code == 403
        assert response.cache_control.no_store
        assert "Set-Cookie" not in response.headers
    with closing(sqlite3.connect(store.db_path)) as con:
        assert con.execute("SELECT sum(hits) FROM traffic_counts WHERE signal='blocked_bulk'").fetchone() == (2,)
        assert con.execute("SELECT count(*) FROM events").fetchone() == (0,)
    assert "blocked_bulk" not in json.dumps(store.summary())
    assert client.get("/methodology", headers={**external, "User-Agent": "Browser"}).status_code == 200
    assert store.summary()["visitors"]["unique"] == 1
    monkeypatch.setattr(app_module, "traffic_monitor", Monitor.configured(
        dict(env, VALUCAST_TRAFFIC_MODE="monitor"), store))
    assert client.get("/methodology", headers=external).status_code == 200
    assert b"Disallow: /" not in client.get("/robots.txt", headers=external).data


def test_private_actions_require_externally_monitored_visitor(metrics_client, monkeypatch):
    from contextlib import closing
    import sqlite3

    client, store = metrics_client
    mon = app_module.Monitor.configured(
        {"RENDER": "true", "VALUCAST_HOME_NETWORKS": "8.8.8.8",
         "VALUCAST_TRAFFIC_MODE": "block_bulk"}, store)
    monkeypatch.setattr(app_module, "traffic_monitor", mon)
    other = {"CF-Connecting-IP": "1.1.1.1", "User-Agent": "Example Browser"}

    def signal(headers, metric="player_search"):
        return client.post("/metrics/event", headers=headers, json={
            "metric": metric, "target": "private.example", "query": "private name",
        }).status_code

    assert signal(other) == 204  # no page cookie
    assert client.get("/methodology", headers=other).status_code == 200
    assert signal({**other, "CF-Connecting-IP": "8.8.8.8"}) == 204
    assert signal({}) == 204
    assert signal({**other, "Sec-Fetch-Site": "cross-site"}) == 204
    assert signal({**other, "User-Agent": "Twitterbot"}) == 204
    assert signal({**other, "User-Agent": "Amazonbot"}) == 403
    for metric in ("player_search", "card_open", "board_filter", "active_30s"):
        assert signal(other, metric) == 204
    assert store.summary()["clicks"] == {}
    with closing(sqlite3.connect(store.db_path)) as db:
        assert db.execute("SELECT count(*) FROM events WHERE kind='engagement'").fetchone() == (4,)
        dump = " ".join(db.iterdump())
        assert "private.example" not in dump and "private name" not in dump
