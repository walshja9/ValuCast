"""Build the candidate shadow ValuCast Prospect Rank v1 artifact."""
import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--signed-hitters-2026", action="store_true",
                        help="Use the published rank and the verified 2026 signed-hitter roster.")
    parser.add_argument(
        "--slot-start", action="store_true", help="Apply private draft-slot starting ranks for hitters."
    )
    parser.add_argument("--slot-start-class", type=int, choices=[2026], help="Restrict the private rule to the 2026 draft.")
    parser.add_argument("--slot-pool", dest="slot_pool_path", type=Path, help="Qualified 2026 draft roster.")
    parser.add_argument("--previous-rank", dest="previous_rank_path", type=Path, help="Frozen previous rank for transitions.")
    parser.add_argument("--artifact-path", "--output", type=Path, metavar="PATH", help="Write the rank artifact here.")
    parser.add_argument("--archive-dir", type=Path, metavar="PATH", help="Write the dated archive here.")
    args = parser.parse_args(argv)
    if args.slot_start and (args.artifact_path is None or args.archive_dir is None):
        parser.error("--slot-start requires both --artifact-path and --archive-dir")
    if args.slot_start_class is not None and not args.slot_start:
        parser.error("--slot-start-class requires --slot-start")
    if args.slot_pool_path is not None and (args.slot_start_class != 2026 or args.previous_rank_path is None):
        parser.error("--slot-pool requires --slot-start-class 2026 and --previous-rank")
    if args.previous_rank_path is not None and args.slot_pool_path is None:
        parser.error("--previous-rank requires --slot-pool")

    from prospects.rank_v1 import run_prospect_rank_v1

    result = run_prospect_rank_v1(**{key: value for key, value in vars(args).items() if value is not None})
    print(
        "ValuCast Prospect Rank v1: "
        f"live={result['live_consumer']} "
        f"ranked={result['ranked_count']}/{result['candidate_count']} "
        f"coverage={result['coverage_rate']:.1%} -> {result['artifact_path']}"
    )


if __name__ == "__main__":
    main()
