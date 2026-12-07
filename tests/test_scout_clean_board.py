"""The private board forecasts: the frozen clean model as of one date, from records through it. Made-up careers only."""
from dataclasses import replace
from functools import partial

import pytest

from prospects.scout_clean import board, draftyear
from prospects.scout_clean.evaluate import DEFAULT
from prospects.scout_clean.labels import careers, mlb_totals
from scout_clean_madeup import world

STINTS, PICKS = world(seed=3, rookies=100, last=2026)
JUDGE = partial(careers, final=mlb_totals(STINTS))


def test_the_board_reads_careers_once_through_its_date_grades_no_one_and_forecasts_its_whole_class():
    seen = []

    def judge(known, rejected, players=None, window=None):
        seen.append((max(s.season for s in known), players, window))
        return JUDGE(known, rejected)

    date, made, _ = board.forecasts(STINTS, PICKS, [], judge, 2025)
    assert seen == [(2025, None, None)]
    for role in ("hitter", "pitcher"):
        assert list(made[role].odds) == date.members(role, 2025)
        assert made[role].trained_on[-1] <= 2025 - 6
        assert all(1 >= e >= r >= s >= 0 for e, r, s in made[role].odds.values())


def test_a_board_forecast_ignores_every_record_after_its_date():
    _, cut, cut_switched = board.forecasts([s for s in STINTS if s.season <= 2025], PICKS, [], JUDGE, 2025)
    _, full, full_switched = board.forecasts(STINTS, PICKS, [{"season": "2026", "level": "MLB"}], JUDGE, 2025)
    assert {role: f.odds for role, f in cut.items()} == {role: f.odds for role, f in full.items()}
    assert cut_switched == full_switched and cut_switched


def test_the_board_uses_the_default_settings_and_grades_by_the_plain_average_of_the_three_odds():
    assert board.SETTINGS == DEFAULT
    assert board.grade((0.9, 0.7, 0.1)) == 100 * 1.7 / 3 and round(board.grade((0.6, 0.45, 0.3))) == 45


def test_a_first_round_pick_in_the_class_of_his_draft_year_takes_the_pick_age_and_school_forecast():
    picks = {pid: [replace(p, round="1" if p.number <= 30 else "5") for p in own] for pid, own in PICKS.items()}
    date, made, switched = board.forecasts(STINTS, picks, [], JUDGE, 2025)
    members = {pid for f in made.values() for pid in f.odds}
    first = {pid for pid in members for p in picks.get(pid, []) if p.round == "1" and p.year == 2025}
    assert set(switched) == first and first                                  # this year's first round, in the class
    assert any(p.round == "1" and p.year == 2024 for pid in members - first for p in picks.get(pid, []))
    comparator = draftyear.Comparator(picks, [s for s in STINTS if s.season <= 2025], date.known, 2025, False)
    assert switched == {pid: comparator.odds(p) for pid in first for p in picks[pid] if p.year == 2025}
    assert all(switched[pid] != f.odds[pid] for f in made.values() for pid in first & set(f.odds))


def test_the_switch_is_built_for_six_season_odds_only():
    with pytest.raises(ValueError, match="six"):
        board.forecasts(STINTS, PICKS, [], JUDGE, 2025, horizon=4)


def test_lettered_and_later_rounds_stay_on_the_clean_model_and_no_first_rounder_means_no_switch():
    picks = {pid: [replace(p, round="1" if p.number <= 30 else "5") for p in own] for pid, own in PICKS.items()}
    date, made, switched = board.forecasts(STINTS, picks, [], JUDGE, 2025)
    lettered = dict(zip(sorted(switched)[:4], ("1C", "CB-A", "C-A", "2")))  # same players and pick numbers, other rounds
    relabelled = {pid: [replace(p, round=lettered[pid]) if pid in lettered and p.year == 2025 else p for p in own]
                  for pid, own in picks.items()}
    _, _, kept = board.forecasts(STINTS, relabelled, [], JUDGE, 2025)
    assert not set(lettered) & set(kept) and set(kept) == set(switched) - set(lettered)
    later = {pid: [replace(p, round="5") for p in own] for pid, own in PICKS.items()}
    assert board.forecasts(STINTS, later, [], JUDGE, 2025)[2] == {}


