"""Traffic observation and opt-in bulk crawler filtering. No stored addresses."""
from collections import OrderedDict, deque
from dataclasses import dataclass
from hashlib import blake2s
from ipaddress import ip_address, ip_network, IPv6Address
import logging
import re
import secrets
import threading
import time

from web.card_sweeps import Trial


# Counts per source, per surface, in a rolling ten seconds. Trial values only.
LIMITS = {"page": 40, "share": 20, "image": 20, "fragment": 80,
          "beacon": 30, "summary": 15, "export": 10}
_PRIVATE = tuple(map(ip_network, ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12",
                                  "192.168.0.0/16", "::1/128", "fc00::/7")))
_UA_GROUPS = (
    ("preview", ("twitterbot", "facebookexternalhit", "slackbot", "discordbot",
                 "linkedinbot", "whatsapp", "preview")),
    ("search", ("googlebot", "bingbot", "duckduckbot", "oai-searchbot")),
    ("script", ("headless", "python-requests", "curl", "python-httpx", "wget/",
                "go-http-client", "python-urllib", "scrapy", "node-fetch")),
    ("crawler", ("bot", "crawl", "spider")),
)


# Match declared product names, not generic "bot" strings, script clients or
# rate signals. Search, link previews and user-initiated fetches remain available.
_BULK_PRODUCTS = (
    "Amazonbot", "meta-externalagent", "GPTBot", "ClaudeBot", "CCBot",
    "Bytespider", "AhrefsBot", "SemrushBot", "MJ12bot", "DotBot",
)
_BULK_AGENT = re.compile(
    r"(?:^|[\s(;])(?:" + "|".join(map(re.escape, _BULK_PRODUCTS)) + r")(?=$|[/\s;)])",
    re.IGNORECASE | re.ASCII,
)
_BULK_ROBOTS = "".join(f"User-agent: {name}\n" for name in _BULK_PRODUCTS) + (
    "Disallow: /\n\nUser-agent: *\nAllow: /\n\nSitemap: https://valucast.app/sitemap.xml\n"
)


def _address(value):
    if not value or "%" in value:
        return None
    try:
        address = ip_address(value.strip())
    except ValueError:
        return None
    if isinstance(address, IPv6Address) and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


def _surface(req, *, include_head=False):
    rule = req.url_rule
    if rule is None or req.endpoint == "static":
        return None
    path = rule.rule
    if req.method == "POST" and path == "/metrics/event":
        return "beacon"
    if req.method != "GET" and not (include_head and req.method == "HEAD"):
        return None
    if path.startswith("/health") or path == "/robots.txt":
        return None
    if path == "/metrics/summary":
        return "summary"
    if path.endswith((".png", ".svg")):
        return "image"
    if path.endswith("/share-card") or "/player-card/" in path:
        return "share"
    if path.startswith("/export") or path.endswith(".csv"):
        return "export"
    if req.headers.get("HX-Request") == "true":
        return "fragment"
    return "page"


@dataclass(frozen=True)
class Observation:
    surface: str
    signal: str
    over: bool = False
    sweep: str = ""

    @property
    def blocked(self):
        return self.signal == "blocked_bulk"

    @property
    def excluded(self):
        return self.signal in ("local", "unresolved")


class Monitor:
    def __init__(self, *, render, networks=(), capacity=4096, block_bulk=False):
        self.block_bulk = block_bulk
        self.render = render
        self.networks = tuple(networks)
        self.capacity = capacity
        self._key = secrets.token_bytes(32)
        self._lock = threading.Lock()
        self._recent = OrderedDict()
        self.trial = None

    @classmethod
    def configured(cls, env, store):
        mode = env.get("VALUCAST_TRAFFIC_MODE")
        if mode not in ("monitor", "block_bulk") or not store.enabled:
            return None
        try:
            render = env.get("RENDER") == "true"
            networks = tuple(ip_network(v.strip()) for v in
                             env.get("VALUCAST_HOME_NETWORKS", "").split(",") if v.strip())
            if render and not networks:
                raise ValueError
            for n in networks:
                if (not n.is_global or n.is_multicast or
                        n.prefixlen < (32 if n.version == 4 else 64)):
                    raise ValueError
            store.prepare_monitor()
            monitor = cls(render=render, networks=networks, block_bulk=mode == "block_bulk")
            if monitor.block_bulk and render and getattr(store, "db_path", None):
                monitor.trial = Trial(store.db_path)
            return monitor
        except Exception:
            # Never echo configuration or exception text containing a home IP.
            logging.getLogger(__name__).warning(
                "Traffic monitoring inactive. Check home networks and metrics storage.")
            return None

    @property
    def robots_policy(self):
        return _BULK_ROBOTS if self.block_bulk else None

    def _over(self, address, surface):
        # An ephemeral process key, bounded entries, no IP or digest in SQLite.
        key = (blake2s(address.packed, key=self._key, digest_size=16).digest(), surface)
        limit = LIMITS[surface]
        with self._lock:
            now = time.monotonic()
            recent = self._recent
            while recent and next(iter(recent.values()))[-1] <= now - 10:
                recent.popitem(last=False)
            hits = recent.pop(key, None)
            if hits is None:
                if len(recent) >= self.capacity:
                    recent.popitem(last=False)
                hits = deque(maxlen=limit)
            over = len(hits) == limit and hits[0] > now - 10
            hits.append(now)
            recent[key] = hits
            return over

    def observe(self, req):
        surface = _surface(req, include_head=self.block_bulk)
        if not surface:
            return None
        # Render public ingress supplies this single header. Private service
        # callers are outside that guarantee. Never use it for authorization,
        # or treat a load balancer's private address as the visitor.
        if self.render:
            addr = _address(req.headers.get("CF-Connecting-IP"))
            if addr is None or not addr.is_global or addr.is_multicast:
                return Observation(surface, "unresolved")
        else:
            addr = _address(req.remote_addr)
            if addr is None:
                return Observation(surface, "unresolved")
            if any(addr in n for n in _PRIVATE):
                return Observation(surface, "local")
        if any(addr in n for n in self.networks):
            return Observation(surface, "local")
        ua = (req.user_agent.string or "").strip().lower()
        if self.block_bulk and _BULK_AGENT.search(ua):
            return Observation(surface, "blocked_bulk")
        signal = next((name for name, tokens in _UA_GROUPS if any(t in ua for t in tokens)),
                      "unflagged" if ua else "no_agent")
        sweep = ""
        if self.trial is not None:
            try:
                sweep = self.trial.observe(req, addr, signal)
            except Exception:
                # An unavailable window must never affect normal traffic handling.
                sweep = "unavailable"
        return Observation(surface, signal, self._over(addr, surface), sweep)
