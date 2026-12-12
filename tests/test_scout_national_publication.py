"""National comparison receipts require the complete export and an exact prospect role."""
import json
from copy import deepcopy

import pytest

from scripts.scout_national_comparisons import (
    FARM_SYSTEMS, NATIONAL_INPUTS, _fg_slots, attach_national_comparison, national_inputs,
)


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


@pytest.mark.parametrize("slots", [3, 99, 100, 107])
def test_national_publication_validates_the_two_complete_editions(tmp_path, slots):
    pipe, resolved, hitters, pitchers, fg = (tmp_path / name for name in NATIONAL_INPUTS)
    pipe.parent.mkdir()
    fg.parent.mkdir()
    day = "2026-12-11"
    players = [{"rank": i, "mlbam_id": 1000+i, "role": "hitter"} for i in range(1,101)]
    edition = {"observed_on": day, "as_of": day, "players": players}
    pipe.write_text(json.dumps(edition))
    resolved.write_text(json.dumps({"as_of": day, "players_by_mlbam": {"1001": {"pipeline_rank": 1}}}))
    teams = sorted(FARM_SYSTEMS)
    export = "PlayerId,Top 100,Pos,Org\n" + "".join(
        f"id{i},{i if i <= slots else ''},SS,{teams[i % len(teams)]}\n" for i in range(1, 108)
    )
    for path in hitters, pitchers:
        path.write_text(export)
    match = {"fg_player_id": "id2", "mlbam_id": 1001, "fg_top100": 2, "pos": "SS"}
    matches = {"1001": match}
    fg.write_text(json.dumps({"players_by_mlbam": matches}))
    assert national_inputs(tmp_path, "2026-12-10") is None
    if slots < 100:
        assert national_inputs(tmp_path, day) is None
        return
    ranks, receipts = national_inputs(tmp_path, day)
    assert ranks == {("1001", "hitter"): {"pipeline": 1, "fg_ord": 2}}
    assert set(receipts) == set(NATIONAL_INPUTS)

    match["verified_draft_org"] = True
    for stamp, eligible in [(None, False), ("bad", False), (day + "T09:00:00", False),
                            (day + "T13:00:00Z", False), ("2026-12-12T09:00:00Z", False),
                            (day + "T07:00:00-05:00", True)]:
        fg.write_text(json.dumps({"identity_as_of": stamp, "players_by_mlbam": matches}))
        dated, _ = national_inputs(tmp_path, day + "T12:00:00Z")
        assert ("fg_ord" in dated[("1001", "hitter")]) is eligible
        assert dated[("1001", "hitter")]["pipeline"] == 1
    del match["verified_draft_org"]
    matches["1002"] = dict(match, mlbam_id=1002)
    fg.write_text(json.dumps({"players_by_mlbam": matches}))
    with pytest.raises(ValueError, match="FanGraphs match"):
        national_inputs(tmp_path, day)
    players[4]["mlbam_id"] = "0015"
    pipe.write_text(json.dumps(edition))
    with pytest.raises(ValueError, match="Pipeline national edition"):
        national_inputs(tmp_path, day)
