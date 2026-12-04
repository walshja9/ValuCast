"""Synthetic identity, ordering, and transition cases for the private 2026 pool."""
from copy import deepcopy

import pytest

from prospects import slot_start as rule


def pick(pid=301, number=1, **overrides):
    player = dict(mlbam_id=pid, name=f"Hitter {pid}", position="CF", birth_date="2006-08-19",
                  draft_year=2026, draft_pick_number=number, role="hitter", signed=True,
                  rule4_drafted=True, cohort="slot_only_candidate", draft_team="Draft club", draft_team_id=145)
    return {**player, **overrides}


def model_rows():
    return [dict(mlbam_id=i, name=f"Hitter {i}", role="hitter", rank=i, score=100-i,
                 components={}, score_source="test_model") for i in range(1, 81)]


def prepare(players, rows=None, prior=None, **kwargs):
    rows = model_rows() if rows is None else rows
    previous = {"board": model_rows()} if prior is None else prior
    settings = dict(universe_rows=rows, stage_keys=set(), excluded_ids=set(),
                    as_of="2026-12-03", model_source="test_model")
    return rule.prepare_slot_pool({"draft_year": 2026, "players": players}, previous, rows,
                                  **{**settings, **kwargs})


def test_pure_slot_has_no_model_estimate_and_does_not_change_model_order():
    rows = model_rows()
    original = deepcopy(rows)
    roster, additions, excluded = prepare([pick()], rows)
    board, _ = rule.apply_slot_start(rows, [{} for _ in rows], season=2026,
                                     latest_draft_year=2026, draft_class=2026, slot_rows=additions)
    entrant = next(r for r in board if r["mlbam_id"]==301)
    evidence = entrant["components"]["slot_start"]
    assert list(roster) == ["301"] and excluded == []
    assert entrant["rank"] == 8 and entrant["score"] is None
    assert entrant["score_source"] == "draft_slot_only" and entrant["confidence"] is None
    assert evidence["slot_only"] and evidence["weight"] == 1.0 and "model_rank" not in evidence
    assert evidence["final_rank"] == 8 and evidence["target_rank"] == 7.0362
    assert evidence["draft_team"] == "Draft club" and entrant["mlb_team"] is None
    assert [r["mlbam_id"] for r in board if r is not entrant] == list(range(1,81))
    assert rows == original


def test_2026_class_never_applies_the_old_or_next_year_rule():
    rows = model_rows()
    facts = [{} for _ in rows]
    for ix, year in enumerate((2025, 2026, 2027), 70):
        facts[ix] = dict(pick=1, draft_year=year, rule4=True, pa=50)
    board, summary = rule.apply_slot_start(rows, facts, season=2027, latest_draft_year=2027,
                                           draft_class=2026)
    assert summary["eligible_count"] == 1
    assert {r["mlbam_id"] for r in board if "slot_start" in r["components"]} == {72}


@pytest.mark.parametrize("players", [
    [pick(), pick(number=2)], [pick(), pick(pid=303)], [pick(signed=False)],
    [pick(rule4_drafted=False)], [pick(position="P")], [pick(position="TWP")],
    [pick(number=76)], [pick(role="pitcher")], [pick(draft_year=2025)],
    [pick(birth_date="1987-01-01")], [pick(name="Hitter 2")],
    [pick(), pick(pid=303, number=2, name="Hitter 301")],
    [pick(pid=2, name="Wrong identity")],
])
def test_unqualified_or_ambiguous_identity_stops_the_run(players):
    with pytest.raises(ValueError):
        prepare(players)


def test_qualified_signing_ages_out_on_his_birthday_without_losing_other_estimates():
    players = [pick(birth_date="2004-08-19"), pick(pid=302, number=2, birth_date="2006-03-07")]
    _, before, _ = prepare(players, as_of="2030-08-18")
    assert [r["mlbam_id"] for r in before] == [301, 302]
    assert before[0]["age"] == 25
    after_ids, after, graduated = prepare(players, as_of="2030-08-19", prior={"board":before})
    assert [r["mlbam_id"] for r in after] == [302]
    assert "301" not in after_ids and graduated == []


