"""Pipeline identity joins for current official exports and legacy name-only editions."""
import json
import sys

import pytest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_pipeline_consensus_snapshot as pipe  # noqa: E402


def _cand(mlbam, *, org="MIN", age=21, role="hitter"):
    return {"mlbam_id": mlbam, "org": org, "age": age, "role": role}


def _run(tmp_path, monkeypatch, players, index, graded=()):
    scout = tmp_path / "board.json"
    scout.write_text(json.dumps({"players": list(graded)}), encoding="utf-8")
    monkeypatch.setattr(pipe, "SCOUT_BOARD_PATH", scout, raising=False)
    src = tmp_path / "pipeline_top100.json"
    src.write_text(json.dumps({"players": players}), encoding="utf-8")
    monkeypatch.setattr(pipe, "SOURCE_PATH", src)
    monkeypatch.setattr(pipe, "SNAPSHOT_PATH", tmp_path / "out.json")
    monkeypatch.setattr(pipe, "_name_index", lambda: index)
    return pipe.build_pipeline_consensus_snapshot()


def test_ambiguous_name_routes_to_unmatched(tmp_path, monkeypatch):
    # Two board identities share the name; a name-only source cannot pick one.
    snap = _run(
        tmp_path, monkeypatch,
        [{"rank": 10, "name": "Carlos Sanchez"}],
        {"carlos sanchez": [_cand("800176"), _cand("801522", org="MIA")]},
    )
    assert snap["players_by_mlbam"] == {}
    assert [u["name"] for u in snap["unmatched"]] == ["Carlos Sanchez"]


def test_accented_name_does_not_silently_collide(tmp_path, monkeypatch):
    # "Luis Hernandez" normalizes across the accent; if the board holds two identities
    # under that key it stays unmatched rather than routing to either.
    snap = _run(
        tmp_path, monkeypatch,
        [{"rank": 46, "name": "Luis Hernandez"}],
        {"luis hernandez": [_cand("801346"), _cand("999999", org="SFG", age=17)]},
    )
    assert snap["players_by_mlbam"] == {}
    assert [u["name"] for u in snap["unmatched"]] == ["Luis Hernandez"]


def test_unique_name_still_matches(tmp_path, monkeypatch):
    snap = _run(
        tmp_path, monkeypatch,
        [{"rank": 1, "name": "Jesus Made"}],
        {"jesus made": [_cand("111", org="MIL", age=19)]},
    )
    assert snap["players_by_mlbam"]["111"]["pipeline_rank"] == 1
    assert snap["unmatched"] == []

def test_official_ids_recover_only_corresponding_graded_cards(tmp_path, monkeypatch):
    entries = [
        {"rank": 10, "name": "Cruz Pérez", "mlbam_id": 123456},
        {"rank": 11, "name": "Juan Perez", "mlbam_id": 123457},
        {"rank": 12, "name": "Hugo Perez", "mlbam_id": 123458},
        {"rank": 13, "name": "Paco Perez", "mlbam_id": 123459},
        {"rank": 14, "name": "Jorge Perez", "mlbam_id": 123460},
    ]
    board = [
        {"mlbam_id": 123456, "name": "Cruz Perez", "grade": 63.0, "clean_rank": 21},
        {"mlbam_id": 123457, "name": "Juan Perez", "grade": 41.0, "clean_rank": 89},
        {"mlbam_id": 123458, "name": "Hugo Perez", "grade": None, "clean_rank": None},
        {"mlbam_id": 123459, "name": "Different Player", "grade": 51.0, "clean_rank": 53},
    ]
    index = {
        "cruz perez": [_cand("123456"), _cand("987654")],
        "paco perez": [_cand("999999")],
        "jorge perez": [_cand("123460")],
    }
    snap = _run(tmp_path, monkeypatch, entries, index, board)
    assert set(snap["players_by_mlbam"]) == {"123456", "123457", "123460"}
    assert {row["name"] for row in snap["unmatched"]} == {"Hugo Perez", "Paco Perez"}


@pytest.mark.parametrize("identifier", [False, -1, 1.5, "1e3", "123abc", "0123"])
def test_invalid_official_id_never_falls_back_to_another_player(tmp_path, monkeypatch, identifier):
    snap = _run(tmp_path, monkeypatch, [{"rank": 9, "name": "Test Player", "mlbam_id": identifier}],
                {"test player": [_cand("987654")]})
    assert snap["matched_count"] == 0
    assert snap["unmatched_count"] == 1


def test_duplicate_official_id_cannot_overwrite_a_completed_snapshot(tmp_path, monkeypatch):
    out = tmp_path / "out.json"
    out.write_text("previous edition", encoding="utf-8")
    rows = [{"rank": 8, "name": "Test Player", "mlbam_id": 123456},
            {"rank": 9, "name": "Other Name", "mlbam_id": "123456"}]
    with pytest.raises(ValueError, match="uplicate.*ID"):
        _run(tmp_path, monkeypatch, rows, {"test player": [_cand("123456")]})
    assert out.read_text(encoding="utf-8") == "previous edition"


@pytest.mark.parametrize("reverse", [False, True])
def test_mixed_source_rows_cannot_share_an_official_identity(tmp_path, monkeypatch, reverse):
    rows = [{"rank": 10, "name": "José Perez", "mlbam_id": 123456},
            {"rank": 20, "name": "Jose Perez"}]
    if reverse:
        rows.reverse()
    with pytest.raises(ValueError, match="uplicate.*ID"):
        _run(tmp_path, monkeypatch, rows, {"jose perez": [_cand("123456")]})
