import re
from pathlib import Path


ROOT = Path(__file__).parent.parent
CSS = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
DYNASTY_TEMPLATE = (
    ROOT / "templates" / "partials" / "player_detail_dynasty.html"
).read_text(encoding="utf-8")


def _blocks(selector: str) -> list[str]:
    return re.findall(rf"{re.escape(selector)}\s*\{{([^}}]+)\}}", CSS, flags=re.S)


def _last_block(selector: str) -> str:
    blocks = _blocks(selector)
    assert blocks, f"Missing CSS block for {selector}"
    return blocks[-1]


def _last_block_containing(selector: str, needle: str) -> str:
    blocks = [block for block in _blocks(selector) if needle in block]
    assert blocks, f"Missing CSS block for {selector} containing {needle}"
    return blocks[-1]


def _template_block(source: str, class_name: str) -> str:
    match = re.search(
        rf'<div class="{re.escape(class_name)}">\s*(.*?)\s*</div>',
        source,
        flags=re.S,
    )
    assert match, f"Missing template block for {class_name}"
    return match.group(1)


def test_active_controls_use_palette_tint():
    retired = [
        ".mode-btn:has(input:checked)",
        ".htab.on",
        ".htab-prospects.on",
        ".seg-opt:has(input:checked) > span",
        ".mode-btn-prospects:has(input:checked)",
    ]
    live = [
        ".source-opt:has(input:checked) > span",
        ".pool-btn:has(input:checked)",
        ".preset-btn.active",
        ".rank-by-toggle input:checked + span",
    ]

    for selector in retired + live:
        block = _last_block(selector)
        if selector in retired:
            assert "background: var(--accent-soft)" in block, selector
            assert "border-color: var(--accent-green)" in block, selector
            assert "color: var(--c-dynasty)" in [rule.strip() for rule in block.split(";")], selector
            assert "var(--c-signal)" not in block, selector
        else:
            assert "background: var(--active-fill)" in block, selector
            assert "border-color: var(--c-signal)" in block, selector
            assert "color: var(--c-signal)" in [rule.strip() for rule in block.split(";")], selector
        assert "background: var(--c-dynasty)" not in block, selector
        assert "color: #fff" not in block, selector
        assert "var(--c-blue)" not in block, selector
        assert "var(--c-blue-strong)" not in block, selector
        assert "var(--c-prospect)" not in block, selector


def test_functional_buttons_are_slate_not_signal_or_filled_blue():
    fills = {
        ".rank-toolbar .graphic-btn": "--surface-2",
        ".rank-toolbar .graphic-btn:hover": "--hover-fill",
    }

    for selector, fill in fills.items():
        block = _last_block(selector)
        assert f"background: var({fill})" in block, selector
        assert "var(--c-border-strong)" in block, selector
        assert "var(--c-text)" in block, selector
        assert "var(--c-signal)" not in block, selector
        assert "var(--c-prospect)" not in block, selector
        assert "var(--c-blue)" not in block, selector
        assert "var(--c-blue-strong)" not in block, selector
        assert "79, 134, 247" not in block, selector
        assert "110, 161, 255" not in block, selector
        assert "52, 226, 196" not in block, selector


def test_secondary_badges_are_slate_not_signal():
    selectors = [
        ".rank-chip",
        ".confidence-high",
        ".spread-chip.tight",
    ]

    for selector in selectors:
        block = _last_block_containing(selector, "color")
        assert "color: var(--c-muted)" in block, selector
        assert "var(--c-prospect)" not in block, selector
        assert "var(--c-signal)" not in block, selector
        assert "var(--c-positive-muted)" not in block, selector
        assert "52,226,196" not in block.replace(" ", ""), selector


def test_value_uses_signal_and_upward_movement_uses_positive():
    assert "var(--c-signal)" in _last_block(".rankings-table td.col-value")
    assert "var(--c-signal)" in _last_block(".fc-line")
    assert "var(--c-signal)" in _last_block(".fc-dot")
    assert "color: var(--c-positive)" in _last_block(".mover-chip.up")


def test_row_tiers_have_no_inset_stripe_or_phantom_column():
    for selector in [".player-row", *(f".player-row.tier-{tier}" for tier in range(1, 6))]:
        for block in _blocks(selector):
            assert not re.search(r"box-shadow:\s*[^;]*inset", block), selector
    assert "background: var(--surface)" in _last_block_containing(".player-row", "background:")
    assert not _blocks(".player-row::before"), "regressed to a <tr> pseudo-element"
    assert "display: none" in _last_block(".rankings-table td.col-name > .tier-badge")


def test_name_links_inherit_text_not_functional_blue():
    block = _last_block_containing(".buys-main a", "color")
    assert "var(--c-text)" in block
    assert "var(--c-blue)" not in block


