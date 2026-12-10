import json

import pytest

from web.scout_release import selected_manifest


def test_rollback_reads_legacy_without_opening_the_clean_bundle(tmp_path):
    control = tmp_path / "selector.json"
    control.write_text('{"active":"legacy"}')
    assert selected_manifest(control, tmp_path) is None
    control.write_text('{"active":"unexpected"}')
    with pytest.raises(ValueError, match="selector"):
        selected_manifest(control, tmp_path)


def test_activation_refuses_an_unverified_or_stale_release(tmp_path):
    control = tmp_path / "selector.json"
    manifest = {"launch_date": "2026-12-08", "release_date": "2026-12-08",
                "legacy_sha256": "ab" * 32, "files": {}}
    raw = json.dumps(manifest).encode()
    (tmp_path / "manifest.json").write_bytes(raw)
    control.write_text(json.dumps({"active": "clean"}))
    with pytest.raises(ValueError, match="legacy snapshot"):
        selected_manifest(control, tmp_path, legacy_hash="ef" * 32)
    with pytest.raises(ValueError, match="file"):
        selected_manifest(control, tmp_path, legacy_hash="ab" * 32)
    manifest["release_date"] = "2026-12-07"
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="file"):
        selected_manifest(control, tmp_path, legacy_hash="ab" * 32)
    manifest["release_date"] = "2026-12-06"
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="snapshot"):
        selected_manifest(control, tmp_path, legacy_hash="ab" * 32)