@pytest.mark.parametrize("birthday", ["1987-01-01", "2006-11-31", "20060819", "2027-01-01", None, 20060819])
def test_age_out_cannot_hide_a_bad_original_birth_date(birthday):
    with pytest.raises(ValueError):
        prepare([pick(birth_date=birthday)], as_of="2040-01-01", excluded_ids={"301"})


def test_age_out_cannot_hide_conflicting_identity_or_draft():
    old = pick(birth_date="2004-08-19")
    with pytest.raises(ValueError, match="role conflict"):
        prepare([old], as_of="2030-08-19", stage_keys={("301","pitcher")})
    with pytest.raises(ValueError, match="duplicate draft pick"):
        prepare([old,pick(pid=302,number=1)], as_of="2030-08-19")


def test_model_cannot_revert_to_slot_or_disappear_behind_role_change():
    rows = model_rows()
    with pytest.raises(ValueError, match="disappear"):
        prepare([pick()], prior={"board": rows+[dict(rows[0], mlbam_id=301, name="Hitter 301")]})
    with pytest.raises(ValueError, match="disappear"):
        prepare([pick(cohort="modeled")])
    with pytest.raises(ValueError, match="role"):
        prepare([pick()], stage_keys={("301","pitcher")})
    with pytest.raises(ValueError, match="disappear"):
        prepare([pick(pid=80)], rows=rows[:-1]+[dict(rows[-1],score_source="identity_only_fallback")])


def test_existing_board_and_exclusions_are_not_appended_and_qualified_transition_keeps_id():
    previous = model_rows()
    roster = [pick(), pick(pid=302,number=2)]
    ids, rows, excluded = prepare(roster, prior={"board":previous}, excluded_ids={"302"})
    assert [r["mlbam_id"] for r in rows] == [301] and excluded == ["302"]
    first = dict(previous[-1], mlbam_id=301,name="Hitter 301",rank=81)
    ids, additions, excluded = prepare(roster, rows=previous+[first], prior={"board":previous+rows},
                                          excluded_ids={"302"})
    assert additions == [] and excluded == ["302"] and "301" in ids


def rank_build(include_model, pa=50, previous=None, draft_facts=None, observed=False, input_date=None,
               second_stint=0, date="2026-12-03", model_score=0.05):
    from prospects.rank_v1 import build_prospect_rank_from_stage1
    rows = [dict(mlbam_id=i,name=f"Hitter {i}",role="hitter") for i in range(1,81)]
    prospect = dict(mlbam_id=301,name="Hitter 301",role="hitter")
    if include_model:
        rows.append(prospect)
    profiles = {(str(r["mlbam_id"]), "hitter"): {
        "model_profile": {**r, "expected_outcome_score": 0.8 if r is not prospect else model_score},
        "outcome_profile": {**r,"sample_reliability":0.8},
    } for r in rows}
    inputs = [{**r,"sample_season":2026,"level":"A","plate_appearances":200} for r in rows
              if r is not prospect]
    inputs.append({**prospect, "age":20, "sample_season":2026, "level":"A", "plate_appearances":pa,
                   **(draft_facts or {})})
    source = {}
    if observed:
        source = {**prospect, "team":"Affiliate Club", "sample_fetched_date":"2026-12-03"}
        inputs[-1].update(**source, source_kind="current_season", source_artifact="milb_season_stats")
    if second_stint:
        inputs.append({**inputs[-1], "level":"A+", "plate_appearances":second_stint})
    return build_prospect_rank_from_stage1(
        {"players": rows, "generated_at":date},
        {"profiles_by_key":profiles,"score_source":"prospect_model_v0_6","contract_version":"test",
         "generated_date":date,"state":"incumbent"}, {"current":{"hitters":inputs},"generated_at":input_date or date},
        milb_history_by_key={("301","hitter"):{"current_season":2026,"rows":[
            {**source,"level":"A","role":"hitter","season":2026,"plate_appearances":pa},
            {"level":"Rk","role":"hitter","season":2026,"plate_appearances":40},
            {"level":"A+","role":"hitter","season":2026,"plate_appearances":second_stint}]}},
        manual_graduated_ids=set(),consensus_snapshots={n:{} for n in ("sts","fangraphs","prospectslive","pipeline","hkb")},
        investment_permitted_use="prospect_rank_v1_factual_investment_context_only",
        rank_name="test",rank_version="test",score_source="prospect_model_v0_6",model_score_field=None,
        normalize_role_quantiles=False,slot_start=True,slot_start_class=2026,
        slot_pool_roster={"draft_year":2026,"players":[pick()]},previous_rank=previous or {"board":rows[:-1]},
    )


