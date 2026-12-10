"""Stage a checked Scout release alongside the native legacy snapshot. Never activates or publishes it."""

# Direct invocation also works from outside the repository.
# ruff: noqa: E402
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from mlb.value_table import PRESETS, VALUE_TABLE_PATH, cached_value_table
from prospects.scout_history import clean_history_inputs, edition_history_day
from prospects.scout_release_prices import add_ranks, build_prices
from scripts.build_prospect_rank_history import build_history
from scripts.scout_release_native import native_candidate, publication_checks
from scripts.validate_public_dynasty_snapshot import (
    governor_consistency_problems,
    validate_snapshot,
)
from web.public_snapshot_models import PublicSnapshotRow
from web.public_snapshot_store import _signed_pick_evidence
from web import scout_comps

BOARD_SHA = "5c52fab689a053fefb5ef24240c00e478da86fac994d5f85245fa061347c00b6"
DETAILS_SHA = "ec1f3c59fae1c7f4b618feed106b6868c550a6509d69ca36ed6894dc4651d333"
# This pre-existing table is text-normalized by Git on Windows checkouts.
CURVE_LF_SHA = "da3427e786d9f41142a7ef3518d821b6a7999eb5e9f9d4ac2756fdf1a501bd8a"
FILES = (
    "board.json",
    "prices.json",
    "card-details.json",
    "public_dynasty_snapshot.json",
    "rank-history.json",
    "price-history.json",
)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path, obj):
    path.write_text(
        json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        + "\n",
        encoding="utf-8",
        newline="\n",
    )


def checked(path, sha):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != sha:
        raise ValueError(f"Unexpected fingerprint for {path.name}")
    return json.loads(raw)


def opening_freeze(rows, graded):
    return {
        row["id"]: {fmt: dict(pair["repriced"]) for fmt, pair in row["prices"].items()}
        for row in rows
        if row["player_type"] == "prospect"
        and row["id"] not in graded
        and row["prices"]["5x5"]["repriced"] is not None
    }


def apply_role_freeze(rows, frozen, graded):
    remaining = {key: prices for key, prices in frozen.items() if key not in graded}
    carried = {
        row["id"]
        for row in rows
        if row["player_type"] == "prospect"
        and row["id"] not in graded
        and row["prices"]["5x5"]["repriced"] is not None
    }
    if remaining.keys() - carried:
        raise ValueError("A carried role disappeared from the current snapshot")
    if carried - remaining.keys():
        raise ValueError("A new ungraded price has no launch-day value")
    for row in rows:
        if row["id"] in remaining:
            prices = remaining[row["id"]]
            for fmt in PRESETS:
                row["prices"][fmt]["repriced"] = dict(prices[fmt])
    return remaining


def check_previous_freeze(frozen, previous_roles):
    for key, prices in frozen.items():
        for fmt, opening in prices.items():
            previous = previous_roles[key]["prices"][fmt]["repriced"]
            for field in (
                "value",
                "source",
                "source_rank",
                "curve_rank",
                "curve_value",
            ):
                if previous.get(field) != opening.get(field):
                    raise ValueError(
                        f"Previous {fmt} price for {key} disagrees with its frozen price"
                    )


def opening_mlb_history(rows, day):
    result = {}
    for row in rows:
        if row["player_type"] == "mlb":
            # Native charts track the base 5x5 measure. Never reuse it for OBP or points.
            history = [
                point
                for point in row["context"].get("chart_value_history", [])
                if point[0] < day
            ]
            if history:
                result[row["id"]] = {"5x5": history}
    return result


def price_history(rows, day, previous):
    histories = {}
    for row in rows:
        new = {}
        for fmt, pair in row["prices"].items():
            price = pair["repriced"]
            earlier = previous.get(row["id"], {}).get(fmt, [])
            if earlier and earlier[-1][0] > day:
                raise ValueError("Price history dates out of order")
            if price is not None:
                new[fmt] = [p for p in earlier if p[0] != day] + [[day, price["value"]]]
        if new:
            histories[row["id"]] = new
    return histories


def rank_history(board, roles, previous, day, scratch, *, generated_at=None):
    folder = scratch / "rank-observations"
    folder.mkdir()
    old_by_date = {d: [] for d in previous.get("archive_dates", []) if d < day}
    for pid, row in previous.get("players", {}).items():
        for d, rank in row["series"]:
            if d < day:
                old_by_date[d].append(
                    dict(mlbam_id=int(pid), scout_list_rank=rank, name=row["name"])
                )
    for d, projections in old_by_date.items():
        write_json(
            folder / f"{d}.json",
            {
                "scout_list_method": board["scout_list_method"],
                "projections": projections,
            },
        )
    _, peak = clean_history_inputs(board, day, roles)
    write_json(folder / f"{day}.json", peak)
    return build_history(folder, generated_at=generated_at)


