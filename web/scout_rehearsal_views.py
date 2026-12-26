"""Locally served release presentation for the clean Scout switch rehearsal."""
import csv
import io
import math
import os
import re
import unicodedata
from datetime import date
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode

from flask import Blueprint, Flask, Response, abort, current_app, make_response, redirect, render_template, request, url_for
from web.league_settings import parse_league_settings
from web.mlb_images import TEAM_NAMES
from web.private_scout_store import PreviewUnavailable
from web.scout_facts import display_row, native_row, player_facts
from web.position_matching import PITCHER_POSITIONS
from web.prospect_context import prospect_fantasy_tier
from web.prospect_percentiles import named_sample_levels
from web.scout_grade_display import GAP_POINTS, board_dividers
from web.value_spark import build_spark


blueprint = Blueprint("scout_release", __name__, template_folder="scout_rehearsal_templates",
                      static_folder="scout_rehearsal_assets", static_url_path="/scout-assets")
PAGE_SIZE = 200
SCOUT_POSITIONS = ("C", "1B", "2B", "3B", "SS", "OF", "LF", "CF", "RF", "DH", "P")
OUTFIELD_POSITIONS = frozenset({"OF", "LF", "CF", "RF"})
STATES = {
    "ranked": "Ranked",
    "signed_unranked": "Drafted, not yet graded",
    "missed_season": "No 2026 games recorded",
    "age_ineligible_or_disputed": "Age eligibility",
}
FACT_FILTERS = {"org": "team", "level": "level", "eta": "eta"}
AVAILABILITY = {"injured": "Injured", "rehab": "Rehab", "available": "Recorded available",
                "unknown": "No status recorded"}
RANGES = {"age_min": "Min age", "age_max": "Max age",
          "rank_min": "Best Scout rank", "rank_max": "Worst Scout rank"}
RANK_MOVES = {"rising": "Rising Scout rank", "falling": "Falling Scout rank"}
EXTRA_LIST_FILTERS = (*FACT_FILTERS, "availability", "draft_year", "rank_move", *RANGES)
SIGNED_DRAFT_YEAR = re.compile(r"since the ([0-9]{4}) draft$")
DRAFT_PICK = re.compile(r"\b([0-9]{4}) (#\d+) (\S+)")


def snapshot():
    if "public_scout" in current_app.extensions:
        return current_app.extensions["public_scout"]
    return current_app.extensions["scout_rehearsal"].get()


def draft_pick_for_card(row, *, require_signed=False):
    signed = SIGNED_DRAFT_YEAR.search(row.get("games_since_draft") or "")
    picks = DRAFT_PICK.findall(row.get("draft_picks") or "")
    for year, pick, code in reversed(picks):
        if (signed and signed[1] == year) or (not signed and not require_signed):
            return year, pick, code
    return None


def display_name(row):
    if row["name"]:
        return row["name"]
    selected = draft_pick_for_card(row)
    if selected:
        year, pick, code = selected
        return f"{year} draft pick, {draft_round(code)} ({pick})"
    return "Unnamed prospect"


def signed_draft_year(row):
    # A player can be picked in multiple years. The edition records which class he signed with.
    selected = draft_pick_for_card(row, require_signed=True)
    return selected[0] if selected else None