def test_rank_builder_handoff_at_exactly_50_pa_reuses_verified_facts_and_ignores_rookie_pa():
    before = rank_build(False, pa=49)
    after = rank_build(True, previous=before)
    again = rank_build(True, pa=51, previous=after)
    for board in (before,after,again):
        assert sum(row["mlbam_id"]==301 for row in board["board"]) == 1
    entrant = next(r for r in before["board"] if r["mlbam_id"]==301)
    new = next(r for r in after["board"] if r["mlbam_id"]==301)
    assert entrant["score"] is None and new["score_source"]=="prospect_model_v0_6"
    evidence = new["components"]["slot_start"]
    assert evidence["pa"] == 50 and evidence["weight"] == 0.8 and evidence["model_rank"] == 81
    assert evidence["target_rank"] == round(rule.slot_target(81,1,50),4)
    assert before["validation"]["coverage_rate"] == after["validation"]["coverage_rate"] == 1
    assert not before["validation"]["current_stat_context_mismatch_count"]
    with pytest.raises(ValueError,match="disappear"):
        rank_build(False,pa=51,previous=again)
    with pytest.raises(ValueError,match="Conflicting draft facts"):
        rank_build(True,previous=before,draft_facts={"draft_pick_number":2})


def test_fifty_qualified_pa_with_no_model_keeps_row_and_explicitly_blocks_build():
    result = rank_build(False,pa=50)
    assert result["status"] == "blocked"
    assert result["validation"]["slot_pool"]["at_or_above_model_minimum_without_score"] == [301]
    assert next(r for r in result["board"] if r["mlbam_id"]==301)["score"] is None


def test_aged_out_estimate_can_become_a_normal_fallback_without_draft_weight():
    before = rank_build(False, pa=49)
    later = rank_build(True, pa=45, previous=before, date="2032-08-19", model_score=None,
                       draft_facts={"age":26, "draft_year":2026, "draft_pick_number":1, "rule4_drafted":True})
    [player] = [r for r in later["board"] if r["mlbam_id"] == 301]
    assert player["score_source"] not in {"draft_slot_only", "prospect_model_v0_6"}
    assert "slot_start" not in player["components"]


def test_short_stints_do_not_create_a_model_rank_by_adding_them_together():
    split = rank_build(False, pa=30, second_stint=25)
    assert split["validation"]["slot_pool"]["at_or_above_model_minimum_without_score"] == []
    assert next(r for r in split["board"] if r["mlbam_id"]==301)["score_source"] == "draft_slot_only"
    with pytest.raises(ValueError, match="eligible PA"):
        rank_build(True, pa=30, second_stint=25, previous=split)


def test_bad_draft_facts_on_unranked_player_and_premature_model_crossover_stop():
    before = rank_build(False, pa=49)
    with pytest.raises(ValueError,match="Conflicting draft facts"):
        rank_build(False,pa=45,draft_facts={"draft_year":2025})
    with pytest.raises(ValueError,match="eligible PA"):
        rank_build(True,pa=49,previous=before)


