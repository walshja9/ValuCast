"""Freezing step D's forecasts: all written, read back under their full SHA-256, and only then judged."""
import hashlib
from functools import partial

import pytest

from prospects.scout_clean import frozen
from prospects.scout_clean.evaluate import Study
from prospects.scout_clean.labels import career_outcomes, careers, mlb_totals
from scout_clean_madeup import world

STINTS, PICKS = world(seed=3, rookies=100, last=2021)
JUDGE = partial(careers, final=mlb_totals(STINTS))
PLAN = [("hitter", 6, [2012, 2013]), ("pitcher", 6, [2012]), ("hitter", 4, [2010]), ("pitcher", 4, [2010, 2011])]
CANDIDATES = ("baseline", "interim")


def as_tuples(rows):
    return [{k: tuple(v) if isinstance(v, list) else v for k, v in row.items()} for row in rows]


def test_forecasts_and_their_settings_come_back_exactly_as_written_and_only_under_their_full_hash(tmp_path):
    rows, record = Study(STINTS, PICKS, judge=JUDGE).forecasts("hitter", [2012], 6, CANDIDATES)
    path = tmp_path / "forecasts.json"
    digest = frozen.write(path, [{"role": "hitter", "horizon": 6, "classes": [2012], "rows": rows, "record": record}])
    assert digest == hashlib.sha256(path.read_bytes()).hexdigest()
    back = frozen.read(path, digest)[0]
    assert (back["role"], back["horizon"], back["classes"]) == ("hitter", 6, [2012])
    assert as_tuples(back["rows"]) == rows
    assert back["record"].keys() == record.keys()
    for key, used in record.items():
        assert {k: (list(v) if isinstance(v, tuple) else v) for k, v in used.items() if k != "skipped"} == {
            k: v for k, v in back["record"][key].items() if k != "skipped"}
    with pytest.raises(ValueError, match="SHA-256"):
        frozen.read(path, digest[:-1] + ("0" if digest[-1] != "0" else "1"))
    with pytest.raises(ValueError, match="SHA-256"):
        frozen.read(path, digest[:16])
    path.write_bytes(path.read_bytes().replace(b"0.", b"1.", 1))
    with pytest.raises(ValueError, match="SHA-256"):
        frozen.read(path, digest)


def test_a_frozen_file_is_never_overwritten(tmp_path):
    frozen.write(tmp_path / "forecasts.json", [])
    with pytest.raises(FileExistsError):
        frozen.write(tmp_path / "forecasts.json", [])


def test_every_batch_is_written_and_read_back_before_any_class_is_judged(tmp_path, monkeypatch):
    events = []
    real_read = frozen.read

    def read(path, sha256):
        events.append("read")
        return real_read(path, sha256)

    def judge(stints, rejected, players=None, window=None):
        events.append("as of" if players is None else "final")
        return JUDGE(stints, rejected, players=players, window=window)

    monkeypatch.setattr(frozen, "read", read)
    path = tmp_path / "forecasts.json"
    digest, batches = frozen.run(Study(STINTS, PICKS, judge=judge), PLAN, path, CANDIDATES)
    assert digest == hashlib.sha256(path.read_bytes()).hexdigest()
    first = events.index("final")
    assert events.count("read") == 1 and events.index("read") < first and "as of" not in events[first:]
    assert events.count("final") == 6                                  # one per class in the plan
    assert [(b["role"], b["horizon"], b["classes"]) for b in batches] == [(r, h, c) for r, h, c in PLAN]
    saved = frozen.read(path, digest)
    for batch, kept in zip(batches, saved):
        assert all("outcome" not in row for row in kept["rows"])
        assert [{k: v for k, v in row.items() if k != "outcome"} for row in batch["rows"]] == kept["rows"]
        assert all(len(row["outcome"]) == 3 for row in batch["rows"])


def test_a_plan_with_any_unapproved_batch_writes_nothing_and_judges_no_one(tmp_path):
    calls = []

    def judge(*args, **only):
        calls.append(1)
        return JUDGE(*args, **only)

    for extra in (("hitter", 4, [2022]), ("pitcher", 4, [2021]), ("pitcher", 6, [2022])):
        with pytest.raises(ValueError, match="approved"):
            frozen.run(Study(STINTS, PICKS, judge=judge), PLAN + [extra], tmp_path / "f.json", CANDIDATES)
    assert calls == [] and not (tmp_path / "f.json").exists()


@pytest.mark.parametrize("plan", [
    [("pitcher", 4, [2022]), ("pitcher", 4, [2022])],
    [("pitcher", 4, [2022]), ("hitter", 6, [2019])],
    [("hitter", 4, [2019]), ("pitcher", 4, [2022])]])
def test_the_sealed_2022_pitchers_run_alone_and_any_other_batch_beside_them_stops_the_plan_first(tmp_path, plan):
    calls = []
    study = Study(STINTS, PICKS, judge=lambda *a, **k: calls.append("judge") or JUDGE(*a, **k))
    study.forecasts = lambda *a, **k: calls.append("forecast")
    study.score = lambda *a, **k: calls.append("score")
    with pytest.raises(ValueError, match="alone"):
        frozen.run(study, plan, tmp_path / "f.json", CANDIDATES)
    assert calls == [] and not (tmp_path / "f.json").exists()


def test_the_sealed_2022_pitchers_are_forecast_as_of_2022_frozen_and_only_then_judged_over_2023_to_2026(tmp_path):
    stints, picks = world(seed=3, rookies=100, last=2026)
    real = partial(careers, final=mlb_totals(stints))
    events = []

    def judge(known, rejected, players=None, window=None):
        last = max(s.season for s in known)
        events.append(("as of", last) if players is None else ("final", last, frozenset(players), tuple(window)))
        return real(known, rejected, players=players, window=window)

    study = Study(stints, picks, judge=judge)
    digest, (batch,) = frozen.run(study, [("pitcher", 4, [2022])], tmp_path / "forecasts.json", CANDIDATES)
    finals = [event for event in events if event[0] == "final"]
    assert len(finals) == 1 and events[-1] == finals[0]                  # one judgement, after every forecast
    assert max(last for kind, last, *_ in events if kind == "as of") == 2022  # forecasting saw nothing after 2022
    enrolled = {row["player"] for row in batch["rows"]}
    assert enrolled and enrolled == set(study.as_of(2022).members("pitcher", 2022))
    assert finals[0][1:] == (2026, frozenset(enrolled), (2023, 2024, 2025, 2026))
    everything = real(stints)
    assert all(row["outcome"] == career_outcomes(row["player"], 2022, 4, everything) for row in batch["rows"])
    assert frozen.read(tmp_path / "forecasts.json", digest)[0]["classes"] == [2022]
