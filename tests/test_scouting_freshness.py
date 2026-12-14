"""Offline regressions for cached MLB reads and projection-source switches."""
from types import SimpleNamespace

import pytest

from scouting import report_generator, repository
from scouting.voice import validate_report_text


def _row():
    return SimpleNamespace(
        role="hitter", name="Example Player", team="SEA", player_type="mlb",
        positions=["CF"], age=23, confidence="medium", mlbam_id="42", is_prospect=False,
        stat_line={"stats": {"PA": 552, "HR": 14, "SB": 31, "AVG": .276,
                             "OBP": .335, "OPS": .761}},
    )


def _facts(row):
    return repository._llm_grounding(row, {}, None)


def _writer(*answers):
    replies = iter(answers)
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        reason, text = next(replies)
        return SimpleNamespace(stop_reason=reason, content=[SimpleNamespace(type="text", text=text)])

    return SimpleNamespace(messages=SimpleNamespace(create=create)), calls


@pytest.mark.parametrize("stop,text", [
    ("max_tokens", "The bat plays."),
    ("end_turn", "The bat plays. The"),
    ("refusal", "No."),
    ("end_turn", ""),
])
def test_unfinished_scouting_read_cannot_publish(stop, text):
    client, calls = _writer((stop, text))
    result = report_generator.generate_report(_facts(_row()), client=client, max_attempts=1)
    assert not result["valid"] and not result["hard_ok"]
    assert result["problems"]["completion"]
    assert len(calls) == 1


def test_short_writer_is_opt_in_and_retries_format_errors():
    good = "The speed plays. He projects for 31 steals. Getting on base is the question."
    client, calls = _writer(("end_turn", good + " Watch the walks."), ("end_turn", good))
    model = report_generator.SHORT_MODEL
    result = report_generator.generate_report(_facts(_row()), model=model, client=client)
    assert result["valid"] and result["text"] == good
    assert calls[0]["thinking"] == {"type": "between_tools"}
    assert calls[0]["system"] == report_generator.SCOUT_REPORT_PROMPT
    assert calls[0]["messages"][0]["content"].endswith(report_generator.SHORT_INSTRUCTIONS)
    assert "short_format" in calls[1]["messages"][-1]["content"]
    legacy = "claude-sonnet-4-6"
    assert report_generator.prompt_fingerprint(legacy) != report_generator.prompt_fingerprint(model)
    client, calls = _writer(("end_turn", good))
    assert report_generator.generate_report(_facts(_row()), model=legacy, client=client)["valid"]
    assert "thinking" not in calls[0]
    assert calls[0]["system"] == report_generator.VOICE_PROMPT
    assert calls[0]["messages"][0]["content"] == report_generator.build_prompt(_facts(_row()))


@pytest.mark.parametrize("claim", [
    "31 home runs and 14 steals.", "Fourteen stolen bases.", "Six projected home runs.",
    "An OPS of .760.", "A .760 OPS.", ".276/.335/.761", "Over 337 PA.",
    "Twenty-five stolen bases.", "Over 552 innings.",
])
def test_wrong_stat_is_a_hard_failure_even_when_the_number_is_present(claim):
    guard = validate_report_text(claim, _facts(_row()))
    assert guard["projection_problems"]
    assert not guard["ok"] and not guard["hard_ok"]


def test_projection_claims_do_not_cross_with_age_velocity_or_statcast():
    text = ("Fourteen home runs projected at 23 years old. He runs at 29 ft/s. "
            "An xSLG of .450 and a .761 OPS at 552 PA. Thirty-one steals. "
            "His line is .276/.335/.426.")
    assert not validate_report_text(text, _facts(_row()))["projection_problems"]