def stage(
    *,
    data_root,
    board_path,
    details_path,
    output,
    launch_date,
    policy,
    previous=None,
    comparison_output=None,
):
    if output.exists() or (comparison_output and comparison_output.exists()):
        raise ValueError("Choose new output paths for the staged edition")
    if comparison_output and (
        comparison_output.resolve() == output.resolve()
        or comparison_output.resolve().is_relative_to(output.resolve())
    ):
        raise ValueError("Private comparison must stay outside the release directory")
    board, details = checked(board_path, BOARD_SHA), checked(details_path, DETAILS_SHA)
    scout_comps.load(data_root, board, BOARD_SHA, scout_comps.APPROVED_SHA256)
    if details["board_sha256"] != BOARD_SHA or board["counts"]["ranked"] != 3194:
        raise ValueError("Approved Scout inputs disagree")
    legacy_path = data_root / "public/public_dynasty_snapshot.json"
    legacy_sha = digest(legacy_path)
    legacy, problems = validate_snapshot(legacy_path)
    if legacy:
        problems += governor_consistency_problems(
            legacy, data_root / "models/valucast_quality_governor.json"
        )
    if (
        problems
        or not legacy
        or legacy["quality_governor"]["status"] != "candidate_ready"
        or not all(
            legacy["quality_governor"]["surface_readiness"].get(k) is True
            for k in ("dynasty", "prospects", "movers", "buys")
        )
    ):
        raise ValueError(f"Legacy publication checks have not passed: {problems[:4]}")
    day = legacy["generated_at"][:10]
    history_day = edition_history_day(launch_date, day, opening=previous is None)
    previous_prices, previous_ranks, prior_players, previous_manifest = {}, {}, {}, {}
    if not previous:
        previous_prices = opening_mlb_history(legacy["players"], history_day)
    if previous:
        previous_manifest = json.loads((previous / "manifest.json").read_bytes())
        if (
            previous_manifest["launch_date"] != launch_date
            or previous_manifest["release_date"] > day
        ):
            raise ValueError("Daily release epoch or date mismatch")
        if previous_manifest["pitcher_policy"] != policy:
            raise ValueError(
                "Changing the priced-pitcher policy requires a separate release"
            )
        if previous_manifest.get("comps_sha256") != scout_comps.APPROVED_SHA256:
            raise ValueError("Earlier release used different seasonal Scout comparisons")
        if set(previous_manifest["files"]) != set(FILES) or any(
            digest(previous / key) != previous_manifest["files"][key] for key in FILES
        ):
            raise ValueError("Earlier release failed its fingerprints")
        previous_prices = json.loads((previous / "price-history.json").read_bytes())
        previous_ranks = json.loads((previous / "rank-history.json").read_bytes())
        before = json.loads((previous / "public_dynasty_snapshot.json").read_bytes())
        prior_players = {r["id"]: r for r in before["players"]}
    evidence = _signed_pick_evidence()
    if not evidence:
        raise ValueError("The vetted signed-pick register is unavailable")
    no_lines = {
        int(pid) for pid, p in evidence["players"].items() if p["observed"] is None
    }
    if len(no_lines) != 8 or len(evidence["players"]) != 10:
        raise ValueError("Unknown signed-pick cohort")
    if (
        hashlib.sha256(
            VALUE_TABLE_PATH.read_bytes().replace(b"\r\n", b"\n")
        ).hexdigest()
        != CURVE_LF_SHA
    ):
        raise ValueError("Unreviewed fantasy value curve")
    table = cached_value_table()
    prices = build_prices(legacy, board, table, no_lines, BOARD_SHA, legacy_sha)
    rows = {r["id"]: r for r in prices["dynasty"]}
    key_by_pid = prices["players"]
    graded = {
        key_by_pid[str(s["mlbam_id"])]
        for s in board["players"]
        if s["clean_rank"] is not None
    }
    if len(graded) != 3194:
        raise ValueError("A ranked role is missing its approved Scout mapping")
    if policy == "unpriced":
        for pid in no_lines:
            row = rows[key_by_pid[str(pid)]]
            for pair in row["prices"].values():
                if pair["current"] is not None:
                    raise ValueError(
                        f"Fallback role {pid} already has a legacy price; review before removal"
                    )
                pair["repriced"] = None
    frozen = (
        previous_manifest["carried_role_prices"]
        if previous
        else opening_freeze(rows.values(), graded)
    )
    if not previous and len(frozen) != 42:
        raise ValueError(
            f"The approved 42 carried roles changed at launch ({len(frozen)} observed)"
        )
    if previous:
        previous_rows = json.loads((previous / "prices.json").read_bytes())["dynasty"]
        check_previous_freeze(frozen, {row["id"]: row for row in previous_rows})
    frozen = apply_role_freeze(rows.values(), frozen, graded)
    originals = {r["id"]: r for r in legacy["players"]}
    add_ranks(
        rows,
        originals,
        [PublicSnapshotRow.from_snapshot(r) for r in originals.values()],
    )
    prices["repriced_count"] = sum(
        r["prices"]["5x5"]["repriced"] is not None for r in rows.values()
    )
    native = native_candidate(
        legacy,
        prices,
        board,
        details,
        evidence,
        table,
        data_root,
        policy,
        prior_players,
    )
    roles = {int(pid): rows[key]["role"] for pid, key in key_by_pid.items()}
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temporary:
        tmp = Path(temporary)
        staged = tmp / "complete"
        staged.mkdir()
        shutil.copyfile(board_path, staged / "board.json")
        shutil.copyfile(details_path, staged / "card-details.json")
        write_json(
            staged / "price-history.json",
            price_history(rows.values(), history_day, previous_prices),
        )
        # Stamp with the snapshot's own time, never the wall clock: rebuilding the
        # same inputs must reproduce the sealed bytes.
        history = rank_history(
            board,
            roles,
            previous_ranks,
            history_day,
            tmp,
            generated_at=legacy["generated_at"],
        )
        if history["generated_at"] != legacy["generated_at"]:
            raise ValueError("Rank history must carry the snapshot's own timestamp")
        write_json(staged / "rank-history.json", history)
        if comparison_output:
            write_json(tmp / "comparison.json", prices)
        for role in prices["dynasty"]:
            for pair in role["prices"].values():
                del pair["current"]
        write_json(staged / "prices.json", prices)
        native["input_artifacts"]["scout_prices_sha256"] = digest(
            staged / "prices.json"
        )
        write_json(staged / "public_dynasty_snapshot.json", native)
        publication_checks(
            staged / "public_dynasty_snapshot.json",
            tmp,
            data_root,
            legacy["generated_at"],
        )
        manifest = {
            "launch_date": launch_date,
            "comps_sha256": scout_comps.APPROVED_SHA256,
            "release_date": day,
            "legacy_sha256": legacy_sha,
            "pitcher_policy": policy,
            "carried_role_prices": frozen,
            "files": {k: digest(staged / k) for k in FILES},
        }
        write_json(staged / "manifest.json", manifest)
        if digest(legacy_path) != legacy_sha:
            raise ValueError(
                "Legacy snapshot changed while the release was being built"
            )
        if comparison_output:
            comparison_output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(tmp / "comparison.json", comparison_output)
        staged.rename(output)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, default=ROOT / "data")
    parser.add_argument("--board", type=Path)
    parser.add_argument("--card-details", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--launch-date")
    parser.add_argument("--pitchers", choices=("priced", "unpriced"))
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--comparison-output", type=Path)
    args = parser.parse_args()
    prior = (
        json.loads((args.previous / "manifest.json").read_bytes())
        if args.previous
        else {}
    )
    board = args.board or (args.previous / "board.json" if args.previous else None)
    details = args.card_details or (
        args.previous / "card-details.json" if args.previous else None
    )
    launch = args.launch_date or prior.get("launch_date")
    policy = args.pitchers or prior.get("pitcher_policy")
    if not (board and details and launch and policy):
        parser.error(
            "Opening the clean board requires --board, --card-details, --launch-date and --pitchers"
        )
    manifest = stage(
        data_root=args.data_root,
        board_path=board,
        details_path=details,
        output=args.output,
        launch_date=launch,
        policy=policy,
        previous=args.previous,
        comparison_output=args.comparison_output,
    )
    print(
        f"{manifest['release_date']} staged with {len(manifest['files'])} verified files at {args.output}"
    )


if __name__ == "__main__":
    main()
