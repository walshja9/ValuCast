"""Regenerate only the public comparison display. Keep the working ledger off Git."""
import argparse
from collections import defaultdict
from datetime import date
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

if __package__:
    from .prospect_comparison import payload
    from .refresh_prospect_games import ROOT, refresh, season_reference
else:
    from prospect_comparison import payload
    from refresh_prospect_games import ROOT, refresh, season_reference

PUBLIC = ROOT / "web" / "development_2026.zip"
FIELDS = "day level id k bb h hr out bf er gs pa ab hbp sf tb sb r rbi".split()


def directory(previous, board, rookie):
    # Scout roles and grades belong to the published edition. Never transfer a
    # grade to a second role. Rookie directory membership updates independently.
    players = {p["key"]: p for p in previous if not p["rook"]}
    for line in board["players"]:
        pid = line["mlbam_id"]
        role = line["forecast_role"] or line["listed_role"]
        matches = [players.get(f"{pid}{letter}S") for letter in ("H", "P")]
        if not any(matches):
            raise ValueError("New Scout edition needs a matching role directory")
        if not role:
            continue
        p = players[f"{pid}{role[0].upper()}S"]
        if line["grade"] is not None:
            odds = [int(f"{line[k]:.0%}"[:-1]) for k in ("p_established", "p_regular", "p_star")]
            if (line["grade"], line["clean_rank"], odds) != (p["grade"], p["rank"], p["odds"]):
                raise ValueError("Scout edition changed")
    for row in rookie["rows"]:
        key = f"{row['id']}{row['role']}R"
        if key not in players:
            players[key] = dict(key=key, rook=True, levels=[], flags=[], draft=False,
                                rank=None, grade=None, odds=None,
                                **{k: row[k] for k in ("id", "name", "role", "club", "age", "pos")})
        players[key]["levels"].append(row["lg"])
    return list(players.values())


def pack(data, day, target=PUBLIC):
    # One compressed record per player. The application reads only the selected
    # pair. Never include team IDs, original payloads, revisions or research.
    meta = dict(as_of=day.isoformat(), index=data["index"])
    hbp = defaultdict(dict)
    temp = NamedTemporaryFile(dir=target.parent, delete=False)
    temp.close()

    def put(name, obj):
        archive.writestr(ZipInfo(name), json.dumps(obj, separators=(",", ":")), compress_type=ZIP_DEFLATED)

    try:
        with ZipFile(temp.name, "w") as archive:
            for player in meta["index"]:
                key = player["key"]
                games = data["games"][key]
                if not games:
                    continue
                put(key, [{k: g[k] for k in FIELDS if k in g} for g in games])
                if key.endswith("HS") and not player["flags"]:
                    for level in player["levels"]:
                        rows = [g for g in games if g["level"] == level]
                        hbp[key[:-2] + "_H"][level] = {
                            k: sum(g[k] for g in rows) for k in ("pa", "ab", "h", "sf", "bb", "k", "hbp")}
            put("directory", meta)
            put("batting", hbp)
        with ZipFile(temp.name) as check:
            if check.testzip() is not None:
                raise ValueError("Incomplete comparison file")
        os.replace(temp.name, target)
    finally:
        Path(temp.name).unlink(missing_ok=True)


def publish(folder, day, source=PUBLIC, target=PUBLIC):
    with ZipFile(source) as previous:
        old = json.loads(previous.read("directory"))
        if old["as_of"] > day.isoformat():
            raise ValueError("Stale refresh")
        rookie = json.loads((ROOT / "web/rookie_ball_2026.json").read_bytes())
        board = json.loads((ROOT / "data/scout_release/board.json").read_bytes())
        roster = directory(old["index"], board, rookie)
        data = payload(folder, 2026, roster)
        # A new CI runner starts with an empty private database. Apply the
        # missing-game guard against the last published snapshot as well.
        for p in old["index"]:
            key = p["key"]
            if key not in data["games"] or not p["n"]:
                continue
            ids = {g["id"] for g in data["games"][key]}
            if any(g["id"] not in ids for g in json.loads(previous.read(key))):
                raise ValueError("Previously credited game missing")
    pack(data, day, target)


def main(day):
    with TemporaryDirectory(prefix="vc-games-") as folder:
        raw = json.loads((ROOT / "data/prospects/raw/milb_season_stats.json").read_bytes())
        report = refresh(folder, day, 2026, reference=season_reference(raw, 2026, day))
        if report.get("withheld") or report.get("retained"):
            raise ValueError("Incomplete season lines, keeping previous comparison")
        publish(folder, day)
        print("Development trends", day, report["season_lines"], "lines,", report["count_warnings"], "count alerts")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", type=date.fromisoformat, required=True)
    main(parser.parse_args().date)
