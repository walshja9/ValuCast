"""Active Scout rows used by the site's Compare and My Players views."""
import re

from flask import render_template, request, url_for

from web import scout_rehearsal_views as scout


def scout_selection(edition, row, fmt, role=None):
    primary_role = scout.display_role(edition, row)
    role = role or primary_role
    if role == primary_role:
        record = scout.priced_player(edition, row)
    else:
        record = next((player for player in edition.dynasty_by_id.values()
                       if player.get("mlbam_id") == row["mlbam_id"] and player["role"] == role), None)
        if record is None:
            return None
    price = record["prices"].get(fmt, {}).get("repriced") if record and scout.priced_format(fmt) else None
    return dict(row=row, name=scout.display_name(row), role=role, primary=role == primary_role,
                rank=row["clean_rank"] if role == primary_role else None, price=price or {},
                facts=scout.player_facts(edition, row, role),
                url=url_for("scout_release.card", pid=row["mlbam_id"], format=fmt, view_role=role))


def compare(ids, projections):
    edition = scout.snapshot()
    fmt = scout.selected_format(edition)
    selected = []
    for identity in ids:
        native = edition.dynasty_by_id.get(identity)
        if native:
            row = edition.by_id.get(native["mlbam_id"])
            role = native["role"]
        else:
            row = edition.by_id.get(int(identity)) if re.fullmatch(r"[1-9][0-9]{0,9}", identity) else None
            role = None
        selection = scout_selection(edition, row, fmt, role) if row else None
        if selection is None:
            return render_template("scout_compare.html", players=[])
        selected.append(selection)
    return render_template("scout_compare.html", players=selected, fmt=fmt,
                           category_rows=projections(selected, request.args))


def watched(watch_keys):
    edition = scout.snapshot()
    fmt = scout.selected_format(edition)
    fantasy = request.args.get("rank_by") == "fantasy"
    rows = {}
    for key in watch_keys:
        pid, role = key.split("_")
        row = edition.by_id.get(int(pid))
        if row is None:
            continue
        item = scout_selection(edition, row, fmt, None if role == "scout" else role)
        if item is None:
            continue
        price, facts = item["price"], item["facts"]
        rank = price.get("prospect_rank") if fantasy else item["rank"]
        value = price.get("value")
        rows[key] = (rank or float("inf"), dict(
            key=key, resolved=True, is_prospect=True, name=item["name"],
            rank_label=scout.rank_label(rank) if rank is not None else None,
            value_label=f"{value:.2f}" if value is not None else None,
            detail_url=item["url"], alternate_url=None, team=facts["team"],
            positions=", ".join(facts["positions"]), movement_label=None,
            status_label=facts["call_up_label"] or None,
        ))
    return rows
