"""Isolated help-link and navigation checks. No app startup, board data or research artifacts."""
from pathlib import Path
import unittest

from bs4 import BeautifulSoup
from jinja2 import DictLoader, Environment

ROOT = Path(__file__).resolve().parents[1]


def environment():
    # Explicit template allowlist. Navigation needs a destination for studies, not the study.
    files = ("methodology.html", "partials/_board_table.html",
             "partials/_editorial_date.html", "partials/_prospect_rank_definitions.html")
    templates = {name: (ROOT / "templates" / name).read_text(encoding="utf-8") for name in files}
    templates.update({
        "base.html": "{% block content %}{% endblock %}",
        "partials/_scout_studies.html": '<section id="scout-top-100-studies"><h2>Study fixture</h2></section>',
        "partials/_mlb_images.html": "{% macro headshot(id,name) %}{% endmacro %}{% macro team_logo(team) %}{% endmacro %}",
        "partials/_stat_tint.html": "{% macro tint(cell) %}{% endmacro %}",
        "partials/_card_numbers.html": "{% macro redraft_score_line(score,show_scale) %}{% endmacro %}",
        "partials/_board_badges.html": "",
    })
    env = Environment(loader=DictLoader(templates), autoescape=True)
    env.filters["format_stat"] = lambda stat, cat: stat
    return env


def article(env, hitter=None, pitcher=None, **overrides):
    context = dict(
        scout_pricing_date="Test season", scout_forecast_window=(2030, 2035),
        target_season=2030, preseason=True, hp_paused=True,
        hp_season_context={"target_season": 2030},
        worked={"ex": [(1, 10)] * 3, "weights": [3, 2, 1]},
        forward_gate={
            "gate": {"validated_through": "2030-01-01"},
            "comparison_basis": {"rate_actuals_method": "post_freeze_component_deltas"},
            "role_scores": {"hitters": {"marcel_mean_ratio_vs_steamer": hitter},
                            "pitchers": {"marcel_mean_ratio_vs_steamer": pitcher}},
            "publication_veto": {"status": "held"},
        },
    )
    context.update(overrides)
    return BeautifulSoup(env.get_template("methodology.html").render(**context), "html.parser")


def board(env, mode, custom=False):
    player = dict(id="example", name="Example Player", positions=["OF"], metadata={})
    row = dict(player=player, rank=1, z={}, cells=[], headline=[], value=50, dollars=1, redraft_score=50)
    html = env.get_template("partials/_board_table.html").render(
        mode=mode, board_table=lambda: dict(rows=[row], headers=[], nstats=0),
        watch_identity_for_player=lambda p: None, watch_identity_for_row=lambda p: None,
        offseason_hold_note=lambda p: None, dd_schema_version="1.1", preset_value_enabled=True,
        custom_cats_active=custom, now_dollars={}, shown=1, total=1,
        preseason=True, target_season=2030,
    )
    return BeautifulSoup(html, "html.parser")