def _first_rounders_outside_the_class():
    """2025 first-rounders in the class, three of them taken out: two with no 2025 games, one with rookie ball only."""
    picks = {pid: [replace(p, round="1" if p.number <= 30 else "5") for p in own] for pid, own in PICKS.items()}
    _, _, switched = board.forecasts(STINTS, picks, [], JUDGE, 2025)
    none, rookie = sorted(switched)[:2], sorted(switched)[2]
    stints = [s for s in STINTS if not (s.season == 2025 and s.player_id in none)]
    stints = [replace(s, level="CPX", league="FCL") if s.season == 2025 and s.player_id == rookie else s
              for s in stints]
    return picks, stints, none, rookie, switched


def test_signed_first_round_and_ppi_picks_outside_the_class_take_the_pick_forecast_in_their_draft_year():
    picks, stints, none, rookie, before = _first_rounders_outside_the_class()
    unsigned = sorted(before)[3]
    stints = [s for s in stints if not (s.season == 2025 and s.player_id == unsigned)]
    ppi = sorted(before)[4]  # a prospect-promotion pick inside the first round, still in the class
    picks = {pid: [replace(p, round="PPI") if pid == ppi and p.year == 2025 else p for p in own]
             for pid, own in picks.items()}
    picks = {pid: [replace(p, round="PPI") if pid == none[0] and p.year == 2025 else p for p in own]
             for pid, own in picks.items()}  # and a PPI pick outside the class
    last = _member(picks, 2024, first=True)  # last year's first-rounder, no Class A stop this year
    stints = [s for s in stints if not (s.season == 2025 and s.player_id == last)]
    signed = {(pid, 2025) for pid in (*none, rookie)} | {(unsigned, 2024), (last, 2024)}  # wrong-year; last year's
    date, made, switched = board.forecasts(stints, picks, [], JUDGE, 2025, signed=signed)
    members = {pid for f in made.values() for pid in f.odds}
    assert not {*none, rookie, unsigned, last} & members               # outside the class
    assert set(switched) == set(before) - {unsigned}                  # signed ones ranked; PPI kept; unsigned not
    comparator = draftyear.Comparator(picks, [s for s in stints if s.season <= 2025], date.known, 2025, False)
    assert switched == {pid: comparator.odds(p) for pid in switched for p in picks[pid] if p.year == 2025}
    later = {pid: [replace(p, round="5") if pid in none else p for p in own] for pid, own in picks.items()}
    assert not set(none) & set(board.forecasts(stints, later, [], JUDGE, 2025, signed=signed)[2])
    for unknown in ({"high_school": None}, {"age": None}):
        gap = {pid: [replace(p, **unknown) if pid == rookie else p for p in own] for pid, own in picks.items()}
        assert rookie not in board.forecasts(stints, gap, [], JUDGE, 2025, signed=signed)[2]


def test_a_signed_first_rounder_outside_the_class_who_has_played_class_a_or_above_keeps_no_pick_forecast():
    picks, stints, none, rookie, before = _first_rounders_outside_the_class()
    older = sorted(before)[3]  # turned 26: out of the class, his Class A or higher games still on record
    stints = [replace(s, age=26) if s.player_id == older and s.season == 2025 else s for s in stints]
    signed = {(pid, 2025) for pid in (*none, rookie, older)}
    _, made, switched = board.forecasts(stints, picks, [], JUDGE, 2025, signed=signed)
    assert older not in {pid for f in made.values() for pid in f.odds}
    assert any(s.player_id == older and s.season == 2025 and s.level in board.CLASS_A_UP for s in stints)
    assert older not in switched and {*none, rookie} <= set(switched)


def _member(picks, year, first):
    """The lowest player id drafted in `year` (in the first round or not) who is in the 2025 class."""
    made = board.forecasts(STINTS, picks, [], JUDGE, 2025)[1]
    return min(pid for f in made.values() for pid in f.odds for p in picks.get(pid, [])
               if p.year == year and (p.round == "1") == first)


