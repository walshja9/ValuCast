"""Saved prospect board links preserve the default order and values."""
import re
import unittest

import app


def _player_values(html):
    return dict(re.findall(
        r'<tr class="player-row[^"]*"\s+data-player-id="([^"]+)".*?'
        r'<td class="col-value val-pos">(.*?)</td>',
        html,
        re.DOTALL,
    ))


class TestProspectLeagueAdapterRoute(unittest.TestCase):
    def setUp(self):
        self.client = app.app.test_client()
        app.app.config["TESTING"] = True
        if not app.dd_store.is_available:
            self.skipTest("prospect board not available")

    def test_ops_7x7_preserves_default_values_and_order(self):
        default = self.client.get("/?mode=prospects")
        league = self.client.get("/?mode=prospects&preset=ops_7x7&rank_by=league")
        self.assertEqual(default.status_code, 200)
        self.assertEqual(league.status_code, 200)
        default_html = default.get_data(as_text=True)
        league_html = league.get_data(as_text=True)
        self.assertNotIn("Your League #", league_html)
        self.assertNotIn("Your League #", default_html)
        self.assertIn("Dynasty value (5x5)", league_html)
        default_values = _player_values(default_html)
        league_values = _player_values(league_html)
        self.assertTrue(default_values)
        self.assertEqual(list(default_values.items()), list(league_values.items()))

    def test_roto_5x5_keeps_the_default_order(self):
        default = self.client.get("/?mode=prospects")
        roto = self.client.get("/?mode=prospects&preset=roto_5x5&rank_by=league")
        self.assertEqual(roto.status_code, 200)
        roto_html = roto.get_data(as_text=True)
        self.assertNotIn("coverage-notice", roto_html)
        self.assertNotIn("Your League #", roto_html)
        default_players = list(_player_values(default.get_data(as_text=True)))
        self.assertTrue(default_players)
        self.assertEqual(default_players, list(_player_values(roto_html)))

    def test_garbage_preset_degrades_to_default_board(self):
        for query in (
            "/?mode=prospects&preset=zzz&rank_by=league",
            "/?mode=prospects&preset=ops_7x7&rank_by=bogus",
            "/?mode=prospects&preset=ops_7x7",  # rank_by missing
        ):
            with self.subTest(query=query):
                response = self.client.get(query)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn("Your League #", response.get_data(as_text=True))

    def test_rankings_route_forwards_preset_and_rank_by(self):
        response = self.client.get(
            "/rankings?mode=prospects&preset=ops_7x7&rank_by=league"
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("Your League #", response.get_data(as_text=True))
        push_url = response.headers.get("HX-Replace-Url", "")
        self.assertIn("preset=ops_7x7", push_url)
        self.assertIn("rank_by=league", push_url)

    def test_unsupported_categories_keep_the_default_order(self):
        default = self.client.get("/?mode=prospects")
        custom = self.client.get(
            "/?mode=prospects&rank_by=league&cats=HR,SB&pcats=W,K"
        )
        self.assertEqual(custom.status_code, 200)
        custom_html = custom.get_data(as_text=True)
        self.assertNotIn("coverage-notice", custom_html)
        self.assertNotIn("Your League #", custom_html)
        default_players = list(_player_values(default.get_data(as_text=True)))
        self.assertTrue(default_players)
        self.assertEqual(default_players, list(_player_values(custom_html)))


if __name__ == "__main__":
    unittest.main()
