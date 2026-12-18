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
               prospect_order="default", position="3B", pool="", stats=None, scores=None, tiers=None, cutoff_rank=1,
               **context):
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
        offseason_hold_note=lambda row: None, exceptionally_young_for_level=lambda age, level: False, **context,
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
        table = table_html(count=3, tiers={"1": 1, "2": 1, "3": 2}, cutoff_rank=1)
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
            assert page.locator(".game-board.client-sorted .tier-start").count() == 0
            assert not page.locator(".cutoff-row").is_visible()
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

        page.locator("#board-sort").evaluate("select => sortTable(select)")
        assert page.locator("tr.player-row").evaluate_all("rows => rows.map(r => r.dataset.playerId)") == ["1", "2", "3"]
        assert page.locator(".client-sorted, th[aria-sort=descending], th[aria-sort=ascending]").count() == 0
        assert page.locator(".cutoff-row").is_visible()
        assert page.locator(".cutoff-row + .tier-start").get_attribute("data-player-id") == "2"
        assert page.locator("tr.tier-start .col-tier").all_text_contents() == ["Tier 1", "Tier 1", "Tier 2"]
        assert page.locator(".player-row").evaluate_all(
            "rows => rows.every(r => r.nextElementSibling.id === 'detail-' + r.dataset.playerId)"
        )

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
        phone_sizes = [(390, 844), (360, 800), (412, 915)]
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
                    assert tools.get_by_role("navigation", name="Sort prospects").count() == 0
                    guide = tools.locator("details.scout-rank-guide")
                    assert guide.locator("summary").is_visible() and not guide.evaluate("el => el.open")
                    guide.locator("summary").click()
                    assert guide.get_by_text("Fantasy prospect rank", exact=True).is_visible()
                    guide.locator("summary").click()
                    assert tools.get_by_role("link", name="Share top 10 as image", exact=True).is_visible()
                    items = tools.locator(":scope > div > :is(a,button), .scout-rank-guide > summary")
                    assert items.evaluate_all("""items => items.every(item => {
                        const range = document.createRange();
                        range.selectNode(item.firstChild);
                        const box = item.getBoundingClientRect(), first = items[0].getBoundingClientRect();
                        return box.x === first.x && box.width === first.width && range.getClientRects().length === 1
                            && getComputedStyle(item).fontWeight === getComputedStyle(items[0]).fontWeight
                            && range.getBoundingClientRect().right <= box.right;
                    })""")
                    tools.locator("summary").first.click()
                    search = phone.locator(".site-header .board-search").get_by_role("searchbox", name="Find a player")
                    assert search.bounding_box()["width"] == search.bounding_box()["height"] == 44
                    assert phone.get_by_role("heading", name="VC Scout Prospect Rankings", exact=True).count() == 1
                    assert phone.locator(".rank-title h1").is_visible()
                    assert phone.locator(".debut-tabs").is_visible()
                    search.click()
                    assert search.evaluate("""field => {
                        const style = getComputedStyle(field), hint = getComputedStyle(field, '::placeholder');
                        const context = document.createElement('canvas').getContext('2d');
                        context.font = [hint.fontWeight, hint.fontSize, hint.fontFamily].join(' ');
                        const available = field.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
                        return field.placeholder === 'Name or ID' && context.measureText(field.placeholder).width <= available
                            && style.fontSize === '16px' && style.fontWeight === '400'
                            && style.outlineWidth === '2px' && style.outlineOffset === '2px';
                    }""")
                    search.press("Tab")
                    group = phone.get_by_role("group", name="Rank by")
                    scoring = phone.locator("#league-setup select[name=format]")
                    assert group.get_by_role("radio", name="VC Scout").is_checked() and not scoring.is_visible()
                    for label, order in (("Fantasy", "fantasy"), ("VC Scout", "default")):
                        group.get_by_role("radio", name=label).check()
                        phone.locator(f'.rank-topline[data-scout-order="{order}"]').wait_for()
                        assert scoring.is_visible() == (order == "fantasy")
                        if order == "fantasy":
                            assert scoring.bounding_box()["width"] == pytest.approx(group.locator("..").bounding_box()["width"], abs=1)
                            tier = rows.locator(":is(.row-position,.row-team):not(.is-missing) ~ .scout-tier").first
                            assert tier.evaluate("el => getComputedStyle(el, '::before').content") == '"·"'
                        head = phone.locator(".rank-head")
                        right_label = head.locator(".grade-text").bounding_box()
                        number = rows.first.locator(".grade-number").bounding_box()
                        assert right_label["x"] + right_label["width"] == pytest.approx(number["x"] + number["width"], abs=1)
                        assert head.locator(".rank-label").bounding_box()["height"] == pytest.approx(right_label["height"], abs=1)
                    assert tools.locator(":scope > summary").evaluate("""summary => {
                        const box = summary.getBoundingClientRect();
                        return summary.clientWidth >= summary.scrollWidth && box.height >= 40;
                    }""")
                    box = rows.first.bounding_box()
                    assert 0 <= box["y"] and box["y"] + box["height"] <= height
                    for expected in (False, True, False):
                        if phone.locator("#board-filter").get_attribute("aria-expanded") != str(expected).lower():
                            phone.locator("#board-filter").click()
                        assert phone.locator("#toolbar-secondary select[name=position]").is_visible() == expected
                        # The debut filter is the tabs above the list now, not a dropdown.
                        assert not phone.locator("#toolbar-secondary select[name=callups]").is_visible()
                        assert phone.evaluate("document.documentElement.scrollWidth === innerWidth")
                        assert phone.locator(".rank-directory").evaluate("e => e.scrollWidth <= e.clientWidth")
                        if expected and width in (360, 390, 412):
                            assert phone.locator("#toolbar-secondary select").evaluate_all("""fields => fields.every(field => {
                                const probe = field.cloneNode(true);
                                probe.style.cssText = 'position:absolute;visibility:hidden;width:max-content;max-width:none';
                                field.after(probe);
                                const style = getComputedStyle(field);
                                const fits = probe.offsetWidth <= field.offsetWidth && style.fontSize === '16px'
                                    && style.fontWeight === '400' && style.paddingLeft === '10px' && style.paddingRight === '10px';
                                probe.remove();
                                return fits;
                            })""")
                        if width in (360, 390, 412):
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
                    strip = phone.locator(".board-column-labels")
                    assert strip.is_visible() and strip.get_attribute("aria-hidden") == "true"
                    assert strip.bounding_box()["height"] == pytest.approx(22, abs=1)
                    assert strip.locator("span").evaluate_all("""cells => cells.every(cell => {
                        const range = document.createRange(); range.selectNodeContents(cell);
                        return range.getClientRects().length === 1;
                    })""")
                    assert strip.locator("span").nth(1).bounding_box()["x"] == pytest.approx(
                        rows.first.locator(".player-name-link").bounding_box()["x"], abs=1)
                    assert strip.locator("span").all_text_contents() == [
                        "Rank", "Player",
                        ("Value" if horizon == "dynasty" else "Score") + " / 100 · Auction $",
                    ]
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
                if horizon != "prospects":
                    assert phone.locator("label:has(> #board-sort) > span").inner_text() == "Sort"
                    menu = phone.locator("#board-sort")
                    assert menu.locator("option").first.text_content() == "Default order"
                    panel = phone.locator("#toolbar-secondary")
                    positions = panel.get_by_role("group", name="Position", exact=True)
                    assert positions.get_by_role("radio", name="All", exact=True).count() == 1
                    assert positions.locator("legend").inner_text() == "Position"
                    if horizon == "dynasty":
                        assert panel.get_by_role("group", name="Player universe").locator("legend").inner_text() == "Players"
                    assert panel.locator(".board-filter-caption").evaluate_all("""captions => {
                        const sort = getComputedStyle(document.querySelector('label:has(#board-sort) > span'));
                        return captions.every(el => el.offsetHeight > 0 && getComputedStyle(el).font === sort.font
                            && getComputedStyle(el).color === sort.color);
                    }""")
                    chips = panel.locator(":is(.pool-btn,.source-opt,.rank-by-toggle label) > span:visible, .preset-btn:visible")
                    assert chips.evaluate_all("""chips => chips.every(chip => {
                        const range = document.createRange(); range.selectNodeContents(chip);
                        const lines = [...range.getClientRects()].filter(rect => rect.width > 0);
                        return lines.length === 1 && lines[0].width <= chip.clientWidth;
                    })""")
                    assert phone.locator(".board-pools label").first.inner_text() == "All"
                    ids = "rows => rows.map(row => row.dataset.playerId)"
                    original = rows.evaluate_all(ids)
                    menu.select_option("asc:name")
                    assert phone.locator(".game-board.client-sorted").count() == 1
                    assert phone.locator(".game-board .tier-start").count() == 0
                    menu.select_option("")
                    assert rows.evaluate_all(ids) == original
                    assert phone.locator(".game-board.client-sorted").count() == 0
                if horizon == "dynasty" and width == 390:
                    phone.locator(".pool-toggle").get_by_text("Prospects", exact=True).click()
                    phone.locator(".board-pools label").filter(has_text="Hitters").click()
                    assert phone.evaluate("""() => {
                        const board = new FormData(document.getElementById('league-setup'));
                        const manual = new FormData(document.getElementById('dynasty-league-manual'));
                        const links = document.querySelectorAll('#export-btn, [data-dynasty-limit]');
                        return [board, manual, ...Array.from(links, a => new URL(a.href).searchParams)]
                            .every(params => params.get('pool') === 'hitter' && params.get('universe') === 'prospect');
                    }""")
                assert phone.evaluate("document.documentElement.scrollWidth === innerWidth")
                phone.locator("#board-filter").click()
                phone.locator(".board-league").click()
                assert phone.locator("#dynasty-league-editor" if horizon == "dynasty" else "#setup-panel").is_visible()
            if scout_active and width != 412:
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
        # At tablet widths hidden cells must still align with the detail-row colspans.
        # Check the actual name and header geometry, not just page overflow.
        for horizon in ("dynasty", "redraft"):
            phone.set_viewport_size({"width": 800, "height": 880})
            phone.goto(f"http://valucast.test/{horizon}")
            phone.evaluate("document.fonts.ready")
            for width in (800, 768, 1024):
                phone.set_viewport_size({"width": width, "height": 880})
                assert phone.evaluate("""() => {
                    const table = document.querySelector('.game-board');
                    const names = [...table.querySelectorAll('tr.player-row td.col-name')].slice(0, 10);
                    const header = table.tHead.getBoundingClientRect();
                    return names.length === 10 && document.documentElement.scrollWidth <= innerWidth
                        && header.bottom <= names[0].getBoundingClientRect().top + 1
                        && names.every(c => c.offsetWidth >= 140 && c.offsetHeight <= 90);
                }"""), (horizon, width)
        phone.set_viewport_size({"width": 2000, "height": 1050})
        if scout_active:
            phone.goto("http://valucast.test/prospects")
            assert phone.locator(".site-header").get_by_role("button", name="Compare", exact=True).is_visible()
            assert not phone.locator('#league-setup > label select[name=callups]').is_visible()
            assert phone.locator('#league-setup select[name=callups]').count() == 1
            assert phone.get_by_role("group", name="Rank by").is_visible()
            assert phone.locator(".rank-title").bounding_box()["height"] > 1
            assert phone.locator(".rank-topline .rank-outlook").is_hidden()
            assert phone.locator("#scout-main").evaluate("""el => {
                const box = el.getBoundingClientRect();
                const rows = el.querySelector('.rank-directory').getBoundingClientRect();
                return rows.width <= box.width && box.width < innerWidth
                    && Math.abs(box.left + box.right - innerWidth) <= 2;
            }""")
        phone.goto("http://valucast.test/dynasty?pool=pitcher")
        assert phone.locator(".board-column-labels").is_hidden()
        desktop_positions = phone.locator(".game-toolbar .board-positions")
        assert desktop_positions.is_visible() and desktop_positions.locator("legend").is_hidden()
        assert desktop_positions.get_by_role("radio", name="All positions", exact=True).count() == 1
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
    html = table_html(count=1, listed_position_ranks={"1": 68})
    assert '>1 player</span>' in html
    assert "1 players" not in html
    assert "Showing the top" not in html
    assert '<span class="phone-meta">3B #68 · TBR · 23</span>' in html
    assert '3B<sub>68</sub>' in html


@pytest.mark.parametrize("query,visible", [
    ("pool=hitter", False), ("universe=mlb&pool=pitcher&forecast=hp", True),
    ("universe=prospect&pool=hitter&forecast=hp", True), ("pool=prospect", False),
])
def test_dynasty_mlb_projection_caption_follows_the_selected_universe(monkeypatch, query, visible):
    import app as site

    monkeypatch.setattr(site, "_dynasty_vc_season", lambda: 2027)
    response = site.app.test_client().get("/rankings?mode=dd_dynasty&" + query)
    assert response.status_code == 200
    assert ("2027 ValuCast H+P projections" in response.get_data(as_text=True)) == visible


def test_dynasty_cap_explains_the_filtered_total():
    pager = dict(page=1, pages=6, size=200, total=1130, first=1, last=200,
                 prev_url=None, next_url="/dynasty?page=2")
    html = table_html(count=200, total_rows=1130, board_pager=pager)
    assert ">Top 200 of 1,130 players</span>" in html
    assert "1–200 of 1,130 players" in html
    assert 'href="/dynasty?page=2"' in html
    assert "Page 1 of 6" in html
    assert "Search or filter to find the rest" not in html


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
