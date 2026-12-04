import json

import pytest

from prospects import rank_v1 as rank
from scripts.run_daily_public_build import BUILD_STEPS


def test_daily_release_uses_the_committed_rank_on_every_attempt(tmp_path, monkeypatch):
    assert ("scripts/build_prospect_rank_v1.py", "--signed-hitters-2026") in BUILD_STEPS
    prior = {"status": "candidate_ready", "board": [{"mlbam_id": 100}]}
    source = tmp_path / "inputs.json"
    source.write_text("{}")
    artifact = tmp_path / "rank.json"
    roster = tmp_path / "roster.json"
    roster.write_text('{"players":[]}')
    monkeypatch.setattr(rank, "SIGNED_HITTERS_2026", roster)
    monkeypatch.setattr(rank, "load_milb_history_index", lambda: {})

    def read_commit(command):
        assert command == ["git", "-C", str(rank.ROOT), "show", "HEAD:data/models/valucast_prospect_rank_v1.json"]
        return json.dumps(prior).encode()

    def build(*args, **options):
        assert options["previous_rank"] == prior and options["slot_pool_roster"] == {"players": []}
        assert options["slot_start"] and options["slot_start_class"] == 2026
        return {"status": "candidate_ready", "rank_version": "test", "candidate_count": 1, "ranked_count": 1,
                "board": [{"mlbam_id": 200}], "generated_at": "2026-12-04T12:00:00Z",
                "validation": {"coverage_rate": 1}, "promotion": {"live_consumer": False}}

    monkeypatch.setattr(rank.subprocess, "check_output", read_commit)
    monkeypatch.setattr(rank, "build_prospect_rank_v1", build)
    options = dict(prospect_universe_path=source, dynasty_layer_path=source, prospect_model_path=source,
                   input_contract_path=source, investment_evidence_path=None, availability_path=None,
                   mlb_roster_status_path=None, artifact_path=artifact, archive_dir=tmp_path/"dated",
                   signed_hitters_2026=True)
    first = rank.run_prospect_rank_v1(**options)
    second = rank.run_prospect_rank_v1(**options)
    assert first["archive_changed"] and not second["archive_changed"]
    qualified = artifact.read_bytes()
    monkeypatch.setattr(rank, "build_prospect_rank_v1", lambda *a, **kw: {"status": "blocked", "validation": {"blockers": ["failed handoff"]}})
    with pytest.raises(ValueError, match="failed handoff"):
        rank.run_prospect_rank_v1(**options)
    assert artifact.read_bytes() == qualified
    with pytest.raises(ValueError, match="cannot be combined"):
        rank.run_prospect_rank_v1(previous_rank_path=source, **options)
