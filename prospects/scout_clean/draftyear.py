"""First-round picks in their first pro seasons (TEST-PLAN-DRAFT-YEAR.md).

Does the frozen clean model forecast a pick at the end of his draft year (groups A to C), or of the season
after it (group D), at least as well as a forecast from his pick, age and school type alone? The clean odds
come in already made, from step D's frozen file. `run` makes the pick, age and school type odds from records
through each forecast date, writes every forecast once and reads the file back, and only then judges the six
seasons after each date.
"""
from __future__ import annotations

from collections import defaultdict
from math import log, nan
from pathlib import Path

import numpy as np

from prospects.scout_clean import frozen
from prospects.scout_clean.context import RATES
from prospects.scout_clean.evaluate import APPROVED, DEFAULT, RESAMPLES, SEED, members
from prospects.scout_clean.labels import career_outcomes
from prospects.scout_clean.odds import fit_nested, flag_missing, losses
from prospects.scout_clean.stints import FIRST_SEASON

WINDOW = 6
TOP = 100  # picks 1 to 100 overall train the comparator, and are reported again on their own
BETWEEN = "between the first and second rounds"
ROUNDS = {  # each lettered code in the 2012-2019 drafts: (drafts it appears in, group reported or None), by its pick numbers
    "C-A": ((2012,), BETWEEN),  # picks 32-60: compensation and competitive balance A together
    "C-B": ((2012,), None),  # picks 126-128, after the third round
    "CB-A": (range(2013, 2020), BETWEEN),  # competitive balance A
    "CB-B": (range(2013, 2020), "competitive balance B"),  # after the second round
    "1C": ((2018, 2019), BETWEEN),  # right after the first round
    "2C": ((2018, 2019), None),  # after the second round
    "SUP": (range(2013, 2016), None),  # one pick near 105
}


def round_group(code: str, year: int) -> str | None:
    """The group a pick's round is reported in, or None for a round left out. An unmapped code stops the run."""
    if code.isdecimal():
        return "first round" if code == "1" else None
    years, group = ROUNDS.get(code, ((), None))
    if year not in years:
        raise ValueError(f"draft round {code!r} in {year} is not mapped")
    return group


def group_of(player_id: int, year: int, clean: dict, seen: dict) -> str:
    """His group at the end of his draft year, from that year alone.

    A: in the clean model's class. B: signed, shown by a game that year at any level. C: signing unknown.
    """
    if (year, player_id) in clean:
        return "A"
    if player_id in seen.get(year, ()):
        return "B"
    return "C"


def features(pick) -> list:
    """Log overall pick, age on July 1 of the draft year, and high school (1) or not (0); missing stays missing."""
    return [log(pick.number), nan if pick.age is None else pick.age,
            nan if pick.high_school is None else float(pick.high_school)]


def class_members(stints, season: int, known) -> set:
    """Everyone in the clean model's class of `season`, in either role."""
    return {pid for role in RATES for pid in members([s for s in stints if s.role == role], role, season, known)}


class Comparator:
    """Pick, age and school type odds as of the end of `date`, from records through it.

    Trained on picks 1 to 100 of every draft from 2005 whose window had closed by then. For a forecast at the
    end of the draft year: the picks with a game that year. For one a season later (group D): the picks in
    the clean model's class that season, group D's own rule, read at their own date.
    """

    def __init__(self, picks, stints, known, date: int, second_year: bool):
        if any(s.season > date for s in stints):
            raise ValueError(f"a forecast as of {date} was given records from after it")
        self.drafts = range(FIRST_SEASON, date - WINDOW - second_year + 1)
        rows, tiers = [], []
        for draft in self.drafts:
            start = draft + second_year
            keep = (class_members(stints, start, known) if second_year
                    else {s.player_id for s in stints if s.season == draft})
            for pid, own in picks.items():
                for pick in own:
                    if pick.year == draft and pick.number <= TOP and pid in keep:
                        rows.append(features(pick))
                        tiers.append(sum(career_outcomes(pid, start, WINDOW, known)))
        x, self.means = flag_missing(np.array(rows, dtype=float))
        self.model = fit_nested(x, tiers, DEFAULT[1])
        self.size = len(tiers)
        self.rates = tuple(float(np.mean(np.array(tiers) >= k)) for k in (1, 2, 3))  # groups B and C's reference

    def odds(self, pick) -> tuple:
        x, _ = flag_missing(np.array([features(pick)], dtype=float), self.means)
        return tuple(float(p[0]) for p in self.model.predict(x))


