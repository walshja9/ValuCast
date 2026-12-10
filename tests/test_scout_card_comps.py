import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

from bs4 import BeautifulSoup
from flask import Flask, render_template
import pytest

from web import scout_comps
from web import scout_release
from web.scout_rehearsal_views import create_app


def person(n):
    return {"id": n, "name": f"Past player {n}", "season": 2016, "level": "AAA",
            "distance": n / 100, "outcome": "Impact season"}


def target(matches, *, role="hitter", season=2025):
    return {"role": role, "target_season": season, "target_level": "AAA" if season else None,
            "status": "matched" if matches else "no_match" if season else "insufficient_playing_time",
            "comps": matches}


BOARD = {"grading_season": 2026, "forecast_window": [2027, 2032], "players": [{"mlbam_id": 11}, {"mlbam_id": 12}]}


def write_asset(tmp_path, monkeypatch, mutate=lambda payload: None):
    payload = {"schema_version": 1, "grading_season": 2026, "board_sha256": "f"*64,
               "rules_sha256": scout_comps.RULES_SHA256, "input_hashes": {"input": "a"*64},
               "players": {"11": target([person(i) for i in range(1, 6)]), "12": target([], season=None)}}
    mutate(payload)
    path = tmp_path / scout_comps.ASSET
    path.parent.mkdir(exist_ok=True)
    raw = json.dumps(payload).encode()
    path.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    monkeypatch.setattr(scout_comps, "APPROVED_SHA256", digest)
    return path, digest


def test_clean_comps_check_all_membership_provenance_and_fingerprint(tmp_path, monkeypatch):
    path, digest = write_asset(tmp_path, monkeypatch)
    assert len(scout_comps.load(tmp_path, BOARD, "f"*64, digest)[11]["comps"]) == 5
    with pytest.raises(ValueError, match="fingerprint"):
        scout_comps.load(tmp_path, BOARD, "f"*64, "b"*64)
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="fingerprint"):
        scout_comps.load(tmp_path, BOARD, "f"*64, digest)
    path.unlink()
    with pytest.raises(FileNotFoundError):
        scout_comps.load(tmp_path, BOARD, "f"*64, digest)


def test_clean_selector_checks_comp_pin_and_legacy_skips_the_asset(tmp_path, monkeypatch):
    control = tmp_path / "selector.json"
    control.write_text('{"active":"clean"}')
    hashes = {}
    for name in scout_release.FILES:
        path = tmp_path / name
        path.write_bytes(b"{}")
        hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    monkeypatch.setattr(scout_release, "APPROVED_BOARD", hashes["board.json"])
    monkeypatch.setattr(scout_release, "APPROVED_DETAILS", hashes["card-details.json"])
    manifest = {"launch_date":"2026-12-09", "release_date":"2026-12-08",
                "legacy_sha256":"b"*64, "files":hashes}
    path = tmp_path / "manifest.json"
    for missing_or_wrong in ({}, {"comps_sha256": "c"*64}):
        path.write_text(json.dumps({**manifest, **missing_or_wrong}))
        with pytest.raises(ValueError, match="comparisons fingerprint"):
            scout_release.selected_manifest(control, tmp_path, legacy_hash="b"*64)
    control.write_text('{"active":"legacy"}')
    assert scout_release.selected_manifest(control, tmp_path) is None


@pytest.mark.parametrize("mutate", [
    lambda p: p.update(board_sha256="0"*64), lambda p: p.update(grading_season=2025),
    lambda p: p.update(rules_sha256="0"*64), lambda p: p.update(input_hashes={}),
    lambda p: p["players"].pop("12"), lambda p: p["players"].update({"13": target([])}),
    lambda p: p["players"]["12"].update(status="matched"),
    lambda p: p["players"]["11"]["comps"].reverse(),
    lambda p: p["players"]["11"]["comps"][1].update(id=1),
    lambda p: p["players"]["11"]["comps"][1].update(outcome="Rotation starter"),
])
def test_wrong_edition_or_invalid_profile_refused(tmp_path, monkeypatch, mutate):
    _, digest = write_asset(tmp_path, monkeypatch, mutate)
    with pytest.raises(ValueError):
        scout_comps.load(tmp_path, BOARD, "f"*64, digest)


@pytest.mark.parametrize("profile,expected", [
    (target([person(n) for n in range(1, 6)]), "Past player 3"),
    (target([person(1)], role="pitcher"), "Past player 1"),
    (target([], season=None), "Not enough playing time yet to compare. A comparison needs a season of 150 plate appearances or batters faced at Single-A or above."),
    (target([]), "No close historical match for this profile."),
])
def test_card_comp_rows_and_empty_states(profile, expected):
    app = create_app(SimpleNamespace())
    with app.test_request_context():
        html = render_template("scout_comps.html", comps=profile, board=BOARD, row={"grade": 50})
    section = BeautifulSoup(html, "html.parser").select_one("section")
    text = " ".join(section.get_text(" ", strip=True).split())
    assert expected in text and "%" not in text
    assert len(section.select("li")) == min(3, len(profile["comps"]))
    assert ("2025" in text) == bool(profile["target_season"])
    assert "Past player 4" not in text
    if profile["comps"]:
        assert (
            "Past prospects in the same role (hitter or pitcher), at a similar age (within a year) "
            "and the same main level (where he played most that season), whose stat line was closest to his. "
            "Each label is that player's best MLB season in the six seasons after the season shown, scored with "
            "the four outcomes above. It is history, not this prospect's forecast, and plays no part in his grade."
        ) in text
        for outcome in section.select(".comp-outcome"):
            assert outcome.select_one('[aria-hidden="true"]').get_text(strip=True) == "→"
            assert outcome.select_one(".sr-only").get_text(strip=True) == "became"


