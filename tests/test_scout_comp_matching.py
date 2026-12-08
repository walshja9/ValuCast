"""Invented records for the Scout card comparison rules."""

import unittest
from scripts.build_scout_comps import Profile, nearest, select_target, outcome_text


def row(pid, season=2016, level="AA", role="hitter", age=22.0, group="IF", k=2.0):
    return Profile(pid, season, role, level, group, 180, age, (age, k, 1.0))


class ComparisonTests(unittest.TestCase):
    def test_unranked_earlier_target_and_each_empty_state(self):
        from collections import defaultdict
        from dataclasses import replace
        from scripts.build_scout_comps import selected_matches

        def target_row(pid, source=None, role="hitter"):
            return {
                "mlbam_id": pid,
                "forecast_source": source,
                "listed_role": role,
                "forecast_role": None,
            }

        board = {
            "players": [
                target_row(101),
                target_row(102, "pick, age and school type"),
                target_row(103),
                target_row(104),
                target_row(105, role=None),
            ]
        }
        historical = defaultdict(list, {("hitter", "AA"): [row(3)]})
        lines = {
            101: [row(101, season=2025), replace(row(101, season=2026), volume=149)],
            102: [row(102, season=2026)],
            103: [row(103, level="A")],
            104: [row(104, season=2025), replace(row(104, season=2026), features=None)],
        }
        result, wanted = selected_matches(
            board,
            historical,
            lines,
            {"3": {"name": "Example Infielder", "death_date": None}},
            {"105": "pitcher"},
        )
        self.assertEqual(result["101"]["target_season"], 2025)
        self.assertEqual([c["id"] for c in result["101"]["comps"]], [3])
        self.assertEqual(result["102"]["status"], "insufficient_playing_time")
        self.assertIsNone(result["102"]["target_level"])
        self.assertEqual(result["103"]["status"], "no_match")
        self.assertEqual(result["104"]["status"], "no_match")
        self.assertEqual(result["104"]["target_season"], 2026)
        self.assertEqual(result["105"]["role"], "pitcher")
        self.assertEqual(result["105"]["status"], "insufficient_playing_time")
        self.assertEqual(dict(wanted), {"hitter": {(3, 2016)}})

    def test_age_level_role_and_death(self):
        target = row(900, season=2026)
        pool = [
            row(11, age=23),
            row(12, age=23.01),
            row(13, level="AAA"),
            row(14, role="pitcher"),
            row(15),
            row(16),
            row(17, age=21),
            row(18, age=20.99),
        ]
        death = {15: "2022-12-31", 16: "2023-01-01"}
        self.assertEqual({p.pid for p, _ in nearest(target, pool, death)}, {11, 16, 17})
        self.assertEqual(
            {
                p.pid
                for p, _ in nearest(
                    row(900, level="MLB"),
                    [row(3, level="AAA"), row(4, level="MLB"), row(5, level="AA")],
                    {},
                )
            },
            {3, 4},
        )

    def test_fallback_counts_distinct_eligible_people_before_standardization(self):
        target = row(900)
        pool = [row(i, k=20) for i in range(1, 31)] + [row(200, k=2, group="OF")]
        self.assertNotIn(200, [p.pid for p, _ in nearest(target, pool, {})])
        pool[-2] = row(29, season=2015, k=20)
        self.assertEqual(nearest(target, pool, {})[0][0].pid, 200)
        self.assertEqual(
            nearest(
                target,
                [row(i, k=20) for i in range(1, 31)] + pool[-1:],
                {30: "2020-01-01"},
            )[0][0].pid,
            200,
        )

    def test_distance_scales_pool_and_keeps_five_distinct_closest_sorted(self):
        target = row(900)
        pool = [
            row(17, k=4),
            row(13, k=2),
            row(13, season=2017, k=3),
            row(12, k=2),
            row(11, k=2),
            row(18, k=5),
            row(19, k=7),
            row(20, k=9),
        ]
        a = nearest(target, pool, {})
        self.assertEqual([p.pid for p, _ in a], [11, 12, 13, 17, 18])
        self.assertEqual(a[2][0].season, 2016)
        import statistics

        self.assertAlmostEqual(
            a[3][1], 2 / statistics.pstdev([p.features[1] for p in pool])
        )
        self.assertEqual(a, nearest(target, list(reversed(pool)), {}))

    def test_draft_and_latest_qualifying_target(self):
        older = row(100, season=2024)
        newer = row(100, season=2025)
        from dataclasses import replace

        latest = replace(row(100, season=2026), volume=149)
        self.assertEqual(select_target([older, newer, latest], "hitter", False), newer)
        self.assertIsNone(select_target([older, newer, latest], "hitter", True))
        self.assertEqual(
            select_target([replace(newer, volume=150)], "hitter", False).season, 2025
        )
        self.assertIsNone(select_target([newer], "pitcher", False))
        self.assertIsNone(select_target([latest], "hitter", False))

    def test_exclusive_outcome_labels(self):
        self.assertEqual(outcome_text([1, 1, 1], "pitcher"), "Impact season")
        self.assertEqual(outcome_text([1, 1, 0], "pitcher"), "Rotation starter")
        self.assertEqual(outcome_text([1, 1, 0], "hitter"), "Everyday player")
        self.assertEqual(outcome_text([1, 0, 0], "hitter"), "Reached the majors")
        self.assertEqual(outcome_text([0, 0, 0], "pitcher"), "Didn't stick")