def test_private_cli_cannot_omit_previous_rank_or_either_scratch_destination():
    from scripts.build_prospect_rank_v1 import main
    for args in (["--slot-start-class","2026"],["--slot-start","--slot-start-class","2026","--slot-pool","r"],
                 ["--slot-start","--slot-start-class","2026","--slot-pool","r","--output","rank.json","--archive-dir","scratch"]):
        with pytest.raises(SystemExit) as err:
            main(args)
        assert err.value.code == 2


def observations(source=None, history=None):
    pid = 301
    row = dict(mlbam_id=pid, role="hitter", source_kind="current_season", source_artifact="milb_season_stats",
               sample_fetched_date="2026-12-03", sample_season=2026, team="Affiliate Club",
               level="A+", plate_appearances=46)
    facts = {**row, **(source or {})}
    raw = {**row, "season":2026, **(history or {})}
    return rule.slot_observations_for_hitter(pid, facts, {"current_season":2026,"rows":[raw]},
                                            season=2026, as_of="2026-12-03")


def test_displayed_qualified_sample_preserves_identity_source_and_affiliate():
    expected = {"observed_sample":{"level":"A+", "pa":46,"season":2026,"as_of":"2026-12-03",
                                   "source":"milb_season_stats","team":"Affiliate Club"}}
    assert observations() == expected
    assert rule.validate_slot_observations({**expected, "draft_team":"Some Club"},
                                           as_of="2026-12-03T00:00:00Z") == expected
    assert rule.slot_observations_for_hitter(301,None,{},season=2026,as_of="2026-12-03") == {}
    # Official draft organization and an undated cached currentTeam cannot prove today's club.
    assert observations({"draft_team":"SEA","mlb_team":"SEA","current_org_evidence":{"team":"SEA"}}) == expected


@pytest.mark.parametrize("side,override", [
    ("source", {"sample_fetched_date":"2026-11-27"}), ("source", {"sample_season":2025}),
    ("source", {"source_kind":"prior_season"}), ("source", {"source_artifact":"other"}),
    ("source", {"role":"pitcher"}), ("source", {"mlbam_id":999}),
    ("history", {"mlbam_id":999}), ("history", {"role":"pitcher"}), ("history", {"season":2025}),
    ("history", {"sample_fetched_date":"2026-12-02"}), ("history", {"level":"AA"}),
    ("history", {"team":"Other Club"}), ("history", {"plate_appearances":45}),
])
def test_mismatched_or_stale_evidence_is_not_attached(side,override):
    assert observations(**{side:override}) == {}


def test_positive_direct_current_org_proof_is_independent_of_sample():
    direct = dict(mlbam_id=301,role="hitter",source="mlb_statsapi_people_currentTeam",
                  as_of="2026-12-03",team="CHW")
    assert observations({"current_org_evidence":direct})["current_org_evidence"] == {
        "team":"CHW","source":"mlb_statsapi_people_currentTeam","as_of":"2026-12-03"}
    for bad in ({"mlbam_id":302},{"role":"pitcher"},{"source":"draft_club"},{"as_of":"2026-12-02"}):
        assert "current_org_evidence" not in observations({"current_org_evidence":{**direct,**bad}})


def test_rank_builder_attaches_verified_facts_without_affecting_score_rank_or_components():
    no_facts = rank_build(False, pa=46)
    with_facts = rank_build(False, pa=46, observed=True)
    stale = rank_build(False, pa=46, observed=True, input_date="2026-12-02")
    cards = [next(r for r in run["board"] if r["mlbam_id"]==301) for run in (no_facts,with_facts,stale)]
    assert "observed_sample" not in cards[0]["context_only"]
    assert cards[1]["context_only"]["observed_sample"]["pa"] == 46
    assert "observed_sample" not in cards[2]["context_only"]
    for field in ("rank","score","score_source","components","confidence","mlb_team"):
        assert cards[0][field] == cards[1][field] == cards[2][field]
