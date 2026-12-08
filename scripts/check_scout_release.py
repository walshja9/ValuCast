"""Check the selected public Flask app against its release files, without network access."""
import csv
import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def check_native_app(site, directory):
    manifest = json.loads((directory / "manifest.json").read_bytes())
    board = json.loads((directory / "board.json").read_bytes())
    prices = json.loads((directory / "prices.json").read_bytes())
    expected = {str(r["mlbam_id"]): r for r in board["players"]}
    client = site.test_client()
    health = client.get("/health/ready")
    if health.status_code != 200 or health.json["scout_active"] != "clean":
        raise ValueError("Native app is not serving the selected clean edition")
    results = {}
    for fmt in prices["formats"]:
        scout = client.get("/export", query_string={"mode": "prospects", "preset": fmt}, follow_redirects=True)
        records = list(csv.DictReader(io.StringIO(scout.get_data(as_text=True))))
        if (scout.status_code != 200 or len(records) != len(expected)
                or {r["mlbam_id"] for r in records} != set(expected)):
            raise ValueError(f"{fmt}: Scout membership differs")
        for row in records:
            wanted = expected[row["mlbam_id"]]
            if row["scoring_format"] != fmt or row["scout_rank"] != str(wanted["clean_rank"] or ""):
                raise ValueError(f"{fmt}: Scout rank/format differs for {row['mlbam_id']}")
        dynasty = client.get("/export", query_string={"mode": "dd_dynasty", "preset": fmt})
        actual = list(csv.DictReader(io.StringIO(dynasty.get_data(as_text=True))))
        by_role = {(str(r["mlbam_id"]), r["role"]): r["prices"][fmt]["repriced"]
                   for r in prices["dynasty"] if r["prices"][fmt]["repriced"] is not None}
        if (dynasty.status_code != 200 or len(actual) != len(by_role)
                or {(r["MLBAM ID"], r["Role"]) for r in actual} != set(by_role)):
            raise ValueError(f"{fmt}: native dynasty membership differs")
        for index, row in enumerate(actual, 1):
            price = by_role[row["MLBAM ID"], row["Role"]]
            if (int(row["Overall Dynasty Rank"]) != index or index != price["dynasty_rank"]
                    or abs(float(row["Dynasty Value"]) - price["value"]) > 0.00501
                    or row["Prospect Rank"] != str(price["prospect_rank"] or "")):
                raise ValueError(f"{fmt}: native price or rank differs for {row['MLBAM ID']} {row['Role']}")
        results[fmt] = len(actual)
    for url, phrase in {
        "/prospects": "Through the 2026 season",
        "/player/vc_prospect_701527_hitter?mode=dd_dynasty": "VC Scout rank #44",
        "/methodology": "FanGraphs",
        "/scout/methodology": "FanGraphs",
        "/scout/dynasty": "Dynasty",
    }.items():
        response = client.get(url, follow_redirects=True)
        if response.status_code != 200 or phrase not in response.get_data(as_text=True):
            raise ValueError(f"Public surface check failed: {url}")
    blank = sum(row["clean_rank"] is None for row in expected.values())
    return {"release_date": manifest["release_date"], "launch_date": manifest["launch_date"],
            "ranked": len(expected) - blank, "unranked": blank, "native_price_rows": results}


if __name__ == "__main__":
    import app
    from web.scout_release import RELEASE_DIR

    print(json.dumps(check_native_app(app.app, RELEASE_DIR), indent=2))
