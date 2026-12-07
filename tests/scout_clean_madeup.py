"""A made-up baseball world for rehearsing step D. No real player, season or career is in it.

Prospects enter at Single-A, climb, wash out or simply leave, and some reach MLB, where better players play
more. Some seasons are cut short. Older organisation players fill out every minor-league level.
Extra MLB players make each season's record whole, so that a career can be judged in it. Like the real record, there is no minor-league season
in 2020 and the MLB season that year is 60 games. The simulation starts well before the first kept season, so
the first kept season is already a full one.
"""
from functools import lru_cache
from math import ceil

import numpy as np

from prospects.scout_clean.labels import GAMES
from prospects.scout_clean.pedigree import Pick
from prospects.scout_clean.stints import Stint

LEVELS = ("A", "A+", "AA", "AAA", "MLB")
LEAGUES = {"A": ("MID", "SAL"), "A+": ("CAL", "FSL"), "AA": ("EAS", "TEX"), "AAA": ("INT", "PCL"), "MLB": ("AL", "NL")}


def _hitting(rng, pa, level, talent):
    k = float(np.clip(0.19 + 0.025 * level - 0.02 * talent, 0.05, 0.45))
    bb = float(np.clip(0.09 - 0.004 * level + 0.01 * talent, 0.02, 0.2))
    hr = float(np.clip(0.03 - 0.003 * level + 0.008 * talent, 0.003, 0.08))
    in_play = 1 - k - bb - hr - 0.017
    hit = in_play * float(np.clip(0.31 - 0.004 * level + 0.008 * talent, 0.2, 0.4))
    so, walks, hbp, sf, homers, singles, doubles, triples, _ = map(int, rng.multinomial(
        pa, [k, bb, 0.010, 0.007, hr, 0.75 * hit, 0.22 * hit, 0.03 * hit, in_play - hit]))
    steals = int(rng.poisson(0.03 * pa))
    return dict(plateAppearances=pa, atBats=pa - walks - hbp - sf, hits=singles + doubles + triples + homers,
                doubles=doubles, triples=triples, homeRuns=homers, baseOnBalls=walks, strikeOuts=so, hitByPitch=hbp,
                sacFlies=sf, sacBunts=0, stolenBases=steals, caughtStealing=steals // 3)


def _pitching(rng, bf, level, talent, starter):
    k = float(np.clip(0.23 - 0.02 * level + 0.03 * talent, 0.05, 0.45))
    bb = float(np.clip(0.085 + 0.004 * level - 0.01 * talent, 0.02, 0.2))
    hr = float(np.clip(0.022 + 0.003 * level - 0.004 * talent, 0.003, 0.08))
    in_play = 1 - k - bb - hr - 0.01
    so, walks, hbp, homers, hits, outs = map(int, rng.multinomial(bf, [k, bb, 0.01, hr, 0.3 * in_play, 0.7 * in_play]))
    games = max(1, round(bf / 24) if starter else round(bf / 5))
    return dict(outs=so + outs, battersFaced=bf, strikeOuts=so, baseOnBalls=walks, hits=hits + homers,
                homeRuns=homers, hitBatsmen=hbp, gamesPlayed=games, gamesStarted=games if starter else 0,
                earnedRuns=int(rng.poisson(0.25 * (hits + walks + hbp) + 1.4 * homers)))


def _role(rng, role, first, last, rookies, warmup, id_base):
    counts = _hitting if role == "hitter" else _pitching
    stints, picks, players, next_id = [], {}, [], id_base

    def line(p, season, level, volume):
        if volume < 1 or season < first:
            return
        age = p["born"] + season
        args = (rng, int(volume), level, p["talent"]) + ((p["starter"],) if role == "pitcher" else ())
        stints.append(Stint(p["id"], season, LEVELS[level], LEAGUES[LEVELS[level]][p["id"] % 2], age, role, counts(*args),
                            position="SS" if role == "hitter" else "P", reported_age=int(age)))

    for season in range(first - warmup, last + 1):
        for veteran in (False,) * rookies + (True,) * (rookies // 4):
            next_id += 1
            age = rng.uniform(26, 30) if veteran else rng.uniform(18, 23)
            p = dict(id=next_id, talent=rng.normal(-0.5, 0.7) if veteran else rng.normal(), born=age - season,
                     level=int(rng.integers(0, 4)) if veteran else 0, veteran=veteran, stuck=0,
                     starter=bool(rng.random() < 0.6))
            players.append(p)
            if not veteran and rng.random() < 0.75:
                year = season - int(rng.random() < 0.3)
                picks[p["id"]] = [Pick(year, int(np.clip(600 - 250 * p["talent"] + rng.normal(0, 300), 1, 1500)), "1",
                                       None if rng.random() < 0.1 else bool(age < 19.5), age - (season - year))]
        staying = []
        for p in players:
            age, level, t = p["born"] + season, p["level"], p["talent"]
            if level == 4:  # MLB: better players play more; 2020 is 60 games of 162
                full = (rng.normal(380 + 130 * t, 90) if role == "hitter" else
                        rng.normal(420 + 180 * t, 120) if p["starter"] else rng.normal(200 + 80 * t, 60))
                volume = float(np.clip(full, 15, 720)) * (60 / 162 if season == 2020 else 1)
                line(p, season, 4, volume)
                if age < 34 and not (full < 150 and rng.random() < 0.5):
                    staying.append(p)
                continue
            if season == 2020:  # no minor-league season
                staying.append(p)
                continue
            volume = rng.integers(350, 560) if role == "hitter" or p["starter"] else rng.integers(180, 300)
            if rng.random() < 0.08:  # a season cut short
                volume = volume // 10
            if p["veteran"]:
                line(p, season, level, volume)
                p["level"] = int(np.clip(level + rng.integers(-1, 2), 0, 3))
                if age < 32 and rng.random() < 0.7:
                    staying.append(p)
                continue
            moved = rng.random() < 0.25 and t + rng.normal(0, 0.7) > -0.3  # promoted in mid-season: two stops
            if moved:
                line(p, season, level, 0.55 * volume)
                line(p, season, level + 1, 0.45 * volume)
            else:
                line(p, season, level, volume)
                moved = t + rng.normal(0, 0.8) > 0.1 + 0.25 * level
            p["stuck"] = 0 if moved else p["stuck"] + 1
            p["level"] = level + int(moved)
            if p["stuck"] < 3 and age < 29 and rng.random() > 0.12:  # some leave the game for no reason on the page
                staying.append(p)
        players = staying
    return stints, picks


# A league-average regular, and the pitching he faced: every balanced count matches.
BATTING = dict(plateAppearances=600, atBats=540, hits=140, doubles=28, triples=3, homeRuns=18, baseOnBalls=50,
               strikeOuts=140, hitByPitch=6, sacFlies=4, sacBunts=0, stolenBases=8, caughtStealing=3)
PITCHING = dict(outs=404, battersFaced=600, strikeOuts=140, baseOnBalls=50, hits=140, homeRuns=18, hitBatsmen=6,
                gamesPlayed=30, gamesStarted=30, earnedRuns=64)
PAIRS = (("plateAppearances", "battersFaced"), ("hits", "hits"), ("homeRuns", "homeRuns"),
         ("baseOnBalls", "baseOnBalls"), ("strikeOuts", "strikeOuts"), ("hitByPitch", "hitBatsmen"))


def _whole(stints, first, last, lines=320, volume=190_000):
    """Extra MLB lines so each season's record is whole, as the real one is.

    Each side is topped up with league-average regulars to at least 320 lines and 190,000 plate appearances
    or batters faced (scaled for 2020), then one line a side takes up the difference, so that every batting
    event is met by a pitching one. The extra players never appear in the minors.
    """
    extra = []
    for season in range(first, last + 1):
        side = {role: [s for s in stints if s.season == season and s.level == "MLB" and s.role == role]
                for role in ("hitter", "pitcher")}
        target = ceil(volume * GAMES.get(season, 162) / 162)
        for role, counts, base, faced in (("hitter", BATTING, 5_000_000, "plateAppearances"),
                                          ("pitcher", PITCHING, 6_000_000, "battersFaced")):
            short = target - sum(s.counts[faced] for s in side[role])
            side[role] += [Stint(base + season * 1000 + i, season, "MLB", "AL", 30.0, role, dict(counts))
                           for i in range(max(0, lines - len(side[role]), ceil(short / counts[faced])))]
        gap = {bat: sum(s.counts[bat] for s in side["hitter"]) - sum(s.counts[pit] for s in side["pitcher"])
               for bat, pit in PAIRS}
        add = {bat: max(0, -g) for bat, g in gap.items()}
        batting = dict(BATTING, **add, atBats=max(0, add["plateAppearances"] - add["baseOnBalls"] - add["hitByPitch"]))
        pitching = dict(PITCHING, **{pit: max(0, gap[bat]) for bat, pit in PAIRS})
        pitching.update(outs=max(1, round(0.7 * pitching["battersFaced"])))
        pitching.update(earnedRuns=round(pitching["outs"] / 27 * 4.5))
        side["hitter"].append(Stint(5_999_000 + season, season, "MLB", "AL", 30.0, "hitter", batting))
        side["pitcher"].append(Stint(6_999_000 + season, season, "MLB", "AL", 30.0, "pitcher", pitching))
        extra += [s for role in side.values() for s in role if s.player_id >= 5_000_000]
    return extra


@lru_cache(maxsize=None)
def world(seed=7, first=2005, last=2025, rookies=150, warmup=12):
    """(stints, picks) for hitters and pitchers, seasons `first` to `last`. Each MLB season's record is whole."""
    rng = np.random.default_rng(seed)
    hitters, picks = _role(rng, "hitter", first, last, rookies, warmup, 0)
    pitchers, more = _role(rng, "pitcher", first, last, rookies, warmup, 1_000_000)
    return hitters + pitchers + _whole(hitters + pitchers, first, last), {**picks, **more}
