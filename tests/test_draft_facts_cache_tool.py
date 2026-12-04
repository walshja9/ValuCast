import json
import sys

import pytest

from prospects.raw_input_builder import _write_json
from scripts.add_draft_class_to_facts_cache import main, merge_rows, rows_from_draft_feed


def pick(number, name, school_class, **fields):
    return {
        "pickNumber": number,
        "person": {
            "id": 9000000 + number,
            "fullName": name,
            "batSide": {"code": "S"},
            "pitchHand": {"code": "R"},
        },
        "school": {"schoolClass": school_class},
        "draftType": {"code": "JR"},
        "pickRound": "1",
        "pickValue": "1500",
        **fields,
    }


def feed(*picks):
    return {"drafts": {"draftYear": 2080, "rounds": [{"picks": list(picks)}]}}


def test_signed_rows_and_unsigned_skip():
    college = pick(1, "Aster Fenn", "4YR JR", signingBonus="1250")
    high_school = pick(
        2, "Nix Wren", "HS SR", pickRound="CB-A", pickValue="0", signingBonus="500"
    )
    unsigned = pick(3, "Paz Reed", "HS SR")
    rows, skipped = rows_from_draft_feed(feed(college, high_school, unsigned))

    first = {
        "bats": "S",
        "draft_pick_number": 1,
        "draft_record_known": True,
        "draft_round": "1",
        "draft_year": 2080,
        "pick_value": 1500.0,
        "rule4_drafted": True,
        "school_type": "college",
        "signing_bonus": 1250.0,
        "throws": "R",
    }
    second = dict(
        first, draft_pick_number=2, draft_round="CB-A", pick_value=0.0,
        school_type="high_school", signing_bonus=500.0,
    )
    assert rows == {"9000001": first, "9000002": second}
    for row in rows.values():
        assert {key: type(value) for key, value in row.items()} == {
            key: type(value) for key, value in first.items()
        }
    assert skipped == [{"pick": 3, "name": "Paz Reed", "reason": "unsigned"}]


def test_junior_college():
    rows, _ = rows_from_draft_feed(feed(pick(1, "Tavi Elm", "JC J2", signingBonus="75")))
    assert rows["9000001"]["school_type"] == "college"


def test_merge_identical_and_conflicting_rows():
    cache = {"9000001": {"signing_bonus": 75.0}, "9000002": {"signing_bonus": 90.0}}
    assert merge_rows(cache, {"9000001": {"signing_bonus": 75.0}}) == cache
    with pytest.raises(ValueError) as error:
        merge_rows(cache, {key: {"signing_bonus": 50.0} for key in cache})
    assert all(key in str(error.value) for key in cache)


def test_missing_only_cli(tmp_path, monkeypatch, capsys):
    draft = feed(
        pick(1, "Tavi Elm", "JC J2", signingBonus="75"),
        pick(2, "Nix Wren", "HS SR", signingBonus="500"),
    )
    rows, _ = rows_from_draft_feed(draft)
    feed_path = tmp_path / "feed.json"
    cache_path = tmp_path / "cache.json"
    feed_path.write_text(json.dumps(draft), encoding="utf-8")
    _write_json(cache_path, {"9000001": dict(rows["9000001"], draft_year="2080")})
    original = cache_path.read_bytes()
    # Strip the outer object to retain the exact serialized key and row.
    existing_entry = original.strip()[1:-1].strip()

    args = ["tool", str(feed_path), "--cache", str(cache_path)]
    monkeypatch.setattr(sys, "argv", args)
    with pytest.raises(ValueError, match="^conflicting cache ids: 9000001$"):
        main()
    assert cache_path.read_bytes() == original

    monkeypatch.setattr(sys, "argv", [*args, "--missing-only", "--dry-run"])
    main()
    assert "rows added: 1" in capsys.readouterr().out.splitlines()
    assert cache_path.read_bytes() == original

    monkeypatch.setattr(sys, "argv", [*args, "--missing-only"])
    main()
    lines = capsys.readouterr().out.splitlines()
    difference = "rows present but different (left unchanged): 1 [9000001]"
    assert difference in lines
    assert "rows added: 1" in lines
    assert "rows already present: 1" in lines
    updated = cache_path.read_bytes()
    assert existing_entry in updated
    assert json.loads(updated)["9000002"] == rows["9000002"]

    main()
    lines = capsys.readouterr().out.splitlines()
    assert difference in lines
    assert "rows added: 0" in lines
    assert "rows already present: 2" in lines
    assert cache_path.read_bytes() == updated


@pytest.mark.parametrize("side", ["batSide", "pitchHand"])
def test_bad_handedness_names_pick(side):
    invalid = pick(37, "Luz Glade", "HS SR", signingBonus="80")
    invalid["person"][side]["code"] = "X"
    with pytest.raises(ValueError, match="37"):
        rows_from_draft_feed(feed(invalid))