@pytest.mark.parametrize("level, phrase", [
    ("A", "at Single-A"), ("A+", "at High-A"), ("AA", "at Double-A"),
    ("AAA", "at Triple-A"), ("MLB", "in the majors"),
])
@pytest.mark.parametrize("role, unit", [("pitcher", "batters faced"), ("hitter", "plate appearances")])
def test_prior_comp_season_spells_out_its_level(level, phrase, role, unit):
    profile = {**target([person(1)], role=role), "target_level": level}
    app = create_app(SimpleNamespace())
    with app.test_request_context():
        html = render_template("scout_comps.html", comps=profile, board=BOARD)
    section = BeautifulSoup(html, "html.parser").select_one("#scout-comps")
    assert section.select_one(".comp-target").text == (
        f"Based on his 2025 season {phrase}. His 2026 sample is under the 150 {unit} a comparison needs."
    )
    text = " ".join(section.get_text(" ", strip=True).split())
    assert ("main level was Triple-A or MLB" in text) == (level == "MLB")
    if level == "MLB":
        assert (
            "His main level (where he played most that season) was MLB. These are past prospects in the same "
            "role (hitter or pitcher), at a similar age (within a year), whose main level was Triple-A or MLB "
            "and whose stat line was closest to his."
        ) in text


def test_registered_native_card_uses_verified_local_comps_for_ranked_and_unranked(tmp_path, monkeypatch):
    path, digest = write_asset(tmp_path, monkeypatch)
    release_dir = tmp_path / "scout_release"
    release_dir.mkdir()
    (release_dir / "price-history.json").write_text("{}")
    common = dict(name="Invented player", listed_role="hitter", counted_stints="", other_stints_2024_2026="",
                  injury_note=None, games_since_draft=None, draft_picks=None)
    first = dict(common, mlbam_id=11, clean_rank=None, grade=None, forecast_role=None,
                 forecast_source=None, listing_state="missed_season")
    second = dict(common, mlbam_id=12, clean_rank=1, grade=50., forecast_role="hitter",
                  forecast_source="pick, age and school type", listing_state="ranked",
                  p_established=.8, p_regular=.5, p_star=.2)
    board = {**BOARD, "players":[first, second], "counts":{"ranked":1}}
    prices = dict(snapshot_sha256="e"*64, players={}, formats=["5x5", "obp"], dynasty=[],
                  snapshot_generated_at="2026-12-07")
    edition = SimpleNamespace(board=board, prices=prices, by_id={11:first, 12:second}, dynasty_by_id={}, details={})
    monkeypatch.setattr(scout_release, "load_pair", lambda paths, hashes: (edition, []))
    monkeypatch.setattr(scout_release, "APPROVED_BOARD", "f"*64)
    manifest = {"launch_date":"2026-12-08", "legacy_sha256":"e"*64, "comps_sha256":digest,
                "files":{key:"c"*64 for key in scout_release.SCOUT_FILES}}
    app = Flask(__name__, template_folder=str(Path(__file__).resolve().parents[1] / "templates"))
    second["p_regular"] = .9
    with pytest.raises(ValueError, match="must be nested"):
        scout_release.register(app, manifest, release_dir)
    assert "scout_release" not in app.blueprints
    second["p_regular"] = .5
    scout_release.register(app, manifest, release_dir)
    path.unlink()  # Serving must require no more file reads or name lookups.
    response = app.test_client().get("/scout/players/11?format=obp")
    assert response.status_code == 200
    section = BeautifulSoup(response.data, "html.parser").select_one("#scout-comps")
    assert section["data-target-season"] == "2025"
    assert [el.text for el in section.select(".comp-name")] == ["Past player 1", "Past player 2", "Past player 3"]
    assert (
        "Each label is that player's best MLB season in the six seasons after the season shown, scored with "
        "the same four Scout outcomes. It is history and plays no part in Scout grading."
    ) in " ".join(section.get_text(" ", strip=True).split())
    draft = BeautifulSoup(app.test_client().get("/scout/players/12").data, "html.parser")
    assert draft.select_one(".comp-empty").text == (
        "No playing-record comparison is made for a draft-pick grade. A comparison needs a season of "
        "150 plate appearances or batters faced at Single-A or above."
    )
    with pytest.raises(FileNotFoundError):
        scout_release.register(Flask(__name__), manifest, release_dir)
