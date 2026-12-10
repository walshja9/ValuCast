"""Redraft individual player share-card routes."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from werkzeug.datastructures import MultiDict

import app as app_module
from mlb.availability import availability_lookup, build_mlb_availability

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()


def _first_redraft_player_id(role: str) -> str:
    ctx = app_module._build_context(MultiDict())
    for result in ctx["results"]:
        is_pitcher = result.player.pool in app_module._PITCHER_POOLS
        if (role == "pitcher" and is_pitcher) or (role == "hitter" and not is_pitcher):
            return result.player.id
    pytest.skip(f"no valued redraft {role} available")


def _redraft_results():
    ctx = app_module._build_context(MultiDict())
    return app_module._redraft_value_players(
        app_module._valuation_players(active_store=ctx["active_store"]),
        ctx["config"],
    )


def _first_raw_out_of_scale_result():
    for result in _redraft_results():
        if result.total_value < 0 or result.total_value > 100:
            return result
    pytest.skip("no out-of-scale redraft result available")


def _first_redraft_player_id_with_dynasty_match() -> str:
    if not app_module.dd_store.is_available:
        pytest.skip("needs dynasty feed")
    identities = {
        (str(row.mlbam_id), row.role)
        for row in app_module.dd_store.get_all()
        if row.mlbam_id and row.role in {"hitter", "pitcher"}
    }
    ctx = app_module._build_context(MultiDict())
    for result in ctx["results"]:
        player = result.player
        mlbam_id = (player.metadata or {}).get("mlbam_id")
        role = "pitcher" if player.pool in app_module._PITCHER_POOLS else "hitter"
        if mlbam_id and (str(mlbam_id), role) in identities:
            return player.id
    pytest.skip("no redraft player with dynasty snapshot match")


@pytest.mark.parametrize("role,mode", [("hitter", "categories"), ("pitcher", "points")])
def test_redraft_player_card_png_renders_for_hitters_and_pitchers(client, role, mode, monkeypatch):
    from PIL import ImageDraw

    player_id = _first_redraft_player_id(role)
    args = MultiDict([("mode", mode)])
    context, _ = app_module._build_redraft_player_card_context(player_id, args)
    raw_value = context["dyn_result"].total_value
    score = app_module._redraft_scaled_value(raw_value, context["redraft_value_scale"])
    painted = {}
    paint = ImageDraw.ImageDraw.text

    def record(draw, xy, value, *args, **kwargs):
        painted[value] = draw.textbbox(xy, value, font=kwargs.get("font"))
        return paint(draw, xy, value, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record)

    response = client.get(f"/redraft/player-card/{player_id}.png", query_string=args)

    assert response.status_code == 200
    assert response.data[:8] == PNG_MAGIC
    assert "image/png" in response.content_type
    assert len(response.data) > 1000
    first_line = painted[f"Redraft score · {score:.1f}/100"]
    second_line = painted[f"Raw season value · {raw_value:.2f}"]
    assert first_line[3] < second_line[1]
    assert max(first_line[2], second_line[2]) < 1002


def test_redraft_player_card_value_is_scaled_to_zero_100():
    raw_result = _first_raw_out_of_scale_result()

    context, status = app_module._build_redraft_player_card_context(
        raw_result.player.id,
        MultiDict(),
    )
    fields = app_module._card_value_fields("redraft", context["player"], context)

    assert status == 200
    assert 0 <= fields["value"] <= 100
    assert fields["value"] != raw_result.total_value
    assert fields["raw_value"] == raw_result.total_value


def test_redraft_share_row_value_is_scaled_to_zero_100():
    raw_result = _first_raw_out_of_scale_result()
    ctx = app_module._build_context(MultiDict())

    row = app_module._RedraftShareRow(raw_result, ctx["redraft_value_scale"])

    assert 0 <= row.value <= 100


def test_dynasty_snapshot_identity_lookup_matches_mlbam_and_role():
    if not app_module.dd_store.is_available:
        pytest.skip("needs dynasty feed")
    expected = next(
        (
            row for row in app_module.dd_store.get_all()
            if row.mlbam_id and row.role in {"hitter", "pitcher"}
        ),
        None,
    )
    if expected is None:
        pytest.skip("no MLBAM-keyed dynasty snapshot rows")

    assert app_module._dynasty_snapshot_row_for(expected.mlbam_id, expected.role) is expected
    assert app_module._dynasty_snapshot_row_for("not-a-real-id", expected.role) is None


def test_artifact_context_falls_back_from_pitcher_to_starter_role_tracker(monkeypatch):
    def fake_load_artifact(path):
        if str(path).endswith("valucast_playing_time_role_tracker.json"):
            return {
                "profiles": [
                    {
                        "identity_key": "123_starter",
                        "mlbam_id": "123",
                        "pool": "starter",
                        "projected_role": "rotation_starter",
                    }
                ]
            }
        return {}

    monkeypatch.setattr(app_module, "_load_artifact", fake_load_artifact)

    context = app_module._artifact_context_for_row(
        SimpleNamespace(mlbam_id="123", role="pitcher")
    )

    assert context["role_profile"]["projected_role"] == "rotation_starter"


def test_artifact_context_hides_clamped_opportunity_judgment(monkeypatch):
    def fake_load_artifact(path):
        if str(path).endswith("valucast_playing_time_role_tracker.json"):
            return {
                "profiles": [
                    {
                        "identity_key": "701398_hitter",
                        "mlbam_id": "701398",
                        "pool": "hitter",
                        "projected_role": "bench_or_depth",
                        "projected_volume": 0.0,
                        "projected_volume_unit": "PA",
                        "role_basis": "thin projected plate appearances",
                        "role_context_status": "blocked",
                        "role_context_blockers": ["remaining_opportunity_clamped"],
                        "remaining_opportunity_clamped": True,
                        "availability_status": "active_mlb_roster",
                    }
                ]
            }
        return {}

    monkeypatch.setattr(app_module, "_load_artifact", fake_load_artifact)

    context = app_module._artifact_context_for_row(
        SimpleNamespace(mlbam_id="701398", role="hitter")
    )

    profile = context["role_profile"]
    assert profile["projected_role_label"] == "Not rated"
    assert profile["projected_volume"] is None
    assert profile["availability_status_label"] == "Active Mlb Roster"
    assert profile["role_basis"] == (
        "ROS opportunity unavailable because current playing time exceeded "
        "the projection baseline"
    )
    read = app_module._dynasty_card_read(
        SimpleNamespace(
            name="Sal Stewart",
            dna="",
            dynasty_rank=11,
            dynasty_value=73.5,
            positions=("1B",),
            stat_line=None,
            role="hitter",
        ),
        context,
    )
    assert "depth role" not in read
    assert "0 PA" not in read
    assert "active MLB roster" in read


def test_redraft_context_joins_dynasty_age_for_matched_player():
    player_id = _first_redraft_player_id_with_dynasty_match()

    context, status = app_module._build_redraft_player_card_context(player_id, MultiDict())
    fields = app_module._card_value_fields("redraft", context["player"], context)

    assert status == 200
    assert "Age " in fields["meta"]


def test_redraft_context_without_dynasty_match_does_not_crash(monkeypatch):
    player_id = _first_redraft_player_id("hitter")
    monkeypatch.setattr(
        app_module,
        "_dynasty_snapshot_row_for",
        lambda _mlbam_id, _role: None,
        raising=False,
    )

    context, status = app_module._build_redraft_player_card_context(player_id, MultiDict())
    fields = app_module._card_value_fields("redraft", context["player"], context)

    assert status == 200
    assert "Age " not in fields["meta"]


def _card_dynasty_row(value_history=()):
    return SimpleNamespace(
        name="Momentum Bat",
        team="BOS",
        positions=("SS",),
        level="MLB",
        age=25,
        dynasty_value=70.0,
        dynasty_rank=12,
        confidence={"level": "high", "range": {"low": 66, "high": 74}},
        value_by_preset={},
        dna="Card read.",
        value_history=value_history,
    )


def test_dynasty_player_card_fields_include_value_momentum():
    row = _card_dynasty_row((
        ("2026-06-12", 66.8),
        ("2026-06-28", 70.0),
    ))

    fields = app_module._card_value_fields("dynasty", row, {"statcast_groups": []})

    assert fields["momentum_label"] == "UP +3.2 OVER 16D"


def test_dynasty_player_card_fields_use_chart_history_for_momentum():
    row = _card_dynasty_row((
        ("2026-06-12", 80.0),
        ("2026-06-26", 65.0),
        ("2026-06-28", 70.0),
    ))
    row.chart_value_history = row.value_history[1:]

    fields = app_module._card_value_fields("dynasty", row, {"statcast_groups": []})

    assert fields["momentum_label"] == "UP +5.0 OVER 2D"


def test_dynasty_player_card_fields_skip_empty_value_momentum():
    fields = app_module._card_value_fields(
        "dynasty",
        _card_dynasty_row(()),
        {"statcast_groups": []},
    )

    assert fields["momentum_label"] == ""


@pytest.mark.parametrize("context,expected_value,expected_rank", [
    ({"headline_value": 55.5, "headline_rank": 7}, 55.5, 7),
    ({"headline_value": 0.0, "headline_rank": 1}, 0.0, 1),
    ({}, 70.0, 12),
])
def test_dynasty_player_card_fields_use_headline_context_with_legacy_fallback(
    context, expected_value, expected_rank,
):
    fields = app_module._card_value_fields(
        "dynasty", _card_dynasty_row(), {"statcast_groups": [], **context},
    )

    assert fields["value"] == expected_value
    assert fields["rank"] == expected_rank


def test_dynasty_player_detail_uses_selected_preset_value_and_share_link(client, monkeypatch):
    monkeypatch.setenv("VALUCAST_DYNASTY_PRESET_VALUE", "1")
    row = next((
        row for row in app_module.dd_store.get_all()
        if not row.is_prospect and row.value_for("7x7_ops") != row.dynasty_value
    ), None)
    if row is None:
        pytest.skip("no MLB dynasty row with a distinct 7x7 OPS value")

    response = client.get(
        f"/player/{row.id}?mode=dd_dynasty&preset=7x7_ops",
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    headline = html.split('<span class="headline-value">', 1)[1].split('</span>', 2)
    assert headline[1] == f"{row.value_for('7x7_ops'):.1f}"
    assert '<span class="headline-context">Dynasty</span>' not in html
    assert '<span class="headline-context">7x7 OPS' not in html
    assert f'href="/dynasty/player-card/{row.id}?preset=7x7_ops"' in html

    base_response = client.get(
        f"/player/{row.id}?mode=dd_dynasty", headers={"HX-Request": "true"},
    )
    assert base_response.status_code == 200
    base_html = base_response.get_data(as_text=True)
    base_headline = base_html.split('<span class="headline-value">', 1)[1].split('</span>', 2)
    assert base_headline[1] == f"{row.dynasty_value:.1f}"
    assert '<span class="headline-context">7x7 OPS' not in base_html
    assert f'href="/dynasty/player-card/{row.id}"' in base_html


def test_dynasty_share_preview_forwards_query_to_png_and_public_page(client, monkeypatch):
    row = SimpleNamespace(id="preset-test", name="Preset Bat", is_prospect=False)
    monkeypatch.setattr(app_module, "dd_store", SimpleNamespace(is_available=True))
    monkeypatch.setattr(app_module, "_build_dynasty_player_detail_context", lambda *_: {"row": row})

    response = client.get(f"/dynasty/player-card/{row.id}?preset=7x7_ops")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert f'/dynasty/player-card/{row.id}.png?preset=7x7_ops' in html
    assert f'/dynasty/player-card/{row.id}?preset=7x7_ops' in html


def test_redraft_player_card_fields_use_joined_dynasty_value_history():
    row = SimpleNamespace(
        id="redraft-1",
        name="Redraft Bat",
        pool=app_module.PlayerPool.HITTER,
        positions=("OF",),
        metadata={"team": "BOS"},
        stats={},
    )
    context = {
        "as_of": "2026-06-28",
        "dyn_result": SimpleNamespace(total_value=12.0),
        "overall_ranks": {"redraft-1": 7},
        "redraft_value_scale": (0.0, 20.0),
        "redraft_dynasty_row": _card_dynasty_row((
            ("2026-06-12", 66.8),
            ("2026-06-28", 70.0),
        )),
        "statcast_groups": [],
    }

    fields = app_module._card_value_fields("redraft", row, context)

    assert fields["momentum_label"] == "UP +3.2 OVER 16D"


def test_redraft_player_card_fields_skip_joined_dynasty_row_without_history():
    row = SimpleNamespace(
        id="redraft-1",
        name="Redraft Bat",
        pool=app_module.PlayerPool.HITTER,
        positions=("OF",),
        metadata={"team": "BOS"},
        stats={},
    )
    context = {
        "as_of": "2026-06-28",
        "dyn_result": SimpleNamespace(total_value=12.0),
        "overall_ranks": {"redraft-1": 7},
        "redraft_value_scale": (0.0, 20.0),
        "redraft_dynasty_row": _card_dynasty_row(()),
        "statcast_groups": [],
    }

    fields = app_module._card_value_fields("redraft", row, context)

    assert fields["momentum_label"] == ""


@pytest.mark.parametrize("role", ["hitter", "pitcher"])
def test_redraft_player_card_preview_renders_for_hitters_and_pitchers(client, role):
    player_id = _first_redraft_player_id(role)

    response = client.get(f"/redraft/player-card/{player_id}")

    assert response.status_code == 200
    assert "text/html" in response.content_type
    assert b"Redraft Value Card" in response.data
    assert f"/redraft/player-card/{player_id}.png".encode() in response.data


@pytest.mark.parametrize(
    "profile, on_board",
    [
        ({"status": "injured", "offseason_hold": True}, True),
        ({"status": "rehab", "offseason_hold": True}, True),
        ({"status": "injured"}, False),
        ({"status": "rehab"}, False),
        ({"status": "available"}, True),
    ],
)
def test_offseason_hold_stays_on_the_redraft_board(monkeypatch, profile, on_board):
    monkeypatch.setattr(app_module, "_mlb_availability_by_id", lambda: {"1": profile})
    player = SimpleNamespace(metadata={"mlbam_id": 1})

    assert app_module._is_live_redraft_projection(player) is on_board


def _transaction(transaction_id, day, text):
    return {
        "id": transaction_id, "date": day, "effectiveDate": day,
        "person": {"id": 1, "fullName": "Guy"}, "description": text,
    }


_PLACED = _transaction(1, "2026-08-01", "Club placed RHP Guy on the 60-day injured list. Elbow.")
_ACTIVATED = _transaction(2, "2026-11-02", "Club activated RHP Guy from the 60-day injured list.")


@pytest.mark.parametrize(
    "transactions, held, on_board",
    [
        # MLB's paperwork activation is the only thing the exemption covers.
        ([_PLACED, _ACTIVATED], True, True),
        # A later record is a current injury, so the normal redraft check applies.
        ([_PLACED, _ACTIVATED, _transaction(
            3, "2027-02-15", "Club placed RHP Guy on the 60-day injured list. Shoulder.")], False, False),
        ([_PLACED, _ACTIVATED, _transaction(
            3, "2027-02-15", "Club sent RHP Guy on a rehab assignment to Iowa.")], False, False),
        # No activation means no hold: an old status stays under the normal check.
        ([_PLACED], False, False),
        # Hitters are not held, and their activation is accepted.
        ([_transaction(1, "2026-08-01", "Club placed 1B Guy on the 60-day injured list. Knee."),
          _transaction(2, "2026-11-02", "Club activated 1B Guy from the 60-day injured list.")], False, True),
    ],
)
def test_redraft_exemption_covers_only_the_administrative_hold(monkeypatch, transactions, held, on_board):
    payload = build_mlb_availability(
        [{"metadata": {"mlbam_id": "1"}}],
        generated_at="2027-02-20",
        season=2026,
        transactions=transactions,
        schedule_fetcher=lambda season: [
            {"date": "2026-09-27", "games": [{"status": {"detailedState": "Final"}}]},
        ] if season == 2026 else [],
        game_log_fetcher=lambda *_: [],
    )
    availability = availability_lookup(payload)
    monkeypatch.setattr(app_module, "_mlb_availability_by_id", lambda: availability)

    assert (availability["1"].get("offseason_hold") is True) is held
    assert app_module._is_live_redraft_projection(
        SimpleNamespace(metadata={"mlbam_id": 1})) is on_board


def test_held_player_keeps_another_exclusion(monkeypatch):
    monkeypatch.setattr(app_module, "_mlb_availability_by_id", lambda: {
        "1": {"status": "injured", "offseason_hold": True},
    })
    monkeypatch.setattr(app_module, "_ineligible_mlbam_ids", lambda: frozenset({"1"}))
    monkeypatch.setattr(app_module, "filter_by_playing_time", lambda players, **_: players)
    player = SimpleNamespace(id="1", metadata={"mlbam_id": 1})

    assert app_module._valuation_players(active_store=SimpleNamespace(get_all=lambda: [player])) == []


def test_offseason_hold_shows_on_redraft_row_and_detail(client, monkeypatch):
    player = app_module.store.get_by_id(_first_redraft_player_id("pitcher"))
    note = "End-of-season injury status held."
    monkeypatch.setattr(app_module, "_mlb_availability_by_id", lambda: {
        str(player.metadata["mlbam_id"]): {
            "status": "injured", "offseason_hold": True, "hold_note": note,
        },
    })
    headers = {"HX-Request": "true"}

    detail = client.get(f"/player/{player.id}", headers=headers).get_data(as_text=True)
    table = client.get("/rankings", query_string={"search": player.name},
                       headers=headers).get_data(as_text=True)

    assert note in detail
    assert "no injury discount to this redraft value" in detail
    assert "Injury hold" in table


@pytest.mark.parametrize("player_type", ["mlb", "prospect"])
@pytest.mark.parametrize("held", [True, False])
def test_offseason_hold_shows_on_dynasty_row(monkeypatch, player_type, held):
    from web.dynasty_models import DynastyRankingRow

    note = "End-of-season injury status held."
    row = DynastyRankingRow(
        id="offseason-test", name="Held Pitcher", player_type=player_type,
        positions=("SP",), team="TST", age=27, dynasty_rank=1,
        dynasty_value=50.0, status="active", mlbam_id="1", metadata={},
    )
    monkeypatch.setattr(app_module, "_mlb_availability_by_id", lambda: {
        "1": {"status": "injured", "offseason_hold": held, "hold_note": note},
    })

    with app_module.app.test_request_context("/rankings?mode=dd_dynasty"):
        table = app_module.render_template(
            "partials/rankings_table_dynasty.html", mode="dd_dynasty",
            dd_rows=[row], tiers={}, dynasty_dollars={}, dyn_z_map={},
            dd_schema_version="1.0", custom_cats_active=False,
        )

    assert ("Injury hold" in table) is held
    assert (f'title="{note}"' in table) is held


def test_offseason_hold_note_resolves_dynasty_and_redraft_ids(monkeypatch):
    note = "End-of-season injury status held."
    monkeypatch.setattr(app_module, "_mlb_availability_by_id", lambda: {
        "1": {"offseason_hold": True, "hold_note": note},
    })

    assert app_module._offseason_hold_note(SimpleNamespace(mlbam_id=1)) == note
    assert app_module._offseason_hold_note(SimpleNamespace(metadata={"mlbam_id": 1})) == note


@pytest.mark.parametrize(
    "player_type,held,note_count,discount_sentence",
    [
        pytest.param("mlb", True, 1, True, id="held-mlb"),
        pytest.param("mlb", False, 0, False, id="non-held-mlb"),
        pytest.param("prospect", True, 1, False, id="held-prospect-no-duplicate"),
    ],
)
def test_offseason_hold_on_dynasty_card(client, monkeypatch, player_type, held, note_count, discount_sentence):
    from web.dynasty_models import DynastyRankingRow

    note = "End-of-season injury status held."
    # Published MLB rows carry no components, so the card cannot read a discount from the row.
    row = DynastyRankingRow(
        id="offseason-test", name="Held Pitcher", player_type=player_type,
        positions=("SP",), team="TST", age=27, dynasty_rank=1,
        dynasty_value=50.0, status="active", mlbam_id="1",
        metadata={"components": {
            "availability_risk_discount": 0.12,
            "availability": {"status": "injured", "note": note},
        }} if player_type == "prospect" else {},
    )
    monkeypatch.setattr(app_module, "dd_store", SimpleNamespace(is_available=True))
    monkeypatch.setattr(app_module, "_build_dynasty_context", lambda *_, **kwargs: {
        "mode": "dd_dynasty", "dd_rows": [row], "dynasty_dollars": {}, "tiers": {},
    })
    monkeypatch.setattr(app_module, "_build_dynasty_player_detail_context", lambda *_, **kwargs: {
        "row": row, "active_preset": None, "headline_value": row.dynasty_value,
    })
    monkeypatch.setattr(app_module, "_mlb_availability_by_id", lambda: {
        "1": {"status": "injured", "offseason_hold": held, "hold_note": note},
    })

    response = client.get(f"/player/{row.id}?mode=dd_dynasty", headers={"HX-Request": "true"})

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert html.count(note) == note_count
    assert (f"{note} This dynasty value includes an injury discount." in html) is discount_sentence
    assert '<h4>Opportunity ' not in html


def test_redraft_player_detail_share_link_carries_query_string(client):
    player_id = _first_redraft_player_id("hitter")
    query = "mode=categories&cats=R,HR&pcats=K,ERA&source=steamer"

    response = client.get(
        f"/player/{player_id}?{query}",
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'class="player-share-link"' in html
    assert (
        f'href="/redraft/player-card/{player_id}?'
        "mode=categories&amp;cats=R,HR&amp;pcats=K,ERA&amp;source=steamer"
        '"'
    ) in html


@pytest.mark.skipif(not app_module.dd_store.is_available, reason="needs dynasty feed")
def test_dynasty_player_card_still_renders_after_shared_renderer_refactor(client):
    response = client.get("/dynasty/player-card/vc_mlb_687462_hitter.png")

    assert response.status_code == 200
    assert response.data[:8] == PNG_MAGIC
    assert "image/png" in response.content_type
    assert len(response.data) > 1000


def test_dynasty_share_paints_eight_bubbles_seven_stats_and_one_sentence(monkeypatch):
    from io import BytesIO
    from PIL import Image, ImageColor, ImageDraw

    row = _card_dynasty_row()
    row.positions = ("DH", "SP")
    row.is_prospect = False
    row.dna = "Contact quality drives the projection. Other context follows."
    cats = app_module.BOARD_HITTER_CATS
    config = app_module.build_config(cats=list(cats), pcats=["ERA"])
    context = {
        "dyn_categories": config.categories,
        "dyn_result": SimpleNamespace(
            raw_values=dict(zip(cats, [91, 42, 100, 5, .280, .906, 120])),
            z_scores={"HR": 5., "SO": -4.},
        ),
        "statcast_groups": [{"label": "Batting", "metrics": [
            {"label": f"Metric {i}", "pct": i * 10, "display": f"Raw {i}"}
            for i in range(9)
        ]}],
    }
    rendered = []
    paint = ImageDraw.ImageDraw.text

    def record(draw, xy, value, *args, **kwargs):
        rendered.append(value)
        return paint(draw, xy, value, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record)
    png = app_module._player_value_card_png(row, context, "dynasty")
    assert rendered.count("ValuCast") == 1
    with Image.open(BytesIO(png)) as img:
        assert img.size == (1080, 1350)
        assert img.getpixel((0, 0)) == ImageColor.getrgb(app_module.team_info("BOS")["color"])
        assert img.getpixel((0, 40)) == app_module._GRAPHIC_PALETTE["bg"]
    assert [value for value in rendered if value.startswith("Metric ")] == [f"Metric {i}" for i in range(8)]
    assert [value for value in rendered if value in cats] == list(cats)
    assert ".906" in rendered and "ERA" not in rendered
    assert "Contact quality drives the projection." in rendered
    assert not any("Other context" in value for value in rendered)


def test_redraft_player_card_shows_every_category_not_just_top_four(client):
    """A league format with more than 4 hitting categories must render all of
    them (wrapped across rows), not silently drop everything past the 4th."""
    from io import BytesIO

    from PIL import Image

    player_id = _first_redraft_player_id("hitter")
    base = client.get(f"/redraft/player-card/{player_id}.png?cats=R,HR&pcats=K")
    many = client.get(
        f"/redraft/player-card/{player_id}.png?cats=R,HR,RBI,SB,AVG,OPS,TB&pcats=K"
    )

    assert base.status_code == 200 and many.status_code == 200
    base_h = Image.open(BytesIO(base.data)).height
    many_h = Image.open(BytesIO(many.data)).height
    # 7 categories need 2 rows (4-per-row); the card must grow to fit the 2nd row
    # rather than clipping categories 5-7.
    assert many_h > base_h


@pytest.mark.parametrize("role,primary", [("hitter", "SS"), ("pitcher", "SP"), ("no-sample", "C")])
def test_dynasty_png_fills_missing_mlb_panels_from_prospect_card(monkeypatch, role, primary):
    from io import BytesIO
    from itertools import groupby
    from PIL import Image, ImageChops, ImageDraw

    row = _card_dynasty_row()
    row.name = "Example Prospect"
    row.is_prospect = True
    row.positions = (primary,)
    row.card_level_label = "AA & A+"
    row.age = 18
    row.eta_display = "~1–2 yr"
    row.prospect_score = 75.9
    row.why_rank_chips = [{"label": "Mixed bat" if role == "hitter" else "Sample adjusted"}]
    context = {
        "card_position_rank": 8, "profile_stat_context": {"prospect_model_rank": 1},
        "identity": "He worked through two levels. The walks held up. The sample grew. Later detail.",
    }
    if role == "hitter":
        context["plate_discipline"] = [{
            "level": "AA", "pitches": 401, "metrics": [
                dict(label="Chase%", pct=99, display="21.0%", estimated=True, sample="21/100 out-of-zone pitches"),
                dict(label="Swing%", pct=90, display="40.0%", positional=True),
                dict(label="Zone%", pct=None, display="44.2%"),
            ],
        }]
    if role == "pitcher":
        context["profile_bars"] = [dict(key="k_per_9", label="K/9", value=10.75, percentile=82)]
        context["profile_pool_label"] = "MiLB pitcher pool"
    monkeypatch.setattr(app_module, "dd_store", SimpleNamespace(generated_at=None))
    monkeypatch.setattr(app_module, "_prospect_publication_status", lambda: "preliminary")
    labels = []
    paint = ImageDraw.ImageDraw.text

    def record(draw, xy, value, *args, **kwargs):
        labels.append(value)
        return paint(draw, xy, value, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record)
    png = app_module._player_value_card_png(row, context, "dynasty")
    with Image.open(BytesIO(png)) as img:
        background = Image.new("RGB", img.size, app_module._GRAPHIC_PALETTE["bg"])
        _, occupied = ImageChops.difference(img, background).getprojection()
        assert max(len(list(run)) for ink, run in groupby(occupied) if not ink) <= 120
    text = " ".join(labels)
    for expected in ["Age 18", "AA & A+", "ETA ~1–2 yr", "Scouting rank #1", "Scouting score 75.9",
                     row.why_rank_chips[0]["label"], f"{primary}8", "The sample grew."]:
        assert expected in text
    assert "Later detail." not in text
    if role == "hitter":
        assert {"Plate discipline · AA cohort · 401 pitches", "21.0% est.", "99", "21/100 out-of-zone pitches",
                "Swing%", "90", "Zone%", "Not ranked"} <= set(labels)
    if role == "pitcher":
        assert {"Skills · MiLB pitcher pool", "K/9", "82", "10.75"} <= set(labels)


def test_dense_dynasty_png_keeps_category_tiles_clear_of_footer(monkeypatch):
    from PIL import ImageDraw

    row = _card_dynasty_row()
    row.is_prospect = False
    row.positions = ("SP",)
    row.dna = " ".join(["His command holds up through longer outings"] * 10) + "."
    context = {
        "dyn_result": SimpleNamespace(raw_values={"K": 120}, z_scores={"K": 2.5}),
        "dyn_categories": app_module.build_config(pcats=["K"]).categories,
        "statcast_groups": [{"metrics": [dict(label=f"Pitch {i}", pct=80) for i in range(8)]}],
    }
    boxes, rules = [], []
    rect, line = ImageDraw.ImageDraw.rounded_rectangle, ImageDraw.ImageDraw.line

    def record_rect(draw, xy, *args, **kwargs):
        boxes.append(xy)
        return rect(draw, xy, *args, **kwargs)

    def record_rule(draw, xy, *args, **kwargs):
        rules.append(xy)
        return line(draw, xy, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "rounded_rectangle", record_rect)
    monkeypatch.setattr(ImageDraw.ImageDraw, "line", record_rule)
    app_module._player_value_card_png(row, context, "dynasty")
    tile_bottom = next(box[3] for box in boxes if box[0] == 54 and box[2] == 185)
    footer = next(rule[1] for rule in rules if rule[0] == 54 and rule[2] == 1026)
    assert 24 <= footer - tile_bottom <= 120
