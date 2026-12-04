#!/usr/bin/env python3
"""Report the post-draft suspension to the scheduled public-data workflow."""
import argparse
import sys


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--send", action="store_true", help="Scheduled workflow option. Delivery is paused.")
    parser.parse_args(argv[1:])

    # Receipt, miss, ledger-close and mover drafts all relied on retired public evidence.
    print("ValuCast post drafts are paused because their supporting public pages have been retired.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