def test_cache_keeps_the_original_date_and_rejects_stale_and_reassigned_hashes(tmp_path, monkeypatch):
    row = _row()
    report = {"identity_key": "42_hitter"}
    store = SimpleNamespace(get_all=lambda: [])
    monkeypatch.setattr(repository, "LLM_CACHE_PATH", tmp_path / "cache.json")
    monkeypatch.setattr(report_generator, "default_client", lambda: object())
    monkeypatch.setenv("VALUCAST_SCOUTING_LLM_MAX_GENERATE", "1")
    text = "The speed plays with 31 steals over 552 PA."

    def generate(grounding, client):
        return {"valid": True, "text": text, "model": report_generator.DEFAULT_MODEL,
                "hard_ok": True, "problems": {}}

    monkeypatch.setattr(report_generator, "generate_report", generate)
    attach = repository._attach_llm_reports
    assert attach([row], [report], store)["generated"] == 1
    original = report["report_llm"]["written_at"]
    assert repository.current_mlb_writeup(report, row, [], row.stat_line["stats"]) == text
    assert repository.current_mlb_writeup(report, row, [], {**row.stat_line["stats"], "PA": 333}) is None
    report["report_llm"]["text"] = "The projection is 14 steals."
    assert repository.current_mlb_writeup(report, row, [], row.stat_line["stats"]) is None
    monkeypatch.setenv("VALUCAST_SCOUTING_LLM_MAX_GENERATE", "0")
    copy = {"identity_key": "42_hitter"}
    assert attach([row], [copy], store)["reused"] == 1
    assert copy["report_llm"]["written_at"] == original
    row.stat_line["stats"]["SB"] = 32
    assert repository.current_mlb_writeup(copy, row, [], row.stat_line["stats"]) is None
    assert attach([row], [{"identity_key": "42_hitter"}], store)["skipped_due_to_budget"] == 1
    row.stat_line["stats"]["SB"] = 31
    entries = repository._load_optional(repository.LLM_CACHE_PATH)["entries"]
    entries["42_hitter"]["reused_against_updated_grounding"] = True
    repository._save_llm_cache(entries)
    assert attach([row], [{"identity_key": "42_hitter"}], store)["reused"] == 0


def test_small_percentile_changes_invalidate_the_read():
    assert report_generator.grounding_hash({"pct": 71}) != report_generator.grounding_hash({"pct": 73})


def test_approved_report_is_checked_on_card_and_reused_without_generation(tmp_path, monkeypatch):
    from app import _projection_reads

    row = _row()
    stats = row.stat_line["stats"]
    facts = repository._steamer_writer_facts(row, [], stats)
    text = "The speed plays with 31 steals over 552 PA."
    entry = {"grounding_hash": report_generator.grounding_hash(facts), "text": text}
    edition = {"written_at": "2026-12-14", "model": report_generator.SHORT_MODEL,
               "reports": {"42_hitter": entry}}
    monkeypatch.setattr(repository, "_reviewed_edition", lambda: edition)
    reads = _projection_reads("hitter", {"hitting": stats}, {"hitting": stats}, row=row)
    assert reads["steamer"]["text"] == text and reads["valucast"]["text"] != text
    changed = {"hitting": dict(stats, PA=50)}
    assert _projection_reads("hitter", changed, {}, row=row)["steamer"]["source"] == "deterministic"

    monkeypatch.setattr(repository, "LLM_CACHE_PATH", tmp_path / "cache.json")
    monkeypatch.setattr(report_generator, "default_client", lambda: object())
    monkeypatch.setattr(repository, "_writer_projection_store", lambda: None)
    monkeypatch.setattr(repository, "_steamer_writer_lookup", lambda store: lambda row, groups: facts)
    monkeypatch.setenv("VALUCAST_SCOUTING_LLM_MAX_GENERATE", "0")
    report = {"identity_key": "42_hitter"}
    result = repository._attach_llm_reports([row], [report], SimpleNamespace(get_all=lambda: []))
    assert result["reused"] == 1 and result["generated"] == 0
    assert report["report_llm"]["written_at"] == edition["written_at"]
    entry["text"] = "He projects for 90 steals."
    assert _projection_reads("hitter", {"hitting": stats}, {}, row=row)["steamer"]["source"] == "deterministic"
    edition["reports"] = {"42_pitcher": entry}
    assert repository.reviewed_entry(row) is None


def test_legacy_text_never_leaks_into_either_projection_summary():
    from app import _projection_reads
    row = _row()
    report = {"published_report": "Stale.", "report_llm": {"valid": True, "text": "Stale."}}
    reads = _projection_reads(
        row.role, {"hitting": row.stat_line["stats"]}, {"hitting": {"PA": 398.2, "HR": 9}},
        row=row, report=report,
    )
    assert "14 HR" in reads["steamer"]["text"] and "552.0 PA" in reads["steamer"]["text"]
    assert reads["valucast"]["text"] == "Projects for 9 HR over 398.2 PA."
    assert all(read["source"] == "deterministic" and read["date"] for read in reads.values())
    assert not _projection_reads("hitter", {}, {}, row=row, report=report)


