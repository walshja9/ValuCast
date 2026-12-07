"""Step D: dated forecasts, how their settings are chosen, and how the result is judged.

A forecast for a class is made from the records through that class's season and
nothing later. `Study.as_of` cuts the stint table at the forecast date before
anything else is built, so every reference, factor, shrinkage amount, missing
category, standardising and model comes from the cut table. Settings for a class
are chosen on earlier forecasts, each recreated from its own cut table.

Every candidate uses the same model form and the same training rule: every
class whose outcome window has closed by the forecast date. Only the inputs
differ.

    baseline       age, age for level, levels, playing time, draft pedigree
    clean          the baseline plus the shrunk three-season line, at one of three offset sizes
    interim        the registered single-season formula, refitted on the whole league (interim.py)
    plain pooling, one stop, and the clean model from this season only: reported for comparison

A candidate that cannot make a forecast says why (`Unavailable`). A comparison
with no forecast on both sides is unavailable, and an unavailable comparison
never counts as a pass.

A scored run takes only the approved classes. `forecasts` makes them, each from
what was known at its date; `frozen.run` writes every batch, reads it back under
its SHA-256, and only then calls `score`, which judges each class over its own
window and no further, grading only the players forecast. No class after 2019 is
forecast, and its settings cannot be chosen (2021 has been looked at twice),
except the sealed 2022 class for its one run: the pitchers, over four seasons
(TEST-PLAN-2022-PITCHERS.md).

Reading the outcomes of a class is reading career results. Nothing here runs on
real careers without the go.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from math import log, log1p, nan

import numpy as np

from prospects.scout_clean import interim
from prospects.scout_clean.context import RATES, league_means, level_age_norms, level_means
from prospects.scout_clean.factors import FIT_LEVELS, factor_tables
from prospects.scout_clean.labels import career_outcomes, established_through
from prospects.scout_clean.odds import fit_nested, flag_missing, losses
from prospects.scout_clean.pedigree import pedigree_for
from prospects.scout_clean.shrink import fit_n, shrunk_relative
from prospects.scout_clean.translate import SEASON_WEIGHTS, build_lines, eligible

MAX_AGE = 26  # under 26 on July 1 of the class season
SCALES = (0.0, 0.5, 1.0)  # none, half or all of the controlled level offset
PENALTIES = (0.1, 1.0, 10.0, 100.0)
DEFAULT = (0.5, 10.0)  # offset size and penalty where history is too short to choose them
LEVEL_FLAGS = ("A+", "AA", "AAA", "MLB")  # Single-A is the reference
CLEAN = {"clean": SEASON_WEIGHTS, "clean, this season only": (1.0,)}  # candidate -> season weights
CANDIDATES = ("baseline",) + tuple(CLEAN) + interim.ARMS
TARGET = 0.02  # the clean model must lower the baseline's log loss by at least this share
APPROVED = {6: range(2012, 2020), 4: range(2010, 2020)}  # window -> the classes a scored run may take
SEALED = ("pitcher", 4, 2022)  # the 2022 pitchers: one run of the frozen model on four-season odds, on Alex's word
LAST_CLASS = 2019
AGE_BANDS = ((21, "under 21"), (23, "21 or 22"), (MAX_AGE, "23 to 25"))
RESAMPLES, SEED = 2000, 20261206


def approved(role, classes, horizon) -> None:
    """Stop unless these are approved classes for this window, each once, or exactly the sealed 2022 pitchers."""
    classes = list(classes)
    if (role, horizon, classes) == (SEALED[0], SEALED[1], [SEALED[2]]):
        return
    if horizon not in APPROVED or not classes or len(set(classes)) < len(classes) or any(
            year not in APPROVED[horizon] for year in classes):
        raise ValueError(f"a scored run takes only the approved classes, 2012 to 2019 over six seasons and 2010 "
                         f"to 2019 over four, or the 2022 pitchers alone over four; asked for {role}s {classes} "
                         f"over {horizon}")


class Unavailable(Exception):
    """This candidate cannot make this forecast. The message says why."""


def members(stints, role: str, season: int, known) -> list:
    """The class of `season` for one role: under 26, a Single-A to Triple-A stop in his primary role, not yet established."""
    stops: dict = defaultdict(list)
    for stint in stints:
        if stint.season == season and stint.level in FIT_LEVELS and eligible(stint, role):
            stops[stint.player_id].append(stint)
    return sorted(player_id for player_id, own in stops.items()
                  if all(s.age_basis != "disputed" and s.age < MAX_AGE for s in own)
                  and not established_through(player_id, season, known))


def _number(value) -> float:
    return nan if value is None else float(value)


def baseline_row(line, pick) -> list:
    """Age, age for level, playing time, highest and main level, then pick, draft age, school type, years since.

    A value that is not known is left missing; `flag_missing` makes "missing" a category of its own, so
    "no draft record found" and "school type unclear" are each told apart.
    """
    row = [_number(line.age), _number(line.age_for_level), log1p(line.volume)]
    row += [float(line.highest_level == level) for level in LEVEL_FLAGS]
    row += [float(line.main_level == level) for level in LEVEL_FLAGS]
    row += [nan] * 4 if pick is None else [log(pick.number), _number(pick.age), _number(pick.high_school),
                                           float(line.season - pick.year)]
    if line.role == "pitcher":
        row += [_number(line.start_share), log1p(line.appearances)]
    return row


def line_row(line, amounts: dict) -> list:
    """Each stat on the MLB scale after shrinking toward the league baseline; missing when he had no chances."""
    return [line.stats[stat].par + shrunk_relative(line.stats[stat], amounts[stat]) if stat in line.stats else nan
            for stat in RATES[line.role]]


@dataclass
class Forecast:
    odds: dict  # player id -> (established, regular or rotation, star)
    trained_on: tuple  # the classes the model was fitted on
    rows: int  # training rows
    skipped: dict  # earlier class -> why this candidate could not train on it
    cannot: dict  # player in the forecast class -> why this candidate has no forecast for him


class _AsOf:
    """Everything known at the end of one season. It is only ever given records through that season."""

    def __init__(self, stints, picks, year: int, known):
        self.stints, self.picks, self.year, self.known = stints, picks, year, known
        self.league, self.level, self.norms = league_means(stints), level_means(stints), level_age_norms(stints)
        self.by_role = {role: [s for s in stints if s.role == role] for role in RATES}
        self.seasons = sorted({s.season for s in stints})
        self.first: dict = {}  # player id -> first season he appears in
        for stint in stints:
            self.first[stint.player_id] = min(stint.season, self.first.get(stint.player_id, stint.season))
        self._kept: dict = {}

    def _once(self, key, build):
        if key not in self._kept:
            self._kept[key] = build()
        return self._kept[key]

    def members(self, role, season) -> list:
        return self._once(("members", role, season), lambda: members(self.by_role[role], role, season, self.known))

    def _lines(self, role, season, scale, weights) -> dict:
        factors = self._once(("factors", role), lambda: {
            stat: cell["levels"] for stat, cell in factor_tables(self.stints, role, [self.year])[self.year].items()
        }) if scale else {}
        try:
            return build_lines(self.by_role[role], role, season, self.league, self.level, self.norms, factors,
                               scale=scale, season_weights=weights)
        except ValueError as reason:  # a level with too few moves by this date has no factor
            raise Unavailable(f"{reason} by {self.year}") from None

    def _amounts(self, role, scale, weights) -> dict:
        """stat -> the shrinkage amount, fitted on every pair of consecutive seasons that ends by this date."""
        current, following = {}, {}
        for season in range(self.seasons[0], self.year):
            later = self._lines(role, season + 1, scale, (1.0,))
            for player_id, line in self._lines(role, season, scale, weights).items():
                if line.highest_level != "MLB":
                    current[(player_id, season)] = line
                    if player_id in later:
                        following[(player_id, season)] = later[player_id]
        try:
            return {stat: fit_n(current, following, stat)["n"] for stat in RATES[role]}
        except ZeroDivisionError:
            raise Unavailable(f"no pair of consecutive seasons to fit a shrinkage amount by {self.year}") from None

    def _rows(self, role) -> dict:
        return self._once(("rows", role), lambda: interim.rows(self.by_role[role], role))

    def _interim_table(self, role, season):
        """The whole-league Step D refit: the registered table for one class, from records through its season.

        Every eligible line through that season sets the references and the level-factor pairs, the players
        being forecast included. The registered role, workload and league rules apply. Returns the table, or
        the reason there is none.
        """
        through = {s: lines for s, lines in self._rows(role).items() if s <= season}
        return interim.tables(through, role, [season], excluded=())[season]

    def profile(self, role, season) -> dict:
        """player id -> how the reports group him: main level, age band, draft record found, one stop or several."""
        lines = self._lines(role, season, 0.0, SEASON_WEIGHTS)
        stops = Counter(s.player_id for s in self.by_role[role]
                        if s.season == season and s.level in FIT_LEVELS and eligible(s, role))
        found = {}
        for player_id in self.members(role, season):
            age = lines[player_id].age
            found[player_id] = {
                "level": lines[player_id].main_level,
                "age band": "unknown" if age is None else next(
                    (name for limit, name in AGE_BANDS if age < limit), f"{MAX_AGE} or older"),
                "drafted": pedigree_for(self.picks, player_id, self.first[player_id], known_by=season) is not None,
                "stops": "one stop" if stops[player_id] == 1 else "several stops"}
        return found

    def inputs(self, role, candidate, season, scale) -> tuple:
        """(player ids, their input rows, player id -> why he has none) for the class of `season`."""
        key = (role, candidate, season, scale if candidate in CLEAN else None)
        return self._once(("inputs",) + key, lambda: self._inputs(role, candidate, season, scale))

    def _inputs(self, role, candidate, season, scale) -> tuple:
        ids, rows, cannot = self.members(role, season), {}, {}
        if candidate in interim.ARMS:
            table = None
            if candidate == "interim":
                table = self._once(("table", role, season), lambda: self._interim_table(role, season))
                if not isinstance(table, dict):
                    raise Unavailable(f"no interim level factors through {season} ({table})")
            own = interim.by_player(self._rows(role).get(season, ()))
            for player_id in ids:
                try:
                    row = interim.vector(own.get(player_id, []), role, candidate, table)
                except ValueError as reason:
                    cannot[player_id] = str(reason)
                    continue
                if row is None:
                    cannot[player_id] = "no qualifying stop"
                else:
                    rows[player_id] = row
        else:
            weights = CLEAN.get(candidate, SEASON_WEIGHTS)
            size = scale if candidate in CLEAN else 0.0
            amounts = (self._once(("amounts", role, size, weights), lambda: self._amounts(role, size, weights))
                       if candidate in CLEAN else None)
            lines = self._lines(role, season, size, weights)
            for player_id in ids:
                pick = pedigree_for(self.picks, player_id, self.first[player_id], known_by=season)
                rows[player_id] = baseline_row(lines[player_id], pick) + (
                    line_row(lines[player_id], amounts) if amounts else [])
        kept = [player_id for player_id in ids if player_id in rows]
        return kept, np.array([rows[player_id] for player_id in kept], dtype=float), cannot


def compare(rows, model: str, against: str, outcome: int = 0, resamples: int = RESAMPLES, seed: int = SEED):
    """Pooled log loss of `model` minus that of `against`, on the forecasts both made, or None when there are none.

    rows hold "player", "outcome" (established, regular, star) and each candidate's three odds, or None where
    it made no forecast. The 95% interval resamples whole players, so a player in several classes moves as one.
    """
    paired = [row for row in rows if row.get(model) is not None and row.get(against) is not None]
    if not paired:
        return None
    results = [float(row["outcome"][outcome]) for row in paired]
    ours = losses(results, [row[model][outcome] for row in paired])
    theirs = losses(results, [row[against][outcome] for row in paired])
    players, index = np.unique([row["player"] for row in paired], return_inverse=True)
    gap, count = np.bincount(index, ours - theirs), np.bincount(index)
    rng = np.random.default_rng(seed)
    draws = []
    for _ in range(resamples):
        pick = rng.integers(0, len(players), len(players))
        draws.append(gap[pick].sum() / count[pick].sum())
    low, high = np.percentile(draws, [2.5, 97.5])
    return {"forecasts": len(paired), "players": len(players), "loss": float(ours.mean()),
            "against": float(theirs.mean()), "difference": float(ours.mean() - theirs.mean()),
            "low": float(low), "high": float(high)}


def verdict(rows, resamples: int = RESAMPLES, seed: int = SEED) -> dict:
    """The two conditions for one role, on the main outcome (established).

    A: the clean model's log loss is at least 2% below the baseline's and the interval for the difference is
       wholly below zero.
    B: against interim pooling, on the forecasts both made, the clean model is not shown worse.
    It passes only when it wins A and B is available and does not show harm.
    """
    a = compare(rows, "clean", "baseline", resamples=resamples, seed=seed)
    b = compare(rows, "clean", "interim", resamples=resamples, seed=seed)
    if a is None:
        against_baseline, gain = "comparison unavailable", None
    else:
        gain = 1 - a["loss"] / a["against"]
        against_baseline = ("wins" if a["high"] < 0 and gain >= TARGET else
                            "misses the 2% target" if a["high"] < 0 else "improvement not shown")
    against_interim = ("comparison unavailable" if b is None else "shown worse" if b["low"] > 0 else
                       "shown better" if b["high"] < 0 else "difference uncertain")
    return {"A": against_baseline, "gain": gain, "baseline": a, "B": against_interim, "interim": b,
            "passes": against_baseline == "wins" and against_interim in ("shown better", "difference uncertain")}


class Study:
    """The stint table, the draft picks and a way to judge careers; forecasts as of any season end.

    judge(stints, rejected, players=None, window=None) returns a `labels.Careers`. The real run passes
    `labels.careers` with the saved final totals; a rehearsal on real inputs passes one that makes careers up,
    so that no real career is read.
    """

    def __init__(self, stints, picks, rejected=(), *, judge):
        self.stints, self.picks, self.rejected, self.judge = list(stints), picks, list(rejected), judge
        self._dates: dict = {}
        self._forecasts: dict = {}

    def as_of(self, year: int) -> _AsOf:
        if year > LAST_CLASS and year != SEALED[2]:
            raise ValueError(f"no class after {LAST_CLASS} is forecast or has settings chosen but the sealed 2022 "
                             "class: 2020 has none and 2021 is not scored")
        if year not in self._dates:
            known = [s for s in self.stints if s.season <= year]  # nothing after the date goes any further
            lost = [row for row in self.rejected if int(row["season"]) <= year]
            self._dates[year] = _AsOf(known, self.picks, year, self.judge(known, lost))
        return self._dates[year]

    def forecast(self, role, candidate, year, horizon, scale=DEFAULT[0], penalty=DEFAULT[1]) -> Forecast:
        """Odds for the class of `year`, fitted on every class whose `horizon`-season window has closed by `year`."""
        key = (role, candidate, year, horizon, scale if candidate in CLEAN else None, penalty)
        if key not in self._forecasts:
            self._forecasts[key] = self._forecast(self.as_of(year), role, candidate, horizon, scale, penalty)
        return self._forecasts[key]

    @staticmethod
    def _forecast(date, role, candidate, horizon, scale, penalty) -> Forecast:
        x, tiers, used, skipped = [], [], [], {}
        for season in date.seasons:
            if season > date.year - horizon or not date.members(role, season):
                continue
            try:
                ids, rows, _ = date.inputs(role, candidate, season, scale)
            except Unavailable as reason:
                skipped[season] = str(reason)
                continue
            if ids:
                x.append(rows)
                tiers += [sum(career_outcomes(player_id, season, horizon, date.known)) for player_id in ids]
                used.append(season)
        if not used:
            reasons = "; ".join(f"{season}: {why}" for season, why in skipped.items())
            raise Unavailable(f"no class to train on by {date.year}" + (f" ({reasons})" if reasons else ""))
        ids, rows, cannot = date.inputs(role, candidate, date.year, scale)
        if not ids:
            raise Unavailable(f"no player to forecast in {date.year}")
        filled, means = flag_missing(np.vstack(x))
        odds = fit_nested(filled, np.array(tiers), penalty).predict(flag_missing(rows, means)[0])
        return Forecast({player_id: tuple(float(step[i]) for step in odds) for i, player_id in enumerate(ids)},
                        tuple(used), len(tiers), skipped, cannot)

    def choose(self, role, candidate, year, horizon) -> tuple:
        """((offset size, penalty), why) for the class of `year`.

        The two latest classes whose outcomes are known by `year` are forecast again under every setting, each
        as of its own season, and the setting with the lowest pooled log loss on "established" is used. When
        either cannot be recreated, the defaults stand.
        """
        grid = [(scale, penalty) for scale in (SCALES if candidate in CLEAN else DEFAULT[:1]) for penalty in PENALTIES]
        known = self.as_of(year).known
        scores = {}
        for setting in grid:
            total, count = 0.0, 0
            for season in (year - horizon - 1, year - horizon):
                try:
                    made = self.forecast(role, candidate, season, horizon, *setting)
                except Unavailable as reason:
                    return DEFAULT, f"defaults: the {season} forecast cannot be recreated ({reason})"
                results = [float(career_outcomes(player_id, season, horizon, known)[0]) for player_id in made.odds]
                total += losses(results, [odds[0] for odds in made.odds.values()]).sum()
                count += len(results)
            scores[setting] = total / count
        best = min(grid, key=scores.get)
        return best, f"chosen on the {year - horizon - 1} and {year - horizon} classes, log loss {scores[best]:.4f}"

    def forecasts(self, role, classes, horizon, candidates=CANDIDATES) -> tuple:
        """(rows, log): one row per player and class with each candidate's odds and his report groups; what each
        candidate used. Only approved classes; each forecast is made from what was known at its date. No
        scored outcome is read.
        """
        approved(role, classes, horizon)
        rows, record = [], {}
        for year in classes:
            made = {}
            for candidate in candidates:
                try:
                    setting, why = self.choose(role, candidate, year, horizon)
                    made[candidate] = self.forecast(role, candidate, year, horizon, *setting)
                except Unavailable as reason:
                    record[(candidate, year)] = {"forecast": None, "why": str(reason)}
                    continue
                f = made[candidate]
                record[(candidate, year)] = {
                    "offset": setting[0] if candidate in CLEAN else None, "penalty": setting[1], "settings": why,
                    "trained_on": f.trained_on, "training_rows": f.rows, "forecasts": len(f.odds),
                    "skipped": f.skipped, "cannot": len(f.cannot), "why_not": dict(Counter(f.cannot.values()))}
            profile = self.as_of(year).profile(role, year)
            for player_id in self.as_of(year).members(role, year):
                rows.append({"player": player_id, "class": year, **profile[player_id],
                             **{candidate: f.odds.get(player_id) for candidate, f in made.items()}})
        return rows, record

    def score(self, rows, role, horizon) -> list:
        """The rows with each player's outcome over the `horizon` seasons after his class, as new rows.

        Each class is judged on records through the end of its window and no further, and only its own players
        are graded, in those seasons.
        """
        classes = sorted({row["class"] for row in rows})
        approved(role, classes, horizon)
        scored = []
        for year in classes:
            last, mine = year + horizon, [row for row in rows if row["class"] == year]
            known = self.judge([s for s in self.stints if s.season <= last],
                               [row for row in self.rejected if int(row["season"]) <= last],
                               players={row["player"] for row in mine}, window=range(year + 1, last + 1))
            scored += [{**row, "outcome": career_outcomes(row["player"], year, horizon, known)} for row in mine]
        return scored
