"""Season-matched MiLB component translations for VC Scout. Rates are relative to Triple-A."""
from collections import Counter, defaultdict
from math import isfinite


LEVELS = ("A", "A+", "AA", "AAA")
COMPONENTS = {"hitter": ("strikeouts", "walks", "home_runs"), "pitcher": ("strikeouts", "walks")}
VOLUME = {"hitter": "plate_appearances", "pitcher": "batters_faced"}
EVENT_KEYS = {
    "hitter": dict(plate_appearances="plateAppearances",at_bats="atBats",hits="hits",doubles="doubles",
                   triples="triples",home_runs="homeRuns",strikeouts="strikeOuts",walks="baseOnBalls",
                   hit_by_pitch="hitByPitch",sac_flies="sacFlies",stolen_bases="stolenBases"),
    "pitcher": dict(batters_faced="battersFaced",strikeouts="strikeOuts",walks="baseOnBalls",hits="hits",
                    earned_runs="earnedRuns",home_runs="homeRuns",games_played="gamesPlayed",games_started="gamesStarted"),
}
HITTER_EVENTS = ("plate_appearances", "at_bats", "hits", "doubles", "triples", "home_runs",
                 "strikeouts", "walks", "hit_by_pitch", "sac_flies", "stolen_bases")
PITCHER_EVENTS = ("batters_faced", "strikeouts", "walks", "pitching_outs", "hits",
                  "earned_runs", "home_runs", "games_played", "games_started")
EVENTS = {"hitter": HITTER_EVENTS, "pitcher": PITCHER_EVENTS}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def count(row, field):
    value = row.get(field)
    require(isinstance(value, (int, float)) and not isinstance(value, bool)
            and isfinite(value) and value >= 0 and int(value) == value, f"invalid event count: {field}")
    return int(value)


def league_key(row):
    league = row.get("league_id")
    return str(league) if league and row.get("num_teams") in (1, None) else "all"


def reference_position_eligible(row, role):
    # Source position defines the factor study pool. It can describe a later
    # conversion and cannot invalidate a player's actual hitting/pitching line.
    position = row.get("source_position", row.get("position"))
    return position != "P" if role == "hitter" else position in ("P", "SP", "RP", "TWP")


def build_references(stints, role, *, exclude_ids=()):
    """Exposure-weighted references; ambiguous league rows enter their level only."""
    excluded = set(exclude_ids)
    groups = defaultdict(lambda: defaultdict(Counter))
    for row in stints:
        level = row["level"]
        if level not in LEVELS or row["mlbam_id"] in excluded or not reference_position_eligible(row,role):
            continue
        if not count(row, VOLUME[role]):
            continue
        values = {field: count(row, field) for field in EVENTS[role]}
        groups[level]["all"].update(values)
        league = league_key(row)
        if league != "all":
            groups[level][league].update(values)
    return {level: dict(leagues) for level, leagues in groups.items()}


def with_season_references(table, season, population_by_role, *, exclude_ids=()):
    """Between offseason refits, use last year's offsets and current-season league totals."""
    require(table["fit_through"] <= season, "level factors postdate the grading season")
    roles = {}
    for role, config in table["roles"].items():
        rows = population_by_role[role]
        require(all(r.get("sample_season", r.get("season")) == season for r in rows), "mixed reference seasons")
        roles[role] = {**config, "references": build_references(rows, role, exclude_ids=exclude_ids)}
    return {**table, "reference_season": season, "roles": roles}


def lookup_reference(references, row):
    choices = references.get(row["level"], {})
    key = league_key(row)
    if key not in choices:
        key = "all"
    require(key in choices, f"no reference for {row['level']}")
    return choices[key], key


def residual_events(c):
    one = c["hits"] - c["home_runs"] - c["doubles"] - c["triples"]
    outs = c["at_bats"] - c["hits"] - c["strikeouts"]
    other = c["plate_appearances"] - c["at_bats"] - c["walks"] - c["sac_flies"] - c["hit_by_pitch"]
    parts = (one, c["doubles"], c["triples"], outs, c["hit_by_pitch"], c["sac_flies"], other)
    require(min(parts) >= 0, "inconsistent hitter event totals")
    return parts


def _anchor_row(primary, rows, role):
    candidates = [r for r in rows if r["level"] == primary.get("level")]
    if len(candidates) > 1:
        candidates = [r for r in candidates if primary.get("team_id") and r.get("team_id") == primary["team_id"]
                      or primary.get("team") and r.get("team") == primary["team"]]
    require(len(candidates) == 1, "missing or ambiguous primary stint")
    row = candidates[0]
    if role == "hitter":
        require(count(row, "plate_appearances") == count(primary, "plate_appearances"), "primary PA differs")
    else:
        reported = primary.get("innings_pitched")
        require(isinstance(reported, (int, float)) and isfinite(reported) and
                abs(reported - count(row, "pitching_outs") / 3) <= 0.051, "primary innings differ")
    return row


