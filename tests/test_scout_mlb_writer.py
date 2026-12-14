"""Actual MLB seasons stay separate from minor league performance and translations."""
from types import SimpleNamespace

import pytest

from scouting import report_generator as writer, repository
from scouting.voice import validate_report_text


REPORT = (
    "Anderson could put hitters away at Double-A without giving up many walks. "
    "The strikeouts carried over to the majors, but 9 walks in 35⅔ innings leave me less sure about the control. "
    "I'd keep him in the rotation and see whether he can keep missing bats while cutting the walks."
)


def _pitcher():
    return {
        "player_type": "prospect", "role": "pitcher",
        "card_display_line": {"strikeouts": 135, "walks": 13, "level": "AA"},
        "mlb_appearances": {"debut_date": "2026-08-22", "regular_seasons": [
            {"season": 2026, "actuals": ["7 GS", "35⅔ IP", "32 K", "9 BB", "3.79 ERA"]},
        ]},
    }


def test_short_brief_keeps_model_details_out_of_player_data():
    facts = dict(_pitcher(), name="Example", availability={"risk_discount": 0.4},
                 mlb_equivalent_translation={"stats": []}, current_skill_percentiles={"era": 91},
                 peak_projection_detail={"role_ceiling": "Starter", "eta": "One year"})
    brief = writer.short_writer_input(facts)
    assert set(brief) == {"name", "player_type", "role", "mlb_appearances", "card_display_line", "role_ceiling"}
    assert brief["role_ceiling"] == "Starter"
    assert "availability" in facts


def test_steamer_short_read_uses_displayed_line_not_snapshot():
    from league_values.models import PlayerPool

    row = SimpleNamespace(
        name="Example", mlbam_id="101", is_prospect=False, player_type="mlb", role="hitter",
        team="SEA", positions=["OF"], age=23, confidence="medium",
        stat_line={"stats": {"PA": 206, "HR": 7, "SLG": .410}},
    )
    current = {"PA": 79.42, "HR": 3.1, "SLG": .415, "OBP": .299, "OPS": .715}
    def player(pid):
        return SimpleNamespace(name=row.name, metadata={"mlbam_id": pid}, stats=current,
                               pool=PlayerPool.HITTER)
    def lookup(*players):
        return repository._steamer_writer_lookup(SimpleNamespace(get_all=lambda: players))(row, [])
    assert lookup(player("102")) is None
    assert lookup(player("101"), player("101")) is None
    facts = lookup(player("101"))
    stats = facts["stat_line_stats"]["stats"]
    assert (stats["PA"], stats["HR"], stats["SLG"]) == (79.4, 3, .415)
    text = "His power is modest. He projects for 3 home runs. Playing time is the question."
    report = {"identity_key": "101_hitter", "report_llm": {
        "text": text, "model": writer.SHORT_MODEL, "valid": True, "hard_ok": True,
        "written_at": "2026-12-14", "grounding_hash": writer.grounding_hash(facts),
    }}
    assert repository.current_mlb_writeup(report, row, [], current) == text
    for changed in (dict(current, PA=79.7), dict(current, SLG=.416), None, row.stat_line["stats"]):
        assert repository.current_mlb_writeup(report, row, [], changed) is None


@pytest.mark.parametrize("bad", [
    "His control is worth another look.",
    "He had 32 strikeouts in MLB.",
    "His 135 MLB strikeouts tell me the breaking ball plays.",
    "Those 32 MLB walks leave me wondering how his control will hold up.",
    "He had 32 strikeouts in his MLB debut, showing he can put hitters away.",
    "The 32 strikeouts at Double-A suggest he could miss bats in MLB.",
    "His 32 strikeouts, 9 walks and 7 starts in MLB give me confidence in the control.",
    "He had 32 strikeouts at Double-A. The 7 MLB starts leave the control question open for me.",
    "In MLB the 7 starts leave the control question open for me. His MLB walks also concern me.",
])
def test_bad_or_missing_mlb_context_is_rejected(bad):
    guard = validate_report_text(bad, _pitcher())
    assert not guard["ok"] and not guard["hard_ok"]


