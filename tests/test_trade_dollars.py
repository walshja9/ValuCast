import pytest

from web.trade_dollars import dollar_trade_totals


KNOTS = (
    (-1.3, 0.0), (0.0, 4.7), (3.0, 13.7), (6.0, 18.5), (10.0, 24.1),
    (15.0, 30.6), (20.0, 42.3), (30.0, 52.5), (50.0, 65.9), (80.0, 96.4),
)


def test_two_twenty_five_dollar_players_equal_one_fifty_dollar_player():
    give, get, _ = dollar_trade_totals([(25.0, 25.0)] * 2, [(50.0, 50.0)], KNOTS)
    assert (give, get) == (50.0, 50.0)


def test_raw_margin_points_to_the_higher_total_at_equal_player_counts():
    give, get, band = dollar_trade_totals(
        [(25.0, 25.0)] * 2, [(55.0, 55.0), (0.0, 0.0)], KNOTS,
    )
    assert get - give == 5.0
    assert get - give < band


def test_raw_zero_dollar_throw_in_does_not_change_total_or_even_range():
    give = [(50.0, 50.0)]
    get = [(25.0, 25.0)] * 2
    assert dollar_trade_totals(give, get + [(0.0, 0.0)], KNOTS) == dollar_trade_totals(give, get, KNOTS)


def test_raw_negative_value_reduces_total_but_adds_no_band():
    before = dollar_trade_totals([(25, 25)], [(20, 20)], KNOTS)
    after = dollar_trade_totals([(25, 25), (-4, -5)], [(20, 20)], KNOTS)
    assert after == (before[0] - 4, before[1], before[2])


def test_league_cutoff_player_is_neutral_and_zero_can_be_above_replacement():
    replacement = (-4, -5)
    before = dollar_trade_totals([(-4, -5)], [(-4, -5)], KNOTS, replacement=replacement)
    at_cutoff = dollar_trade_totals([(-4, -5)] * 2, [(-4, -5)], KNOTS, replacement=replacement)
    zero = dollar_trade_totals([(-4, -5), (0, 0)], [(-4, -5)], KNOTS, replacement=replacement)
    assert before[:2] == (0, 0)
    assert at_cutoff == before
    assert zero[:2] == (4, 0)


def test_replacement_charges_the_additional_roster_slot_once():
    give, get, _ = dollar_trade_totals(
        [(50.0, 50.0)], [(25.0, 25.0)] * 2 + [(0.0, 0.0)], KNOTS,
        replacement=(4.0, 4.0),
    )
    assert (give, get) == (46.0, 42.0)
    assert get - give == -4.0


def test_even_range_uses_curve_position_and_wider_direction_at_knot():
    # The ordering value is $50 even though the economic value is $55.
    give, get, band = dollar_trade_totals([(55.0, 50.0)], [(0.0, 0.0)], KNOTS)
    assert (give, get) == (55.0, 0.0)
    assert band == pytest.approx(9 * 20 / (65.9 - 52.5))


def test_even_range_uses_uncapped_end_slope():
    _, _, band = dollar_trade_totals([(100.0, 100.0)], [(0.0, 0.0)], KNOTS)
    assert band == pytest.approx(9 * 30 / (96.4 - 65.9))


def test_floor_and_low_value_cap_keep_the_even_range_defined():
    _, _, band = dollar_trade_totals([(0.5, 0.5)] * 8, [(0.0, 0.0)], KNOTS)
    assert band == pytest.approx(4.0)
    _, _, minimum = dollar_trade_totals([(0.0, 0.0)], [(0.0, 0.0)], KNOTS)
    assert minimum == pytest.approx(3.0)


def test_league_minimum_even_range_is_anchored_at_the_cutoff_order():
    give, get, band = dollar_trade_totals(
        [(25.0, 25.0)], [(25.0, 25.0)], KNOTS, replacement=(55.0, 50.0),
    )
    assert (give, get) == (0.0, 0.0)
    assert band == pytest.approx(9 * 20 / (65.9 - 52.5))


def test_flat_knots_still_allow_inverse_and_end_slope_extrapolation():
    knots = ((0.0, 0.0), (10.0, 10.0), (20.0, 10.0), (40.0, 30.0), (50.0, 30.0))
    _, _, band = dollar_trade_totals([(40.0, 40.0)], [(0.0, 0.0)], knots)
    assert band == pytest.approx(19.0)


@pytest.mark.parametrize("knots", [(), ((0.0, 4.0), (1.0, 4.0)), ((0.0, 4.0), (1.0, 3.0)),
                                   ((0.0, 4.0), (0.0, 6.0)), ((0.0, 4.0), (1.0, float("inf")))])
def test_unusable_curves_are_rejected(knots):
    with pytest.raises(ValueError):
        dollar_trade_totals([(25.0, 25.0)], [(50.0, 50.0)], knots)


def test_unrepresentable_even_range_is_rejected():
    with pytest.raises(ValueError):
        dollar_trade_totals([(50.0, 1e308)], [(25.0, 25.0)], KNOTS)