def test_data_bars_use_slate_teal_clay_not_functional_blue():
    # Phase 2: blue is functional-only (links/focus), never painted on data bars or dots.
    for selector in [".pct-rail-fill", ".spread-dot", ".shape-cohort-track"]:
        block = _last_block(selector)
        assert "var(--c-blue)" not in block, selector
        assert "110, 161, 255" not in block, selector
    # off-token teal retired from the profile skill bars
    assert "#2bcdb2" not in _last_block(".profile-bar-fill.good")


def test_redraft_detail_value_is_the_hero_not_muted():
    # Wave 2E: the redraft card value is the hero metric — keep its val-pos/val-neg
    # teal/clay, not the Phase-2 muted grey it was demoted to.
    block = _last_block(".detail-value")
    assert "var(--c-muted)" not in block


def test_bar_grammar_tokens_are_defined():
    for token in ["--bar-h", "--bar-h-rail", "--bar-radius"]:
        assert f"{token}:" in CSS
    theme = (ROOT / "static/site-theme.css").read_text(encoding="utf-8")
    assert re.search(r":root\s*\{[^}]*--bar-rail:\s*var\(--bar-track\);", theme)
    assert re.search(r":root\s*\{[^}]*--bar-track:\s*light-dark\(#[0-9a-f]{6}, #[0-9a-f]{6}\);", theme)


def test_data_bar_tracks_share_bar_grammar_tokens():
    selectors = [
        ".profile-bar-track",
        ".skill-compare-track",
        ".pct-rail",
        ".pct-track",
        ".shape-cohort-track",
        ".zbar",
        ".spread-rail",
    ]

    for selector in selectors:
        block = _last_block(selector)
        assert "var(--bar-rail)" in block, selector
        assert "var(--bar-radius)" in block, selector
        assert "999px" not in block, selector
        assert "#24262d" not in block, selector
        assert "rgba(39, 48, 74" not in block, selector


def test_statcast_percentile_ramp_matches_bar_palette_tokens():
    from jinja2 import Environment, FileSystemLoader

    env = Environment(loader=FileSystemLoader(ROOT / "templates"))
    bars = env.get_template("partials/_statcast_bars.html")
    for pct, positional, endpoint, weight in [
        (0, False, "cold", 100), (25, False, "cold", 50), (50, False, "hot", 0),
        (75, False, "hot", 50), (100, False, "hot", 100), (95, True, "hot", 0),
    ]:
        metric = dict(label="Example", pct=pct, positional=positional, raw=None, color="#34e2c4")
        html = bars.render(statcast_groups=[dict(metrics=[metric])])
        assert f"color-mix(in srgb, var(--{endpoint}) {weight}%, var(--mid))" in html
        assert not re.search(r"background:\s*#", html)


def test_prospect_profile_badges_only_hold_share_graphic_link():
    block = _template_block(DYNASTY_TEMPLATE, "profile-card-badges")

    assert "player-share-link" in block
    assert "Share graphic" in block
    assert "prospect_rank" not in block
    assert "dynasty_value" not in block
    assert "P#" not in block
    assert "VAL " not in block
    assert "T{{ row.tier" not in block


def test_dynasty_header_keeps_context_chips_and_rank_tiles_separate_from_value():
    identity, following = DYNASTY_TEMPLATE.split('<div class="card-identity">', 1)[1].split('<div class="card-kpis">', 1)
    kpis = following.split('<div class="profile-card-badges">', 1)[0]
    assert kpis.index('class="headline-value"') < kpis.index('class="card-rank-tiles prospect-rank-tiles"')
    assert kpis.index("'VC Scout'") < kpis.index("'Dynasty Prospect ('") < kpis.index("'Overall Dynasty'")
    assert "tiles(headline_rank," in kpis  # MLB cards keep their overall and position ranks.
    assert "if not row.is_prospect and" in identity and "confidence_range" in identity
    assert 'class="headline-context"' in identity and "row.eta_display" in identity
    assert "'Prospect' if prospect_score_mode else 'Dynasty'" in identity and " confidence</span>" in identity


def test_numeric_header_labels_right_align_over_their_values():
    # Redraft/Dynasty boards: every numeric td right-aligns, so their th must
    # too -- .rankings-table th (0,1,1) beats bare .col-* (0,1,0), which left
    # every numeric label flush-left over flush-right values. The residual
    # "columns still aren't lined up" after the c581f37 phantom-column fix.
    match = re.search(r"\.rankings-table th\.col-cat[^{]*\{([^}]+)\}", CSS)
    assert match, "numeric-header alignment rule missing"
    assert "text-align: right" in match.group(1)
    for col in ("col-dollars", "col-dollar", "col-now-dollar", "col-value"):
        assert f".rankings-table th.{col}" in match.group(0), col
