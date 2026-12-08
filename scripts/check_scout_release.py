"""Check the selected public Flask app against its release files, without network access."""
import csv
import io
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

BANNED = re.compile(r"\b(?:clean|legacy|curve\s+input|MLB projection floor|repriced|unverified|"
                    r"signed_unranked|missed_season|age_ineligible_or_disputed)\b", re.I)


class PageLabels(HTMLParser):
    """Visible and accessible labels, excluding code, attributes used as IDs and filter values."""

    def __init__(self):
        super().__init__()
        self.labels = []
        self.in_code = False

    def handle_starttag(self, tag, attrs):
        if tag in {"style", "script"}:
            self.in_code = True
        self.labels.extend(value for name, value in attrs if value and name in {"alt", "title", "aria-label", "placeholder"})

    def handle_endtag(self, tag):
        if tag in {"style", "script"}:
            self.in_code = False

    def handle_data(self, data):
        if not self.in_code:
            self.labels.append(data)


def check_labels(response, location, *, html=False):
    if response.status_code != 200:
        raise ValueError(f"{location}: HTTP {response.status_code}")
    body = response.get_data(as_text=True)
    if html:
        parser = PageLabels()
        parser.feed(body)
        parser.close()
        body = " ".join(parser.labels)
    match = BANNED.search(body)
    if match:
        raise ValueError(f"{location}: internal public label {match[0]!r}")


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
        check_labels(scout, f"{fmt} Scout CSV")
        records = list(csv.DictReader(io.StringIO(scout.get_data(as_text=True))))
        if (scout.status_code != 200 or len(records) != len(expected)
                or {r["mlbam_id"] for r in records} != set(expected)):
            raise ValueError(f"{fmt}: Scout membership differs")
        for row in records:
            wanted = expected[row["mlbam_id"]]
            if row["scoring_format"] != fmt or row["scout_rank"] != str(wanted["clean_rank"] or ""):
                raise ValueError(f"{fmt}: Scout rank/format differs for {row['mlbam_id']}")
        dynasty = client.get("/export", query_string={"mode": "dd_dynasty", "preset": fmt})
        check_labels(dynasty, f"{fmt} dynasty CSV")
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
        for url in ("/prospects", "/dynasty"):
            query = {"preset": fmt, "limit": "all"}
            check_labels(client.get(url, query_string=query, follow_redirects=True), f"{fmt} {url}", html=True)
    card_counts = {}
    for fmt in ("5x5", "obp"):
        count = 0
        for pid, row in expected.items():
            url = f"/scout/players/{pid}"
            response = client.get(url, query_string={"format": fmt})
            check_labels(response, f"{fmt} {url}", html=True)
            expected_rank = str(row["clean_rank"] or "")
            if f'data-scout-rank="{expected_rank}"' not in response.get_data(as_text=True):
                raise ValueError(f"{fmt} {url}: missing or incorrect card rank")
            count += 1
        card_counts[fmt] = count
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
            "ranked": len(expected) - blank, "unranked": blank, "native_price_rows": results,
            "public_list_checks": list(results), "scout_cards_checked": card_counts}


if __name__ == "__main__":
    import app
    from web.scout_release import RELEASE_DIR

    print(json.dumps(check_native_app(app.app, RELEASE_DIR), indent=2))
