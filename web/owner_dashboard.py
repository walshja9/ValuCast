"""Offline owner view. Pipe aggregate web.traffic_report JSON through this module."""
import json
from datetime import datetime
from pathlib import Path
import sys

from jinja2 import Environment, StrictUndefined

ACTIONS = {
    "card_open": "Card open requests",
    "player_search": "Searches",
    "board_filter": "Filter changes",
    "active_30s": "30 seconds in view",
    "watch_player": "Watch clicks",
    "unwatch_player": "Unwatch clicks",
    "share_card": "Share clicks",
    "trade_analyzer": "Trade analyzer clicks",
    "outbound": "External links",
}
SIGNALS = {
    "blocked_bulk": "Blocked crawlers",
    "crawler": "Other crawlers",
    "search": "Search bots",
    "preview": "Link previews",
    "script": "Script clients",
    "unflagged": "Unflagged",
}


def period(data):
    audience = data["audience"]
    groups = data["breakdown"]
    clear = groups.get("unflagged", {})
    ids = clear.get("ids", 0)
    mix = dict.fromkeys([*SIGNALS, "other"], 0)
    over = 0
    for row in data["requests"]:
        name = row["signal"]
        mix[name if name in SIGNALS else "other"] += row["requests"]
        over += row["would_limit"]
    actions = {r["metric"]: r for r in data.get("unflagged_actions", [])}
    cohort = data.get("first_visit_return_24h_to_7d", {})
    start, end = (datetime.fromisoformat(data[k].replace("Z", "+00:00")) for k in ("start", "end"))
    hours = int((end - start).total_seconds() / 3600)
    scans = {}
    for item in data.get("card_sweeps", []):
        decision = item["decision"]
        scans[decision] = scans.get(decision, 0) + item["requests"]
    return dict(
        scans=scans, checked=sum(v for k, v in scans.items() if k not in ("excluded_agent", "unavailable")),
        title=f"{hours//24} days" if hours > 24 and hours % 24 == 0 else f"{hours} hours",
        start=start.strftime("%b %d, %H:%M"), end=end.strftime("%b %d, %Y · %H:%M UTC"),
        requests=sum(mix.values()), coverage=data.get("coverage", {}), over=over,
        mix=[(k, label, mix[k]) for k, label in {**SIGNALS, "other": "Unknown"}.items()
             if mix[k] or k in ("blocked_bulk", "unflagged")],
        ids=ids, engaged=clear.get("engaged", 0), views=clear.get("views", 0),
        single=clear.get("one_view", 0), prior=clear.get("seen_before_window", 0),
        total=audience["ids"], all_prior=audience["seen_before_window"],
        flagged=groups.get("flagged", {}).get("ids", 0),
        unknown=groups.get("unclassified", {}).get("ids", 0),
        actions=[(v, actions.get(k)) for k, v in ACTIONS.items()],
        tracked="unflagged_actions" in data, eligible=cohort.get("unflagged_first_seen", 0),
        returned=cohort.get("unflagged_returned", 0),
    )


def render(reports, *, demo=False, baseline=False):
    if not reports or (demo and baseline):
        raise ValueError("Choose a single snapshot type and supply at least one report")
    env = Environment(autoescape=True, undefined=StrictUndefined)
    env.filters["n"] = lambda n: format(n, ",d")
    env.filters["pct"] = lambda n, d: f"{100*n/d:.1f}%" if d else "—"
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf-8")
    return env.from_string(template).render(periods=[period(d) for d in reports],
                                            demo=demo, baseline=baseline)


if __name__ == "__main__":
    raw = json.load(sys.stdin)
    sys.stdout.buffer.write(render(raw if isinstance(raw, list) else [raw]).encode("utf-8"))
