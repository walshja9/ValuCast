import hashlib
from types import SimpleNamespace

import app as site


def row(mlbam_id, role):
    return SimpleNamespace(mlbam_id=mlbam_id, role=role)


def test_club_forecast_overlays_frozen_reference_and_serves_exact_role_lines(monkeypatch):
    monkeypatch.setattr(site, "store", SimpleNamespace(target_season=2027, projection_phase="preseason_full_season"))
    assert site._dynasty_vc_season() == 2027
    assert hashlib.sha256(site.DYNASTY_VC_PATH.read_bytes()).hexdigest() == (
        "3ad394d1afb7a34ca54cc21f92d2aeb7d5220645fc96f7c41d60f5d14564f2ca"
    )
    soto, = site._dynasty_vc_projections(row(665742, "hitter"))
    assert (soto.stats["PA"], soto.stats["HR"]) == (620.4, 35)
    assert [p.id for p in site._dynasty_vc_projections(row("660271", "two_way"))] == [
        "mlbam_660271_H", "mlbam_660271_P"
    ]
    assert site._dynasty_vc_projections(row(665742, "pitcher")) == []
    assert site._dynasty_vc_projections(row(None, "hitter")) == []


def test_preseason_lines_are_scoped_to_their_season_and_horizon(monkeypatch):
    for season, phase in [(2026, "preseason_full_season"), (2027, "in_season"), (2028, "preseason_full_season")]:
        monkeypatch.setattr(site, "store", SimpleNamespace(target_season=season, projection_phase=phase))
        assert site._dynasty_vc_season() is None
        assert site._dynasty_vc_projections(row(665742, "hitter")) == []
