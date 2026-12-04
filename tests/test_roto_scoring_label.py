from pathlib import Path
import re
from types import SimpleNamespace

from jinja2 import Environment, FileSystemLoader


ROOT = Path(__file__).resolve().parents[1]


def test_roto_selector_names_the_player_pool_scale():
    page = (ROOT / "templates/index.html").read_text(encoding="utf-8")
    picker = re.search(r'<select\b[^>]*name="mode"[^>]*>.*?</select>', page, re.S)
    assert picker, "Redraft needs a named scoring selector"
    template = Environment(autoescape=True).from_string(picker.group())
    for selected_mode in ("categories", "roto", "points"):
        rendered = template.render(mode=selected_mode)
        option = re.search(r'<option value="roto"([^>]*)>([^<]*)</option>', rendered)
        assert option and option.group(2).strip() == "Roto (player-pool gaps)"
        assert ("selected" in option.group(1).split()) == (selected_mode == "roto")


def test_roto_card_shows_measured_value_without_claiming_a_z_score():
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

    assert '<td data-stat="HR">20</td>' in page
    assert re.search(r"<td>Home Runs</td>.*?contribution-track.*?<td>\+2\.00</td>", page, re.S)
    assert "Z-Score" not in page and "zbar-fill" not in page
