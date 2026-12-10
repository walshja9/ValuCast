"""On-demand positional prospect share cards."""
import pytest
from types import SimpleNamespace

import app as app_module


@pytest.fixture
def client():
    return app_module.app.test_client()


@pytest.mark.skipif(not app_module.dd_store.is_available, reason="needs prospect feed")
@pytest.mark.parametrize("pos", ["c", "1b", "2b", "3b", "ss", "of", "p"])
def test_each_position_renders_png(client, pos):
    resp = client.get(f"/share/prospects/{pos}.png")
    assert resp.status_code == 200
    assert resp.headers["Content-Type"] == "image/png"
    assert len(resp.data) > 1000  # a real image, not an error page


def test_unknown_position_404s(client):
    assert client.get("/share/prospects/dh.png").status_code == 404


def test_position_share_displays_rankings_date_without_retired_tagline(monkeypatch):
    from unittest.mock import patch

    monkeypatch.setattr(app_module, "dd_store", SimpleNamespace(generated_at="2026-12-08"))
    with patch.object(app_module, "_graphic_header", wraps=app_module._graphic_header) as draw_header:
        app_module._positional_share_card_png([], position="ss", limit=10)
    assert draw_header.call_args.kwargs["subtitle"] == "Prospect rankings · DECEMBER 8, 2026"
    assert "Ahead of the Curve" not in draw_header.call_args.kwargs.values()


def test_active_position_order_uses_scout_ranks_and_omits_unranked(monkeypatch):
    def pitcher(scout_rank, fantasy_rank):
        return SimpleNamespace(role="pitcher", scouting_rank=scout_rank, prospect_rank=fantasy_rank)

    first, second, unranked = pitcher(5, 80), pitcher(30, 2), pitcher(None, 1)
    monkeypatch.setattr(app_module, "SCOUT_MANIFEST", {"release_date": "2026-12-09"})
    monkeypatch.setattr(app_module.dd_store, "filter", lambda **kwargs: [unranked, second, first])
    assert app_module._positional_prospect_rows("p", 10) == [first, second]


@pytest.mark.skipif(not app_module.dd_store.is_available, reason="needs prospect feed")
def test_limit_is_clamped_and_role_filtered():
    # n is clamped to <= 25, and pitcher pool only returns pitchers.
    rows = app_module._positional_prospect_rows("p", 25)
    assert 0 < len(rows) <= 25
    assert all(getattr(r, "role", None) == "pitcher" for r in rows)
    ss = app_module._positional_prospect_rows("ss", 20)
    assert all("SS" in (r.positions or ()) for r in ss)