def test_signed_picks_with_no_class_a_stop_yet_are_listed_in_their_draft_year_and_after_it_while_under_26():
    picks, stints, none, rookie, _ = _first_rounders_outside_the_class()
    picks = {pid: [replace(p, high_school=None) if pid == none[1] else p for p in own] for pid, own in picks.items()}
    inside = _member(picks, 2025, first=False)                   # signed and in the class: graded, not listed
    played = [pid for pid in board.forecasts(STINTS, picks, [], JUDGE, 2025)[1]["hitter"].odds
              if any(p.year == 2025 and p.round != "1" for p in picks.get(pid, [])) and pid != inside][:2]
    last = _member(picks, 2024, first=True)                      # last year's first-rounder, never played
    reached = next(pid for f in board.forecasts(STINTS, picks, [], JUDGE, 2025)[1].values() for pid in f.odds
                   if any(p.year == 2024 and p.round != "1" for p in picks.get(pid, []))
                   and any(s.player_id == pid and s.season == 2024 and s.level in board.CLASS_A_UP for s in STINTS))
    older = _member(picks, 2023, first=False)                    # two drafts back, 25.5 on July 1, 2025
    used = {*none, rookie, inside, *played, last, reached, older}
    aged, blank = [pid for pid, own in sorted(picks.items()) if pid not in used
                   and any(p.year == 2023 for p in own)][:2]     # 26 on July 1, 2025; age unknown
    between = next(pid for pid, own in sorted(picks.items()) if pid not in used | {aged, blank}
                   and any(p.year == 2023 for p in own)
                   and any(s.player_id == pid and s.season == 2024 and s.level in board.CLASS_A_UP for s in STINTS))
    future = next(pid for pid, own in sorted(picks.items()) if pid not in used and any(p.year == 2026 for p in own))
    ages = {older: 23.5, aged: 24, blank: None, played[0]: 27, none[1]: None}  # on July 1 of the draft year
    picks = {pid: [replace(p, age=ages[pid]) if pid in ages else p for p in own] for pid, own in picks.items()}
    gone = {played[0], played[1]}                                 # 2025 later-round picks, all games taken out
    stints = [s for s in stints if not ((s.player_id in gone and s.season == 2025)
                                        or s.player_id in (older, aged, blank)
                                        or (s.player_id == between and s.season in (2023, 2025))
                                        or (s.player_id == last and s.season in (2024, 2025))
                                        or (s.player_id == reached and s.season == 2025))]
    signed = {(none[0], 2025), (none[1], 2025), (inside, 2025), (played[0], 2025), (played[1], 2023),
              (last, 2024), (reached, 2024), (older, 2023), (aged, 2023), (blank, 2023), (between, 2023),
              (future, 2026)}
    switched = board.forecasts(stints, picks, [], JUDGE, 2025, signed=signed)[2]
    listed = board.unranked(stints, switched, picks, signed, 2025)
    assert none[0] in switched and none[1] not in switched       # school type unknown: no rank
    assert set(listed) == {played[0], last, none[1], older}     # played[0] is 27 and none[1]'s age unknown, but
    #                                                             both in their draft year
    # not listed: graded (inside, none[0]), signing on record for another draft (played[1]), reached Class A in
    # his draft year (reached) or only in a season between (between), 26 on July 1 after his draft year (aged),
    # age unknown after it (blank), drafted after the board's season (future), no signing (rookie)
    assert {listed[pid].year for pid in listed} == {2023, 2024, 2025}
    assert older not in board.unranked(stints, switched, picks, signed, 2026)  # 26 on July 1, 2026


def test_a_rookie_ball_debut_changes_the_games_note_but_not_the_draft_year_rank():
    picks, stints, none, rookie, _ = _first_rounders_outside_the_class()
    signed = {(pid, 2025) for pid in (*none, rookie)}
    switched = board.forecasts(stints, picks, [], JUDGE, 2025, signed=signed)[2]
    assert {*none, rookie} <= set(switched)
    this_year, since_last = range(2025, 2026), range(2024, 2026)
    assert board.games_note(stints, none[0], this_year) == "no pro games recorded"
    assert board.games_note(stints, rookie, this_year) == "rookie ball only"
    assert board.games_note(STINTS, rookie, this_year) == "Class A or above"
    mlb = [replace(s, level="MLB", league="AL") if s.player_id == rookie else s for s in stints]
    assert board.games_note(mlb, rookie, this_year) == "Class A or above"
    moved = [replace(s, season=2024) if s.player_id == rookie and s.season == 2025 else s for s in stints]
    assert board.games_note(moved, rookie, this_year) == "no pro games recorded"
    assert board.games_note(moved, rookie, since_last) == "rookie ball only"   # counted since his draft