def normalized(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


def format_label(fmt):
    return {"custom": "Custom", "5x5": "5×5", "obp": "OBP", "6x6": "6×6", "sv_hld": "SV + HLD",
            "7x7": "7×7", "7x7_ops": "7×7 OPS", "points": "Points"}.get(fmt, fmt)


def selected_format(data, *, allow_unpriced=True):
    available = data.prices["formats"]
    fmt = request.args.get("format") or request.args.get("preset") or "5x5"
    if fmt == "roto_5x5":
        fmt = "5x5"
    # League Fit's older seven-category systems have no matching published dynasty price.
    if allow_unpriced and fmt in ("dd_7x7", "ops_7x7", "custom"):
        return "custom"
    if fmt not in available:
        return "5x5"
    if not allow_unpriced and not priced_format(fmt):
        return "5x5"
    return fmt


def priced_format(fmt):
    return fmt == "5x5" or (fmt != "custom" and os.environ.get("VALUCAST_DYNASTY_PRESET_VALUE", "1") == "1")


def format_options(data, fmt):
    return [key for key in data.prices["formats"] if key == fmt or priced_format(key)]


def price_date(data):
    day = date.fromisoformat(data.prices["snapshot_generated_at"][:10])
    return f"{day:%B} {day.day}, {day.year}"


def priced_player(data, row):
    identity = data.prices["players"].get(str(row["mlbam_id"]))
    return data.dynasty_by_id.get(identity)


def display_role(data, row):
    role = row["forecast_role"] or row["listed_role"]
    if role:
        return role
    # The matched fantasy row can carry a verified draft position before a pick has a playing record.
    priced = priced_player(data, row)
    return priced["role"] if priced else None


def outcome_percentages(established, regular, impact):
    """Round the nested milestones once so the card adds back to the board."""
    established, regular, impact = (Decimal(str(p)) for p in (established, regular, impact))
    if not 0 <= impact <= regular <= established <= 1:
        raise ValueError("Scout milestone probabilities must be nested and between zero and one")
    high, full, part = (int(f"{float(p):.0%}"[:-1]) for p in (impact, regular, established))
    return [high, full - high, part - full, 100 - part]


def price_pair(data, row, fmt):
    priced = priced_player(data, row)
    return priced["prices"].get(fmt, {}) if priced and priced_format(fmt) else {}


def projection_ahead(data, row, fmt, price):
    """Find a lower Scout rank whose published MLB projection lifts it past this rank-based price."""
    scout_rank = row.get("clean_rank")
    fantasy_rank = price.get("prospect_rank")
    value = price.get("value")
    if (price.get("source") != "Clean Scout rank" or scout_rank is None or price.get("source_rank") != scout_rank
            or not isinstance(fantasy_rank, int) or not isinstance(value, (int, float))):
        return None
    nearest = None
    for peer in data.board["players"]:
        peer_rank = peer.get("clean_rank")
        if peer_rank is None or peer_rank <= scout_rank:
            continue
        record = priced_player(data, peer)
        if not record or record["role"] != display_role(data, peer):
            continue
        projected = record["prices"].get(fmt, {}).get("repriced") or {}
        if projected.get("source") != "MLB projection floor" or projected.get("curve_rank") != peer_rank:
            continue
        rank = projected.get("prospect_rank")
        if not isinstance(rank, int) or not 0 < rank < fantasy_rank or (nearest and rank <= nearest["rank"]):
            continue
        curve, projected_value = projected.get("curve_value"), projected.get("value")
        if isinstance(curve, (int, float)) and isinstance(projected_value, (int, float)) and curve < value < projected_value:
            nearest = dict(name=display_name(peer), scout_rank=peer_rank, rank=rank, value=projected_value)
            if rank == fantasy_rank - 1:
                break
    return nearest


def prices_for_card(data, row, role, fmt):
    """A separate active value and source for each matched role, in the chosen format."""
    pid = row["mlbam_id"]
    primary = priced_player(data, row)
    role_records = [(role, primary)]
    if role in ("hitter", "pitcher"):
        other = "hitter" if role == "pitcher" else "pitcher"
        alternate = next((p for p in data.prices["dynasty"] if p["mlbam_id"] == pid and p["role"] == other), None)
        if alternate:
            role_records.append((other, alternate))
    values = []
    for role_name, record in role_records:
        price = record["prices"].get(fmt, {}).get("repriced") if record and priced_format(fmt) else None
        source = (price or {}).get("source")
        carried = (role_name != role or row["clean_rank"] is None) and (
            source in ("Legacy Scout pricing rank", "Draft-slot pricing rank")
            and price.get("source_rank") is not None)
        points = price_points(record["id"], fmt) if record and price else ()
        ahead = projection_ahead(data, row, fmt, price) if price and role_name == role == record["role"] else None
        values.append(dict(role=role_name, price=price, carried=carried, source=price_source(price, carried), ahead=ahead,
                           points=points, spark=build_spark(points, precision=2)))
    for item in values:
        item["event_days"] = price_event_days(pid, item["points"], item["spark"])
    return values


def price_event_days(pid, points, spark):
    events = current_app.config.get("SCOUT_ROSTER_EVENTS", {}).get(str(pid), ())
    if not points or not events:
        return {}
    indices = {day: i for i, (day, _) in enumerate(points)}
    coords = spark["points"].split() if spark else ()
    days = {}
    for event in events:
        day = event["date"]
        if points[0][0] <= day <= points[-1][0]:
            index = indices.get(day)
            coordinate = coords[index].split(",") if coords and index is not None else None
            entry = days.setdefault(day, {"labels": [], "has_price": index is not None, "coordinate": coordinate})
            entry["labels"].append(event["label"])
    return days


@blueprint.app_template_global()
def price_points(identity, fmt):
    return current_app.config.get("DYNASTY_PRICE_HISTORIES", {}).get((identity, fmt), ())


@blueprint.app_template_filter("rank_label")
def rank_label(rank):
    return f"#{rank:,}"


def price_source(price, carried):
    if not price:
        return "No price"
    source = price.get("source")
    if source == "MLB projection floor":
        return "MLB projection, worth more than his prospect-rank price"
    if source == "MLB dynasty projection":
        return "MLB projection"
    labels = {"Clean Scout rank": "VC Scout rank", "Legacy Scout pricing rank": "Fantasy pricing rank",
              "Draft-slot pricing rank": "Draft-slot pricing rank"}
    if source not in labels or price.get("source_rank") is None:
        return "Pricing source unverified"
    label = f"{labels[source]} {rank_label(price['source_rank'])}"
    if carried and source == "Legacy Scout pricing rank":
        label += ", from our previous prospect list"
    return label


def position_filter(token):
    position = (token or "").upper()
    if position in PITCHER_POSITIONS:
        return "P"
    return position if position in SCOUT_POSITIONS else ""


def list_filters(data):
    role = request.args.get("role") or request.args.get("pool", "")
    state = request.args.get("state", "")
    callups = request.args.get("callups")
    draft_year = request.args.get("draft_year", "")
    return {
        "search": (request.args.get("q") or request.args.get("search", "")).strip(),
        "role": role if role in ("hitter", "pitcher") else "",
        "state": state if state in STATES else "",
        "draft_year": draft_year if re.fullmatch(r"[0-9]{4}", draft_year) else "",
        "rank_move": request.args.get("rank_move") if request.args.get("rank_move") in RANK_MOVES else "",
        "position": position_filter(request.args.get("position")),
        "callups": "undebuted" if callups == "milb" else callups if callups in ("undebuted", "debuted") else "",
        "rank_by": "fantasy" if request.args.get("rank_by") == "fantasy" and priced_format(selected_format(data)) else "default",
        **{key: request.args.get(key, "").strip()[:40] for key in FACT_FILTERS},
        "availability": request.args.get("availability") if request.args.get("availability") in AVAILABILITY else "",
        **{key: n if (n := request.args.get(key, type=int)) is not None and n > 0 else None for key in RANGES},
    }


def fact_filter_options(data, filters):
    choices = {key: set() for key in FACT_FILTERS}
    for row in data.board["players"]:
        facts = player_facts(data, row)
        for key, field in FACT_FILTERS.items():
            value = facts.get(field)
            if value is not None and value != "":
                choices[key].add(str(value))
    # A saved view can outlive its last matching player. Keep its selection visible.
    for key, values in choices.items():
        if filters[key] and filters[key] != "unknown":
            values.add(filters[key])
    return {key: sorted(values) for key, values in choices.items()}


def within_range(value, minimum, maximum):
    if minimum is None and maximum is None:
        return True
    return value is not None and (minimum is None or value >= minimum) and (maximum is None or value <= maximum)


def active_chips(filters):
    labels = {
        "search": filters["search"],
        "position": "Pitcher" if filters["position"] == "P" else filters["position"],
        "role": filters["role"].title(),
        "callups": "No MLB debut" if filters["callups"] == "undebuted" else "Debuted",
        "state": STATES.get(filters["state"]),
        "draft_year": f"{filters['draft_year']} MLB Draft",
        "availability": AVAILABILITY.get(filters["availability"]),
        "rank_move": RANK_MOVES.get(filters["rank_move"]),
    }
    for key, label in {"org": "Org", "level": "Level", "eta": "ETA", **RANGES}.items():
        labels[key] = f"{label} · {filters[key]}"
    return [(key, label) for key, label in labels.items()
            if filters[key] and not (key == "callups" and filters[key] == "undebuted")]


def filtered(data, filters=None):
    if filters is None:
        filters = list_filters(data)
    query = normalized(filters["search"])
    _, changes = current_app.config.get("SCOUT_RANK_CHANGES", ((), {}))
    debuted = None
    if filters["callups"]:
        lookup = current_app.config.get("SCOUT_DEBUTED_IDS")
        if lookup is None:
            abort(503, description="The MLB appearance record is unavailable.")
        debuted = lookup()
    rows = [row for row in data.board["players"]
            if (not filters["state"] or row["listing_state"] == filters["state"])
            and (not filters.get("rank_move") or changes.get(row["mlbam_id"]) == filters["rank_move"])
            and (not filters.get("draft_year") or signed_draft_year(row) == filters["draft_year"])
            and (not filters.get("availability") or (row.get("injury_status") or "unknown") == filters["availability"])
            and within_range(row.get("clean_rank"), filters.get("rank_min"), filters.get("rank_max"))
            and (debuted is None or (str(row["mlbam_id"]) in debuted) == (filters["callups"] == "debuted"))
            and (not filters["role"] or filters["role"] == display_role(data, row))
            and (not query or query in normalized(display_name(row)) or query == str(row["mlbam_id"]))]
    selected_facts = [(field, filters[key]) for key, field in FACT_FILTERS.items() if filters.get(key)]
    if selected_facts or filters.get("age_min") or filters.get("age_max"):
        matches = []
        for row in rows:
            facts = player_facts(data, row)
            if within_range(facts.get("age"), filters.get("age_min"), filters.get("age_max")) and all(
                str(facts.get(field) or "unknown") == value for field, value in selected_facts
            ):
                matches.append(row)
        rows = matches
    position = filters["position"]
    if position:
        eligible = OUTFIELD_POSITIONS if position == "OF" else PITCHER_POSITIONS if position == "P" else {position}
        rows = [row for row in rows if (position == "P" and display_role(data, row) == "pitcher")
                or not eligible.isdisjoint(player_facts(data, row)["positions"])]
    if filters["rank_by"] == "fantasy":
        fmt = selected_format(data)
        rows.sort(key=lambda row: (price_pair(data, row, fmt).get("repriced") or {}).get("prospect_rank") or math.inf)
    return rows


def publication():
    lookup = current_app.config.get("SCOUT_PUBLICATION")
    return lookup() if lookup else ("unknown", "")


def replacement_row(rows, data, fmt, cutoff):
    if not cutoff:
        return None
    previous = None
    for row in rows:
        rank = (price_pair(data, row, fmt).get("repriced") or {}).get("prospect_rank")
        if previous is not None and rank is not None and previous <= cutoff < rank:
            return row["mlbam_id"]
        previous = rank
    return None


def page_of(rows):
    page = request.args.get("page", 1, type=int)
    last = max(1, math.ceil(len(rows) / PAGE_SIZE))
    page = max(1, min(page, last))
    return rows[(page - 1) * PAGE_SIZE:page * PAGE_SIZE], page, last


def public_query_args():
    # Flask interprets these as URL-building controls rather than query parameters.
    return {k: v for k, v in request.args.items() if k != "endpoint" and not k.startswith("_")}


def query_link(endpoint, **overrides):
    args = public_query_args()
    args.update(overrides)
    return url_for(f"scout_release.{endpoint}", **{k: v for k, v in args.items() if v is not None})


@blueprint.app_context_processor
def template_tools():
    return dict(display_name=display_name, states=STATES, format_label=format_label, query_link=query_link,
                named_sample_levels=named_sample_levels, prospect_fantasy_tier=prospect_fantasy_tier,
                board_odds=board_odds)


@blueprint.app_template_filter("scout_history_date")
def scout_history_date(iso_day):
    day = date.fromisoformat(iso_day)
    return f"{day:%b} {day.day}, {day.year}"


# A listing state never renumbers: "Ranked" keeps every ranked player, and the other states hold none.
NARROWING_FILTERS = ("callups", "position", "role", *EXTRA_LIST_FILTERS)


def filtered_list_positions(data, filters, rows, fmt):
    """Each ranked player's place in the filtered list, or None when no filter narrows the board.

    A name search finds players; it does not make a new list. So places are counted
    before the search is applied, and a searched player keeps his place.
    """
    if not any(filters.get(key) for key in NARROWING_FILTERS):
        return None
    if filters["search"]:
        rows = filtered(data, {**filters, "search": ""})
    list_positions = {}
    fantasy = filters["rank_by"] == "fantasy"
    for row in rows:
        rank = ((price_pair(data, row, fmt).get("repriced") or {}).get("prospect_rank")
                if fantasy else row["clean_rank"])
        if rank is not None:
            list_positions[row["mlbam_id"]] = len(list_positions) + 1
    return list_positions


def card_list_args(filters, settings, page):
    """Carry only board controls. Always build the return path locally."""
    args = {key: value for key, value in filters.items() if value and key != "rank_by"}
    if filters["rank_by"] == "fantasy":
        args["rank_by"] = "fantasy"
    if request.args.get("limit") == "all":
        args["limit"] = "all"
    elif page > 1:
        args["page"] = page
    for field in ("teams", "budget", "roster", "pslots"):
        if field in request.args:
            args[field] = getattr(settings, field)
    return args


def card_list_place(data, row, fmt, filters):
    """A search locates a player without changing his place in the original order."""
    filters = {**filters, "search": ""}
    active = [key for key in NARROWING_FILTERS if filters[key]]
    if not active:
        return None
    place = filtered_list_positions(data, filters, filtered(data, filters), fmt).get(row["mlbam_id"])
    if place is None:
        return None
    name = (f"among {'non-debuted' if filters['callups'] == 'undebuted' else 'debuted'} prospects"
            if active == ["callups"] else "in this filtered list")
    return place, name


def odds_label(probability, whole):
    """A whole percentage that never calls a real chance 0%. The top end matches the card, which rounds."""
    if whole == 0 and probability > 0:
        return "<1%"
    return f"{whole}%"


def outcome_labels(established, regular, impact):
    whole = outcome_percentages(established, regular, impact)
    bands = (impact, regular - impact, established - regular, 1 - established)
    return [odds_label(p, w) for p, w in zip(bands, whole)]


def milestone_odds(row):
    """Cumulative part-time, full-time and impact odds using the card's rounding."""
    probabilities = (row["p_established"], row["p_regular"], row["p_star"])
    impact, full_only, part_only, _ = outcome_percentages(*probabilities)
    whole = (impact + full_only + part_only, impact + full_only, impact)
    return [(odds_label(p, w), max(w, 1) if p > 0 else 0) for p, w in zip(probabilities, whole)]


def board_odds(row):
    """Full-time and impact odds as (label, bar width) pairs, in the Scout card's own figures."""
    if row.get("grade") is None:
        return None
    return milestone_odds(row)[1:]


def scout_list_path():
    return "/prospects" if "public_scout" in current_app.extensions else url_for("scout_release.scout_list")


def top_100_by_organization(data):
    counts = dict.fromkeys(TEAM_NAMES, 0)
    for row in data.board["players"]:
        if within_range(row.get("clean_rank"), 1, 100):
            code = player_facts(data, row)["team"] or "unknown"
            counts[code] = counts.get(code, 0) + 1
    rows = [(code, TEAM_NAMES.get(code, "Organization unavailable" if code == "unknown" else code), count)
            for code, count in counts.items()]
    return sorted(rows, key=lambda row: (-row[2], row[1]))


@blueprint.get("/organizations")
def organizations():
    data = snapshot()
    return render_template("scout_organizations.html", orgs=top_100_by_organization(data),
                           board=data.board, list_path=scout_list_path(),
                           can_share="scout_organizations_png" in current_app.view_functions)


@blueprint.get("/")
def scout_list():
    data = snapshot()
    fmt = selected_format(data)
    filters = list_filters(data)
    filtered_rows = filtered(data, filters)
    list_positions = filtered_list_positions(data, filters, filtered_rows, fmt) or {}
    show_all = request.args.get("limit") == "all"
    rows, page, pages = (filtered_rows, 1, 1) if show_all else page_of(filtered_rows)
    preceding = filtered_rows[(page - 1) * PAGE_SIZE - 1] if page > 1 else None
    settings = parse_league_settings(request.args)
    cutoff = settings.prospect_cutoff if filters["rank_by"] == "fantasy" and priced_format(fmt) else None
    partial = request.headers.get("HX-Target") == "rankings-container" and request.headers.get("HX-Request") == "true"
    list_path = scout_list_path()
    share_args = {**filters, "format": fmt, "pool": filters["role"]}
    share_args.pop("role")
    publication_status, publication_note = publication()
    markup = render_template("scout_list_results.html" if partial else "scout_list.html",
                           board=data.board, price_date=price_date(data), filters=filters, positions=SCOUT_POSITIONS,
                           list_positions=list_positions, grade_gap=GAP_POINTS,
                           grade_dividers=board_dividers(rows, filters, list_positions, preceding),
                           card_list=card_list_args(filters, settings, page),
                           fact_options={} if partial else fact_filter_options(data, filters),
                           rank_move_dates=current_app.config.get("SCOUT_RANK_CHANGES", ((), {}))[0],
                           rank_moves=RANK_MOVES,
                           range_labels=RANGES, availability=AVAILABILITY, chips=active_chips(filters), list_path=list_path,
                           settings=settings, cutoff=cutoff, divider_id=replacement_row(filtered_rows, data, fmt, cutoff),
                           publication_status=publication_status, publication_note=publication_note,
                           share_query=urlencode({k: v for k, v in share_args.items() if v}),
                           fmt=fmt, formats=format_options(data, fmt), format_priced=priced_format(fmt),
                           rows=[(r, display_role(data, r), price_pair(data, r, fmt).get("repriced"), player_facts(data, r))
                                 for r in rows],
                           total=len(filtered_rows), ranked_count=sum(r["clean_rank"] is not None for r in filtered_rows),
                           page=page, pages=pages, page_size=len(rows) if show_all else PAGE_SIZE)
    response = make_response(markup)
    if partial:
        params = public_query_args()
        params.pop("mode", None)
        if "rank_by" in params:
            params["rank_by"] = filters["rank_by"]
        if "page" in params:
            params["page"] = page
        if "position" in params:
            params["position"] = filters["position"]
        params = {key: value for key, value in params.items() if key not in EXTRA_LIST_FILTERS or filters[key]}
        response.headers["HX-Replace-Url"] = list_path + ("?" + urlencode(params) if params else "")
    return response


def stint_records(text):
    return [part.split() for part in (text or "").split(";") if part.strip()]


def stint_unit(unit):
    return "batters faced" if unit == "BF" else unit


def structured_stint(fields):
    # League names can contain spaces. Season, level, count and unit are at the edges.
    return (len(fields) >= 5 and fields[0].isascii() and fields[0].isdecimal() and len(fields[0]) == 4
            and fields[-2].isascii() and fields[-2].isdecimal() and fields[-1] in {"BF", "PA"})


def stint_lines(records):
    return [f"{s[0]} · {'Rookie ball' if s[1] == 'CPX' else s[1]} · {int(s[-2]):,} {stint_unit(s[-1])}"
            if structured_stint(s) else " ".join(s) for s in records]


def record_summary(records):
    if not records:
        return ""
    level_order = ("A", "A+", "AA", "AAA", "MLB")
    if (any(not structured_stint(s) or s[1] not in level_order for s in records)
            or len({s[-1] for s in records}) != 1):
        return "See the playing record below."
    seasons = sorted({int(s[0]) for s in records})
    levels = sorted({s[1] for s in records}, key=level_order.index)
    years = str(seasons[0]) if len(seasons) == 1 else f"{seasons[0]}–{seasons[-1]}"
    level = levels[0] if len(levels) == 1 else f"{levels[0]} to {levels[-1]}"
    volume = f"{sum(int(s[-2]) for s in records):,} {stint_unit(records[0][-1])}"
    return f"{years} · {level} · {volume}"


def season_evidence(row, role, counted, line):
    """Keep each counting stat with the levels and workload that produced it."""
    levels = ("A", "A+", "AA", "AAA", "MLB")
    unit = "BF" if role == "pitcher" else "PA"
    records = [s for s in counted if structured_stint(s) and s[-1] == unit]
    if not records:
        return ""
    season = max(s[0] for s in records)
    current = [s for s in records if s[0] == season]
    subject = row.get("name") or "He"

    def location(codes):
        names = named_sample_levels([level for level in levels if level in codes])
        if len(names) == 1:
            return "in the majors" if names[0] == "the majors" else f"at {names[0]}"
        return "across " + ", ".join(names[:-1]) + " and " + names[-1]

    if any(s[1] not in levels for s in current):
        return ""
    if line and line.get("role") == role and str(line.get("season")) == season:
        places = line.get("levels") or []
        played = {s[1] for s in current}
        if isinstance(places, (list, tuple)) and places and all(p in levels[:-1] and p in played for p in places):
            volume = sum(int(s[-2]) for s in current if s[1] in places)
            if role == "hitter" and volume > 0 and line.get("pa") == volume:
                homers = line.get("home_runs")
                if isinstance(homers, int) and 0 <= homers <= volume:
                    sample = " (a short sample)" if volume < 100 else ""
                    return (f"{subject} hit {homers} home run{'s' if homers != 1 else ''} in "
                            f"{volume} plate appearance{'s' if volume != 1 else ''} {location(places)} in {season}{sample}.")
            if role == "pitcher" and volume > 0 and line.get("batters_faced") == volume:
                strikeouts, ip = line.get("strikeouts"), line.get("ip")
                if isinstance(strikeouts, int) and 0 <= strikeouts <= volume:
                    sample = " (a short sample)" if isinstance(ip, (int, float)) and ip < 30 else ""
                    return (f"{subject} struck out {strikeouts} of {volume} batter{'s' if volume != 1 else ''} "
                            f"{location(places)} in {season}{sample}.")

    volume = sum(int(s[-2]) for s in current)
    if not volume:
        return ""
    sample = " (a short sample)" if role == "hitter" and volume < 100 else ""
    workload = (f"faced {volume} batter{'s' if volume != 1 else ''}" if role == "pitcher" else
                f"made {volume} plate appearance{'s' if volume != 1 else ''}")
    return f"{subject} {workload} {location({s[1] for s in current})} in {season}{sample}."


def record_only_read(row, role, year):
    """Use verified milestones for players without a current graded performance line."""
    pick = draft_pick_for_card(row, require_signed=True)
    state = row.get("listing_state")
    if state == "signed_unranked" or row.get("forecast_source") == "pick, age and school type":
        source = f"{pick[0]} draft · Pick {pick[1]}" if pick else "Draft record"
        progress = draft_progress(row.get("games_since_draft"))
        if state == "signed_unranked":
            watch = "A Single-A appearance will give Scout its first eligible performance sample."
        elif role == "pitcher":
            watch = "Watch his strikeouts and walks as his workload grows. His draft grade does not measure either skill."
        else:
            watch = "Watch his contact and extra-base hits as his sample grows. His draft grade does not measure either skill."
        return {"source": source, "text": f"{progress} {watch}".strip()}
    records = [s for s in stint_records(row.get("counted_stints") or row.get("other_stints_2024_2026"))
               if structured_stint(s)]
    if role in ("pitcher", "hitter"):
        records = [s for s in records if s[-1] == ("BF" if role == "pitcher" else "PA")]
    latest = max((s[0] for s in records), default=None)
    last = [s for s in records if s[0] == latest]
    source = record_summary(last) if last else "Playing record"
    if state == "ranked" and last:
        text = "This sample is too short to judge his performance against other prospects."
    elif state == "missed_season":
        text = (f"Scout has no {year} appearances on file. The earlier workload tells us how much "
                "he played, but we need a new sample to assess his current form.")
    elif state == "age_ineligible_or_disputed":
        text = "Age eligibility kept him out of this class. The recorded workload stands on its own without a grade."
    else:
        text = "The available record is too limited to compare his performance with other prospects."
    return {"source": source, "text": text}


def card_explanation(board, row, role, counted, line):
    probability = row.get("p_regular")
    if row.get("grade") is None or probability is None:
        return None
    start, end = board["forecast_window"][0], board["forecast_window"][-1]
    window_end = str(end)[-2:] if str(start)[:2] == str(end)[:2] else str(end)
    workload = {"hitter": "450 PA", "pitcher": "120 innings"}.get(role, "450 PA or 120 innings")
    target = f"reaching {workload} in an MLB season during {start}–{window_end}"
    percent = f"{probability:.0%}"
    article = "an" if percent.startswith("8") or percent in {"11%", "18%"} else "a"
    chance = (f"puts his chance of {target} at under 5%" if probability < .05 else
              f"gives him {article} {percent} chance of {target}")
    if row.get("forecast_source") == "pick, age and school type":
        pick = draft_pick_for_card(row, require_signed=True)
        subject = f"the {pick[0]} No. {pick[1][1:]} pick" if pick else "him"
        return (f"Scout grades {subject} on draft position, age, and whether he was drafted out of high school or college. "
                f"It {chance}.")
    fact = season_evidence(row, role, counted, line) if role in {"hitter", "pitcher"} else ""
    return f"{fact} Scout {chance}.".lstrip()


def draft_progress(note):
    if not note:
        return ""
    status, since, when = note.partition(" since ")
    wording = {"Class A or above": "Has played at Single‑A or above",
               "rookie ball only": "Has played only in rookie ball"}
    return f"{wording.get(status, status[:1].upper() + status[1:])}{since}{when}."


def draft_round(code):
    labels = {
        "PPI": "Prospect Promotion Incentive",
        "CB-A": "Competitive Balance Round A", "CB-B": "Competitive Balance Round B",
        "1C": "Round 1 compensation", "2C": "Round 2 compensation", "4C": "Round 4 compensation",
        "SUP-2": "Supplemental Round 2", "SUP-3": "Supplemental Round 3",
    }
    return f"Round {code}" if code.isdigit() else labels.get(code, f"Round code {code}")


def draft_record(picks):
    lines = []
    for entry in (picks or "").split("; "):
        fields = entry.split()
        if len(fields) != 3:
            lines.append(entry)
            continue
        year, pick, code = fields
        lines.append(f"{year} draft, pick {pick} ({draft_round(code)})")
    return "; ".join(lines)


def availability_lines(row):
    if not row["injury_note"]:
        return []
    first, sep, later = row["injury_note"].partition(" Reinstated ")
    label = "Injury transaction" if sep else "Latest transaction"
    if row.get("injury_status_date"):
        label += f" ({row['injury_status_date']})"
    lines = [f"{label}: {first}"]
    if sep:
        activation = re.match(r"(\d{4}-\d{2}-\d{2}) in MLB's offseason roster activation", later)
        if activation:
            later = f"{activation[1]} in MLB's offseason roster move. That is not a return to games."
        lines.append("Reinstated " + later)

    def format_date(match):
        try:
            return scout_history_date(match[0]).replace(" ", "\u00a0")
        except ValueError:
            return match[0]

    return [re.sub(r"\b\d{4}-\d{2}-\d{2}\b", format_date, line) for line in lines]


def find_player(data, pid):
    if pid not in data.by_id:
        abort(404, description="This player has no VC Scout listing.")
    return data.by_id[pid]


@blueprint.get("/players/<int:pid>")
def card(pid, view_role=None):
    data = snapshot()
    row = find_player(data, pid)
    fmt = selected_format(data)
    details = data.details.get(pid, {})
    comps = current_app.config.get("SCOUT_COMPS", {}).get(pid)
    counted = stint_records(row["counted_stints"])
    role = display_role(data, row)
    outside_lookup = current_app.config.get("SCOUT_OUTSIDE_MEDIAN")
    outside = outside_lookup(pid, role) if outside_lookup else None
    season_line = getattr(display_row(pid, role), "combined_season_stat_line", None)
    pitching_lookup = current_app.config.get("SCOUT_PITCHING_LINE")
    if not season_line and role == "pitcher" and row.get("forecast_source") == "clean" and pitching_lookup:
        season_line = pitching_lookup(pid, data.board["grading_season"])
    role_prices = prices_for_card(data, row, role, fmt)
    forecast_lookup = current_app.config.get("SCOUT_SEASON_FORECASTS")
    forecast_roles = tuple(entry["role"] for entry in role_prices if entry["role"] in ("hitter", "pitcher"))
    season_forecasts = None
    if forecast_lookup and forecast_roles:
        pair = forecast_lookup(pid, forecast_roles, data.board["forecast_window"][0])
        if pair:
            # Suppress placeholder lines only in the prospect card presentation.
            visible = {
                provider: {side: stats for side, stats in lines.items()
                           if stats and (stats.get("IP" if side == "pitching" else "PA") or 0) > 1}
                for provider, lines in pair.items()
            }
            if any(visible.values()):
                season_forecasts = visible
    requested_role = view_role or request.args.get("view_role")
    view_role = requested_role if requested_role in {entry["role"] for entry in role_prices} else role
    facts = player_facts(data, row, view_role)
    record_lookup = current_app.config.get("SCOUT_CARD_RECORD")
    dated_record = None
    if record_lookup and "public_scout" in current_app.extensions and publication()[0] == "qualified":
        dated_record = record_lookup(pid, view_role, primary=view_role == role)
    measurements = current_app.config.get("SCOUT_CARD_MEASUREMENTS")
    evidence = measurements(pid, view_role) if measurements else {}
    prior_lookup = current_app.config.get("SCOUT_PRIOR_MILB_SEASONS")
    prior_milb = prior_lookup(pid, view_role, data.board["grading_season"]) if prior_lookup else []
    history = current_app.config.get("SCOUT_RANK_HISTORY")
    two_way = ""
    if len(role_prices) == 2:
        two_way = (f"Two-way player. VC Scout grades him as a {role}." if row["clean_rank"] is not None
                   else f"Two-way player. VC Scout lists him as an unranked {role}.")
    lookup = current_app.config.get("SCOUT_PLAYER_REPORT")
    debut_lookup = current_app.config.get("SCOUT_DEBUT_NOTE")
    debut = debut_lookup(pid, view_role, data.board["grading_season"]) if debut_lookup else None
    scouting_read = None
    if lookup and row.get("forecast_source") == "clean" and view_role:
        native = native_row(pid, view_role)
        scouting_read = lookup(native, debut=debut) if debut else lookup(native)
    if not scouting_read:
        scouting_read = record_only_read(row, view_role, data.board["grading_season"])
    template = "scout_card_body.html" if request.headers.get("HX-Request") == "true" else "scout_card.html"
    filters = list_filters(data)
    card_list = card_list_args(filters, parse_league_settings(request.args), request.args.get("page", 1, type=int))
    return render_template(template, board=data.board, row=row, role_prices=role_prices,
                           card_list=card_list, list_fantasy=filters["rank_by"] == "fantasy",
                           list_url=scout_list_path() + "?" + urlencode(dict(format=fmt, **card_list)),
                           season_forecasts=season_forecasts, scouting_read=scouting_read, debut=debut,
                           facts=facts, native=display_row(pid, view_role), view_role=view_role,
                           outside=outside, list_place=card_list_place(data, row, fmt, filters),
                           dated_record=dated_record, prior_milb=prior_milb,
                           public_scout_actions="prospect_player_card_preview" in current_app.view_functions,
                           **evidence,
                           two_way=two_way, trend=history(pid) if history else None,
                           role=role, summary=record_summary(counted),
                           explanation=card_explanation(data.board, row, role, counted, season_line),
                           outcome_labels=outcome_labels, board_odds=board_odds,
                           percentages=(outcome_percentages(row["p_established"], row["p_regular"], row["p_star"])
                                        if row["grade"] is not None else None),
                           counted_lines=stint_lines(counted),
                           other_lines=stint_lines(stint_records(row["other_stints_2024_2026"])),
                           draft_progress=draft_progress(row["games_since_draft"]),
                           details=details, comps=comps, draft_record=draft_record(row["draft_picks"]), price_date=price_date(data),
                           availability=availability_lines(row), formats=format_options(data, fmt), fmt=fmt)


@blueprint.get("/dynasty")
def dynasty():
    if "public_scout" in current_app.extensions:
        return redirect(url_for("index", mode="dd_dynasty", preset=selected_format(snapshot(), allow_unpriced=False)))
    data = snapshot()
    fmt = selected_format(data, allow_unpriced=False)
    query = normalized(request.args.get("q", "").strip())
    rows = []
    for priced in data.prices["dynasty"]:
        pair = priced["prices"].get(fmt, {})
        if not pair.get("repriced") or (
                query and query not in normalized(display_name(priced)) and query != str(priced["mlbam_id"])):
            continue
        rows.append((priced, pair["repriced"]))
    rows.sort(key=lambda item: (item[1].get("dynasty_rank") or math.inf, item[0]["id"]))
    visible, page, pages = page_of(rows)
    return render_template("scout_dynasty.html", board=data.board, price_date=price_date(data),
                           fmt=fmt, formats=format_options(data, fmt), rows=visible,
                           scout_price_ids=set(data.prices["players"].values()), total=len(rows),
                           page=page, pages=pages, page_size=PAGE_SIZE)


@blueprint.get("/distribution")
def value_distribution():
    data = snapshot()
    fmt = selected_format(data)
    bands = [[0, 0] for _ in range(10)]
    missing, outside = [0, 0], [0, 0]
    for row in data.board["players"]:
        price = price_pair(data, row, fmt).get("repriced") or {}
        for column, value in enumerate((row["grade"], price.get("value"))):
            if value is None:
                missing[column] += 1
            elif 0 <= value <= 100:
                bands[min(int(value // 10), 9)][column] += 1
            else:
                outside[column] += 1
    return render_template("scout_distribution.html", fmt=fmt, formats=format_options(data, fmt),
                           priced=priced_format(fmt), total=len(data.board["players"]),
                           board=data.board, price_date=price_date(data),
                           preliminary=publication()[0] == "preliminary",
                           bands=bands, missing=missing, outside=outside)


@blueprint.get("/methodology")
def methodology():
    if "public_scout" in current_app.extensions:
        return current_app.view_functions["methodology"]()
    public_site = current_app.extensions["public_site"]
    if public_site is None:
        abort(503, description="The full Methodology page is unavailable.")
    return Response.from_app(public_site, request.environ.copy())


@blueprint.get("/export")
def dynasty_download():
    if request.args.get("mode") != "dd_dynasty":
        abort(404)
    if "public_scout" in current_app.extensions:
        return redirect(url_for("export_csv", **public_query_args()))
    data = snapshot()
    fmt = request.args.get("preset", "5x5")
    if fmt not in data.prices["formats"]:
        abort(400, description="Unknown dynasty scoring preset.")
    rows = [(p, p["prices"][fmt]["repriced"]) for p in data.prices["dynasty"] if p["prices"][fmt]["repriced"]]
    rows.sort(key=lambda item: item[1]["dynasty_rank"])
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["Overall Dynasty Rank", "Player", "Type", "Dynasty Value", "Prospect Rank", "Board Rank",
                     "MLBAM ID", "Role", "As Of", "ID", "Valuation format"])
    for i, (player, price) in enumerate(rows, 1):
        writer.writerow([price["dynasty_rank"], csv_name(player), player["player_type"].upper(), price["value"],
                         price["prospect_rank"], i, player["mlbam_id"], player["role"],
                         data.prices["snapshot_generated_at"], player["id"], fmt])
    return Response(output.getvalue(), mimetype="text/csv", headers={
        "Content-Disposition": f'attachment; filename="valucast-dynasty-{fmt}.csv"'})



def csv_name(player):
    name = display_name(player)
    return "'" + name if name.startswith(("=", "+", "-", "@", "\t", "\r")) else name


@blueprint.get("/export.csv")
def download():
    data = snapshot()
    fmt = selected_format(data)
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["grading_season", "scoring_format", "mlbam_id", "name", "role", "listed_role",
                     "forecast_role", "scout_rank", "listing_state", "grade", "p_established", "p_regular", "p_star",
                     "dynasty_value", "fantasy_prospect_rank", "overall_dynasty_rank", "price_source", "price_source_rank",
                     "season_label", "Positions", "Age", "Level", "Team", "ETA", "Young for level", "MLB status",
                     "Publication Status", "Publication Note", "list_position"])
    publication_status, publication_note = publication()
    filters = list_filters(data)
    matches = filtered(data, filters)
    positions = filtered_list_positions(data, filters, matches, fmt)
    for row in matches:
        price = price_pair(data, row, fmt).get("repriced") or {}
        facts = player_facts(data, row)
        writer.writerow([data.board["grading_season"], fmt, row["mlbam_id"], csv_name(row), display_role(data, row),
                         row["listed_role"], row["forecast_role"], row["clean_rank"], STATES[row["listing_state"]], row["grade"],
                         row["p_established"], row["p_regular"], row["p_star"], price.get("value"),
                         price.get("prospect_rank"), price.get("dynasty_rank"), price_source(price, row["clean_rank"] is None),
                         price.get("source_rank"), f"Through the {data.board['grading_season']} season",
                         ", ".join(facts["positions"]), facts["age"], facts["level"], facts["team"], facts["eta"],
                         f"Young for {facts['level']}" if facts["young_for_level"] else "", facts["call_up_label"],
                         publication_status, publication_note,
                         positions.get(row["mlbam_id"]) if positions is not None else
                         price.get("prospect_rank") if filters["rank_by"] == "fantasy" else row["clean_rank"]])
    return Response(output.getvalue(), mimetype="text/csv", headers={
        "Content-Disposition": f'attachment; filename="vc-scout-{data.board["grading_season"]}-{fmt}.csv"'})


def create_app(store, public_site=None):
    root = Path(__file__).resolve().parents[1]
    app = Flask(__name__, template_folder=str(root / "templates"), static_url_path="/static",
                static_folder=public_site.static_folder if public_site else str(root / "static"))
    app.extensions["public_site"] = public_site
    app.config["TRUSTED_HOSTS"] = ["localhost", "127.0.0.1"]
    app.extensions["scout_rehearsal"] = store
    app.register_blueprint(blueprint)

    @app.after_request
    def local_response(response):
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        return response

    @app.errorhandler(PreviewUnavailable)
    def unavailable(error):
        return str(error), 503

    return app