def translate_stints(primary, stints, annual, *, role, season, setting, all_stints=True):
    """Return an independent model row with one shared anchor for age, pedigree and reliability.

    Unknown results or incomplete supported lines raise rather than letting a player
    quietly lose a stint. Additional supported levels never need to pass a PA/IP minimum.
    """
    require(role in COMPONENTS and setting in (0, .5, 1), "unsupported role or setting")
    require(annual["fit_through"] <= season == annual["reference_season"], "out-of-date or future parameter table")
    require(primary.get("sample_season", primary.get("season", season)) == season, "primary grading season differs")
    by_level = defaultdict(list)
    outside = Counter()
    rows = []
    for r in stints:
        require(r.get("role") == role and r.get("mlbam_id") == primary.get("mlbam_id")
                and r.get("sample_season",r.get("season")) == season, "mixed stint identity or season")
        level = r.get("level")
        if level not in LEVELS:
            outside[str(level)] += 1
            continue
        n = count(r, VOLUME[role])
        if n == 0:
            continue
        by_level[level].append(r)
        rows.append(r)
    for level, group in by_level.items():
        teams = [r.get("team_id") for r in group]
        require(len(group)==1 or all(teams) and len(set(teams))==len(group)
                and all(r.get("num_teams")==1 for r in group), f"overlapping or unidentified stints at {level}")
    anchor = _anchor_row(primary, rows, role)
    # Match the frozen A-through-AAA order for both the evidence and the sum.
    selected = sorted(rows, key=lambda row: (row["level"], row.get("team_id") or 0)) if all_stints else [anchor]
    config = annual["roles"][role]
    references = config["references"]
    require("all" in references.get("AAA",{}), "no Triple-A reference")
    aaa = references["AAA"]["all"]
    components = COMPONENTS[role]
    volume = VOLUME[role]
    m = count(aaa, volume)
    require(m > 0, "empty Triple-A reference")
    observed = Counter()
    translated = Counter()
    other = [0.] * 7
    evidence = []
    for r in selected:
        level = r["level"]
        counts = {field: count(r, field) for field in EVENTS[role]}
        n = counts[volume]
        require(sum(counts[f] for f in components) <= n, "impossible joint event count")
        lg, reference_key = lookup_reference(references, r)
        lg_n = count(lg, volume)
        require(lg_n > 0, "empty source reference")
        rates = []
        for component in components:
            lo, hi = config["factors"][component][level]
            rate = counts[component]/n - lg[component]/lg_n + aaa[component]/m + lo + setting*(hi-lo)
            require(isfinite(rate), "invalid translated component")
            rates.append(rate)
        bounded = [max(0., q) for q in rates]
        total = sum(bounded)
        if total > 1:
            bounded = [q/total for q in bounded]
        observed.update(counts)
        translated.update({c:q*n for c,q in zip(components,bounded)})
        fallback = False
        if role == "hitter":
            remainder = n*(1-sum(bounded))
            parts = residual_events(counts)
            if sum(parts)==0 and remainder>1e-10:
                parts = residual_events(aaa)
                fallback = True
            denom = sum(parts)
            if denom > 0:
                other = [x + remainder*y/denom for x,y in zip(other,parts)]
        evidence.append(dict(level=level, team_id=r.get("team_id"), league_id=r.get("league_id"),
                             reference=reference_key, opportunities=n, clipped=any(abs(a-b)>1e-12 for a,b in zip(rates,bounded)),
                             used_reference_residual=fallback))
    n = observed[volume]
    k, bb = translated["strikeouts"], translated["walks"]
    updates = {"k_pct": 100*k/n, "bb_pct": 100*bb/n}
    if role == "hitter":
        one, two, three, outs, hbp, sf, _ = other
        hr = translated["home_runs"]
        hits = one + two + three + hr
        ab = hits+outs+k
        obden = ab+bb+hbp+sf
        bip = ab-k-hr+sf
        require(min(ab,obden,bip)>1e-12, "undefined translated batting rate")
        avg = hits/ab
        slg = (one+2*two+3*three+4*hr)/ab
        obp = (hits+bb+hbp)/obden
        sample = anchor[volume]
        updates.update(avg=avg,slg=slg,obp=obp,ops=obp+slg,iso=slg-avg,babip=(hits-hr)/bip,
                       home_runs=hr/n*sample,stolen_bases=observed["stolen_bases"]/n*sample)
    else:
        ip = observed["pitching_outs"]/3
        require(ip>0, "undefined pitcher innings")
        sample = primary["innings_pitched"]
        updates.update(k_per_9=9*k/ip,bb_per_9=9*bb/ip,k_bb_pct=100*(k-bb)/n,
                       # ERA and WHIP pool the observed counts without level adjustments.
                       era=9*observed["earned_runs"]/ip,whip=(observed["hits"]+observed["walks"])/ip,
                       hits=observed["hits"]/ip*sample,home_runs=observed["home_runs"]/ip*sample,
                       strikeouts=k/ip*sample,walks=bb/ip*sample,batters_faced=n/ip*sample)
        # Starter role is recorded evidence, fixed on the chosen primary stint.
    return {**primary, **updates, "scout_stint_evidence": {
        "rule":"all_stints" if all_stints else "largest_stint", "role":role, "season":season,
        "anchor_level":anchor["level"], "unit":"PA" if role=="hitter" else "BF",
        "opportunities":n, "stints":evidence, "unsupported_levels":dict(outside),
        "supported_levels":list(LEVELS), "setting":setting, "fit_through":annual["fit_through"]}}
