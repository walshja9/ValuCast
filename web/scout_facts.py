"""Join the verified Scout edition to current display records by MLB ID and role."""
from flask import current_app, g

from web.mlb_images import team_info
from web.prospect_percentiles import exceptionally_young_for_level


def _sources():
    if "scout_fact_sources" not in g:
        lookup = current_app.config.get("SCOUT_FACT_SOURCES")
        native, pulse = lookup() if lookup else ({}, {})
        debut_lookup = current_app.config.get("SCOUT_DEBUTED_IDS")
        g.scout_fact_sources = native, pulse, debut_lookup() if debut_lookup else {}
    return g.scout_fact_sources


def native_row(pid, role):
    native, _, _ = _sources()
    return native.get((str(pid), role))


def display_row(pid, role):
    """Use rounded values only for rendering. Report verification needs the original row."""
    row = native_row(pid, role)
    display = current_app.config.get("SCOUT_DISPLAY_ROW")
    return display(row) if row is not None and display else row


def player_facts(edition, row, role=None):
    """Return the known facts for this role, leaving unavailable fields empty."""
    pid = str(row["mlbam_id"])
    if not role:
        role = row.get("forecast_role") or row.get("listed_role")
    if not role:
        price_id = edition.prices["players"].get(pid)
        role = (edition.dynasty_by_id.get(price_id) or {}).get("role")

    cache = g.setdefault("scout_player_facts", {})
    key = (pid, role)
    if key in cache:
        return cache[key]
    index, pulse, debuted = _sources()
    native = index.get((pid, role))
    move = pulse.get(f"{pid}_{role}")
    club = ((move or {}).get("mlb_team") or getattr(native, "team", None)
            or current_app.config.get("SCOUT_CURRENT_ORGS", {}).get(pid))
    team = team_info(club)["code"] or None
    on_roster = move is not None or getattr(native, "active_mlb_callup", False)
    call_up_label = ""
    call_up_note = ""
    if on_roster:
        if "offseason roster activation" in (row.get("injury_note") or ""):
            call_up_label = "MLB roster"
            call_up_note = "Offseason reinstatement is a roster move. It does not confirm a return to games."
        elif row.get("injury_status") in {"injured", "rehab"}:
            call_up_label = "MLB roster"
            call_up_note = "Listed on an MLB roster. See the dated availability record for his playing status."
        elif pid not in debuted:
            call_up_label = "On MLB roster · No debut recorded"
            call_up_note = "A roster move alone does not count as an MLB appearance."
        else:
            call_up_label = "Called up" if move is not None else "In MLB · rookie-eligible"
            call_up_note = "He has played in MLB, so he’s excluded from the Non-Debuted list."
        if move is not None and team:
            call_up_label += f" · {team}"
    elif pid in debuted:
        sample = str(debuted.get(pid, "")) if isinstance(debuted, dict) else ""
        if role in {"pitcher", "hitter"} and sample.endswith(" IP" if role == "pitcher" else " PA"):
            call_up_label = f"MLB taste · {sample}"
            call_up_note = "Recorded MLB playing time in this role on a previous call-up."
        else:
            call_up_label = "MLB debut recorded"
            call_up_note = "He has appeared in MLB. This record has no playing-time total for this role."
    age = getattr(native, "age", None)
    level = getattr(native, "level", None)
    positions = tuple(getattr(native, "positions", ()) or ())
    # The public prospect writer defaults a missing position to DH.
    if positions in ((), ("DH",)) and getattr(native, "player_type", None) != "mlb":
        position = (move or {}).get("position")
        allowed = {"P", "SP", "RP"} if role == "pitcher" else {"C", "1B", "2B", "3B", "SS", "LF", "CF", "RF", "OF", "DH"}
        positions = (position,) if position in allowed and role in {"hitter", "pitcher"} else ()
    facts = dict(
        age=age, age_listed=(getattr(edition, "details", {}).get(int(pid), {}).get("age_reason") == "disputed"),
        level=level, team=team,
        eta=None if on_roster else (getattr(native, "eta_display", None) or getattr(native, "eta", None)),
        positions=positions, player_id=getattr(native, "id", None),
        young_for_level=exceptionally_young_for_level(age, level), call_up_label=call_up_label,
        call_up_note=call_up_note,
        pending_team_level=not team and not level and (row.get("games_since_draft") or "").lower().startswith("no pro games recorded"),
        has_debuted=pid in debuted,
    )
    cache[key] = facts
    return facts
