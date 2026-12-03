from collections import OrderedDict

import pytest

from web.field_comparison import public_comparison_rows, public_field_comparison


@pytest.mark.parametrize("count", [None, 0, 1, True, 1.5, "2", -1])
def test_only_typed_multi_board_counts_can_show_a_rank_or_numeric_difference(count):
    row = {"board_count": count, "consensus_rank": 149, "divergence": 116,
           "valucast_rank": 33, "field_label": "source ~#149", "near_note": "a 116-place difference"}
    view = public_field_comparison(row)
    assert view["consensus_rank"] is None
    assert view["divergence"] is None
    assert view["near_note"] is None
    assert "149" not in view["field_label"]


def test_public_rows_preserve_membership_and_history_and_bind_the_delta_to_the_median():
    raw = [{"name": "Thin", "board_count": 1, "field_label": "1 board, ~#149", "valucast_rank": 33},
           {"name": "Broad", "board_count": 3, "consensus_rank": 85, "divergence": 52,
            "valucast_rank": 33, "call_up_date": "2026-05-01", "maturation_status": "CONFIRMED"}]
    thin, broad = public_comparison_rows(raw)
    assert [thin["name"], broad["name"]] == ["Thin", "Broad"]
    assert raw[0]["field_label"] == "1 board, ~#149"
    assert thin["field_label"] == "One qualifying outside board"
    assert broad["field_label"] == "Field median ~#85 across 3 boards"
    assert (broad["divergence"], broad["call_up_date"], broad["maturation_status"]) == (52, "2026-05-01", "CONFIRMED")
    assert public_field_comparison(dict(broad, divergence=777))["divergence"] is None
    assert public_comparison_rows([thin, broad]) == [thin, broad]


def test_legacy_label_requires_matching_numeric_coverage():
    row = {"board_count": 2, "field_label": "2 boards, consensus ~#85"}
    assert public_field_comparison(row)["consensus_rank"] == 85
    assert public_field_comparison(dict(row, board_count=None))["consensus_rank"] is None
    assert public_field_comparison(dict(row, board_count=3, consensus_rank=85))["consensus_rank"] is None
    assert public_field_comparison(dict(row, field_label="1 board, ~#149", consensus_rank=85))["consensus_rank"] is None


def test_coverage_stays_with_its_vintage_for_the_same_player():
    first = {"mlbam_id": "17", "valucast_rank": 33, "consensus_rank": 149,
             "divergence": 116, "board_count": 1, "call_up_date": "2026-05-01"}
    current = dict(first, board_count=3, consensus_rank=87, divergence=54, call_up_date="2026-06-01")
    older_auto = dict(first, seed=False)
    del older_auto["board_count"]
    assert [r["consensus_rank"] for r in public_comparison_rows([first, current, older_auto])] == [None, 87, None]


def test_retired_gaps_page_cannot_disclose_either_side(monkeypatch):
    import app as app_mod

    common = {"valucast_rank": 30, "consensus_rank": 155, "divergence": 125,
              "board_min": 144, "board_max": 166}
    payload = {"higher": [dict(common, name="Single source", board_count=1)],
               "lower": [dict(common, name="Three sources", board_count=3)]}
    monkeypatch.setattr(app_mod, "_load_artifact", lambda path: payload if path == app_mod.CONSENSUS_GAP_PATH else {})
    response = app_mod.app.test_client().get("/methodology/historical-calls/disagreements")
    assert response.status_code == 404
    body = response.get_data(as_text=True)
    for value in ("Single source", "Three sources", "#144", "#155", "#166", "+125"):
        assert value not in body


def test_receipts_png_masks_rank_and_delta_before_drawing(monkeypatch):
    import app as app_mod
    from PIL import ImageDraw

    text = []
    original = ImageDraw.ImageDraw.text

    def capture(draw, xy, value, *args, **kwargs):
        text.append(str(value))
        return original(draw, xy, value, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", capture)
    row = {"name": "Thin", "valucast_rank": 33, "consensus_rank": 149, "divergence": 116,
           "board_count": 1, "field_label": "1 board, ~#149"}
    broad = dict(row, name="Broad", board_count=2, field_label=None, consensus_rank=76, divergence=43)
    image = app_mod._receipts_share_card_png([row, broad], [row], generated_at="2026-03-01")
    rendered = " ".join(text)
    assert image.startswith(b"\x89PNG\r\n\x1a\n")
    assert "Thin" in rendered and "Broad" in rendered
    assert "#149" not in rendered and "+116" not in rendered and " 116 " not in rendered
    assert "field #76" in rendered and "+43" in rendered


@pytest.mark.parametrize("versioned_first", [False, True])
def test_receipts_png_both_urls_bypass_a_prepolicy_cache_entry(monkeypatch, versioned_first):
    import app as app_mod

    path = "/receipts/share-card.png"
    generation = "frozen-synthetic-snapshot"
    old_image = b"synthetic legacy single-source disclosure"
    cache = OrderedDict({(generation, path, ()): (old_image, {"Content-Type": "image/png"})})
    monkeypatch.setattr(app_mod, "_png_cache_generation", lambda: generation)
    monkeypatch.setattr(app_mod, "_PNG_CACHE", cache)
    monkeypatch.setattr(app_mod, "RECEIPTS_HOLD", False)
    monkeypatch.setitem(app_mod.app.config, "TESTING", False)
    rendered = []

    def context():
        rendered.append(True)
        return {"receipts": [], "misses": [], "receipts_generated_at": "2026-03-01"}

    monkeypatch.setattr(app_mod, "_build_receipts_page_context", context)
    urls = [path, f"{path}?v={app_mod._RECEIPTS_CARD_VERSION}"]
    if versioned_first:
        urls.reverse()
    client = app_mod.app.test_client()
    cold, warm = (client.get(url) for url in urls)
    assert cold.status_code == warm.status_code == 404
    assert all(old_image not in response.data for response in (cold, warm))
    assert rendered == []
    assert cache[(generation, path, ())][0] == old_image


def test_backfields_cannot_publish_a_single_source_streak_after_retirement():
    import app as app_mod

    for path in ("/backfields", "/prospects/backfields"):
        response = app_mod.app.test_client().get(path, follow_redirects=False)
        assert response.status_code == 404
        assert "Ahead of the field" not in response.get_data(as_text=True)
