from pathlib import Path
import re
from types import SimpleNamespace

from jinja2 import Environment, FileSystemLoader


ROOT = Path(__file__).resolve().parents[1]


def test_roto_selector_names_the_player_pool_scale():
    page = (ROOT / "templates/index.html").read_text(encoding="utf-8")
    label = re.search(r'<input[^>]*name="mode" value="roto"[^>]*>\s*<span>([^<]+)</span>', page)
    assert label and label.group(1) == "Roto (player-pool gaps)"


def test_empty_z_scores_card_shows_dash_without_zbar():
    template = Environment(
        loader=FileSystemLoader(ROOT / "templates"), autoescape=True,
    ).get_template("partials/player_detail.html")
    page = template.render(
        player=SimpleNamespace(id="invented", name="Invented Hitter", positions=("OF",),
                               metadata={}, stats={"HR": 20}),
        result=SimpleNamespace(total_value=2.0, raw_values={"HR": 20},
                               z_scores={}, category_values={"HR": 2.0}),
        active_categories=[SimpleNamespace(id="HR", label="Home Runs")],
        request=SimpleNamespace(query_string=b""),
        offseason_hold_note=lambda _: None,
        category_applies=lambda *_: True,
    )

    assert re.search(r"<td>Home Runs</td>\s*<td>20\.00</td>\s*<td[^>]*>\s*&mdash;", page)
    assert 'class="zbar"' not in page
    assert 'class="zbar-fill' not in page
