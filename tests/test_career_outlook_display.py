"""Synthetic display-only contract tests. No published or private payload required."""
from datetime import date, datetime
import json
from types import SimpleNamespace

import pytest

from league_values.models import PlayerPool, PlayerProjection
from web import career_outlook as outlook, club_projections as hp


def save(path, obj):
    path.write_text(json.dumps(obj, sort_keys=True, separators=(",", ":"),
                               ensure_ascii=False), encoding="utf8")
    return path


KEY = "mlbam_123_H"


def line(**metadata):
    return PlayerProjection(id=KEY, name="Example", pool=PlayerPool.HITTER,
                            stats={"PA": 50}, metadata={"mlbam_id": 123,
                            "as_of_season": 2027, **metadata})


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    data = {"h123": {"id": KEY, "old": {"PA": 50}, "stats": {"PA": 125},
                     "work": {"role": "bench"}, "reason": "Recent usage"}}
    calls = {KEY: {"name": "Example", "pool": "hitter", "positions": ["OF"],
                   "stats": {"PA": 85}, "note": "If promoted"}}
    monkeypatch.setattr(hp, "APPROVED_WORKLOADS", outlook.digest(data))
    monkeypatch.setattr(hp, "APPROVED_CALLUPS", outlook.digest(calls))
    return save(tmp_path / "usage.json", data), save(tmp_path / "calls.json", calls)


def test_precedence_and_no_mutation(inputs):
    workloads, calls = inputs
    base = {KEY: line()}
    display = hp.add_callup_scenarios(hp.apply_workloads(base, workloads), calls)
    assert display[KEY].stats["PA"] == 125
    assert hp.display_note(display[KEY])[1] == "Recent usage"
    assert base[KEY].stats["PA"] == 50
    assert "chart_source" not in base[KEY].metadata
    assert hp.apply_workloads({}, workloads) == {}
    scenario = hp.add_callup_scenarios({}, calls)[KEY]
    assert hp.display_note(scenario) == ("Call-up scenario", "If promoted")
    assert scenario.metadata["chart_conditional"] is True
    assert scenario.stats["PA"] == 85
    assert hp.stats_source(scenario) == "ValuCast H+P · Call-up scenario"
    assert hp.stats_source(display[KEY]) == "ValuCast H+P"
    assert hp.stats_source(None) == "Unavailable"


@pytest.mark.parametrize("meta", [{"chart_source": "club"}, {"mlbam_id": 456},
                                  {"as_of_season": 2028}])
def test_never_override_new_club_or_other_identity(inputs, meta):
    original = line(**meta)
    assert hp.apply_workloads({KEY: original}, inputs[0])[KEY] is original


def test_skip_drifted_baseline(inputs):
    from dataclasses import replace
    updated = replace(line(), stats={"PA": 70})
    assert hp.apply_workloads({KEY: updated}, inputs[0])[KEY] is updated


def test_reject_empty_callup_note(inputs, monkeypatch):
    data = json.loads(inputs[1].read_bytes())
    data[KEY]["note"] = "  "
    monkeypatch.setattr(hp, "APPROVED_CALLUPS", outlook.digest(data))
    assert hp.add_callup_scenarios({}, save(inputs[1], data)) == {}


@pytest.mark.parametrize("bad", ["{}", "broken", None])
def test_unavailable_or_unapproved_feeds_preserve_original(inputs, bad):
    base = {KEY: line()}
    for source, apply in zip(inputs, (hp.apply_workloads, hp.add_callup_scenarios)):
        if bad is None:
            source.unlink()
        else:
            source.write_text(bad, encoding="utf8")
        assert apply(base, source) is base
        assert apply(base, None) is base


def test_package_validates_all_before_writing(tmp_path, inputs, monkeypatch):
    from scripts import package_career_outlook as pack
    forecast = {"schema": 1}
    checksum = outlook.digest(forecast)
    monkeypatch.setattr(pack, "APPROVED_EDITION", checksum)
    source = save(tmp_path / "edition.json", dict(forecast, sha256=checksum))
    workloads, calls = inputs
    target = tmp_path / "bundle"
    with pytest.raises(ValueError, match="call-up"):
        pack.package(source, workloads, target, save(tmp_path / "wrong.json", {}))
    assert not target.exists()
    pack.package(source, workloads, target, calls)
    assert (target / "hp-callups-2027.json").read_bytes() == calls.read_bytes()
    assert (target / "hp-workloads-2027.json").read_bytes() == workloads.read_bytes()
    assert json.loads((target / "career-outlook-2027.json").read_bytes()) == {
        "edition": json.loads(source.read_bytes())}


def test_newer_roster_and_same_day_moves_beat_snapshot():
    release = object.__new__(outlook.BoardRelease)
    release.day = date(2026, 12, 18)
    release.active = {"123": "SEA", "456": "CLE", "789": "LAD"}
    release.clubs = {}
    profiles = {"h123": {"org": "BOS"}, "p456": {"org": "SDP"},
                "h789": {"org": "NYY"}, "h990": {"org": "MIN"}}
    state = {"through": "2026-12-19", "day": "2026-12-19", "active": {"456": "SDP"},
             "recent": [["2026-12-18", 1, 123]]}
    release.apply(profiles, state, datetime(2026, 12, 19))
    assert [p["org"] for p in profiles.values()] == ["BOS", "SDP", "LAD", "MIN"]
    with pytest.raises(ValueError, match="Future"):
        release.apply(profiles, state, datetime(2026, 12, 18))


def test_reject_conflicting_two_way_clubs():
    with pytest.raises(ValueError, match="Conflicting"):
        outlook.Outlook._teams({"h123": {}, "p123": {}},
                               {"teams": {"h123": "NYM", "p123": "LAD"}})


def test_bad_update_retains_previous_cards_and_excludes_existing_ids(tmp_path):
    reader = outlook.Outlook(save(tmp_path / "broken.json", {}))
    reader.profiles = {f"h{i}": {"name": "Example", "pitch": False, "org": "BOS"}
                       for i in [123, 456, 789]}
    cards = reader.outside_board([SimpleNamespace(mlbam_id=123)], [456])
    assert reader.stale
    assert list(cards) == ["vc_mlb_789_hitter"]
