"""The odds model: three yes-or-no models per role, multiplied through."""
import numpy as np
import pytest

from prospects.scout_clean.odds import fit_nested, fit_yes_no, flag_missing, log_loss


def planted(n, seed, coefficients=(1.0, -0.5), intercept=-1.0, scale=(1.0, 1.0)):
    rng = np.random.default_rng(seed)
    x = rng.normal(0, 1, (n, len(coefficients))) * np.array(scale)
    p = 1 / (1 + np.exp(-(intercept + (x / np.array(scale)) @ np.array(coefficients))))
    return x, (rng.random(n) < p).astype(float)


def test_a_planted_relation_is_recovered_on_standardised_inputs_whatever_their_units():
    x, y = planted(60000, 1, scale=(1.0, 250.0))
    model = fit_yes_no(x, y, penalty=0.1)
    assert model.intercept == pytest.approx(-1.0, abs=0.05)
    assert model.coefficients == pytest.approx([1.0, -0.5], abs=0.05)


def test_a_larger_penalty_pulls_the_coefficients_toward_zero_and_leaves_the_base_rate():
    x, y = planted(3000, 2)
    light, heavy = fit_yes_no(x, y, penalty=0.1), fit_yes_no(x, y, penalty=3000.0)
    assert np.all(np.abs(heavy.coefficients) < 0.5 * np.abs(light.coefficients))
    assert heavy.predict(x).mean() == pytest.approx(y.mean(), abs=0.01)


def test_the_model_is_fixed_by_its_training_rows_alone():
    """Standardising uses the training rows; later rows cannot move a forecast for someone else."""
    x, y = planted(2000, 3)
    model = fit_yes_no(x, y, penalty=1.0)
    alone = model.predict(x[:5])
    crowd = model.predict(np.vstack([x[:5], x[5:] * 1000]))[:5]
    assert alone == pytest.approx(crowd, abs=0) and np.all((alone > 0) & (alone < 1))


def test_an_input_that_never_varies_is_ignored_not_divided_by_zero():
    x, y = planted(2000, 4)
    model = fit_yes_no(np.column_stack([x, np.ones(len(x))]), y, penalty=1.0)
    assert model.coefficients[2] == 0.0 and np.isfinite(model.predict(np.column_stack([x, np.ones(len(x))]))).all()


def test_a_missing_value_stops_the_fit():
    x, y = planted(100, 5)
    x[3, 1] = np.nan
    with pytest.raises(ValueError, match="missing"):
        fit_yes_no(x, y, penalty=1.0)


def tiers_from(x, seed):
    """Established depends on input 0; regular given established on input 1; star given regular is a coin flip."""
    rng = np.random.default_rng(seed)
    established = rng.random(len(x)) < 1 / (1 + np.exp(-(-1.0 + 1.2 * x[:, 0])))
    regular = established & (rng.random(len(x)) < 1 / (1 + np.exp(-(0.0 + 1.0 * x[:, 1]))))
    star = regular & (rng.random(len(x)) < 0.3)
    return established.astype(int) + regular + star


def test_the_three_odds_are_ordered_and_each_step_is_fitted_on_the_players_who_got_that_far():
    rng = np.random.default_rng(6)
    x = rng.normal(0, 1, (40000, 2))
    model = fit_nested(x, tiers_from(x, 7), penalty=1.0)
    established, regular, star = model.predict(x)
    assert np.all(established >= regular) and np.all(regular >= star) and np.all(star > 0)
    assert model.steps[0].coefficients == pytest.approx([1.2, 0.0], abs=0.08)
    assert model.steps[1].coefficients == pytest.approx([0.0, 1.0], abs=0.08)
    assert (star / regular).mean() == pytest.approx(0.3, abs=0.03)


def test_a_step_with_too_few_cases_falls_back_to_the_plain_rate():
    rng = np.random.default_rng(8)
    x = rng.normal(0, 1, (500, 2))
    tiers = (rng.random(500) < 0.3).astype(int)
    tiers[:4] = 3  # four players reached regular and star: too few to fit anything
    model = fit_nested(x, tiers, penalty=1.0)
    established, regular, star = model.predict(x)
    assert np.all(model.steps[1].coefficients == 0) and np.all(model.steps[2].coefficients == 0)
    assert np.allclose(regular / established, 4 / (tiers >= 1).sum()) and np.allclose(star, regular)


def test_log_loss_rewards_honest_odds_and_survives_a_certain_miss():
    outcome = np.array([1.0, 0.0, 1.0, 0.0])
    assert log_loss(outcome, np.array([0.9, 0.1, 0.8, 0.2])) < log_loss(outcome, np.array([0.5, 0.5, 0.5, 0.5]))
    assert log_loss(outcome, np.full(4, 0.5)) == pytest.approx(np.log(2))
    assert np.isfinite(log_loss(outcome, np.array([0.0, 1.0, 1.0, 0.0])))


def test_a_lopsided_split_converges_to_the_right_odds():
    """2 of 180 in one group and 18 of 20 in the other. An undamped fit ran away and gave zero for both."""
    x = np.array([[0.0]] * 180 + [[1.0]] * 20)
    y = np.array([1.0] * 2 + [0.0] * 178 + [1.0] * 18 + [0.0] * 2)
    odds = fit_yes_no(x, y, penalty=1.0).predict(np.array([[0.0], [1.0]]))
    assert odds == pytest.approx([0.0142, 0.8723], abs=0.0005)


def test_a_fit_that_has_not_converged_stops():
    x, y = planted(500, 9)
    with pytest.raises(ValueError, match="converge"):
        fit_yes_no(x, y, penalty=1.0, iterations=1)


def test_log_loss_needs_one_finite_probability_for_each_outcome():
    outcome = np.array([0.0, 1.0])
    assert log_loss(outcome, np.array([0.1, 0.9])) == pytest.approx(0.10536, abs=1e-5)
    for odds in (np.array([[0.1], [0.9]]), np.array([0.1]), np.array([0.1, np.nan]), np.array([0.1, 1.2])):
        with pytest.raises(ValueError):
            log_loss(outcome, odds)  # a column would pair every forecast with every outcome
    with pytest.raises(ValueError):
        log_loss(np.array([0.0, 2.0]), np.array([0.1, 0.9]))


def test_missing_values_take_the_training_mean_and_a_flag_of_their_own():
    filled, means = flag_missing(np.array([[1.0, np.nan], [3.0, 4.0]]))
    assert filled.tolist() == [[1.0, 4.0, 0.0, 1.0], [3.0, 4.0, 0.0, 0.0]]
    later, _ = flag_missing(np.array([[np.nan, 9.0]]), means)
    assert later.tolist() == [[2.0, 9.0, 1.0, 0.0]]  # the training mean, not the later rows' own
    never_seen, _ = flag_missing(np.array([[np.nan], [np.nan]]))
    assert never_seen.tolist() == [[0.0, 1.0], [0.0, 1.0]]
