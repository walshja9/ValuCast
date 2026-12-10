import json

import pytest
from flask import Flask, request

from scripts.check_scout_release import check_native_app


@pytest.fixture
def release(tmp_path):
    formats = ("5x5", "obp", "6x6", "sv_hld", "7x7", "7x7_ops", "points")
    for name, contents in {
        "manifest": {"release_date": "2026-12-08", "launch_date": "2026-12-08"},
        "board": {"players": [{"mlbam_id": 1, "clean_rank": 1}, {"mlbam_id": 2, "clean_rank": None}]},
        "prices": {"formats": formats, "dynasty": []},
    }.items():
        (tmp_path / (name + ".json")).write_text(json.dumps(contents))
    app = Flask(__name__)
    bad = {}

    @app.route("/health/ready")
    def ready():
        return {"scout_active": "clean"}

    @app.route("/export")
    def export():
        fmt = request.args["preset"]
        if request.args["mode"] == "prospects":
            return "mlbam_id,scoring_format,scout_rank,label\n" + (
                f"1,{fmt},1,Ranked\n2,{fmt},,{bad.get(('scout csv', fmt), '')}\n")
        return "MLBAM ID,Role," + bad.get(("dynasty csv", fmt), "Player") + "\n"

    @app.route("/")
    @app.route("/<path:page>")
    def public_page(page=""):
        fmt = request.args.get("format") or request.args.get("preset") or "5x5"
        if page.startswith("scout/players/"):
            pid = int(page.split("/")[-1])
            return f'<h1>Player {pid}</h1><main data-scout-rank="{1 if pid == 1 else ""}">' + (
                bad.get(("card", fmt, pid), "") + "</main>")
        return ('<p>Through the 2026 season · VC Scout rank #44 · FanGraphs · Dynasty</p>'
                '<input value="signed_unranked"><script>let legacy=1;</script>' +
                bad.get((page or "dynasty list", fmt), ""))

    return app, tmp_path, bad


def test_checks_all_formats_and_both_card_sets(release):
    app, directory, _ = release
    result = check_native_app(app, directory)
    assert result["scout_cards_checked"] == {"5x5": 2, "obp": 2}
    assert len(result["public_list_checks"]) == 7


@pytest.mark.parametrize(("where", "leak"), [
    (("scout csv", "points"), "missed_season"),
    (("dynasty csv", "7x7_ops"), "Curve input"),
    (("scout csv", "7x7"), "MLB projection floor"),
    (("prospects", "6x6"), "<span>Repriced</span>"),
    (("dynasty", "7x7"), '<button aria-label="Clean Scout rank">More</button>'),
    (("card", "obp", 2), "<p>Pricing source unverified</p>"),
])
def test_public_checks_reject_internal_labels(release, where, leak):
    app, directory, bad = release
    bad[where] = leak
    with pytest.raises(ValueError, match="public label"):
        check_native_app(app, directory)
