from types import SimpleNamespace

import pytest
from flask import render_template

import app as app_module
from scraper import season
from web.dynasty_models import DynastyRankingRow


NOTE = "In-house line: 2026 season; not a 2027 comparison."


@pytest.fixture(autouse=True)
def preseason(monkeypatch):
    monkeypatch.setattr(season, "TARGET_SEASON", 2027)


def test_template_context_has_both_in_house_and_target_seasons():
    with app_module.app.test_request_context("/"):
        context = app_module._snapshot_staleness()
    assert context["hp_season_context"] == {
        "in_house_season": 2026,
        "target_season": 2027,
        "season_note": NOTE,
    }


def test_methodology_labels_the_in_house_season():
    with app_module.app.test_client() as client:
        html = client.get("/methodology").get_data(as_text=True)
        assert "The latest H+P run available to the Redraft engine covers 2026." in html
        assert "Steamer sets Redraft ranks and prices for 2027." in html
        assert "Choose <strong>Both</strong> on a player card" in html
        for path in ("/role-watch", "/scouting", "/intelligence"):
            assert client.get(path, follow_redirects=False).status_code == 404


@pytest.mark.parametrize("player_type", ["mlb", "prospect"])
def test_dynasty_card_opportunity_labels_the_in_house_season(player_type):
    row = DynastyRankingRow(
        id="season-label-fixture", name="Season Label Fixture",
        player_type=player_type, positions=("SP",), team="TST", age=27,
        dynasty_rank=1, dynasty_value=50.0, status="active", mlbam_id="999999",
        level="MLB" if player_type == "mlb" else "AAA",
    )
    with app_module.app.test_request_context("/player/season-label-fixture"):
        body = render_template(
            "partials/player_detail_dynasty.html", row=row,
            role_profile={"projected_role_label": "Rotation Starter", "projected_volume": None},
        )
    assert NOTE in body


def test_dynasty_graphic_read_labels_in_house_opportunity():
    row = SimpleNamespace(
        name="Season Label Fixture", dna="", positions=("SP",),
        dynasty_rank=1, dynasty_value=50.0,
    )
    read = app_module._dynasty_card_read(row, {
        "role_profile": {"projected_role": "rotation_starter", "season_note": NOTE},
    })
    assert read.startswith(NOTE)


def test_card_role_context_stamps_older_tracker_artifacts(monkeypatch):
    row = SimpleNamespace(mlbam_id="999999", role="pitcher")
    profile = {"mlbam_id": "999999", "identity_key": "999999_pitcher"}
    monkeypatch.setattr(app_module, "_ahead_of_consensus_for_key", lambda key: None)
    monkeypatch.setattr(app_module, "_consensus_gap_for_key", lambda key: None)
    monkeypatch.setattr(
        app_module, "_load_artifact",
        lambda path: {"profiles": [profile]} if path.name == "valucast_playing_time_role_tracker.json" else None,
    )
    context = app_module._artifact_context_for_row(row)
    assert context["role_profile"]["season_note"] == NOTE
    assert "season_note" not in profile


def test_soto_opportunity_uses_the_workload_displayed_on_his_card(monkeypatch):
    from bs4 import BeautifulSoup
    steamer = _projection("665742", "hitter", {"PA": 625.663})
    vc = _projection("665742", "hitter", {"PA": 512.5})
    old_role = {"projected_role": "bench_or_depth", "projected_volume": 146.8, "in_house_season": 2026}
    monkeypatch.setattr(app_module, "_dynasty_vc_season", lambda: 2027)
    monkeypatch.setattr(app_module, "_dynasty_vc_projections", lambda _: [vc])
    monkeypatch.setattr(app_module, "find_outlook_projections", lambda *_: [steamer])
    monkeypatch.setattr(app_module, "find_season_outlook", lambda *_: (steamer.stats, None, None))
    monkeypatch.setattr(app_module, "find_season_outlook_split", lambda *_: app_module.split_outlook([steamer]))
    monkeypatch.setattr(app_module, "_artifact_context_for_row", lambda _: {"role_profile": old_role})
    monkeypatch.setattr(app_module.store, "_projection_phase", "preseason_full_season")
    monkeypatch.setattr(app_module.store, "_target_season", 2027)
    with app_module.app.test_client() as client:
        response = client.get('/player/vc_mlb_665742_hitter?mode=dd_dynasty', headers={'HX-Request': 'true'})
    assert response.status_code == 200
    card = BeautifulSoup(response.data, 'html.parser')
    opportunity = next(h.parent for h in card.select('h4') if h.get_text(strip=True).startswith('Opportunity'))
    assert card.select_one('.forecast-pair')['data-projection-source'] == 'steamer'
    assert card.select_one('tr[data-feed="steamer"] td[data-stat="PA"]').get_text(strip=True) == '625.7'
    assert card.select_one('tr[data-feed="valucast"] td[data-stat="PA"]').get_text(strip=True) == '512.5'
    text = opportunity.get_text(' ', strip=True)
    assert '625.7 PA' in text and 'Regular' in text and '2027 Steamer' in text
    assert '512.5 PA' not in text
    assert '147 PA' not in text and 'Bench Or Depth' not in text


