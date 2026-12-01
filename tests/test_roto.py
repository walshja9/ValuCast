import unittest
from statistics import pstdev

from league_values import (
    CategorySpec, Direction, LeagueConfig, PlayerPool, PlayerProjection,
    ScoringMode, ValuationEngine, value_players,
)


class TestRotoSGP(unittest.TestCase):
    def test_roto_mode_ranks_by_sgp(self):
        league = LeagueConfig(
            name="Roto", scoring_mode=ScoringMode.ROTO,
            categories=(
                CategorySpec(id="HR", label="HR", pool=PlayerPool.HITTER, stat="HR"),
                CategorySpec(id="SB", label="SB", pool=PlayerPool.HITTER, stat="SB"),
            ),
        )
        players = [
            {"id": "power", "name": "Power", "pool": "hitter", "stats": {"HR": 40, "SB": 5}},
            {"id": "speed", "name": "Speed", "pool": "hitter", "stats": {"HR": 10, "SB": 40}},
            {"id": "balanced", "name": "Balanced", "pool": "hitter", "stats": {"HR": 25, "SB": 22}},
        ]
        results = value_players(players, league)
        self.assertEqual(len(results), 3)
        for r in results:
            self.assertIsNotNone(r.total_value)

    def test_roto_lower_is_better(self):
        league = LeagueConfig(
            name="Roto ERA", scoring_mode=ScoringMode.ROTO,
            categories=(
                CategorySpec(
                    id="ERA", label="ERA", pool=PlayerPool.PITCHER,
                    numerator_stats=("ER",), denominator_stats=("IP",),
                    ratio_multiplier=9, direction=Direction.LOWER_IS_BETTER, baseline=4.00,
                ),
            ),
        )
        players = [
            {"id": "ace", "name": "Ace", "pool": "pitcher", "stats": {"ER": 50, "IP": 180}},
            {"id": "bad", "name": "Bad", "pool": "pitcher", "stats": {"ER": 90, "IP": 180}},
        ]
        results = value_players(players, league)
        self.assertEqual(results[0].name, "Ace")

    def test_roto_mixed_pools(self):
        league = LeagueConfig(
            name="Roto Mixed", scoring_mode=ScoringMode.ROTO,
            categories=(
                CategorySpec(id="HR", label="HR", pool=PlayerPool.HITTER, stat="HR"),
                CategorySpec(id="K", label="K", pool=PlayerPool.PITCHER, stat="K"),
            ),
        )
        players = [
            {"id": "h1", "name": "Hitter", "pool": "hitter", "stats": {"HR": 30}},
            {"id": "p1", "name": "Pitcher", "pool": "pitcher", "stats": {"K": 200}},
        ]
        results = value_players(players, league)
        self.assertEqual(len(results), 2)

    def test_roto_single_player_gets_zero(self):
        league = LeagueConfig(
            name="Roto Solo", scoring_mode=ScoringMode.ROTO,
            categories=(
                CategorySpec(id="HR", label="HR", pool=PlayerPool.HITTER, stat="HR"),
            ),
        )
        results = value_players(
            [{"id": "solo", "name": "Solo", "pool": "hitter", "stats": {"HR": 30}}],
            league,
        )
        self.assertEqual(results[0].total_value, 0.0)

    def test_roto_scale_matches_h2h_range_and_preserves_sgp_order(self):
        league = LeagueConfig(
            name="Invented mixed Roto pool", scoring_mode=ScoringMode.ROTO,
            categories=(
                CategorySpec(id="HR", label="HR", pool=PlayerPool.HITTER, stat="HR"),
                CategorySpec(id="SB", label="SB", pool=PlayerPool.HITTER, stat="SB", weight=1.3),
                CategorySpec(id="K", label="K", pool=PlayerPool.PITCHER, stat="K", weight=0.9),
                CategorySpec(
                    id="ERA", label="ERA", pool=PlayerPool.PITCHER,
                    numerator_stats=("ER",), denominator_stats=("IP",),
                    ratio_multiplier=9, direction=Direction.LOWER_IS_BETTER,
                    baseline=4.0, weight=1.1,
                ),
            ),
        )
        players = [
            PlayerProjection(
                f"h-{i}", f"Hitter {i}", PlayerPool.HITTER,
                {"HR": 5 + i / 16, "SB": (i * 7) % 47},
            )
            for i in range(400)
        ] + [
            PlayerProjection(
                f"p-{i}", f"Pitcher {i}", PlayerPool.PITCHER,
                {"K": 50 + i / 2, "ER": 20 + (i * 11) % 53, "IP": 180},
            )
            for i in range(300)
        ]
        engine = ValuationEngine()
        unscaled = {player.id: {} for player in players}
        unit_ratios = []
        for category in league.categories:
            eligible = [player for player in players if category.applies_to(player.pool)]
            impacts = engine._category_impacts(category, eligible)
            observed = [value for value in impacts.values() if value is not None]
            denominator = (max(observed) - min(observed)) / (len(observed) - 1)
            unit_ratios.append(pstdev(observed) / denominator)
            for player in players:
                unscaled[player.id][category.id] = impacts.get(player.id, 0.0) * category.weight / denominator

        scaled = engine.value_players(players, league)
        unit = sum(unit_ratios) / len(unit_ratios)
        expected_order = sorted(players, key=lambda player: sum(unscaled[player.id].values()), reverse=True)
        self.assertEqual([result.player.id for result in scaled], [player.id for player in expected_order])
        for result in scaled:
            self.assertAlmostEqual(result.total_value, sum(unscaled[result.player.id].values()) / unit)
            for category_id, value in result.category_values.items():
                self.assertAlmostEqual(value, unscaled[result.player.id][category_id] / unit)

        h2h = engine.value_players(players, LeagueConfig(
            name="Same invented H2H pool", scoring_mode=ScoringMode.CATEGORIES,
            categories=league.categories,
        ))
        roto_max = max(abs(result.total_value) for result in scaled)
        h2h_max = max(abs(result.total_value) for result in h2h)
        self.assertGreaterEqual(roto_max, h2h_max / 3)
        self.assertLessEqual(roto_max, h2h_max * 3)

    def test_roto_flat_category_is_excluded_from_unit_average(self):
        league = LeagueConfig(
            name="Varying and flat Roto categories", scoring_mode=ScoringMode.ROTO,
            categories=tuple(
                CategorySpec(id=stat, label=stat, pool=PlayerPool.HITTER, stat=stat)
                for stat in ("HR", "SB", "R")
            ),
        )
        players = [
            {"id": str(i), "name": str(i), "pool": "hitter",
             "stats": {"HR": hr, "SB": sb, "R": 30}}
            for i, (hr, sb) in enumerate(((10, 4), (20, 8), (40, 12)))
        ]
        unit = (pstdev([10, 20, 40]) / 15 + pstdev([4, 8, 12]) / 4) / 2

        results = value_players(players, league)

        self.assertEqual(len(results), 3)
        for result in results:
            stats = result.player.stats
            self.assertAlmostEqual(result.category_values["HR"], stats["HR"] / 15 / unit)
            self.assertAlmostEqual(result.category_values["SB"], stats["SB"] / 4 / unit)
            self.assertAlmostEqual(result.category_values["R"], 30 / unit)
            self.assertAlmostEqual(
                result.total_value, (stats["HR"] / 15 + stats["SB"] / 4 + 30) / unit,
            )

    def test_roto_constant_categories_leave_scale_at_one(self):
        league = LeagueConfig(
            name="Constant Roto pool", scoring_mode=ScoringMode.ROTO,
            categories=(CategorySpec(id="HR", label="HR", pool=PlayerPool.HITTER, stat="HR"),),
        )
        players = [
            {"id": str(i), "name": str(i), "pool": "hitter", "stats": {"HR": 30}}
            for i in range(2)
        ]
        self.assertEqual([result.total_value for result in value_players(players, league)], [30.0, 30.0])
        self.assertEqual(value_players([], league), [])


if __name__ == "__main__":
    unittest.main()
