"""The sticky header and the player rows must share the same visible column grid."""
import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest
from jinja2 import ChainableUndefined, Environment, FileSystemLoader


ROOT = Path(__file__).resolve().parents[1]
CATEGORIES = "R HR RBI SB AVG OPS SO K QS SV HLD ERA WHIP K/BB".split()


def table_html(*, schema="1.1", preset=True, custom=False, mode="dd_dynasty", count=2,
               prospect_order="default"):
    env = Environment(loader=FileSystemLoader(ROOT / "templates"), undefined=ChainableUndefined)
    env.filters["format_stat"] = lambda value, category: value
    rows = [
        dict(id=str(i), name=f"Example {i}", dynasty_rank=i, prospect_rank=i, dynasty_value=50,
             fantasy_prospect_rank=i, scouting_rank=i,
             tier=None, positions=["3B"], team="TBR", age=23, confidence={"level": "high"})
        for i in range(1, count + 1)
    ]
    return env.get_template("partials/rankings_table_dynasty.html").render(
        request=dict(endpoint="index"), mode=mode, dd_schema_version=schema, dd_rows=rows,
        prospect_rank_by=prospect_order,
        active_preset="5x5", preset_value_enabled=preset, custom_cats_active=custom, tiers={},
        dynasty_dollars={}, now_dollars={}, cutoff_rank=1, dyn_stats_map={"1": {"HR": 42}},
        dyn_stat_cats=CATEGORIES, watch_identity_for_row=lambda row: row["id"],
        offseason_hold_note=lambda row: None, exceptionally_young_for_level=lambda age, level: False,
    )


class Columns(HTMLParser):
    def __init__(self):
        super().__init__()
        self.headings = []
        self.spans = []
        self.help_links = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "th":
            self.headings.append(attrs.get("class", "").split()[0])
        if tag == "td" and "colspan" in attrs:
            self.spans.append(int(attrs["colspan"]))
        if tag == "a" and attrs.get("title"):
            self.help_links.append(attrs["href"])


@pytest.mark.parametrize("schema,preset,custom,mode", [
    ("1.1", True, False, "dd_dynasty"), ("1.1", True, True, "dd_dynasty"),
    ("1.1", False, True, "dd_dynasty"), ("1.0", True, False, "dd_dynasty"),
    ("1.1", True, False, "prospects"), ("1.1", False, True, "prospects"),
])
def test_detail_and_cutoff_span_visible_columns(schema, preset, custom, mode):
    columns = Columns()
    columns.feed(table_html(schema=schema, preset=preset, custom=custom, mode=mode,
                            prospect_order="fantasy" if mode == "prospects" else "default"))
    expected = sum(not (preset and column == "col-fit") for column in columns.headings)
    assert columns.spans == [expected, expected, expected]
    assert all(link.startswith("/methodology#") for link in columns.help_links)


def test_scouting_rows_span_both_ranks_without_a_fantasy_cutoff():
    columns = Columns()
    columns.feed(table_html(mode="prospects"))
    assert columns.spans == [len(columns.headings)] * 2


def test_desktop_grid_with_a_card_open():
    playwright = pytest.importorskip("playwright.sync_api")

    with playwright.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(channel="msedge" if sys.platform == "win32" else None)
        except playwright.Error as error:
            pytest.skip(f"Chromium unavailable: {error}")
        page = browser.new_page(viewport={"width": 1388, "height": 924})
        page.set_content('<html data-vc-shell data-vc-board="dynasty" data-vc-mobile-board>'
                         '<main><section id="rankings-container">' + table_html() + '</section></main></html>')
        for name in ("style.css", "site-theme.css", "dynasty-board.css"):
            page.add_style_tag(path=str(ROOT / "static" / name))
        page.evaluate("""() => {
            const detail = document.querySelector('.detail-row');
            detail.style.display = '';
            detail.cells[0].innerHTML = '<article style="height:400px">Expanded player</article>';
        }""")
        geometry = page.evaluate("""() => {
            const table = document.querySelector('.dynasty-rankings');
            const row = table.querySelector('.player-row'), head = table.tHead.rows[0];
            const box = node => node.getBoundingClientRect();
            const equal = (a,b) => Math.abs(a-b) < 1;
            const visible = [...head.cells].filter(c => c.offsetWidth);
            return {
                headers: visible.every(c => getComputedStyle(c).whiteSpace === 'nowrap'),
                cells: visible.every(c => equal(box(c).left, box(row.cells[c.cellIndex]).left)
                                      && equal(box(c).right, box(row.cells[c.cellIndex]).right)),
                player: equal(box(head.querySelector('.col-name button')).left,
                              box(row.querySelector('.player-name-link')).left),
                rowVisible: box(row).top >= box(head).bottom-1,
                span: table.querySelector('.detail-row td').colSpan === visible.length
            };
        }""")
        assert all(geometry.values()), geometry
        page.set_viewport_size({"width": 360, "height": 800})
        assert page.locator(".dynasty-rankings > thead th:visible").count() == 4
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        # Watchlist JS reveals the usable action after browser storage is available.
        page.locator(".player-row .watch-toggle").first.evaluate("button => button.hidden = false")
        row = page.locator(".player-row").first
        assert row.bounding_box()["height"] == 64
        row.locator(".detail-toggle").evaluate("button => button.setAttribute('aria-expanded','true')")
        watch = row.locator(".watch-toggle").bounding_box()
        compare = row.locator(".compare-cb").bounding_box()
        assert row.bounding_box()["height"] <= 72
        assert min(watch["width"], watch["height"], compare["width"], compare["height"]) >= 44
        assert watch["y"] == compare["y"] and watch["x"] + watch["width"] <= compare["x"]

        browser.close()

def test_one_filtered_player_has_a_singular_result_count():
    html = table_html(count=1)
    assert "1 of 1 player<" in html
    assert '>1 player</span>' in html
    assert "1 players" not in html
