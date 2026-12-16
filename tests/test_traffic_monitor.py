"""Synthetic traffic only. No app data, network calls or real addresses."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
from types import SimpleNamespace
import sqlite3

import pytest

from web.site_metrics import SiteMetricsStore
from web.traffic_monitor import Monitor, Observation
from web.traffic_report import report


ENV = {"RENDER": "true", "VALUCAST_TRAFFIC_MODE": "monitor",
       "VALUCAST_HOME_NETWORKS": "8.8.8.8,2606:4700:4700::/64"}


def req(addr="1.1.1.1", path="/prospects/share-card", ua="Example Browser",
        peer="10.0.0.2", method="GET"):
    return SimpleNamespace(url_rule=SimpleNamespace(rule=path), endpoint="page",
                           method=method, remote_addr=peer, user_agent=SimpleNamespace(string=ua),
                           headers={"CF-Connecting-IP": addr, "X-Forwarded-For": "8.8.8.8"})


@pytest.fixture
def store(tmp_path):
    return SiteMetricsStore(str(tmp_path / "events.sqlite"))


@pytest.mark.parametrize("mode", ["", "off", "block", "MONITOR"])
def test_explicit_opt_in_only(store, mode):
    assert Monitor.configured(dict(ENV, VALUCAST_TRAFFIC_MODE=mode), store) is None


@pytest.mark.parametrize("bad", ["", "10.0.0.0/8", "0.0.0.0/0", "8.8.8.0/24",
                                 "2606:4700::/32", "invalid", "127.0.0.1"])
def test_missing_or_unsafe_hosted_config(store, bad, caplog):
    assert not Monitor.configured(dict(ENV, VALUCAST_HOME_NETWORKS=bad), store)
    if bad:
        assert bad not in caplog.text


def test_ingress_and_address_families(store):
    mon = Monitor.configured(ENV, store)
    for home in ("8.8.8.8", "::ffff:8.8.8.8", "2606:4700:4700::1111"):
        assert mon.observe(req(home)).signal == "local"
    for missing in (None, "", "8.8.8.8, 1.1.1.1", "172.16.0.8", "::1", "invalid"):
        assert mon.observe(req(missing)).signal == "unresolved"
    assert not mon._recent
    assert mon.observe(req()).signal == "unflagged"
    direct = Monitor(render=False)
    for peer in ("127.0.0.1", "192.168.5.8", "10.1.0.1", "::1", "fd12::2"):
        assert direct.observe(req(peer=peer)).signal == "local"
    assert direct.observe(req(addr="8.8.8.8", peer="1.1.1.1")).signal == "unflagged"


@pytest.mark.parametrize("ua,signal", [
    ("Googlebot","search"), ("Twitterbot/1","preview"), ("Bytespider","crawler"),
    ("GPTBot","crawler"), ("Wget/1","script"), ("","no_agent"), ("Browser","unflagged"),
])
def test_signals(ua, signal):
    assert Monitor(render=True).observe(req(ua=ua)).signal == signal


def test_limits_are_separate_rolling_and_bounded(monkeypatch):
    import web.traffic_monitor as tm
    tick = [10]
    monkeypatch.setattr(tm, "time", SimpleNamespace(monotonic=lambda: tick[0]))
    mon = Monitor(render=True, capacity=3)
    assert not any(mon.observe(req()).over for _ in range(20))
    assert mon.observe(req()).over
    assert not mon.observe(req(path="/prospects")).over
    assert not mon.observe(req("1.0.0.1")).over
    tick[0] += 10
    assert not mon.observe(req()).over
    for i in range(15):
        mon.observe(req(f"1.1.1.{i}"))
    assert len(mon._recent) == 3
    assert "1.1.1." not in repr(mon._recent)
    assert mon.observe(req(path="/health/ready")) is None
    assert mon.observe(req(path="/robots.txt")) is None


def test_concurrent_requests(monkeypatch):
    import web.traffic_monitor as tm
    monkeypatch.setattr(tm, "time", SimpleNamespace(monotonic=lambda: 1))
    mon = Monitor(render=True)
    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(lambda _: mon.observe(req()).over, range(70))) == 50


def test_private_report_and_retention(store):
    now = datetime(2026, 12, 15, 18, tzinfo=timezone.utc)
    def stamp(days):
        return (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")

    clean = Observation("page", "unflagged")

    def view(key, days, obs=clean):
        store.record_pageview(route="/", vid=key*32, is_new_visitor=False,
                              observation=obs, ts=stamp(days))

    view("a", 4, None)
    old = report(store.db_path, now=now)
    assert old["breakdown"]["unclassified"]["ids"] == 1 and not old["observations_present"]
    store.prepare_monitor()
    store.prepare_monitor()
    view("b", 5)
    view("b", 2)
    view("c", 6)
    view("c", 4, Observation("page", "unflagged", True))
    view("d", 1)
    store.record_click(metric="share_card", vid="d"*32, ts=stamp(1),
                       observation=Observation("beacon", "unflagged"))
    view("e", 9)
    view("e", 2)
    view("f", 8)
    view("f", 7.5)
    view("g", 13)
    view("g", 5)
    view("h", 0)
    result = report(store.db_path, now=now)
    assert result["audience"] == dict(ids=6, views=8, one_view=4, seen_before_window=2,
                                      multiple_utc_dates=2, span_at_least_24h=2,
                                      with_action=1, engaged=3)
    assert result["breakdown"]["flagged"]["ids"] == 1
    assert result["breakdown"]["unflagged"]["engaged"] == 2
    assert result["first_visit_return_24h_to_7d"] == dict(
        first_seen=3, returned=1, unflagged_first_seen=3, unflagged_returned=1)
    assert sum(r["requests"] for r in result["requests"]) == 8
    assert sum(r["would_limit"] for r in result["requests"]) == 1
    assert "a"*32 not in json.dumps(result)
    assert "would_limit" not in json.dumps(store.summary())
    view("x", 5000)
    store.prune()
    with closing(sqlite3.connect(store.db_path)) as con:
        assert con.execute("SELECT count(*) FROM traffic_tags LEFT JOIN events "
                           "ON events.id=event_id WHERE events.id IS NULL").fetchone()[0] == 0
        assert not con.execute("SELECT 1 FROM traffic_counts WHERE minute<?",
                               (stamp(4900)[:16],)).fetchone()


def test_report_cannot_create_database(tmp_path):
    path = Path(tmp_path) / "absent.sqlite"
    with pytest.raises(FileNotFoundError):
        report(path)
    assert not path.exists()


@pytest.mark.parametrize("agent", [
    "Mozilla/5.0 (compatible; Amazonbot/0.1; +https://developer.amazon.com/support/amazonbot)",
    "Mozilla/5.0 (compatible; meta-externalagent/1.1 (+https://example.org/crawler))",
    "GPTBot/1.1", "ClaudeBot", "CCBot/2.0", "Bytespider", "AhrefsBot",
    "SemrushBot", "MJ12bot", "DotBot",
])
def test_bulk_mode_is_explicit_and_external_only(store, agent):
    guard = Monitor.configured(dict(ENV, VALUCAST_TRAFFIC_MODE="block_bulk"), store)
    assert guard is not None
    assert guard.observe(req(ua=agent)).blocked
    assert guard.observe(req(ua=agent, method="HEAD")).blocked
    assert not Monitor.configured(ENV, store).observe(req(ua=agent)).blocked
    for addr in ("8.8.8.8", "::ffff:8.8.8.8", "2606:4700:4700::a", None, "invalid"):
        obs = guard.observe(req(addr=addr, ua=agent))
        assert obs.excluded and not obs.blocked
    for path in ("/health", "/health/ready", "/robots.txt"):
        assert guard.observe(req(path=path, ua=agent)) is None


@pytest.mark.parametrize("agent", [
    "Googlebot/2.1", "Bingbot", "DuckDuckBot", "OAI-SearchBot", "Amzn-SearchBot",
    "Amzn-User", "Meta-ExternalFetcher", "facebookexternalhit", "Twitterbot/1.0",
    "Discordbot", "Slackbot", "LinkedInBot", "WhatsApp", "Claude-User", "ChatGPT-User",
    "Mozilla/5.0", "ValuCast-Owner-QA", "curl/8", "python-requests/2", "Render/1.0",
    "NotAmazonbot", "fictional-gptbot-agent", "OtherBot", "",
])
def test_bulk_mode_does_not_enforce_rate_or_generic_signals(store, agent):
    guard = Monitor.configured(dict(ENV, VALUCAST_TRAFFIC_MODE="block_bulk"), store)
    assert guard is not None
    assert all(not guard.observe(req(ua=agent)).blocked for _ in range(24))
    assert guard.observe(req(ua=agent)).over


def test_actions_deduplicate_ids_and_exclude_mixed_or_flagged_activity(store):
    store.prepare_monitor()
    now = datetime(2026, 12, 16, 11, tzinfo=timezone.utc)
    stamp = "2026-12-16T10:00:00Z"
    clear = Observation("page", "unflagged")
    for key, obs in (("a", clear), ("b", None), ("c", clear)):
        store.record_pageview(route="/", vid=key*32, is_new_visitor=True, observation=obs, ts=stamp)
    for key in "aabcd":
        store.record_click(metric="player_search", vid=key*32, observation=clear, ts=stamp)
    store.record_click(metric="card_open", vid="c"*32, observation=Observation("beacon","script"), ts=stamp)
    data = report(store.db_path, days=1, now=now)
    assert data["unflagged_actions"] == [{"metric": "player_search", "ids": 1, "events": 2}]
    assert data["breakdown"]["unflagged"]["engaged"] == 1
    assert data["audience"]["ids"] == 3
    assert store.summary()["clicks"] == {}
    assert "a"*32 not in json.dumps(data)


def test_owner_view_offline_empty_and_legacy_snapshots(store):
    from web.owner_dashboard import render

    store.prepare_monitor()
    data = report(store.db_path)
    assert "No monitored requests recorded" in render([data])
    del data["unflagged_actions"]
    assert "predates the action breakdown" in render([data])


def test_owner_view_uses_only_aggregate_fields(store):
    from web.owner_dashboard import render

    store.prepare_monitor()
    stamp = "2026-12-15T19:00:00Z"
    store.record_pageview(route="/hidden-route", vid="x"*32, is_new_visitor=True,
                          observation=Observation("page", "unflagged"), ts=stamp)
    store.record_click(metric="card_open", vid="x"*32,
                       observation=Observation("beacon", "unflagged"), ts=stamp)
    data = report(store.db_path, now=datetime(2026, 12, 15, 20, tzinfo=timezone.utc))
    assert data["coverage"]["active_minutes"] == 1
    data["unflagged_actions"].append(dict(metric="private-name", ids=1, events=1))
    html = render([data])
    assert "Player rows opened</td><td>1</td><td>1" in html
    assert all(key not in html for key in ("private-name", "/hidden-route", "x"*32, "<script"))
