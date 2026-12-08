"""Locally served release presentation for the clean Scout switch rehearsal."""
import csv
import io
import math
import re
import unicodedata
from datetime import date
from decimal import Decimal

from flask import Blueprint, Flask, Response, abort, current_app, redirect, render_template, request, url_for
from web.private_scout_store import PreviewUnavailable
from web.prospect_percentiles import named_sample_levels
from web.value_spark import build_spark


blueprint = Blueprint("scout_release", __name__, template_folder="scout_rehearsal_templates",
                      static_folder="scout_rehearsal_assets", static_url_path="/scout-assets")
PAGE_SIZE = 200
STATES = {
    "ranked": "Ranked",
    "signed_unranked": "Drafted, not yet graded",
    "missed_season": "No 2026 games recorded",
    "age_ineligible_or_disputed": "Age eligibility",
}


def snapshot():
    if "public_scout" in current_app.extensions:
        return current_app.extensions["public_scout"]
    return current_app.extensions["scout_rehearsal"].get()


def display_name(row):
    if row["name"]:
        return row["name"]
    signed = re.search(r"since the (\d{4}) draft", row.get("games_since_draft") or "")
    picks = re.findall(r"(\d{4}) (#\d+) (\S+)", row.get("draft_picks") or "")
    for year, pick, code in reversed(picks):
        if not signed or signed[1] == year:
            return f"{year} draft pick, {draft_round(code)} ({pick})"
    return "Unnamed prospect"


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
        abort(400, description="Unknown scoring format.")
    return fmt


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
    """Apportion whole percentages across the four exclusive best-season outcomes."""
    established, regular, impact = (Decimal(str(p)) for p in (established, regular, impact))
    if not 0 <= impact <= regular <= established <= 1:
        raise ValueError("Scout milestone probabilities must be nested and between zero and one")
    bands = (impact, regular - impact, established - regular, 1 - established)
    exact = [100 * band for band in bands]
    whole = [int(percent) for percent in exact]
    # A tie in the fractional remainder goes to the earlier outcome in display order.
    priority = sorted(range(len(whole)), key=lambda i: exact[i] - whole[i], reverse=True)
    for index in priority[:100 - sum(whole)]:
        whole[index] += 1
    return whole


def price_pair(data, row, fmt):
    priced = priced_player(data, row)
    return priced["prices"].get(fmt, {}) if priced else {}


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
        price = record["prices"].get(fmt, {}).get("repriced") if record else None
        source = (price or {}).get("source")
        carried = (role_name != role or row["clean_rank"] is None) and (
            source in ("Legacy Scout pricing rank", "Draft-slot pricing rank")
            and price.get("source_rank") is not None)
        points = price_points(record["id"], fmt) if record and price else ()
        values.append(dict(role=role_name, price=price, carried=carried, source=price_source(price, carried),
                           points=points, spark=build_spark(points, precision=2) if len(points) >= 7 else None))
    return values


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


def filtered(data):
    query = normalized((request.args.get("q") or request.args.get("search", "")).strip())
    role = request.args.get("role", "")
    state = request.args.get("state", "")
    if role not in ("", "hitter", "pitcher") or (state and state not in STATES):
        abort(400, description="Unknown Scout filter.")
    callups = request.args.get("callups")
    debuted = None
    if callups in ("debuted", "undebuted", "milb"):
        lookup = current_app.config.get("SCOUT_DEBUTED_IDS")
        if lookup is None:
            abort(503, description="The MLB appearance record is unavailable.")
        debuted = lookup()
    return [row for row in data.board["players"]
            if (not state or row["listing_state"] == state)
            and (debuted is None or (str(row["mlbam_id"]) in debuted) == (callups == "debuted"))
            and (not role or role == display_role(data, row))
            and (not query or query in normalized(display_name(row)) or query == str(row["mlbam_id"]))]


def page_of(rows):
    page = request.args.get("page", 1, type=int)
    last = max(1, math.ceil(len(rows) / PAGE_SIZE))
    if not 1 <= page <= last:
        abort(404, description="This page is outside the current results.")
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
                named_sample_levels=named_sample_levels)


@blueprint.app_template_filter("scout_history_date")
def scout_history_date(iso_day):
    day = date.fromisoformat(iso_day)
    return f"{day:%B} {day.day}, {day.year}"


