"""Synthetic observation-only checks. No network, real users or board inputs."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from types import SimpleNamespace

import pytest

from web import card_sweeps as cs
from web.owner_dashboard import render
from web.site_metrics import SiteMetricsStore
from web.traffic_monitor import Monitor
from web.traffic_report import report


ENV = dict(RENDER="true", VALUCAST_TRAFFIC_MODE="block_bulk",
           VALUCAST_HOME_NETWORKS="8.8.8.8,2606:4700:4700::/64")


def req(pid, addr="1.1.1.1", ua="Browser", cookie="", route="/player/<player_id>"):
    return SimpleNamespace(url_rule=SimpleNamespace(rule=route), endpoint="card",
                           view_args={"pid": pid} if "<int:pid>" in route else {"player_id": pid},
                           cookies={"vc_vid": cookie}, method="GET", user_agent=SimpleNamespace(string=ua),
                           headers={"CF-Connecting-IP": addr})


def worker(path):
    store = SimpleNamespace(db_path=path, enabled=True, prepare_monitor=lambda: None)
    return Monitor.configured(ENV, store)


@pytest.fixture
def trial(tmp_path, monkeypatch):
    clock = [1800000000]
    monkeypatch.setattr(cs, "time", SimpleNamespace(time=lambda: clock[0]))
    path = tmp_path / "synthetic.sqlite"
    m = worker(path)
    assert not m.observe(req(1)).sweep and not m.trial.folder.exists()
    assert m.trial.start()["phase"] == "scheduled"
    assert not m.observe(req(1)).sweep
    clock[0] += 60
    try:
        yield path, m, clock
    finally:
        m.trial.close()


def test_restarts_and_expiration(trial):
    path, m, clock = trial
    start = m.trial.status()
    assert start["phase"] == "observing"
    with pytest.raises(FileExistsError):
        m.trial.start()
    with pytest.raises(ValueError):
        m.trial.finish()
    decisions = []
    for i in range(1, 241):
        if i in (101, 201):
            m.trial.close()
            m = worker(path)
            assert m.trial.status() == start
        obs = m.observe(req(i))
        assert not obs.blocked and not obs.excluded and obs.signal == "unflagged"
        decisions.append(obs.sweep)
    assert decisions == ["normal"] * 30 + ["fast"] * 90 + ["both"] * 120
    clock[0] += 60
    assert m.observe(req(241)).sweep == "sustained"
    clock[0] += 600
    assert m.observe(req(242)).sweep == "normal"
    clock[0] += cs.WEEK - 661
    assert m.observe(req(1)).sweep == "normal"
    clock[0] += 1
    assert not m.observe(req(2)).sweep
    assert not worker(path).observe(req(2)).sweep
    assert m.trial.finish()["phase"] == "expired"
    assert not m.trial.key.exists() and not m.trial.db.exists()
    with pytest.raises(FileExistsError):
        m.trial.start()


def test_exclusions_precede_storage(trial):
    path, m, _ = trial
    for home in ["8.8.8.8", "::ffff:8.8.8.8", "2606:4700:4700::abcd"]:
        for agent in ["Browser", "Amazonbot"]:
            o = m.observe(req(2, addr=home, ua=agent))
            assert o.excluded and not o.blocked and not o.sweep
    assert m.observe(req(3, addr=None)).signal == "unresolved"
    assert m.observe(req(3, ua="GPTBot")).blocked
    for agent in ("Googlebot", "Twitterbot"):
        assert m.observe(req(1, ua=agent)).sweep == "excluded_agent"
    for path in ("/export", "/prospects", "/prospects/player-card/<player_id>.png"):
        assert not m.observe(req(1, route=path)).sweep
    assert m.trial.connection is None


def test_worker_overlap_cookie_isolation_aliases_and_busy_store(trial):
    path, m, clock = trial
    other = worker(path)
    try:
        assert m.observe(req(1234567)).sweep == "normal"
        for route in cs.RULES:
            assert other.observe(req("vc_prospect_1234567_hitter", route=route)).sweep == "repeat"
        with closing(sqlite3.connect(m.trial.db)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            assert m.observe(req(7)).sweep == "unavailable"
            assert m.observe(req(7, ua="Amazonbot")).blocked
            writer.rollback()
        for i in range(180):
            clock[0] += 1
            o = m.observe(req(i + 1, cookie=f"{i%12:032x}"))
            assert o.sweep == "normal"
        records = m.trial.connection.execute("SELECT source,cards FROM recent").fetchall()
        assert len(records) == 13
        assert all(len(source) == 16 for source, _ in records)
        assert all(len(card) == 24 for _, body in records for card, _ in json.loads(body))
    finally:
        other.trial.close()


def test_missing_key_and_capacity(trial, monkeypatch):
    _, m, _ = trial
    monkeypatch.setattr(cs, "CAPACITY", 2)
    for i in range(8):
        assert m.observe(req(i+1, addr=f"1.1.1.{i+1}")).sweep == "normal"
    assert m.trial.connection.execute("SELECT count(*) FROM recent").fetchone()[0] == 2
    m.trial.key.unlink()
    assert m.observe(req(7)).sweep == "unavailable"
    assert m.observe(req(7, ua="Amazonbot")).blocked


def test_aggregate_visibility_and_no_double_count(trial):
    path, m, _ = trial
    s = SiteMetricsStore(str(path))
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    stamp = (now - timedelta(minutes=4)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert report(path, now=now)["card_sweeps"] == []
    s.prepare_monitor()
    for i in range(1, 121):
        m.observe(req(i))
    obs = m.observe(req(7654321))
    s.record_pageview(route="/player/<player_id>", vid="d"*32, is_new_visitor=True,
                      observation=obs, ts=stamp)
    s.record_observation(m.observe(req(1, addr="8.8.8.8")))
    data = report(path, now=now)
    assert data["card_sweeps"][0]["decision"] == "both"
    assert sum(x["requests"] for x in data["requests"]) == 1
    assert "1 would pause" in render([data])
    assert not any(v in json.dumps(data) for v in ("7654321", "1.1.1.1", "d"*32))
    with closing(sqlite3.connect(path)) as db:
        db.execute("UPDATE card_sweep_counts SET minute='2001-01-01T00:00'")
        db.commit()
    s.prune()
    assert report(path, now=now)["card_sweeps"] == []
