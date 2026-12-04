"""Private draft-slot starting ranks for recent Rule 4 hitters."""

import math
import unicodedata
from datetime import date, datetime


SLOT_START_VERSION = "slot_start_v1_cautious"
SLOT_START_FADE_PA = 200.0
SLOT_START_MAX_PICK = 75
SLOT_START_MAX_YEARS = 1
SLOT_POOL_CLASS = 2026
SLOT_POOL_QUALIFIED_ON = date(2026, 12, 3)
SLOT_ONLY_SOURCE = "draft_slot_only"
SLOT_START_HITTER_V1 = (
    7.0362, 14.669, 22.5444, 30.5816, 38.7413,
    47.0001, 55.342, 63.7559, 72.2331, 80.7671,
    89.3525, 97.9847, 105.3282, 112.2039, 119.0079,
    125.7456, 132.4218, 139.0407, 145.6057, 152.1203,
    158.5872, 165.009, 171.3882, 177.7268, 184.0268,
    190.2899, 196.5178, 202.7119, 208.8736, 215.0043,
    221.105, 227.1769, 233.2211, 239.2384, 245.2299,
    251.1962, 257.1383, 263.0569, 268.9527, 274.8263,
    280.6785, 286.5097, 292.3206, 298.1117, 303.8836,
    309.6366, 315.3713, 321.0882, 326.7876, 332.47,
    338.1357, 343.7852, 349.4187, 355.0367, 360.6394,
    366.2272, 371.8004, 377.3592, 382.904, 388.4351,
    393.9526, 399.4569, 404.9482, 410.4267, 415.8926,
    421.3463, 426.7878, 432.2174, 437.6354, 443.0418,
    448.4369, 453.8208, 459.1938, 464.5561, 469.9077,
)
SLOT_START_PROVENANCE = {
    "study": "SV-1 draft slot value (2026-12-03)",
    "table": (
        "finished careers (draft classes 2004-2016), hitters, list rank whose prospects "
        "became MLB regulars at the same rate as players taken at the pick"
    ),
    "registration_sha256": "12cc7db027a162a09e6323c9006dfe9b26d726dd6f89d0f9f0d2f4dff5e69c98",
    "result_sha256": "0a49153738fa97f2477bbe033f0ac8a5ea4b8c53801ed4147e852fa0a7cce074",
    "rounded_to": 4,
}


def slot_weight(pa: float) -> float:
    if not math.isfinite(pa) or pa < 0:
        raise ValueError("Professional PA must be finite and nonnegative")
    return SLOT_START_FADE_PA / (SLOT_START_FADE_PA + pa)


def slot_target(model_rank: int, pick: int, pa: float) -> float:
    if type(pick) is not int or not 1 <= pick <= SLOT_START_MAX_PICK:
        raise ValueError("Draft pick must be an integer from 1 to 75")
    start = SLOT_START_HITTER_V1[pick - 1]
    weight = slot_weight(pa)
    if pa == 0:
        return start
    return math.exp(weight * math.log(start) + (1 - weight) * math.log(model_rank))


def _identity_name(name):
    text = unicodedata.normalize("NFKD", str(name or "").casefold())
    return "".join(c for c in text if c.isalnum())


def _capture_day(value):
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).date().isoformat()
        except ValueError:
            pass
    return None


def validate_slot_observations(context, *, as_of):
    """Select only explicitly dated, display-only facts for this card's snapshot."""
    today = _capture_day(as_of)
    if today is None or not isinstance(context, dict):
        return {}
    clean = {}
    sample = context.get("observed_sample")
    if (isinstance(sample, dict) and sample.get("source") == "milb_season_stats"
            and sample.get("as_of") == today and type(sample.get("season")) is int
            and SLOT_POOL_CLASS <= sample["season"] <= int(today[:4])
            and sample.get("level") in ("A", "A+", "AA", "AAA")
            and type(sample.get("pa")) is int and sample["pa"] >= 0):
        clean["observed_sample"] = {k: sample[k] for k in ("source", "as_of", "level", "season", "pa")}
        team = sample.get("team")
        if isinstance(team, str) and team.strip():
            clean["observed_sample"]["team"] = team.strip()
    org = context.get("current_org_evidence")
    if (isinstance(org, dict) and org.get("as_of") == today
            and org.get("source") == "mlb_statsapi_people_currentTeam"):
        team = org.get("team")
        if isinstance(team, str) and 2 <= len(team) <= 3 and team.isascii() and team.isalpha() and team.isupper():
            clean["current_org_evidence"] = {k: org[k] for k in ("team", "source", "as_of")}
    return clean


