"""Build season-end historical Scout comparisons offline, with a separate MLB identity fetch."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from functools import partial
from pathlib import Path
from time import sleep
from urllib.request import Request, urlopen

import numpy as np


FORECAST_SHA = "bb2e405aaca0bc3ae4e881375700a5287ded8f08afae8b58853d75e1ae658dd1"
TOTALS_SHA = "45e3a7e23e2f6dda06456d5b5237d3e5f84c8c10866581432d00e3eac02a3d38"
RULES_SHA = "57eb10e5928a5658f0540c3f0b06b9dccc4a627ffcb27d5aed5f4a6d93296200"
PROTOTYPE_SHA = "7ffd0c59a58b21bec2f0711b3ef5eb8e1e1dcd3505c989b792d77e087096a2a8"
POSITIONS = {
    "C": "C",
    "1B": "1B/DH",
    "DH": "1B/DH",
    "2B": "IF",
    "3B": "IF",
    "SS": "IF",
    "LF": "OF",
    "CF": "OF",
    "RF": "OF",
    "OF": "OF",
}
STATS = {
    "hitter": ("K%", "BB%", "ISO", "BABIP", "SB attempts per 1B+BB+HBP"),
    "pitcher": ("K%", "BB%", "HR%"),
}


@dataclass(frozen=True)
class Profile:
    pid: int
    season: int
    role: str
    level: str
    position_group: str | None
    volume: int
    age: float | None
    features: tuple[float, ...] | None


def select_target(lines, role, draft_profile):
    if draft_profile:
        return None
    return max(
        (p for p in lines if p.volume >= 150 and (role is None or p.role == role)),
        key=lambda p: p.season,
        default=None,
    )


def nearest(target, pool, deaths):
    """Apply eligibility before computing this target's population standard deviations."""
    if target.features is None:
        return []
    levels = {"AAA", "MLB"} if target.level == "MLB" else {target.level}
    eligible = [
        p
        for p in pool
        if p.pid != target.pid
        and p.features is not None
        and p.role == target.role
        and p.level in levels
        and abs(p.age - target.age) <= 1.0
        and (p.pid not in deaths or int(deaths[p.pid][:4]) > p.season + 6)
    ]
    if target.role == "hitter" and target.position_group:
        same = [p for p in eligible if p.position_group == target.position_group]
        if len({p.pid for p in same}) >= 30:
            eligible = same
    if not eligible:
        return []
    # Canonical order also keeps accumulation of standard deviations independent of source ordering.
    eligible.sort(key=lambda p: (p.pid, p.season))
    values = np.asarray([p.features for p in eligible], dtype=float)
    std = values.std(axis=0)
    # A feature constant throughout this eligible pool cannot distinguish candidates.
    varying = values.max(axis=0) != values.min(axis=0)
    diffs = (values[:, varying] - np.asarray(target.features)[varying]) / std[varying]
    distances = np.sqrt(np.sum(diffs * diffs, axis=1))
    ordered = sorted(
        zip(eligible, distances),
        key=lambda pair: (pair[1], pair[0].pid, pair[0].season),
    )
    seen = set()
    result = []
    for profile, distance in ordered:
        if profile.pid not in seen:
            result.append((profile, float(distance)))
            seen.add(profile.pid)
            if len(result) == 5:
                break
    return result


def outcome_text(tiers, role):
    established, regular, star = tiers
    if star:
        return "Impact season"
    if regular:
        return "Rotation starter" if role == "pitcher" else "Everyday player"
    return "Reached the majors" if established else "Didn't stick"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def checked(path, wanted):
    actual = digest(path)
    if actual != wanted:
        raise ValueError(f"Input fingerprint mismatch for {path.name}: {actual}")
    return actual