def run(stints, picks, rejected, judge, clean, path, drafts=range(2012, 2020), second_year=range(2012, 2019)):
    """(SHA-256, {"rows", "comparators"}) with each row judged over the six seasons after its forecast.

    clean: (class season, player id) -> the frozen clean odds. Rows: every pick of `drafts` in the first
    round, a reported lettered round or the top 100 (groups A to C), and the picks of `second_year` in the
    clean class a season later (group D).
    """
    drafts, second_year, rejected = list(drafts), list(second_year), list(rejected)  # each is read many times below
    if not (drafts + second_year and all(type(year) is int for year in drafts + second_year)
            and set(drafts) <= set(APPROVED[WINDOW]) and set(second_year) <= set(APPROVED[WINDOW][:-1])):
        raise ValueError(f"drafts {drafts}, second-year drafts {second_year}: only whole-number drafts of the approved "
                         "classes are forecast, 2012 to 2019 in their draft year and 2012 to 2018 a season on")
    if Path(path).exists():
        raise FileExistsError(f"{path}: the forecast file is written once and never replaced")
    dates = sorted(set(drafts) | {year + 1 for year in second_year})
    seen = defaultdict(set)
    for stint in stints:
        seen[stint.season].add(stint.player_id)
    chosen = [(pid, pick) for pid, own in picks.items() for pick in own
              if (pick.year in drafts or pick.year in second_year)
              and (round_group(pick.round, pick.year) or pick.number <= TOP)]
    rows, comparators = [], []
    for date in dates:
        known_stints = [s for s in stints if s.season <= date]
        known = judge(known_stints, [row for row in rejected if int(row["season"]) <= date])
        for second in (False, True):
            draft = date - second
            if draft not in (second_year if second else drafts):
                continue
            model = Comparator(picks, known_stints, known, date, second)
            comparators.append({"forecast_after": date, "second_year": second, "size": model.size,
                                "drafts": [model.drafts[0], model.drafts[-1]], "rates": model.rates,
                                "fitted": [step.rate is None for step in model.model.steps]})  # else a flat rate
            for pid, pick in chosen:
                if pick.year != draft or (second and (date, pid) not in clean):
                    continue
                group = "D" if second else group_of(pid, date, clean, seen)
                rows.append({"player": pid, "draft": draft, "pick": pick.number, "round": pick.round,
                             "rounds": round_group(pick.round, draft), "high_school": pick.high_school,
                             "age": pick.age, "group": group, "forecast_after": date,
                             "clean": clean.get((date, pid)), "pick_age": model.odds(pick), "base": model.rates})
    digest = frozen.write(path, [{"rows": rows, "comparators": comparators, "record": {}}])
    made = frozen.read(path, digest)[0]
    for row in made["rows"]:  # known only afterwards: labels a subgroup of C on the reporting copy, never the file
        row["debuted_next"] = row["group"] == "C" and row["player"] in seen.get(row["draft"] + 1, ())
    for date in sorted({row["forecast_after"] for row in made["rows"]}):
        mine = [row for row in made["rows"] if row["forecast_after"] == date]
        window = range(date + 1, date + WINDOW + 1)
        final = judge([s for s in stints if s.season <= window[-1]],
                      [row for row in rejected if int(row["season"]) <= window[-1]],
                      players={row["player"] for row in mine}, window=window)
        for row in mine:
            row["outcome"] = career_outcomes(row["player"], date, WINDOW, final)
    return digest, made


def _interval(players, values, resamples: int, seed: int) -> tuple:
    """(low, high, players): the 95% interval of the mean of `values`, resampling whole players."""
    ids, index = np.unique(players, return_inverse=True)
    total, count = np.bincount(index, values), np.bincount(index)
    rng = np.random.default_rng(seed)
    draws = []
    for _ in range(resamples):
        pick = rng.integers(0, len(ids), len(ids))
        draws.append(total[pick].sum() / count[pick].sum())
    low, high = np.percentile(draws, [2.5, 97.5])
    return float(low), float(high), len(ids)


def paired(rows, model: str, against: str, resamples: int = RESAMPLES, seed: int = SEED):
    """The primary measure: the mean of the three log losses, `model` minus `against`, on rows both forecast."""
    both = [row for row in rows if row.get(model) is not None and row.get(against) is not None]
    if not both:
        return None

    def mean_loss(name):
        return np.mean([losses([float(row["outcome"][k]) for row in both], [row[name][k] for row in both])
                        for k in range(3)], axis=0)

    ours, theirs = mean_loss(model), mean_loss(against)
    low, high, players = _interval([row["player"] for row in both], ours - theirs, resamples, seed)
    return {"forecasts": len(both), "players": players, "loss": float(ours.mean()), "against": float(theirs.mean()),
            "difference": float(ours.mean() - theirs.mean()), "low": low, "high": high}


def grade_level(rows, model: str, resamples: int = RESAMPLES, seed: int = SEED):
    """The average grade `model` forecast beside the grade its players reached: both 100 x the mean of the three."""
    made = [row for row in rows if row.get(model) is not None]
    if not made:
        return None
    predicted = np.array([100 * np.mean(row[model]) for row in made])
    achieved = np.array([100 * np.mean([float(o) for o in row["outcome"]]) for row in made])
    low, high, players = _interval([row["player"] for row in made], predicted - achieved, resamples, seed)
    return {"forecasts": len(made), "players": players, "predicted": float(predicted.mean()),
            "achieved": float(achieved.mean()), "gap": float((predicted - achieved).mean()), "low": low, "high": high}


def verdict(result) -> str:
    if result is None:
        return "comparison unavailable"
    if result["low"] > 0:
        return "clean shown worse"
    if result["high"] < 0:
        return "clean shown better"
    return "uncertain"