def slot_observations_for_hitter(mlbam_id, stat_row, history, *, season, as_of):
    """Attach only identity-matched observations, separately from scoring evidence."""
    if not stat_row or str(stat_row.get("mlbam_id")) != str(mlbam_id) or stat_row.get("role") != "hitter":
        return {}
    facts = {}
    org = stat_row.get("current_org_evidence")
    if isinstance(org, dict) and str(org.get("mlbam_id")) == str(mlbam_id) and org.get("role") == "hitter":
        facts["current_org_evidence"] = org
    if (stat_row.get("source_kind") == "current_season" and stat_row.get("source_artifact") == "milb_season_stats"
            and stat_row.get("sample_season") == season and history.get("current_season") == season):
        for raw in history.get("rows") or []:
            if (str(raw.get("mlbam_id")) != str(mlbam_id) or raw.get("role") != "hitter"
                    or raw.get("season") != season or raw.get("level") != stat_row.get("level")
                    or raw.get("sample_fetched_date") != stat_row.get("sample_fetched_date")
                    or raw.get("plate_appearances") != stat_row.get("plate_appearances")
                    or raw.get("team") != stat_row.get("team")):
                continue
            facts["observed_sample"] = {
                "source": "milb_season_stats", "as_of": _capture_day(raw.get("sample_fetched_date")),
                "level": raw.get("level"), "season": season, "pa": raw.get("plate_appearances"),
                "team": raw.get("team"),
            }
            break
    return validate_slot_observations(facts, as_of=as_of)


def _age_on(birthday, day):
    return day.year - birthday.year - ((day.month, day.day) < (birthday.month, birthday.day))


def prepare_slot_pool(roster, previous, model_board, *, universe_rows, stage_keys,
                      excluded_ids, as_of, model_source):
    """Validate the qualified roster and prior rank before attaching any slot-only rows."""
    if roster.get("draft_year") != SLOT_POOL_CLASS or not isinstance(roster.get("players"), list):
        raise ValueError("Expected a qualified 2026 draft roster")
    if not isinstance(previous, dict) or not isinstance(previous.get("board"), list):
        raise ValueError("The slot pool needs an explicit previous rank board")
    board_date = date.fromisoformat(as_of)
    initial_date = min(board_date, SLOT_POOL_QUALIFIED_ON)
    by_id = {}
    picks = set()
    by_name = {}
    ages = {}
    for player in roster["players"]:
        pid, pick = player.get("mlbam_id"), player.get("draft_pick_number")
        key = str(pid)
        name = _identity_name(player.get("name"))
        if type(pid) is not int or pid <= 0 or key in by_id or not name or name in by_name:
            raise ValueError(f"Invalid or duplicate roster identity {pid}")
        if type(pick) is not int or not 1 <= pick <= SLOT_START_MAX_PICK or pick in picks:
            raise ValueError(f"Invalid or duplicate draft pick for {pid}")
        if (player.get("draft_year") != SLOT_POOL_CLASS or player.get("rule4_drafted") is not True
                or player.get("signed") is not True or player.get("role") != "hitter"
                or type(player.get("draft_team_id")) is not int or player["draft_team_id"] <= 0
                or not isinstance(player.get("draft_team"), str) or not player["draft_team"].strip()
                or player.get("position") not in {"C","1B","2B","3B","SS","OF","LF","CF","RF","IF","DH"}
                or player.get("cohort") not in {"modeled", "slot_only_candidate"}):
            raise ValueError(f"Unqualified 2026 draft hitter {pid}")
        bonus = player.get("signing_bonus")
        if bonus is not None and (type(bonus) is not int or bonus <= 0):
            raise ValueError(f"Invalid signing bonus for {pid}")
        raw_birthday = player.get("birth_date")
        birthday = date.fromisoformat(str(raw_birthday))
        if raw_birthday != birthday.isoformat() or not 0 < _age_on(birthday, initial_date) <= 25:
            raise ValueError(f"Invalid prospect age for {pid}")
        by_id[key], by_name[name], ages[key] = player, key, _age_on(birthday, board_date)
        picks.add(pick)

    current = {}
    prior = {}
    for collection, index in ((previous["board"], prior), (universe_rows, None), (model_board, current)):
        for row in collection:
            key, name = str(row.get("mlbam_id")), _identity_name(row.get("name"))
            if name in by_name and key != by_name[name]:
                raise ValueError(f"Conflicting ID for roster name {row['name']}")
            if key not in by_id:
                continue
            if row.get("role") != "hitter" or (name and by_name.get(name) != key):
                raise ValueError(f"Roster name or role conflict for {key}")
            if index is not None:
                if key in index:
                    raise ValueError(f"Duplicate board identity {key}")
                index[key] = row
    universe_ids = {str(r.get("mlbam_id")) for r in universe_rows}
    for key, role in stage_keys:
        if str(key) in by_id and role != "hitter":
            raise ValueError(f"Stage 1 role conflict for {key}")
    stage_ids = {str(key) for key, _role in stage_keys}
    # Validate identity across sources even after the player ages out of draft estimates.
    by_id = {key: player for key, player in by_id.items() if ages[key] <= 25}
    additions, excluded = [], []
    for key, player in by_id.items():
        if key in excluded_ids and key not in current:
            excluded.append(key)
            continue
        prior_source = prior.get(key, {}).get("score_source")
        if key in current:
            if current[key].get("score_source") != model_source and prior_source in (model_source, SLOT_ONLY_SOURCE):
                raise ValueError(f"Model disappeared or transition lacks a model score for {key}")
            continue
        if (player["cohort"] == "modeled" or key in universe_ids or key in stage_ids
                or (key in prior and prior_source != SLOT_ONLY_SOURCE)):
            raise ValueError(f"Previously ranked player or current profile disappeared for {key}")
        pick = player["draft_pick_number"]
        start = SLOT_START_HITTER_V1[pick - 1]
        additions.append({
            "mlbam_id": player["mlbam_id"], "name": player["name"], "normalized_name": None,
            "role": "hitter", "positions": [player["position"]], "mlb_team": None, "age": ages[key],
            "level": None, "eta": None, "eta_window": None, "universe_source": "qualified_draft_slot_roster",
            "score": None, "score_source": SLOT_ONLY_SOURCE, "confidence": None,
            "dynasty_signal": None, "drivers": [], "context_only": {},
            "components": {"slot_start": {
                "version": SLOT_START_VERSION, "slot_only": True, "draft_year": SLOT_POOL_CLASS,
                "pick": pick, "weight": 1.0, "start_rank": start, "target_rank": start,
                "draft_team": player["draft_team"], "draft_team_id": player["draft_team_id"],
                "signed": True, "source": "mlb_rule4_draft",
                **({"signing_bonus": player["signing_bonus"]} if player.get("signing_bonus") is not None else {}),
            }},
        })
    return by_id, additions, excluded


