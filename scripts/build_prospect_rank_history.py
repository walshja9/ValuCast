"""Build the ValuCast prospect rank-history artifact from the dated rank archive.

PURE aggregation: ZERO network. Reads every dated file in the committed archive
data/prediction_archive/valucast_prospect_peak_projection_v1/*.json and rolls the
prospect-board rank (rank_v1_rank) over time into one compact per-player artifact:
data/models/valucast_prospect_rank_history.json.

Record each published position with the method in effect on that date. Preserve
older, unmarked snapshots as one period, and keep breaks when a method returns.

SCOPE: a player is included for any published clean rank or a historical legacy
rank inside TOP_N. No extra legacy positions are inferred for deep clean players.
Per player: the ordered rank series (absent/null-rank dates omitted, never fabricated),
plus the best rank in the player's latest observed method period and last dated rank. Series entries are
compact [date, rank] pairs (documented in source_policy.series_shape).

DUPLICATE POLICY: the archive carries genuine same-mlbam duplicate rows for deep
organizational-depth arms (e.g. 826141 Sean Barnett, split A/A+ rows, rank ~2400/2779,
score 0.0) that appear in every recent file. Those never enter our top-N universe, so
they can never corrupt a series. We fail loudly ONLY on a duplicate mlbam among the
rows we actually INCLUDE on a date -- that is the only case
where two conflicting ranks would make a single date's series entry ambiguous. Verified:
zero such in-universe duplicates across the current archive.

DISPLAY-ONLY: nothing here feeds a model score, public rank, buy score, or AOTC. It is
card context only. Atomic write with an artifact/generated_at/source_policy/validation
envelope in house style (mirrors scripts/build_aaa_statcast_features.py and the archive's
own validation block).
"""
from __future__ import annotations

import argparse
from bisect import bisect_right
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from prospects.scout_history import CLEAN_METHOD

# --- Paths -----------------------------------------------------------------
ARCHIVE_DIR = (
    ROOT / "data" / "prediction_archive" / "valucast_prospect_peak_projection_v1"
)
ARTIFACT_PATH = ROOT / "data" / "models" / "valucast_prospect_rank_history.json"

# --- Scope -----------------------------------------------------------------
# A player must crack the top-N board on at least one archived date to be tracked.
# 500 keeps the artifact focused on the real prospect universe (787 players ever
# ranked <= 500 across the current archive) and compact (well under the ~3MB budget).
TOP_N = 500


def _archive_dates(archive_dir: Path) -> list[str]:
    """Sorted YYYY-MM-DD stems of every *.json in the archive dir."""
    return sorted(p.stem for p in archive_dir.glob("*.json"))


def _iter_ranked_rows(payload: dict, date: str):
    """Yield (mlbam_id_str, name, rank) for in-universe rows on one date.

    A published Scout position takes precedence over the legacy rank_v1_rank.
    Null / missing / out-of-band ranks
    are skipped here (never fabricated). Raises ValueError on a duplicate mlbam_id
    AMONG the included rows -- the only duplicate that would corrupt a series entry.
    """
    seen: set[str] = set()
    clean = payload.get("scout_list_method") == CLEAN_METHOD
    for row in payload.get("projections") or ():
        if clean:
            rank = row.get("scout_list_rank")
        else:
            if row.get("stale_scout_sample_season") or row.get("rank_v1_score_source") == "draft_slot_only":
                continue
            rank = row.get("scout_list_rank", row.get("rank_v1_rank"))
        if type(rank) is not int or (not clean and rank > TOP_N):
            continue
        mlbam = row.get("mlbam_id")
        if mlbam is None:
            continue
        key = str(mlbam)
        if key in seen:
            raise ValueError(
                f"duplicate mlbam_id {key} among included rows in {date}.json "
                "(two conflicting ranks for one player on one date -- refusing to "
                "build an ambiguous rank series)"
            )
        seen.add(key)
        yield key, row.get("name"), rank