@blueprint.get("/")
def scout_list():
    data = snapshot()
    fmt = selected_format(data)
    filtered_rows = filtered(data)
    show_all = request.args.get("limit") == "all"
    rows, page, pages = (filtered_rows, 1, 1) if show_all else page_of(filtered_rows)
    return render_template("scout_list.html", board=data.board, price_date=price_date(data),
                           fmt=fmt, formats=data.prices["formats"],
                           rows=[(r, display_role(data, r), price_pair(data, r, fmt).get("repriced")) for r in rows],
                           total=len(filtered_rows),
                           page=page, pages=pages, page_size=len(rows) if show_all else PAGE_SIZE)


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
    years = str(seasons[0]) if len(seasons) == 1 else f"{seasons[0]}–{str(seasons[-1])[-2:]}"
    level = levels[0] if len(levels) == 1 else f"{levels[0]} to {levels[-1]}"
    volume = f"{sum(int(s[-2]) for s in records):,} {stint_unit(records[0][-1])}"
    return f"{years} · {level} · {volume}"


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
    note = f"{label} ({row['injury_status_date']}): {first}"
    if not sep:
        return [note]
    date = re.match(r"(\d{4}-\d{2}-\d{2}) in MLB's offseason roster activation", later)
    return [note, (f"Reinstated {date[1]} in MLB's offseason roster move. That is not a return to games."
                   if date else "Reinstated " + later)]


def find_player(data, pid):
    if pid not in data.by_id:
        abort(404, description="This player has no VC Scout listing.")
    return data.by_id[pid]


@blueprint.get("/players/<int:pid>")
def card(pid):
    data = snapshot()
    row = find_player(data, pid)
    fmt = selected_format(data)
    details = data.details.get(pid, {})
    comps = current_app.config.get("SCOUT_COMPS", {}).get(pid)
    counted = stint_records(row["counted_stints"])
    role = display_role(data, row)
    role_prices = prices_for_card(data, row, role, fmt)
    history = current_app.config.get("SCOUT_RANK_HISTORY")
    two_way = ""
    if len(role_prices) == 2:
        two_way = (f"Two-way player. VC Scout grades him as a {role}." if row["clean_rank"] is not None
                   else f"Two-way player. VC Scout lists him as an unranked {role}.")
    return render_template("scout_card.html", board=data.board, row=row, role_prices=role_prices,
                           two_way=two_way, trend=history(pid) if history else None,
                           role=role, summary=record_summary(counted),
                           percentages=(outcome_percentages(row["p_established"], row["p_regular"], row["p_star"])
                                        if row["grade"] is not None else None),
                           counted_lines=stint_lines(counted),
                           other_lines=stint_lines(stint_records(row["other_stints_2024_2026"])),
                           draft_progress=draft_progress(row["games_since_draft"]),
                           details=details, comps=comps, draft_record=draft_record(row["draft_picks"]), price_date=price_date(data),
                           availability=availability_lines(row), formats=data.prices["formats"], fmt=fmt)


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
                           fmt=fmt, formats=data.prices["formats"], rows=visible,
                           scout_price_ids=set(data.prices["players"].values()), total=len(rows),
                           page=page, pages=pages, page_size=PAGE_SIZE)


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
                     "season_label"])
    for row in filtered(data):
        price = price_pair(data, row, fmt).get("repriced") or {}
        writer.writerow([data.board["grading_season"], fmt, row["mlbam_id"], csv_name(row), display_role(data, row),
                         row["listed_role"], row["forecast_role"], row["clean_rank"], STATES[row["listing_state"]], row["grade"],
                         row["p_established"], row["p_regular"], row["p_star"], price.get("value"),
                         price.get("prospect_rank"), price.get("dynasty_rank"), price_source(price, row["clean_rank"] is None),
                         price.get("source_rank"), f"Through the {data.board['grading_season']} season"])
    return Response(output.getvalue(), mimetype="text/csv", headers={
        "Content-Disposition": f'attachment; filename="vc-scout-{data.board["grading_season"]}-{fmt}.csv"'})


def create_app(store, public_site=None):
    app = Flask(__name__, static_url_path="/static",
                static_folder=public_site.static_folder if public_site else None)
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