def test_hitter_samples_do_not_cross_seasons_or_levels():
    facts = {
        "player_type": "prospect", "role": "hitter", "sample_context": {"sample": 435, "sample_unit": "PA"},
        "mlb_appearances": {"regular_seasons": [
            {"season": 2025, "actuals": ["4 PA"]},
            {"season": 2026, "actuals": ["67 PA", ".197/.242/.328", "2 HR"]},
        ]},
    }
    text = "His 67 MLB plate appearances in 2026 leave the contact question open."
    assert validate_report_text(text, facts)["ok"]
    assert validate_report_text(text.replace("67 MLB plate appearances", ".242 MLB OBP"), facts)["ok"]
    assert not validate_report_text(text.replace("67 MLB plate appearances", ".197 MLB OBP"), facts)["hard_ok"]
    for bad in [text.replace("67", "435"), text.replace("67", "4"), text.replace("2026", "2025"),
                text.replace(" in 2026", ""), text.replace("67 MLB plate appearances", "67 MLB home runs")]:
        assert not validate_report_text(bad, facts)["hard_ok"]


def test_short_writer_retries_without_excusing_fabricated_counts():
    answers = iter([REPORT.replace("9 walks", "32 walks"), REPORT])
    calls = []

    def create(**kw):
        calls.append(kw)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=next(answers))], stop_reason="end_turn")

    result = writer.generate_report(
        _pitcher(), model=writer.SHORT_MODEL, client=SimpleNamespace(messages=SimpleNamespace(create=create)),
    )
    assert result["valid"] and len(calls) == 2
    assert calls[0]["system"] == writer.DEBUT_REPORT_PROMPT
    assert "35⅔ IP" in calls[0]["messages"][0]["content"]
    assert "mlb_evidence_problems" in calls[1]["messages"][-1]["content"]
    assert writer.prompt_fingerprint(writer.SHORT_MODEL, debut=True) != writer.prompt_fingerprint(writer.SHORT_MODEL)


def test_card_uses_the_same_evidence_as_writer_and_drops_stale_prose(monkeypatch, tmp_path):
    import app as site
    from bs4 import BeautifulSoup

    # Exercise uncached generation, then reuse of the nightly cache alone.
    monkeypatch.setattr(repository, "_reviewed_edition", lambda: {})

    row = site._dynasty_snapshot_row_for(807739, "pitcher")
    note = site._scout_debut_note(807739, "pitcher", 2026)
    assert note and note["lines"]
    original = repository._prospect_writer_facts(row, site.prospect_pool)
    assert "mlb_appearances" not in original
    assert repository._prospect_writer_facts(row, site.prospect_pool, debut=dict(note, lines=[])) == original

    calls = []

    def generate(facts, client):
        calls.append(facts)
        guard = validate_report_text(REPORT, facts)
        return dict(text=REPORT, valid=guard["ok"], hard_ok=guard["hard_ok"], problems=guard, model=writer.SHORT_MODEL)

    monkeypatch.setattr(repository, "LLM_CACHE_PATH", tmp_path / "cache.json")
    monkeypatch.setattr(writer, "default_client", lambda: object())
    monkeypatch.setattr(writer, "DEFAULT_MODEL", writer.SHORT_MODEL)
    monkeypatch.setattr(writer, "generate_report", generate)
    monkeypatch.setenv("VALUCAST_SCOUTING_LLM_MAX_GENERATE", "1")
    report = {"identity_key": "807739_pitcher"}
    for stat in ("generated", "reused"):
        assert repository._attach_llm_reports([row], [report], site.dd_store)[stat] == 1
    assert len(calls) == 1 and "mlb_equivalent_translation" not in calls[0]
    assert calls[0]["mlb_appearances"]["regular_seasons"][-1]["actuals"] == note["lines"][-1][1]
    assert repository.current_prospect_writeup(report, row, site.prospect_pool, debut=note) == REPORT
    assert repository.current_prospect_writeup(report, row, site.prospect_pool) is None
    altered = dict(note, lines=[(2026, ["8 GS", "36 IP", "33 K", "9 BB"])])
    assert repository.current_prospect_writeup(report, row, site.prospect_pool, debut=altered) is None
    monkeypatch.setattr(site, "_scouting_entry", lambda row: report)
    client = site.app.test_client()
    for url, headers in [("/scout/players/807739", {}), ("/player/807739", {"HX-Request": "true"})]:
        response = client.get(url, headers=headers)
        assert response.status_code == 200
        section = BeautifulSoup(response.data, "html.parser").select_one('[id^="scout-report"]')
        assert REPORT in section.select_one(".scouting-card-read").get_text(" ", strip=True)
        assert "32 K" in section.select_one(".scout-debut").get_text(" ", strip=True)