def _projection(mlbam, pool, stats):
    from league_values.models import PlayerProjection

    return PlayerProjection.from_dict({
        "id": "fixture", "name": "Fixture", "pool": pool, "stats": stats,
        "metadata": {"mlbam_id": mlbam},
    })


@pytest.mark.parametrize(("role", "pool", "stats", "label", "unit"), [
    ("pitcher", "starter", {"IP": 172.3, "GS": 28}, "Rotation Workhorse", "IP"),
    ("pitcher", "reliever", {"IP": 65, "GS": 0, "SV": 29, "HLD": 4}, "Leverage Reliever", "IP"),
    ("pitcher", "pitcher", {"IP": 80}, None, "IP"),
    ("hitter", "hitter", {"PA": 625.663}, "Everyday Regular", "PA"),
])
def test_full_season_opportunity_uses_role_specific_workload(role, pool, stats, label, unit):
    row = SimpleNamespace(mlbam_id=123, role=role)
    tracker = {"projected_role": "bench_or_depth", "availability_status": "available"}
    result = app_module._card_opportunity(
        row, [_projection("123", pool, stats)], tracker, target=2027, full_season=True,
    )
    assert result["workloads"][0]["projected_role_label"] == label
    assert result["workloads"][0]["projected_volume"] == stats[unit]
    assert result["availability_status"] == "available"


def test_card_opportunity_omits_mismatched_or_missing_workload_and_keeps_valid_ros():
    row = SimpleNamespace(mlbam_id=1, role="hitter")
    tracker = {
        "projected_role": "bench_or_depth", "projected_role_label": "Bench Or Depth",
        "projected_volume": 147, "projected_volume_unit": "PA", "in_house_season": 2026,
        "availability_status": "available",
    }
    complete = _projection("1", "hitter", {"PA": 610})
    rejected = [
        [], [_projection("2", "hitter", {"PA": 610})], [_projection("1", "hitter", {})],
        [_projection("1", "hitter", {"PA": -1})], [_projection("1", "starter", {"IP": 130})],
        [complete, complete],
    ]
    for matches in rejected:
        profile = app_module._card_opportunity(row, matches, tracker, target=2027, full_season=True)
        assert not profile["workloads"] and not profile.get("projected_role")
        assert profile.get("projected_volume") is None and profile["availability_status"] == "available"
    current_ros = app_module._card_opportunity(row, [], tracker, target=2026, full_season=False)
    assert current_ros["projected_volume"] == 147 and "remaining" in current_ros["season_note"].lower()
    stale_ros = app_module._card_opportunity(row, [], tracker, target=2027, full_season=False)
    assert not stale_ros.get("projected_role")


def test_two_way_opportunity_preserves_both_workloads_and_shares_the_same_source():
    row = SimpleNamespace(name="Two Way", mlbam_id=1, role="two_way", dna="", positions=("DH", "SP"))
    matches = [_projection("1", "hitter", {"PA": 620}), _projection("1", "starter", {"IP": 110, "GS": 18})]
    profile = app_module._card_opportunity(row, matches, None, target=2027, full_season=True)
    assert [(line["side"], line["projected_volume"]) for line in profile["workloads"]] == [("hitter", 620), ("pitcher", 110)]
    read = app_module._dynasty_card_read(row, {"role_profile": profile})
    assert "620 PA" in read and "110.0 IP" in read and "2027 Steamer" in read
    assert app_module._card_opportunity(
        SimpleNamespace(is_prospect=True, mlbam_id=1, role="hitter"), matches, None,
        target=2027, full_season=True,
    ) is None
