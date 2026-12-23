"""Owner-started seven-day observation. No client response or rule changes.

Only the analytics store retains aggregate decisions. A separate, disposable
SQLite file shares short rolling windows between workers on the same disk.
"""
import argparse
from contextlib import closing
from datetime import datetime, timezone
from hashlib import blake2s
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time

WEEK = 7 * 86400
CAPACITY = 1024
RULES = {
    "/player/<player_id>", "/scout/players/<int:pid>",
    "/dynasty/player-card/<player_id>", "/redraft/player-card/<player_id>",
    "/prospects/player-card/<player_id>",
}


def _target(req):
    if req.url_rule.rule not in RULES:
        return ""
    args = req.view_args or {}
    key = str(args.get("pid", args.get("player_id")) or "").strip().lower()
    alias = re.fullmatch(r"(?:vc_(?:prospect|mlb)_)?([0-9]+)(?:_(?:hitter|pitcher|scout))?", key)
    return (alias[1].lstrip("0") or "0") if alias else key


def _window(cards, card, now):
    # Keep only the 120 most recent distinct targets. Model the hypothetical
    # pause without extending it on retries. No request is actually paused.
    cards = [[c, t] for c, t in cards if now - 600 < t <= now]
    kept = [[c, t] for c, t in cards if c != card]
    fast = len(kept) >= 30 and kept[-30][1] > now - 60
    sustained = len(kept) >= 120
    if len(kept) != len(cards):
        decision = "repeat"
    elif fast and sustained:
        return "both", kept
    elif sustained:
        decision = "sustained"
    else:
        decision = "fast" if fast else "normal"
    return decision, kept[-119:] + [[card, now]]


class Trial:
    def __init__(self, analytics):
        self.folder = Path(str(Path(analytics).absolute()) + ".card-trial-v1")
        self.marker = self.folder / "start"
        self.key = self.folder / "window.key"
        self.db = self.folder / "windows.sqlite"
        self.lock = threading.Lock()
        self.connection = None

    def start(self):
        # Exclusive creation also prevents rearming on a restart or retry.
        self.folder.mkdir(mode=0o700)
        with self.key.open("xb") as f:
            f.write(secrets.token_bytes(32))
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA max_page_count=8192")
            db.execute("CREATE TABLE recent (source BLOB PRIMARY KEY, seen REAL, cards TEXT) WITHOUT ROWID")
            db.execute("CREATE INDEX expiry ON recent(seen)")
        # Publish last. UTC minute boundaries match traffic_report exactly.
        begin = (int(time.time()) // 60 + 1) * 60
        temp = self.folder / "arming"
        temp.write_text(str(begin), encoding="ascii")
        temp.replace(self.marker)
        return self.status()

    def status(self):
        if not self.marker.is_file():
            return {"phase": "inactive"}
        begin = int(self.marker.read_text(encoding="ascii"))
        now = time.time()
        phase = "scheduled" if now < begin else "observing" if now < begin + WEEK else "expired"
        return {"phase": phase, "start": datetime.fromtimestamp(begin, timezone.utc).isoformat(),
                "end": datetime.fromtimestamp(begin + WEEK, timezone.utc).isoformat(),
                "window_files": self.key.exists() and self.db.exists()}

    def observe(self, req, address, signal):
        if req.url_rule.rule not in RULES or not self.marker.is_file():
            return ""
        begin = int(self.marker.read_text(encoding="ascii"))
        now = time.time()
        if not begin <= now < begin + WEEK:
            if self.connection is not None:
                self.close()
            return ""
        if signal in ("preview", "search"):
            return "excluded_agent"
        target = _target(req)
        if not target:
            return ""
        browser = req.cookies.get("vc_vid", "")
        if not re.fullmatch("[0-9a-f]{32}", browser):
            browser = ""
        key = self.key.read_bytes()
        if len(key) != 32:
            return "unavailable"
        source = blake2s(address.packed + browser.encode(), key=key, digest_size=16).digest()
        card = blake2s(target.encode(), key=key, digest_size=12).hexdigest()
        if not self.lock.acquire(timeout=.005):
            return "unavailable"
        try:
            if self.connection is None:
                # Never create missing state from a public request.
                db = sqlite3.connect(self.db.as_uri() + "?mode=rw", uri=True,
                                     timeout=.005, check_same_thread=False)
                try:
                    db.execute("PRAGMA synchronous=NORMAL")
                    db.execute("PRAGMA max_page_count=8192")
                    db.execute("PRAGMA wal_autocheckpoint=256")
                except Exception:
                    db.close()
                    raise
                self.connection = db
            with self.connection as db:
                db.execute("BEGIN IMMEDIATE")
                now = time.time()
                if not begin <= now < begin + WEEK:
                    return ""
                db.execute("DELETE FROM recent WHERE seen<=?", (now - 600,))
                row = db.execute("SELECT cards FROM recent WHERE source=?", (source,)).fetchone()
                decision, cards = _window(json.loads(row[0]) if row else [], card, now)
                if row is None and db.execute("SELECT count(*) FROM recent").fetchone()[0] >= CAPACITY:
                    db.execute("DELETE FROM recent WHERE source=(SELECT source FROM recent ORDER BY seen LIMIT 1)")
                db.execute("INSERT OR REPLACE INTO recent VALUES (?,?,?)",
                           (source, now, json.dumps(cards, separators=(",", ":"))))
                return decision
        finally:
            self.lock.release()

    def close(self):
        with self.lock:
            if self.connection is not None:
                self.connection.close()
                self.connection = None

    def finish(self):
        if self.status()["phase"] != "expired":
            raise ValueError("Trial has not expired")
        self.close()
        # Keep the start receipt to prevent a second start. Aggregate counters
        # are in the owner database and follow its existing retention policy.
        for path in (self.key, self.db, Path(str(self.db) + "-wal"),
                     Path(str(self.db) + "-shm"), Path(str(self.db) + "-journal")):
            path.unlink(missing_ok=True)
        return self.status()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "status", "finish"))
    action = parser.parse_args().action
    analytics = Path(os.environ["VALUCAST_ANALYTICS_DB"]).resolve(strict=True)
    trial = Trial(analytics)
    if action == "start":
        from types import SimpleNamespace
        from web.traffic_monitor import Monitor
        store = SimpleNamespace(enabled=True, prepare_monitor=lambda: None)
        monitor = Monitor.configured(os.environ, store)
        if not (monitor and monitor.block_bulk and monitor.render and monitor.networks):
            parser.error("Active bulk mode and valid home exemptions required")
        with closing(sqlite3.connect(analytics.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("SELECT decision FROM card_sweep_counts LIMIT 0")
        result = trial.start()
    else:
        result = trial.status() if action == "status" else trial.finish()
    print(json.dumps(result))


if __name__ == "__main__":
    main()