def test_pitcher_rate_and_count_claims_are_bound_to_their_own_fields():
    facts = {"stat_line_stats": {"label": "projection", "stats": {
        "ERA": 3.27, "WHIP": 1.13, "IP": 136.3, "K": 147, "QS": 13,
    }}}
    valid = "A 3.27 ERA and 1.13 WHIP, with 147 strikeouts in 136.3 IP and 13 quality starts."
    assert not validate_report_text(valid, facts)["projection_problems"]
    for claim in ("A 3.28 ERA.", "A WHIP of 1.12.", "13 strikeouts.", "147 innings."):
        assert validate_report_text(claim, facts)["projection_problems"]


@pytest.mark.parametrize("selected, visible", [
    ("steamer", ["steamer"]), ("hp", ["valucast"]), ("both", ["steamer", "valucast"]),
])
def test_initial_read_follows_card_choice(selected, visible):
    from bs4 import BeautifulSoup
    from flask import render_template_string
    from app import app, _projection_reads
    reads = _projection_reads(
        "pitcher", {"pitching": {"IP": 136.3, "K": 147}}, {"pitching": {"IP": 120, "K": 134}}
    )
    with app.test_request_context("/?forecast=" + selected):
        markup = render_template_string(
            """{% from "partials/_card_numbers.html" import scouting_reads with context %}
            {{ scouting_reads(reads) }}""", reads=reads,
        )
    soup = BeautifulSoup(markup, "html.parser")
    assert [e["data-read-feed"] for e in soup.select("[data-read-feed]:not([hidden])")] == visible
    assert "147 K" in soup.select_one("[data-read-feed=steamer]").text
    assert "134 K" in soup.select_one("[data-read-feed=valucast]").text


@pytest.mark.parametrize("pid, marker", [
    (807739, "strikeouts"), (800604, "draft"), (837060, "Single-A"),
    (811290, "2025"), (672712, "Age eligibility"), (808323, "6 batters faced"),
])
def test_scout_reports_cover_full_and_limited_records(pid, marker, monkeypatch):
    import app as site
    from bs4 import BeautifulSoup
    monkeypatch.setattr(site, "_scouting_entry", lambda row: None)
    monkeypatch.setattr(site, "reviewed_entry", lambda row: None)
    client = site.app.test_client()
    for url, headers in [(f"/scout/players/{pid}", {}), (f"/player/{pid}", {"HX-Request": "true"})]:
        response = client.get(url, headers=headers)
        assert response.status_code == 200
        section = BeautifulSoup(response.data, "html.parser").select_one('[id^="scout-report"]')
        assert marker in section.get_text(" ", strip=True)
        assert section.select_one(".scouting-card-read").get_text(strip=True)


def test_prospect_writeup_follows_record_and_role_independently_of_board_rank():
    from app import _dynasty_snapshot_row_for, prospect_pool
    row = _dynasty_snapshot_row_for(807739, "pitcher")
    facts = repository._prospect_writer_facts(row, prospect_pool)
    assert "prospect_rank" not in facts and "valucast_rank_movement" not in facts
    text = "He limits free passes and can finish hitters."
    original = {"identity_key": "807739_pitcher", "report_llm": {
        "text": text, "valid": True, "hard_ok": True, "written_at": "2026-12-14",
        "grounding_hash": report_generator.grounding_hash(facts),
    }}
    assert repository.current_prospect_writeup(original, row, prospect_pool) == text
    wrong = dict(original, identity_key="807739_hitter")
    assert repository.current_prospect_writeup(wrong, row, prospect_pool) is None
    original["report_llm"]["grounding_hash"] = "stale"
    assert repository.current_prospect_writeup(original, row, prospect_pool) is None


def test_steamer_only_player_keeps_labeled_report_when_hp_is_requested():
    from app import app, _projection_reads
    from bs4 import BeautifulSoup
    from flask import render_template_string
    reads = _projection_reads("hitter", {"hitting": {"PA": 120, "HR": 5}}, {})
    with app.test_request_context("/?forecast=hp"):
        markup = render_template_string(
            """{% from "partials/_card_numbers.html" import scouting_reads with context %}
            {{ scouting_reads(reads) }}""", reads=reads,
        )
    report = BeautifulSoup(markup, "html.parser").select_one("[data-only-read]:not([hidden])")
    assert report["data-read-feed"] == "steamer"
    assert "Only Steamer" in report.text
