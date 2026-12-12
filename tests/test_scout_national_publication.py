"""National comparison receipts require the complete export and an exact graded role."""
from copy import deepcopy

from scripts.scout_national_comparisons import _fg_slots, attach_national_comparison, national_inputs


def test_partial_organization_board_with_consecutive_slots_is_ineligible():
    partial = b"PlayerId,Top 100,Pos,Org\n111,1,SP,SEA\n222,2,C,SEA\n"
    assert not _fg_slots(partial)


def test_card_note_uses_only_verified_national_slots_for_this_role():
    row = {"mlbam_id": 101, "role": "pitcher", "context": {"source_ranks": {"fg_ord": 70, "pipeline": 78, "hkb": 55}}}
    sources = ({("101", "pitcher"): {"pipeline": 7}, ("101", "hitter"): {"fg_ord": 2}}, {})
    attach_national_comparison(row, sources)
    assert row["context"] == {"source_ranks": {"hkb": 55, "pipeline": 7}}

    sources[0][("101", "pitcher")]["fg_ord"] = 10
    attach_national_comparison(row, sources)
    assert row["context"]["national_baseball_lists_verified"] is True
    old_ranks = deepcopy(row["context"]["source_ranks"])
    attach_national_comparison(row, None)
    assert row["context"] == {"source_ranks": old_ranks}


def test_old_snapshot_without_national_inputs_preserves_its_own_ranks(tmp_path):
    assert national_inputs(tmp_path, "2026-08-02") is None