def build_history(
    archive_dir: Path = ARCHIVE_DIR, *, generated_at: str | None = None
) -> dict:
    """Aggregate the dated archive into per-player rank series + summaries.

    A release build passes its edition's own ``generated_at`` so the same inputs
    always give the same bytes; the standalone daily artifact keeps the wall clock.
    """
    dates = []
    periods = []
    # player_key -> {"name": str, "series": [[date, rank], ...]}  (dates ascending)
    players: dict[str, dict] = {}
    for date in _archive_dates(archive_dir):
        payload = json.loads((archive_dir / f"{date}.json").read_text(encoding="utf-8"))
        current_method = payload.get("scout_list_method")
        if not periods or current_method != periods[-1]["method"]:
            periods.append({"start": date, "method": current_method})
        dates.append(date)
        for key, name, rank in _iter_ranked_rows(payload, date):
            entry = players.get(key)
            if entry is None:
                entry = players[key] = {"name": name, "series": []}
            # Keep the most recent non-empty display name we saw for this player.
            if name:
                entry["name"] = name
            entry["series"].append([date, rank])

    out_players: dict[str, dict] = {}
    starts = [period["start"] for period in periods]
    for key, entry in players.items():
        series = entry["series"]  # already date-ascending (dates iterated sorted)
        latest_date, latest_rank = series[-1]
        period_start = starts[bisect_right(starts, latest_date) - 1]
        best_date, best_rank = min((p for p in series if p[0] >= period_start), key=lambda dr: (dr[1], dr[0]))
        out_players[key] = {
            "name": entry["name"],
            "series": series,
            "best_rank": best_rank,
            "best_rank_date": best_date,
            "latest_rank": latest_rank,
            "latest_date": latest_date,
        }

    return {
        "artifact": "valucast_prospect_rank_history",
        "schema_version": 2,
        "generated_at": datetime.now(timezone.utc).isoformat() if generated_at is None else generated_at,
        "source_policy": {
            "display_only": True,
            "feeds_model_score": False,
            "feeds_public_rank": False,
            "feeds_buy_score": False,
            "inputs": "valucast_prospect_peak_projection_v1_dated_archive",
            "top_n": TOP_N,
            "rank_coverage": "Legacy top 500; all published clean positions",
            "series_shape": "[date, rank] pairs, date-ascending; null/absent dates omitted",
        },
        "archive_dates": dates,
        "method_periods": periods,
        "player_count": len(out_players),
        "players": out_players,
        "validation": _validation_block(out_players, dates),
    }


def _validation_block(players: dict[str, dict], dates: list[str]) -> dict:
    """House-style {blockers, sanity counts, ready_for_...} validation envelope."""
    blockers: list[str] = []
    if not dates:
        blockers.append("no archive dates found")
    if not players:
        blockers.append("no players cracked the top-N board on any date")
    # Every series must be non-empty, and every rank in it must be a positive int.
    malformed = 0
    for entry in players.values():
        series = entry.get("series") or []
        if not series or any(
            not isinstance(r, int) or isinstance(r, bool) or r < 1 for _, r in series
        ):
            malformed += 1
    if malformed:
        blockers.append(f"{malformed} players have a malformed rank series")
    return {
        "blockers": blockers,
        "archive_date_count": len(dates),
        "player_count": len(players),
        "malformed_series_count": malformed,
        "ready_for_rank_history": not blockers,
    }


def write_artifact(payload: dict, path: Path = ARTIFACT_PATH) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, separators=(",", ":")) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-dir", type=Path, default=ARCHIVE_DIR)
    parser.add_argument("--out", type=Path, default=ARTIFACT_PATH)
    args = parser.parse_args(argv)

    if not args.archive_dir.is_dir():
        # Cold checkout / missing archive: no-op so the daily build continues and
        # the reader/card fail soft (missing artifact -> feature hidden).
        print(
            f"rank-history: archive dir absent ({args.archive_dir}); "
            "skipping build, keeping any stale artifact",
            flush=True,
        )
        return 0

    payload = build_history(args.archive_dir)
    path = write_artifact(payload, args.out)
    print(
        "prospect rank history: "
        f"dates={len(payload['archive_dates'])} "
        f"players={payload['player_count']} -> {path}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
