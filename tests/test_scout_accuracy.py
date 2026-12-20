"""Historical checks only. The current board is independent of these tables."""
import json
from pathlib import Path

from bs4 import BeautifulSoup
from flask import Flask, render_template

ROOT = Path(__file__).resolve().parents[1]


def test_accuracy_page_and_fallback():
    app = Flask(__name__, template_folder=str(ROOT / "templates"), static_folder=str(ROOT / "static"))
    evidence = json.loads((ROOT / "web" / "scout_accuracy.json").read_bytes())
    with app.test_request_context("/scout/accuracy"):
        html = render_template("scout_accuracy.html", methodology_page=True, evidence=evidence)
    doc = BeautifulSoup(html, "html.parser")
    assert json.loads(doc.select_one("#scout-history").string) == evidence
    assert "hitters" in doc.noscript.text and "pitchers" in doc.noscript.text
    assert doc.select_one("#toLocked")["href"] == "/track-record"
    assert len(doc.select("#historicalGoal option")) == 3
    assert doc.select_one("#bat")["aria-pressed"] == "true"
    assert doc.select_one("#arm")["aria-pressed"] == "false"
    assert len(evidence) == 2
    for row in evidence:
        assert set(row) == {"scores", "comparisons", "bins", "diff", "previous", "single",
                            "years", "levels", "gain"}
        assert [x["group"] for x in row["years"]] == [str(i) for i in range(2012, 2020)]
        assert len(row["bins"]) == 10
        assert all(0 <= p <= 1 and 0 <= a <= 1 for p, a in row["bins"])
        assert len(row["scores"]) == len(row["comparisons"]) == 3
        assert row["diff"]["n"] == row["scores"][0]["clean"]["n"]


def test_accuracy_is_linked_from_scout_tools_and_explanations():
    for template in ("methodology", "track_record", "rankings_hub"):
        html = (ROOT / "templates" / (template + ".html")).read_text(encoding="utf-8")
        assert 'href="/scout/accuracy"' in html
