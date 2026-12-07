"""How far a small sample is pulled toward the league baseline."""
from dataclasses import replace

import numpy as np
import pytest

from prospects.scout_clean.shrink import errors, fit_n, shrunk_relative
from prospects.scout_clean.translate import Adjusted, Line


def line(player_id, relative, chances, par=0.03, stat="K%", **more):
    return Line(player_id, 2018, "hitter", 0.0, int(chances), "AA", {stat: Adjusted(relative, par, chances)}, **more)


def test_shrinking_pulls_a_small_sample_most_and_toward_the_league_baseline():
    assert shrunk_relative(Adjusted(0.10, 0.03, 100), n=100) == pytest.approx(0.05)
    assert shrunk_relative(Adjusted(0.10, 0.03, 900), n=100) == pytest.approx(0.09)
    assert shrunk_relative(Adjusted(0.10, 0.03, 100), n=0) == 0.10


def seasons(n_players, seed):
    """Talent with spread 0.04; a 0.2 rate observed over 50 to 800 chances, then 400 the next year at another level."""
    rng = np.random.default_rng(seed)
    current, following = {}, {}
    for i in range(n_players):
        talent = rng.normal(0, 0.04)
        chances = int(rng.choice([50, 150, 400, 800]))
        current[i] = line(i, talent + rng.normal(0, (0.16 / chances) ** 0.5), chances, par=0.03)
        following[i] = line(i, talent + rng.normal(0, (0.16 / 400) ** 0.5), 400, par=0.02)
    return current, following


def test_the_fitted_amount_matches_the_spread_of_talent_against_luck():
    """Luck variance per chance 0.16 over talent variance 0.0016 is 100 chances."""
    current, following = seasons(20000, 2)
    fitted = fit_n(current, following, "K%")
    assert 75 <= fitted["n"] <= 133 and fitted["pairs"] == 20000
    rmse = errors(current, following, "K%", (0, fitted["n"], 2000))
    assert rmse[fitted["n"]] < rmse[0] and rmse[fitted["n"]] < rmse[2000]


def test_a_level_change_between_the_seasons_does_not_count_as_error():
    current, following = seasons(5000, 3)
    moved = {i: replace(l, stats={"K%": Adjusted(l.stats["K%"].relative - 0.05, l.stats["K%"].par + 0.05, 400)})
             if i % 2 else l for i, l in following.items()}  # every second player moves up a level
    assert errors(current, moved, "K%", (100,)) == pytest.approx(errors(current, following, "K%", (100,)))


def test_the_usual_change_at_each_age_is_not_counted_as_error():
    """Young players improve from one season to the next; that is aging, not a miss."""
    current, following = seasons(6000, 6)
    current = {i: replace(l, age=19.0 + i % 8 + 0.4) for i, l in current.items()}
    aging = {i: replace(l, stats={"K%": Adjusted(l.stats["K%"].relative + 0.01 * (23 - int(current[i].age)),
                                                l.stats["K%"].par, 400)}) for i, l in following.items()}
    assert errors(current, aging, "K%", (100,))[100] == pytest.approx(errors(current, following, "K%", (100,))[100])


def test_a_fixed_workload_rule_shrinks_by_the_stated_workload_not_the_stats_own_chances():
    """Today's rule is 200 plate appearances whatever the stat: 300 PA keeps 300 / 500 of the line."""
    current = {1: line(1, 0.10, 30, workload=300.0), 2: line(2, 0.00, 30, workload=300.0)}
    following = {1: line(1, 0.06, 400, par=0.03), 2: line(2, 0.00, 400, par=0.03)}
    by_workload = errors(current, following, "K%", (200,), sample=lambda l: l.workload)[200]
    by_chances = errors(current, following, "K%", (200,))[200]
    assert by_workload == pytest.approx(0.0, abs=1e-12) and by_chances > 0.01


def test_a_player_missing_from_either_season_or_without_the_stat_makes_no_pair():
    current, following = seasons(50, 5)
    del following[0]
    current[1] = Line(1, 2018, "hitter", 0.0, 300, "AA", {})
    assert fit_n(current, following, "K%")["pairs"] == 48