class MethodologyTopics(unittest.TestCase):
    def setUp(self):
        self.env = environment()

    def test_header_help_opens_the_right_definition(self):
        for mode, expected in (
            ("dd_dynasty", {"rank": "overall-dynasty-rank", "dollar": "auction-value",
                            "now-dollar": "now-dollars", "value": "dynasty-value"}),
            ("categories", {"rank": "redraft-rank", "dollars": "redraft-auction"}),
        ):
            header = board(self.env, mode, custom=True)
            for launch in (None, "Test season"):
                guide = article(self.env, scout_pricing_date=launch)
                for col, anchor in expected.items():
                    link = header.select_one(f"th.col-{col} a")
                    self.assertEqual(link["href"], "/methodology#" + anchor)
                    self.assertEqual(len(guide.find_all(id=anchor)), 1)
                self.assertFalse(header.select("th.col-fit"))
        self.assertFalse(board(self.env, "dd_dynasty").select(".col-now-dollar"))

    def test_menu_order_matches_document_order_and_targets_are_unique(self):
        for launch in (None, "Test season"):
            guide = article(self.env, scout_pricing_date=launch)
            topics = [a["href"][1:] for a in guide.select(".methodology-index-wide a")]
            sections = guide.select(".methodology-sections > section")
            self.assertEqual(list(dict.fromkeys(s.get("data-topic") or s["id"] for s in sections)), topics)
            for link in guide.select('a[href^="#"]'):
                self.assertEqual(len(guide.find_all(id=link["href"][1:])), 1, link["href"])
            self.assertTrue(guide.select_one("#overview a[href='#card-definitions']"))
            self.assertTrue(guide.select_one("details #redraft-auction"))

    def test_scout_workload_and_batting_title_are_distinct(self):
        section = article(self.env).select_one("#prospect-rank .methodology-measures")
        table = section.select_one(".scout-milestones")
        rows = table.select("tbody tr")
        for row in rows[1:3]:
            self.assertTrue(row.select_one("td").get_text().startswith("450+ plate appearances"))
        self.assertNotIn("502", table.get_text())
        note = " ".join(table.find_next_sibling("p").get_text().split())
        self.assertIn("Walks count", note)
        self.assertIn("batting-title cutoff is 502 plate appearances in a 162-game season", note)

    def test_glossary(self):
        guide = article(self.env)
        for term in ("tier", "card-auction", "card-now-dollars", "scouting-read", "scout-odds",
                     "why-this-price", "card-statcast", "card-age", "prospect-slots"):
            self.assertTrue(guide.select_one(f"#card-definitions details dt#{term}"), term)

        def definition(key):
            return " ".join(guide.select_one(f"#{key} + dd").stripped_strings).split()

        self.assertIn("second comparable daily value", " ".join(definition("value-trend")))
        self.assertIn("High or no rating", " ".join(definition("confidence")))
        self.assertIn("rest-of-season", definition("confidence"))

    def test_card_reading_guides_explain_their_own_board(self):
        guide = article(self.env)
        for name, prospect, key, phrase in (
            ("player_detail", False, "redraft-score", "this season"),
            ("player_detail_dynasty", False, "confidence", "projected workload"),
            ("player_detail_dynasty", True, "vc-scout-rank", "his grade"),
        ):
            source = (ROOT / "templates" / "partials" / (name + ".html")).read_text(encoding="utf-8")
            # Render only the reading guide, independent of player data and other card sections.
            fragment = source.split('aria-label="How to read this card">', 1)[1].split("</section>", 1)[0]
            html = self.env.from_string(fragment).render(row=dict(is_prospect=prospect))
            card = BeautifulSoup(html, "html.parser")
            self.assertTrue(card.select_one(f'a[href="/methodology#{key}"]'))
            self.assertIn(phrase, card.get_text())
            self.assertNotIn("how stable", card.get_text())
            for link in card.select('a[href^="/methodology#"]'):
                self.assertIsNotNone(guide.find(id=link["href"].split("#")[1]))
            if name == "player_detail":
                self.assertTrue(card.select_one('a[href="/methodology#redraft-auction"]'))
                self.assertNotIn("ValuCast Value", card.get_text())

    def test_forward_summary_follows_synthetic_ratios(self):
        html = " ".join(str(article(self.env, 1.03, 1.1)).split())
        self.assertIn("<strong>Hitter rates</strong> · Steamer was closer on average (1.03).", html)
        self.assertIn("<strong>Pitcher rates</strong> · Steamer was closer on average (1.1).", html)
        cases = [
            (1.2, 1.3, "Steamer", "Steamer"),
            (0.8, 0.7, "H+P", "H+P"),
            (0.8, 1.2, "H+P", "Steamer"),
            (1.0, 1.0, "Tied at the reported precision", "Tied at the reported precision"),
            (None, 1.2, "Result pending", "Steamer"),
            (0.8, None, "H+P", "Result pending"),
        ]
        for hitter, pitcher, hitter_label, pitcher_label in cases:
            guide = article(self.env, hitter, pitcher)
            plain = " ".join(guide.get_text(" ", strip=True).split())
            self.assertIn(f"Hitter rates · {hitter_label}", plain)
            self.assertIn(f"Pitcher rates · {pitcher_label}", plain)
            self.assertIn("average those ratios", plain)
            self.assertIn("publication check is still on hold", plain)


if __name__ == "__main__":
    unittest.main()
