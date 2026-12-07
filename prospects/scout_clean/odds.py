"""The odds model.

Three yes-or-no questions, each a logistic regression with a ridge penalty:
is he established; given that, is he a regular or in a rotation; given that,
is he a star. The three answers are multiplied through, so the odds of a star
can never exceed the odds of a regular.

Inputs are standardised on the training rows, and those means and spreads are
kept with the model, so a forecast never depends on who else is forecast. The
intercept is not penalised. A step with too few cases on either side is not
fitted: it uses the plain rate among the players who got that far.

A fit that has not converged stops the run. Each step of the fit is shortened
until it improves the fit, because a full step can run away when one group is
nearly all "yes" or all "no".

A missing input is filled with the training mean and given a 0/1 column of its
own, so "missing" is a category the model can weigh.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

MIN_CASES = 20  # of each answer, before a step is fitted


def _sigmoid(z) -> np.ndarray:
    return 1 / (1 + np.exp(-np.clip(z, -50, 50)))


@dataclass
class YesNo:
    means: np.ndarray
    scales: np.ndarray
    intercept: float
    coefficients: np.ndarray  # on the standardised inputs
    rate: float | None = None  # set when the step was not fitted

    def predict(self, x) -> np.ndarray:
        x = np.asarray(x, dtype=float)
        if self.rate is not None:
            return np.full(len(x), self.rate)
        return _sigmoid(self.intercept + ((x - self.means) / self.scales) @ self.coefficients)


def flag_missing(x, means=None) -> tuple[np.ndarray, np.ndarray]:
    """x with each missing value replaced by the training mean, then one 0/1 column per input marking it.

    Returns the widened matrix and the means used. Pass the training means back in for later rows.
    """
    x = np.asarray(x, dtype=float)
    missing = ~np.isfinite(x)
    if means is None:
        seen = (~missing).sum(axis=0)
        means = np.where(missing, 0.0, x).sum(axis=0) / np.maximum(seen, 1)  # 0 for an input never seen
    return np.column_stack([np.where(missing, means, x), missing.astype(float)]), means


def fit_yes_no(x, y, penalty: float, iterations: int = 100) -> YesNo:
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    if np.isnan(x).any():
        raise ValueError("an input value is missing; flag_missing gives it a category of its own")
    means, scales = x.mean(axis=0), x.std(axis=0)
    flat = scales == 0
    scales[flat] = 1.0
    design = np.column_stack([np.ones(len(x)), (x - means) / scales])
    ridge = np.diag([0.0] + [penalty] * x.shape[1])
    beta = np.zeros(design.shape[1])
    beta[0] = np.log(np.clip(y.mean(), 1e-6, 1 - 1e-6) / (1 - np.clip(y.mean(), 1e-6, 1 - 1e-6)))

    def loss(b):
        z = design @ b
        return np.logaddexp(0, z).sum() - y @ z + 0.5 * b @ ridge @ b

    for _ in range(iterations):
        p = _sigmoid(design @ beta)
        gradient = design.T @ (y - p) - ridge @ beta
        hessian = (design * (p * (1 - p))[:, None]).T @ design + ridge + 1e-9 * np.eye(len(beta))
        step = np.linalg.solve(hessian, gradient)
        here = loss(beta)
        while loss(beta + step) > here and np.max(np.abs(step)) >= 1e-9:
            step = step / 2
        beta += step
        if np.max(np.abs(step)) < 1e-9:
            break
    else:
        raise ValueError(f"the odds fit did not converge in {iterations} steps")
    coefficients = beta[1:]
    coefficients[flat] = 0.0
    return YesNo(means, scales, float(beta[0]), coefficients)


@dataclass
class Nested:
    steps: list  # established; regular or rotation given established; star given that

    def predict(self, x) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        established = self.steps[0].predict(x)
        regular = established * self.steps[1].predict(x)
        return established, regular, regular * self.steps[2].predict(x)


def fit_nested(x, tiers, penalty: float) -> Nested:
    """tiers: 0 none, 1 established, 2 regular or rotation, 3 star, one per row of x."""
    x, tiers = np.asarray(x, dtype=float), np.asarray(tiers)
    steps = []
    rows = np.ones(len(tiers), dtype=bool)
    for level in (1, 2, 3):
        reached = tiers[rows] >= level
        if min(reached.sum(), (~reached).sum()) < MIN_CASES:
            width = x.shape[1]
            steps.append(YesNo(np.zeros(width), np.ones(width), 0.0, np.zeros(width),
                               rate=float(reached.mean()) if rows.any() else 0.0))
        else:
            steps.append(fit_yes_no(x[rows], reached, penalty))
        rows = tiers >= level
    return Nested(steps)


def losses(outcome, probability) -> np.ndarray:
    """The log loss of each forecast against its own outcome."""
    outcome, p = np.asarray(outcome, dtype=float), np.asarray(probability, dtype=float)
    if outcome.ndim != 1 or p.shape != outcome.shape or not len(outcome):
        raise ValueError("scoring needs one probability for each outcome, as two plain lists of the same length")
    if not np.isin(outcome, (0, 1)).all() or not (np.isfinite(p) & (p >= 0) & (p <= 1)).all():
        raise ValueError("outcomes must be 0 or 1, and probabilities finite and between 0 and 1")
    p = np.clip(p, 1e-12, 1 - 1e-12)
    return -(outcome * np.log(p) + (1 - outcome) * np.log(1 - p))


def log_loss(outcome, probability) -> float:
    return float(losses(outcome, probability).mean())
