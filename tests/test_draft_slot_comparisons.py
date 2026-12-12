"""The optional draft-slot org must corroborate existing external-list match rules."""
import csv
import json

import pytest

from prospects.slot_start import SLOT_START_HITTER_V1, SLOT_START_VERSION
from scripts import build_fangraphs_fv_snapshot as fg
from scripts import build_hkb_consensus_snapshot as hkb
from scripts import draft_slot_comparisons as identity


CAPTURE = "2026-12-10T19:00:00Z"


def slot():
    return dict(mlbam_id=123, name="Example Hitter", role="hitter", age=21, rank=8,
                score_source="draft_slot_only", components={"slot_start": {
                    "version": SLOT_START_VERSION, "source": "mlb_rule4_draft", "slot_only": True,
                    "signed": True, "pick": 1, "draft_year": 2026, "draft_team_id": 145,
                    "draft_team": "Chicago", "weight": 1, "start_rank": SLOT_START_HITTER_V1[0],
                    "target_rank": SLOT_START_HITTER_V1[0], "final_rank": 8,
                }})


def setup_sources(tmp_path, monkeypatch, rows, org="CHW", stamp="2026-12-10T18:30:00Z", position="SS",
                  age=21, fg_id="test-id", source_org="CHW"):
    def file(name, contents):
        path = tmp_path / name
        path.write_text(json.dumps(contents), encoding="utf8")
        return path

    def source(name, values):
        path = tmp_path / name
        with path.open("w", encoding="utf8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(values))
            writer.writeheader()
            writer.writerow(values)
        return path

    board = file("rank.json", {"board": rows})
    cache = {"orgs": {"123": "CHW"}, "scout_orgs": {"fetched_at": stamp, "orgs": {"123": org}}}
    monkeypatch.setattr(identity, "SCOUT_ORG_PATH", file("org.json", cache))
    monkeypatch.setattr(hkb, "RANK_V1_PATH", board)
    monkeypatch.setattr(hkb, "UNIVERSE_PATH", file("universe.json", {}))
    monkeypatch.setattr(hkb, "SNAPSHOT_PATH", tmp_path / "receipt.json")
    monkeypatch.setattr(hkb, "SOURCE_CSV", source("hkb.csv", dict(Rank=98, Name="Example Hitter",
                                                              Team=source_org, Age=age, Positions=position)))
    monkeypatch.setattr(fg, "RANK_PATH", board)
    monkeypatch.setattr(fg, "ROS_PATH", file("ros.json", []))
    fg_source = source("fg.csv", {"PlayerId": fg_id, "Name": "Example Hitter", "Pos": position,
                                  "Org": source_org, "Top 100": 99})
    monkeypatch.setattr(fg, "HIT_CSV", fg_source)
    monkeypatch.setattr(fg, "PIT_CSV", fg_source)


@pytest.mark.parametrize(("updates", "options", "expected"), [
    ({}, {}, (True, True)),
    ({}, {"stamp": "2026-12-09T23:59:00Z"}, (False, False)),
    ({}, {"stamp": "2026-12-10T19:01:00Z"}, (False, False)),
    ({}, {"stamp": "2026-12-10"}, (False, False)),
    ({}, {"org": "FA"}, (False, False)),
    ({}, {"source_org": "COL"}, (False, False)),
    ({}, {"position": "SP"}, (False, False)),
    ({}, {"fg_id": ""}, (True, False)),
    ({}, {"age": 27}, (False, True)),
    ({"mlb_team": "COL"}, {}, (False, False)),
    ({"role": "pitcher"}, {}, (False, False)),
    ({"components": {}}, {}, (False, False)),
])
def test_matching_uses_verified_org_only_on_qualified_slot_hitters(tmp_path, monkeypatch, updates, options, expected):
    setup_sources(tmp_path, monkeypatch, [{**slot(), **updates}], **options)
    h = hkb.build_hkb_snapshot(identity_as_of=CAPTURE)["players_by_mlbam"]
    snapshot = fg.build_snapshot(identity_as_of=CAPTURE)
    assert snapshot["identity_as_of"] == CAPTURE
    f = snapshot["players_by_mlbam"]
    if expected[1]:
        assert f["123"]["verified_draft_org"] is True
    assert ("123" in h, "123" in f) == expected


def test_collisions_still_require_unique_matching_identity(tmp_path, monkeypatch):
    setup_sources(tmp_path, monkeypatch, [slot(), {**slot(), "mlbam_id": 124, "mlb_team": "CHW"}])
    assert not hkb.build_hkb_snapshot(identity_as_of=CAPTURE)["players_by_mlbam"]
    assert not fg.build_snapshot(identity_as_of=CAPTURE)["players_by_mlbam"]


def test_bad_receipt_and_duplicate_id_never_unlock_draft_org(tmp_path, monkeypatch):
    row = slot()
    setup_sources(tmp_path, monkeypatch, [row])
    assert not identity.verified_draft_orgs([row, row], CAPTURE)
    identity.SCOUT_ORG_PATH.write_text('{"orgs":{"123":"CHW"}}', encoding="utf8")
    assert not identity.verified_draft_orgs([row], CAPTURE)
    identity.SCOUT_ORG_PATH.write_text("{", encoding="utf8")
    assert not identity.verified_draft_orgs([row], CAPTURE)

def test_board_org_cannot_be_borrowed_by_a_different_universe_name(tmp_path, monkeypatch):
    row = {**slot(), "name": "Original Name"}
    setup_sources(tmp_path, monkeypatch, [row])
    hkb.UNIVERSE_PATH.write_text(json.dumps({"players": [{**slot(), "name": "Example Hitter"}]}), encoding="utf8")
    assert not hkb.build_hkb_snapshot(identity_as_of=CAPTURE)["players_by_mlbam"]

@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("direct", [False, True])
def test_fangraphs_rescued_source_ids_cannot_replace_a_direct_id_or_each_other(tmp_path, monkeypatch, reverse, direct):
    setup_sources(tmp_path, monkeypatch, [slot()])
    rows = [{"PlayerId": pid, "Name":"Example Hitter", "Pos":"SS", "Org":"CHW", "Top 100": rank}
            for pid,rank in (("first", "12"), ("other", "99"))]
    monkeypatch.setattr(fg, "_load_csv", lambda path: rows[::-1] if reverse else rows)
    monkeypatch.setattr(fg, "_load_crosswalk", lambda: {"first": "123"} if direct else {})
    result = fg.build_snapshot(identity_as_of=CAPTURE)
    if direct:
        assert result["players_by_mlbam"]["123"]["fg_top100"] == 12
    else:
        assert not result["players_by_mlbam"]
    assert {r["fg_player_id"] for r in result["unmatched"]} == ({"other"} if direct else {"first","other"})


@pytest.mark.parametrize("reverse", [False, True])
def test_hkb_repeated_rescued_rows_do_not_select_an_ordinal(tmp_path, monkeypatch, reverse):
    setup_sources(tmp_path, monkeypatch, [slot()])
    with hkb.SOURCE_CSV.open(encoding="utf8") as handle:
        items = list(csv.DictReader(handle))
    items.append({**items[0], "Rank": 49})
    with hkb.SOURCE_CSV.open("w", newline="", encoding="utf8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(items[0]))
        writer.writeheader()
        writer.writerows(items[::-1] if reverse else items)
    result = hkb.build_hkb_snapshot(identity_as_of=CAPTURE)
    assert not result["players_by_mlbam"]
    assert result["unmatched_count"] == 2
    assert result["generated_at"] != CAPTURE


def test_only_verified_same_day_draft_comparisons_reach_publication(tmp_path, monkeypatch):
    setup_sources(tmp_path, monkeypatch, [slot()])
    directory = tmp_path / "hkb"
    directory.mkdir()
    path = directory / "hkb_consensus_snapshot.json"
    monkeypatch.setattr(hkb, "SNAPSHOT_PATH", path)
    assert identity.draft_comparisons(tmp_path, CAPTURE) == ({}, None)
    payload = hkb.build_hkb_snapshot(identity_as_of=CAPTURE)
    matches, digest = identity.draft_comparisons(tmp_path, CAPTURE)
    assert matches == {"123": payload["players_by_mlbam"]["123"]["hkb_rank"]}
    assert len(digest) == 64
    for date in ("2026-12-10T18:59:00Z", "2026-12-11T00:00:00Z"):
        assert identity.draft_comparisons(tmp_path, date) == ({}, None)
    for entry in ({"hkb_rank": 22}, {"hkb_rank": 601, "verified_draft_org": True},
                  {"hkb_rank": True, "verified_draft_org": True}):
        payload["players_by_mlbam"]["123"] = entry
        path.write_text(json.dumps(payload), encoding="utf8")
        assert identity.draft_comparisons(tmp_path, CAPTURE) == ({}, None)
