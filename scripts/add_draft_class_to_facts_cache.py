"""Add signed Rule 4 picks from a saved MLB draft feed to the draft facts cache.

Save https://statsapi.mlb.com/api/v1/draft/<year> to a local JSON file, then run:
python scripts/add_draft_class_to_facts_cache.py <feed.json> [--cache PATH] [--dry-run] [--missing-only]
"""
import argparse
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from prospects.raw_input_builder import DRAFT_FACTS_PATH, _write_json


def rows_from_draft_feed(feed: dict) -> tuple[dict[str, dict], list[dict]]:
    drafts = feed.get("drafts") or {}
    try:
        year = int(str(drafts.get("draftYear")))
    except ValueError:
        first = next((p.get("pickNumber") for r in drafts.get("rounds", []) for p in r["picks"]), "unknown")
        raise ValueError(f"pick {first}: draftYear must be an integer") from None

    rows, skipped = {}, []
    seen_numbers, seen_ids = set(), set()
    for group in drafts["rounds"]:
        for pick in group["picks"]:
            raw_number = pick.get("pickNumber")
            try:
                number = int(str(raw_number))
            except ValueError:
                raise ValueError(f"pick {raw_number}: pickNumber must be a positive integer") from None
            if number <= 0 or number in seen_numbers:
                raise ValueError(f"pick {number}: pickNumber must be positive and unique")
            seen_numbers.add(number)

            person = pick.get("person") or {}
            person_id = person.get("id")
            key = str(person_id)
            if person_id:
                if key in seen_ids:
                    raise ValueError(f"pick {number}: repeated person.id {key}")
                seen_ids.add(key)

            if pick.get("isPass") or not person_id:
                skipped.append({"pick": number, "name": person.get("fullName"), "reason": "pass"})
                continue
            bonus = float(pick.get("signingBonus") or 0)
            if not bonus > 0:
                skipped.append({"pick": number, "name": person.get("fullName"), "reason": "unsigned"})
                continue

            if (pick.get("draftType") or {}).get("code") != "JR":
                raise ValueError(f"pick {number}: draftType.code must be JR")
            bats = (person.get("batSide") or {}).get("code")
            throws = (person.get("pitchHand") or {}).get("code")
            if bats not in ("L", "R", "S") or throws not in ("L", "R", "S"):
                raise ValueError(f"pick {number}: invalid batSide or pitchHand code")
            draft_round = pick.get("pickRound")
            if not isinstance(draft_round, str) or not draft_round.strip():
                raise ValueError(f"pick {number}: pickRound must be a nonempty string")

            school = (pick.get("school") or {}).get("schoolClass") or ""
            school_type = None
            if school.startswith("HS"):
                school_type = "high_school"
            elif school.startswith(("4YR", "JC")):
                school_type = "college"
            value = pick.get("pickValue")
            rows[key] = {
                "bats": bats,
                "draft_pick_number": number,
                "draft_record_known": True,
                "draft_round": draft_round,
                "draft_year": year,
                "pick_value": None if value in (None, "") else float(value),
                "rule4_drafted": True,
                "school_type": school_type,
                "signing_bonus": bonus,
                "throws": throws,
            }
    return rows, skipped


def differing_ids(cache: dict, new_rows: dict) -> list[str]:
    # Compare JSON types too: Python considers True, 1 and 1.0 equal.
    return sorted(
        key for key in cache.keys() & new_rows.keys()
        if json.dumps(cache[key], sort_keys=True) != json.dumps(new_rows[key], sort_keys=True)
    )


def merge_rows(cache: dict, new_rows: dict) -> dict:
    conflicts = differing_ids(cache, new_rows)
    if conflicts:
        raise ValueError(f"conflicting cache ids: {', '.join(conflicts)}")
    return cache | new_rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("feed", type=Path)
    parser.add_argument("--cache", type=Path, default=DRAFT_FACTS_PATH)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--missing-only", action="store_true",
                        help="Add missing IDs and report differing existing rows without changing them.")
    args = parser.parse_args()
    feed = json.loads(args.feed.read_bytes())
    cache = json.loads(args.cache.read_bytes())
    rows, skipped = rows_from_draft_feed(feed)
    if args.missing_only:
        conflicts = differing_ids(cache, rows)
        merged = cache | {key: row for key, row in rows.items() if key not in cache}
    else:
        merged = merge_rows(cache, rows)
    added = len(merged) - len(cache)
    if added and not args.dry_run:
        _write_json(args.cache, merged)
    print(f"draft year: {feed['drafts']['draftYear']}")
    print(f"picks read: {len(rows) + len(skipped)}")
    print(f"rows added: {added}")
    print(f"rows already present: {len(rows) - added}")
    for reason in ("unsigned", "pass"):
        print(f"picks skipped ({reason}): {sum(p['reason'] == reason for p in skipped)}")
    print(f"cache rows: {len(cache)} before, {len(merged)} after")
    if args.missing_only:
        print(f"rows present but different (left unchanged): {len(conflicts)} [{', '.join(conflicts)}]")


if __name__ == "__main__":
    main()