def apply_slot_start(rows, facts, *, season, latest_draft_year, draft_class=None, slot_rows=()):
    """Reorder shallow copies by unrounded target, recording actual rank movement."""
    ordered = []
    eligible_count = lifted_count = pa_fallback_count = unparseable_fact_count = 0
    for index, row in enumerate(rows):
        fact = facts[index]
        if row["role"] == "hitter" and fact.get("unparseable_fact"):
            unparseable_fact_count += 1
        model_rank = row["rank"]
        pick, draft_year = fact.get("pick"), fact.get("draft_year")
        target = float(model_rank)
        lifted = False
        updated = dict(row)
        if (
            row["role"] == "hitter" and type(pick) is int and 1 <= pick <= SLOT_START_MAX_PICK
            and type(draft_year) is int and season is not None and draft_year <= season
            and (draft_year == draft_class if draft_class is not None else
                 latest_draft_year is not None and 0 <= latest_draft_year - draft_year <= SLOT_START_MAX_YEARS)
            and fact.get("rule4") is not False
        ):
            eligible_count += 1
            pa = fact.get("pa")
            if pa is None or fact.get("pa_fallback"):
                pa_fallback_count += 1
            if pa is None:
                pa = 0
            target = slot_target(model_rank, pick, pa)
            lifted = target < model_rank
            if lifted:
                lifted_count += 1
                updated["components"] = {
                    **row.get("components", {}),
                    "slot_start": {
                        "version": SLOT_START_VERSION,
                        "pick": pick,
                        "draft_year": draft_year,
                        "pa": pa,
                        "weight": round(slot_weight(pa), 6),
                        "start_rank": round(SLOT_START_HITTER_V1[pick - 1], 4),
                        "model_rank": model_rank,
                        "target_rank": round(target, 4),
                    },
                }
        key = (target if lifted else float(model_rank), 0 if lifted else 1, model_rank)
        ordered.append((key, updated))

    for entry in slot_rows:
        evidence = dict(entry["components"]["slot_start"])
        key = (evidence["start_rank"], 2, entry["mlbam_id"])
        ordered.append((key, {**entry, "components": {"slot_start": evidence}}))
    ordered.sort(key=lambda item: item[0])
    new_rows = []
    max_rank_gain = rows_displaced_count = moved_up_count = 0
    model_list_rank = 0
    for rank, (key, row) in enumerate(ordered, 1):
        _, lift_priority, model_rank = key
        if lift_priority != 1:
            row["components"]["slot_start"]["final_rank"] = rank
        if lift_priority != 2:
            model_list_rank += 1
            if lift_priority == 0:
                moved_up_count += model_list_rank < model_rank
            max_rank_gain = max(max_rank_gain, model_rank - model_list_rank)
            rows_displaced_count += model_list_rank > model_rank
        row["rank"] = rank
        new_rows.append(row)
    return new_rows, {
        "version": SLOT_START_VERSION,
        "season": season,
        "latest_draft_year": latest_draft_year,
        "eligible_count": eligible_count,
        "lifted_count": lifted_count,
        "moved_up_count": moved_up_count,
        "pa_fallback_count": pa_fallback_count,
        "unparseable_fact_count": unparseable_fact_count,
        "max_rank_gain": max_rank_gain,
        "rows_displaced_count": rows_displaced_count,
    }
