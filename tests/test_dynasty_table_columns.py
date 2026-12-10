"""The sticky header and the player rows must share the same visible column grid."""
import sys
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from jinja2 import ChainableUndefined, Environment, FileSystemLoader


ROOT = Path(__file__).resolve().parents[1]
CATEGORIES = "R HR RBI SB AVG OPS SO K QS SV HLD ERA WHIP K/BB".split()


def table_html(*, schema="1.1", preset=True, custom=False, mode="dd_dynasty", count=2,
               prospect_order="default", position="3B", pool="", stats=None, scores=None, tiers=None, cutoff_rank=1):
    env = Environment(loader=FileSystemLoader(ROOT / "templates"), undefined=ChainableUndefined)
    from app import board_table
    env.globals["board_table"] = board_table
    env.filters["format_stat"] = lambda value, category: value
    rows = [
        SimpleNamespace(id=str(i), name=f"Example {i}", dynasty_rank=i, prospect_rank=i, dynasty_value=50,
             fantasy_prospect_rank=i, scouting_rank=i,
             mlbam_id=None, metadata={"context": {"prospect_model_rank": 20+i}}, is_prospect=mode == "prospects",
             card_level_label="AA & A+", eta_display="2028", factual_skill_label="Mixed bat", z_scores={}, value=50,
             tier=None, positions=[position], team="TBR", age=23, confidence={"level": "high"})
        for i in range(1, count + 1)
    ]
    return env.get_template("partials/rankings_table_dynasty.html").render(
        request=dict(endpoint="index"), mode=mode, pool=pool, dd_schema_version=schema, dd_rows=rows,
        prospect_rank_by=prospect_order,
        active_preset="5x5", preset_value_enabled=preset, custom_cats_active=custom, tiers=tiers or {},
        dynasty_dollars={}, now_dollars={}, cutoff_rank=cutoff_rank, dyn_stats_map={"1": stats or {"HR": 42}},
        dyn_z_map={"1": scores or {}},
        dyn_stat_cats=CATEGORIES, watch_identity_for_row=lambda row: row.id,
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
            self.headings.extend([attrs.get("class", "").split()[0]] * int(attrs.get("colspan", 1)))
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
    expected = len(columns.headings)
    assert columns.spans == [expected - 1, expected, expected - 1]
    assert all(link.startswith("/methodology#") for link in columns.help_links)


def test_scouting_rows_span_both_ranks_without_a_fantasy_cutoff():
    columns = Columns()
    columns.feed(table_html(mode="prospects"))
    assert "col-fantasy-rank" in columns.headings
    assert columns.spans == [len(columns.headings) - 1] * 2


@pytest.mark.parametrize("pool", ["", "hitter"])
def test_prospect_rows_with_and_without_stub_projections_share_a_profile(pool):
    html = table_html(mode="prospects", pool=pool, stats={"R": 13})
    summary = "AA & A+ · ETA 2028 · Mixed bat"
    assert html.count(summary) == 4  # both rows, on desktop and mobile
    assert "data-stat=" not in html and 'data-sort-field="stat-' not in html
    assert "board-legend" not in html


def test_desktop_grid_with_a_card_open():
    playwright = pytest.importorskip("playwright.sync_api")

    with playwright.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(channel="msedge" if sys.platform == "win32" else None)
        except playwright.Error as error:
            pytest.skip(f"Chromium unavailable: {error}")
        page = browser.new_page(viewport={"width": 1388, "height": 924})
        table = table_html(count=3, tiers={"1": 1, "2": 1, "3": 2}, cutoff_rank=None)
        page.set_content('<html data-vc-shell data-vc-board="dynasty" data-vc-mobile-board>'
                         '<main><form id="league-setup"><select id="board-sort"></select>'
                         '<section id="rankings-container">' + table + '</section></form></main></html>')
        for name in ("style.css", "site-theme.css", "dynasty-board.css", "board.css"):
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
                cells: visible.every((c,i) => {
                    const start = visible.slice(0,i).reduce((n,h) => n+h.colSpan, 0);
                    return equal(box(c).left, box(row.cells[start]).left)
                        && equal(box(c).right, box(row.cells[start + c.colSpan - 1]).right);
                }),
                player: equal(box(head.querySelector('.col-name button')).left,
                              box(row.querySelector('.player-name-link')).left),
                rowVisible: box(row).top >= box(head).bottom-1,
                span: table.querySelector('.detail-row td').colSpan + 1 === visible.reduce((n,h) => n+h.colSpan,0)
            };
        }""")
        assert all(geometry.values()), geometry
        # Each tier spans a mix of collapsed zero-height rows and expanded cards.
        # Sorting the paired rows must also rebuild the spans and leave ranks aligned.
        source = (ROOT / "templates/index.html").read_text(encoding="utf-8")
        page.add_script_tag(content=source[source.index("function refreshTierLabels"):source.index("function exportCsv")]
                            + source[source.index("function pairedAppend"):source.index("function updateCategoryFit")])
        for expected in (["1", "2", "3"], ["3", "2", "1"]):
            page.locator("th.col-name button").click()
            assert page.locator("tr.player-row").evaluate_all("rows => rows.map(r => r.dataset.playerId)") == expected
            assert page.evaluate("""() => {
                const rankX = document.querySelector('th.col-rank').getBoundingClientRect().x;
                return [...document.querySelectorAll('tr.player-row')].every(row =>
                    Math.abs(rankX - row.querySelector('.col-rank').getBoundingClientRect().x) < 1
                    && row.nextElementSibling.id === 'detail-' + row.dataset.playerId);
            }""")
        page.set_viewport_size({"width": 360, "height": 800})
        assert page.locator(".dynasty-rankings > thead th:visible").count() == 0
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        # Watchlist JS reveals the usable action after browser storage is available.
        page.locator(".player-row .watch-toggle").first.evaluate("button => button.hidden = false")
        row = page.locator(".player-row").last
        assert row.bounding_box()["height"] == 56
        row.locator(".detail-toggle").evaluate("button => button.setAttribute('aria-expanded','true')")
        row.locator(".watch-toggle").evaluate("button => button.hidden = false")
        watch = row.locator(".watch-toggle").bounding_box()
        compare = row.locator(".compare-cb").bounding_box()
        assert row.bounding_box()["height"] <= 72
        assert min(watch["width"], watch["height"], compare["width"], compare["height"]) >= 44
        assert watch["y"] == compare["y"] and watch["x"] + watch["width"] <= compare["x"]

        # Exercise the actual board chrome, including Filter-only controls, in both phone viewports.
        from app import app
        client = app.test_client()
        phone = browser.new_page()

        def serve_local(route):
            url = urlsplit(route.request.url)
            if url.hostname != "valucast.test":
                return route.abort()
            response = client.get(url.path + ("?" + url.query if url.query else ""),
                                  headers={k: v for k, v in route.request.headers.items() if k.startswith("hx-")})
            route.fulfill(status=response.status_code, content_type=response.content_type, body=response.data)

        phone.route("**/*", serve_local)
        scout_active = "public_scout" in app.extensions
        phone_sizes = [(390, 844), (360, 800)]
        if scout_active:
            phone_sizes.append((320, 812))
        for width, height in phone_sizes:
            phone.set_viewport_size({"width": width, "height": height})
            for horizon in (("prospects",) if width == 320 else ("dynasty", "prospects", "redraft")):
                phone.goto(f"http://valucast.test/{horizon}")
                phone.evaluate("document.fonts.ready")
                if horizon == "prospects" and scout_active:
                    rows = phone.locator(".rank-names > li[data-mlbam-id]")
                    assert rows.count() == 200
                    assert rows.first.locator("a[data-player-card]").is_visible()
                    assert rows.first.locator(".rank-text").is_visible()
                    assert rows.first.locator(".grade-number").is_visible()
                    tools = phone.locator("details.rank-tools")
                    assert tools.locator(":scope > summary").is_visible() and not tools.evaluate("el => el.open")
                    tools.locator(":scope > summary").click()
                    assert tools.get_by_role("button", name="Compare players", exact=True).is_visible()
                    assert tools.get_by_role("navigation", name="Sort prospects").is_visible()
                    guide = tools.locator("details.scout-rank-guide")
                    assert guide.locator("summary").is_visible() and not guide.evaluate("el => el.open")
                    guide.locator("summary").click()
                    assert guide.get_by_text("Fantasy prospect rank", exact=True).is_visible()
                    guide.locator("summary").click()
                    assert tools.get_by_role("link", name="Share top 10", exact=True).is_visible()
                    tools.locator("summary").first.click()
                    assert phone.get_by_role("searchbox", name="Find a player").evaluate("""field => {
                        const style = getComputedStyle(field), hint = getComputedStyle(field, '::placeholder');
                        const context = document.createElement('canvas').getContext('2d');
                        context.font = [hint.fontWeight, hint.fontSize, hint.fontFamily].join(' ');
                        const available = field.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
                        return field.placeholder === 'Name or ID' && context.measureText(field.placeholder).width <= available;
                    }""")
                    assert tools.locator(":scope > summary").evaluate("""summary => {
                        const box = summary.getBoundingClientRect();
                        return summary.clientWidth >= summary.scrollWidth && box.height >= 40;
                    }""")
                    box = rows.first.bounding_box()
                    assert 0 <= box["y"] and box["y"] + box["height"] <= height
                    assert phone.locator("[name=callups]").is_visible()
                    for expected in (False, True, False):
                        if phone.locator("#board-filter").get_attribute("aria-expanded") != str(expected).lower():
                            phone.locator("#board-filter").click()
                        assert phone.locator("#toolbar-secondary select[name=position]").is_visible() == expected
                        assert phone.evaluate("document.documentElement.scrollWidth === innerWidth")
                        assert phone.locator(".rank-directory").evaluate("e => e.scrollWidth <= e.clientWidth")
                        if width in (360, 390):
                            phone.evaluate("scrollTo(0, 0)")
                            first = rows.first.bounding_box()
                            assert 0 <= first["y"] and first["y"] + first["height"] <= height
                            for control in phone.locator(".scout-list-controls :is(select, input, button):visible").all():
                                assert control.bounding_box()["height"] >= 44
                    continue
                rows = phone.locator(".game-board .player-row")
                visible_rows = rows.evaluate_all("rows => rows.filter(r => r.getBoundingClientRect().bottom <= innerHeight).length")
                first_row_y = rows.first.bounding_box()["y"]
                if horizon == "prospects":
                    # The two list buttons and their definitions stay visible above the table.
                    lists = phone.get_by_role("group", name="Prospect list")
                    guide = phone.locator(".board-rank-guide")
                    assert lists.is_visible() and guide.is_visible()
                    assert first_row_y - lists.bounding_box()["height"] - guide.bounding_box()["height"] <= 300
                    assert visible_rows >= 6
                else:
                    assert first_row_y <= 300
                    assert visible_rows >= 9
                assert phone.evaluate("document.documentElement.scrollWidth === innerWidth")
                assert rows.first.locator(".player-name-link").is_visible()
                assert rows.first.locator(".phone-stats").is_visible()
                assert phone.locator("#toolbar-secondary .board-positions").count() == 1
                assert not phone.locator(".board-positions").is_visible()
                assert phone.locator(".game-toolbar .board-positions").count() == 0
                phone.locator("#board-filter").click()
                assert phone.locator("#toolbar-secondary").is_visible()
                assert phone.locator("#toolbar-secondary .board-positions").is_visible()
                assert phone.locator("#board-sort").is_visible()
                assert phone.evaluate("document.documentElement.scrollWidth === innerWidth")
                phone.locator("#board-filter").click()
                phone.locator(".board-league").click()
                assert phone.locator("#dynasty-league-editor" if horizon == "dynasty" else "#setup-panel").is_visible()
            if scout_active:
                phone.goto("http://valucast.test/dynasty?search=Kade+Anderson")
                phone.locator("tr.player-row").filter(has_text="Kade Anderson").first.locator(".detail-toggle").click()
                inline = phone.locator("article.scout-detail")
                inline.wait_for()
                phone.wait_for_load_state("networkidle")
                phone.evaluate("document.fonts.ready")
                heading = inline.locator("header.page-title > div").first.bounding_box()
                actions = inline.locator("header .scout-actions").bounding_box()
                assert heading["y"] + heading["height"] <= actions["y"] + 1
                chip = inline.locator(".callup-chip")
                assert chip.evaluate("""el => {
                    const range = document.createRange(); range.selectNodeContents(el);
                    const style = getComputedStyle(el), box = el.getBoundingClientRect();
                    const padded = range.getBoundingClientRect().width + parseFloat(style.paddingLeft) + parseFloat(style.paddingRight);
                    return Math.abs(box.width - padded) <= 2 && box.right <= innerWidth;
                }""")
                comparisons = inline.locator(".comp-list")
                assert comparisons.locator("li").first.evaluate("el => getComputedStyle(el).display") == "flex"
                assert comparisons.evaluate("""el => Array.from(el.querySelectorAll('li > *')).every(child => {
                    const box = child.getBoundingClientRect();
                    return box.left >= 0 && box.right <= innerWidth + 1;
                })""")
        phone.set_viewport_size({"width": 2000, "height": 1050})
        if scout_active:
            phone.goto("http://valucast.test/prospects")
            assert phone.locator(".site-header").get_by_role("button", name="Compare", exact=True).is_visible()
            assert phone.locator("#scout-main").evaluate("""el => {
                const box = el.getBoundingClientRect();
                const rows = el.querySelector('.rank-directory').getBoundingClientRect();
                return rows.width <= box.width && box.width < innerWidth
                    && Math.abs(box.left + box.right - innerWidth) <= 2;
            }""")
        phone.goto("http://valucast.test/dynasty?pool=pitcher")
        assert phone.locator(".game-toolbar .board-positions").is_visible()
        assert phone.evaluate("""() => {
            const box = selector => document.querySelector(selector).getBoundingClientRect();
            const board = box('.game-board');
            const region = document.querySelector('#rankings-container');
            return board.left <= 24 && Math.abs(board.left - (document.documentElement.clientWidth - board.right)) <= 2
                && box('th.col-cat').width <= 73
                && Math.abs(board.left - box('.footer-data').left) <= 2
                && region.scrollHeight <= region.clientHeight + 1;
        }""")
        phone.evaluate("window.scrollTo(0, 600)")
        assert phone.evaluate("""() => Math.abs(document.querySelector('.game-board > thead').getBoundingClientRect().top
            - document.querySelector('.game-toolbar').getBoundingClientRect().bottom) <= 2""")
        browser.close()

def test_one_filtered_player_has_a_singular_result_count():
    html = table_html(count=1)
    assert "1 of 1 player<" in html
    assert '>1 player</span>' in html
    assert "1 players" not in html


@pytest.mark.parametrize("category,raw,stat_z,card_value", [
    ("SO", 160, 2.0, -2.0),
    ("ERA", 2.65, -2.5, 2.5),
])
def test_board_category_tint_matches_card_value(category, raw, stat_z, card_value):
    from app import _dynasty_category_card_items
    from web.category_registry import _ALL_CATEGORIES
    from league_values.models import PlayerPool

    cat = _ALL_CATEGORIES[category]
    player = SimpleNamespace(pool=PlayerPool.HITTER if category == "SO" else PlayerPool.STARTER, metadata={})
    result = SimpleNamespace(player=player, raw_values={category: raw}, z_scores={category: card_value},
                             category_values={category: card_value})
    card = _dynasty_category_card_items({"dyn_result": result, "dyn_categories": [cat]})[0]
    html = table_html(count=1, position="3B" if category == "SO" else "SP",
                      stats=result.raw_values, scores={category: stat_z})
    cell = html.split(f'data-stat="{category}"', 1)[1].split("</td>", 1)[0]
    assert f'{card["z"]:+.2f} vs league average' in cell
    assert f'--stat-tone:var(--{"hot" if card["value"] > 0 else "cold"})' in cell