def dump(path, obj):
    payload = (
        json.dumps(
            obj,
            ensure_ascii=False,
            sort_keys=True,
            allow_nan=False,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")
    # A failed run must leave the previous complete artifact intact.
    from tempfile import NamedTemporaryFile
    import os

    with NamedTemporaryFile(dir=path.parent, delete=False) as f:
        try:
            f.write(payload)
        except BaseException:
            f.close()
            Path(f.name).unlink(missing_ok=True)
            raise
    try:
        os.replace(f.name, path)
    finally:
        Path(f.name).unlink(missing_ok=True)


def forecast_rows(study):
    path = study / "frozen" / "forecasts.json"
    checked(path, FORECAST_SHA)
    rows = {}
    for batch in json.loads(path.read_bytes())["batches"]:
        if batch["horizon"] == 6:
            role = batch["role"]
            if role in rows:
                raise ValueError(f"Duplicate six-season batch for {role}")
            rows[role] = {
                (r["player"], r["class"]): r
                for r in batch["rows"]
                if 2012 <= r["class"] <= 2019
            }
    if set(rows) != set(STATS) or not all(rows.values()):
        raise ValueError("Missing historical forecast pool")
    return rows


def people_chunk(ids):
    wanted = set(ids)
    url = (
        "https://statsapi.mlb.com/api/v1/people?fields=people,id,fullName,deathDate"
        "&personIds=" + ",".join(str(i) for i in ids)
    )
    for attempt in range(3):
        try:
            with urlopen(
                Request(url, headers={"User-Agent": "ValuCast-Scout/1"}), timeout=35
            ) as response:
                payload = json.load(response)
            break
        except OSError:
            if attempt == 2:
                raise
            sleep(1 + attempt)
    result = {}
    for person in payload["people"]:
        pid = person["id"]
        if pid not in wanted or pid in result or not person["fullName"].strip():
            raise ValueError("Invalid MLB identity response")
        if person.get("deathDate"):
            date.fromisoformat(person["deathDate"])
        result[pid] = {
            "name": person["fullName"],
            "death_date": person.get("deathDate"),
        }
    if set(result) != wanted:
        raise ValueError(
            f"MLB identity response missing {sorted(wanted - set(result))}"
        )
    return result


def fetch_people(study, path):
    """Fetch identity fields only. The offline builds consume the same saved bytes."""
    ids = sorted({pid for rows in forecast_rows(study).values() for pid, _ in rows})
    chunks = [ids[i : i + 100] for i in range(0, len(ids), 100)]
    with ThreadPoolExecutor(max_workers=4) as threads:
        people = {
            str(pid): person
            for chunk in threads.map(people_chunk, chunks)
            for pid, person in chunk.items()
        }
    dump(path, people)
    print(f"Saved {len(people)} official MLB identities to {path}", flush=True)


def fetch_target_roles(board_path, path):
    """Resolve only missing role tags for the coverage report, without any career statistics."""
    board = json.loads(board_path.read_bytes())
    ids = sorted(
        r["mlbam_id"]
        for r in board["players"]
        if not (r["forecast_role"] or r["listed_role"])
    )
    roles = {}
    for i in range(0, len(ids), 100):
        batch = ids[i : i + 100]
        url = (
            "https://statsapi.mlb.com/api/v1/people?fields=people,id,primaryPosition,code,type"
            "&personIds=" + ",".join(str(pid) for pid in batch)
        )
        with urlopen(
            Request(url, headers={"User-Agent": "ValuCast-Scout/1"}), timeout=35
        ) as response:
            people = json.load(response)["people"]
        if {p["id"] for p in people} != set(batch):
            raise ValueError("Official target-position response incomplete")
        for person in people:
            pos = person.get("primaryPosition", {}).get("code")
            role = (
                "pitcher"
                if pos == "1"
                else "hitter"
                if pos in {"2", "3", "4", "5", "6", "7", "8", "9", "10", "O", "I"}
                else None
            )
            roles[str(person["id"])] = role
    dump(path, roles)
    print(f"Saved {len(roles)} official target role lookups", flush=True)


def season_profiles(stints, member_rows, targets, year):
    from prospects.scout_clean.context import league_means, level_means, level_age_norms
    from prospects.scout_clean.factors import factor_tables
    from prospects.scout_clean.translate import build_lines

    league, level, norms = (
        league_means(stints),
        level_means(stints),
        level_age_norms(stints),
    )
    historical = defaultdict(list)
    target_lines = defaultdict(list)
    for role, stats in STATS.items():
        seasons = defaultdict(list)
        biggest = {}
        for s in stints:
            if s.role != role or not s.primary:
                continue
            key = (s.player_id, s.season)
            if key not in biggest or s.volume > biggest[key].volume:
                biggest[key] = s
            seasons[s.season].append(s)
        factors = {
            stat: cell["levels"]
            for stat, cell in factor_tables(stints, role, [year])[year].items()
        }
        for season, own in sorted(seasons.items()):
            # Source-wide references above are shared, but translate only seasons used by the board or pool.
            if not 2012 <= season <= 2019 and not any(
                s.player_id in targets for s in own
            ):
                continue
            lines = build_lines(
                own,
                role,
                season,
                league,
                level,
                norms,
                factors,
                scale=1.0,
                season_weights=(1.0,),
            )
            for pid, line in lines.items():
                member = (pid, season) in member_rows[role]
                if not member and (pid not in targets or line.volume < 150):
                    continue
                values = None
                if line.age is not None and all(stat in line.stats for stat in stats):
                    values = (line.age, *(line.stats[stat].value for stat in stats))
                    if role == "pitcher":
                        values = (
                            (*values, line.start_share)
                            if line.start_share is not None
                            else None
                        )
                group = (
                    POSITIONS.get(biggest[pid, season].position)
                    if role == "hitter"
                    else None
                )
                profile = Profile(
                    pid,
                    season,
                    role,
                    line.main_level,
                    group,
                    line.volume,
                    line.age,
                    values,
                )
                if member and values is not None:
                    historical[role, line.main_level].append(profile)
                if pid in targets and line.volume >= 150:
                    target_lines[pid].append(profile)
    return historical, target_lines


def selected_matches(board, historical, lines, people, target_roles):
    deaths = {
        int(pid): record["death_date"]
        for pid, record in people.items()
        if record["death_date"]
    }
    result = {}
    wanted = defaultdict(set)
    for row in board["players"]:
        pid = row["mlbam_id"]
        role = row["forecast_role"] or row["listed_role"]
        draft = row["forecast_source"] == "pick, age and school type"
        target = select_target(lines.get(pid, []), role, draft)
        matches = []
        if target:
            role = target.role
            pool = historical[role, target.level]
            if target.level == "MLB":
                pool = pool + historical[role, "AAA"]
            matches = nearest(target, pool, deaths)
        role = role or target_roles.get(str(pid))
        info = {
            "status": "matched"
            if matches
            else "no_match"
            if target
            else "insufficient_playing_time",
            "role": role,
            "target_season": target.season if target else None,
            "target_level": target.level if target else None,
            "comps": [],
        }
        for comp, distance in matches:
            wanted[role].add((comp.pid, comp.season))
            info["comps"].append(
                {
                    "id": comp.pid,
                    "name": people[str(comp.pid)]["name"],
                    "level": comp.level,
                    "season": comp.season,
                    "distance": distance,
                }
            )
        result[str(pid)] = info
    return result, wanted


def label_selected(study_root, stints, rejected, member_rows, wanted):
    from prospects.scout_clean.evaluate import Study
    from prospects.scout_clean.labels import careers, load_final_totals
    from prospects.scout_clean.pedigree import load_draft_picks

    final = load_final_totals(study_root / "mlb-final-totals.csv", TOTALS_SHA)
    judge = Study(
        [s for s in stints if s.season <= 2025],
        load_draft_picks(study_root / "draft_picks.csv"),
        [r for r in rejected if int(r["season"]) <= 2025],
        judge=partial(careers, final=final),
    )
    outcomes = {}
    for role, pairs in wanted.items():
        rows = [member_rows[role][key] for key in sorted(pairs)]
        for row in judge.score(rows, role, 6):
            outcomes[role, row["player"], row["class"]] = outcome_text(
                row["outcome"], role
            )
    return outcomes


def build(args):
    from subprocess import check_output

    board = json.loads(args.board.read_bytes())
    origin = board["input_provenance"]
    sha = check_output(
        ["git", "-C", str(args.clean_repo), "rev-parse", "HEAD"], text=True
    ).strip()
    if sha != origin["model_commit"]:
        raise ValueError(
            "Historical model checkout differs from the board's recorded source"
        )
    model_paths = [
        "prospects/scout_clean",
        "prospects/scout_stints.py",
        "scripts/build_scout_stint_factors.py",
    ]
    if check_output(
        [
            "git",
            "-C",
            str(args.clean_repo),
            "status",
            "--porcelain",
            "--",
            *model_paths,
        ],
        text=True,
    ).strip():
        raise ValueError("Historical model code has local changes")
    sys.path.insert(0, str(args.clean_repo.resolve()))
    from prospects.scout_clean.stints import load_stints

    hashes = {}
    for name in (
        "source/hitting.csv",
        "source/pitching.csv",
        "draft_picks.csv",
        "mlb-final-totals.csv",
    ):
        hashes[name] = checked(args.study / name, origin["inputs_sha256"][name])
    hashes["frozen/forecasts.json"] = FORECAST_SHA
    hashes["mlb_comp_people"] = digest(args.people)
    hashes["mlb_target_roles"] = digest(args.target_roles)
    rules_sha = checked(args.rules, RULES_SHA)
    proto_sha = checked(args.prototype_rules, PROTOTYPE_SHA)
    member_rows = forecast_rows(args.study)
    people = json.loads(args.people.read_bytes())
    if {str(pid) for rows in member_rows.values() for pid, _ in rows} != set(people):
        raise ValueError(
            "MLB identity coverage differs from the frozen forecast population"
        )
    target_roles = json.loads(args.target_roles.read_bytes())
    targets = {r["mlbam_id"] for r in board["players"]}
    if len(targets) != len(board["players"]):
        raise ValueError("Duplicate Scout ID")
    stints, rejected, _ = load_stints(
        args.study / "source", through_season=board["grading_season"]
    )
    historical, lines = season_profiles(
        stints, member_rows, targets, board["grading_season"]
    )
    result, wanted = selected_matches(board, historical, lines, people, target_roles)
    print(
        "Matching complete. Reading six-season outcomes for selected comp seasons only.",
        flush=True,
    )
    outcomes = label_selected(args.study, stints, rejected, member_rows, wanted)
    for target in result.values():
        for comp in target["comps"]:
            comp["outcome"] = outcomes[target["role"], comp["id"], comp["season"]]
    dump(
        args.output,
        {
            "schema_version": 1,
            "grading_season": board["grading_season"],
            "board_sha256": digest(args.board),
            "rules_sha256": rules_sha,
            "prototype_rules_sha256": proto_sha,
            "input_hashes": hashes,
            "model_commit": sha,
            "players": result,
        },
    )
    print(
        f"{len(result)} targets; {len(outcomes)} distinct role/season matches. SHA-256 {digest(args.output)}",
        flush=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    meta = commands.add_parser(
        "metadata",
        help="Fetch official identity and position fields before an offline build",
    )
    for opt in ("study", "board", "people", "target-roles"):
        meta.add_argument("--" + opt, type=Path, required=True)
    run = commands.add_parser("build", help="Build from saved files; no network")
    for opt in (
        "study",
        "clean-repo",
        "board",
        "people",
        "target-roles",
        "rules",
        "prototype-rules",
        "output",
    ):
        run.add_argument("--" + opt, type=Path, required=True)
    args = parser.parse_args()
    if args.action == "metadata":
        fetch_people(args.study, args.people)
        fetch_target_roles(args.board, args.target_roles)
    else:
        build(args)


if __name__ == "__main__":
    main()
