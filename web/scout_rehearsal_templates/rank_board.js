(() => {
    const wide = matchMedia('(min-width: 960px)');
    const header = document.querySelector('.site-header');
    const filters = document.getElementById('league-setup');
    const search = filters.querySelector('label.search');
    header.setAttribute('data-board-header', '');
    search.classList.add('board-search');
    header.append(search);
    // The form clears stale retry feedback as soon as a field is edited.
    search.addEventListener('input', () => filters.dispatchEvent(new Event('input')));
    const debut = filters.elements.callups.closest('label');
    const perPage = filters.elements.limit.closest('label');
    const compare = document.createElement('button');
    compare.type = 'button';
    compare.className = 'board-action';
    compare.textContent = 'Compare';
    compare.setAttribute('aria-controls', 'compare-bar');
    compare.addEventListener('click', () => beginCompare(compare));
    const results = document.getElementById('rankings-container');
    document.getElementById('scout-main').toggleAttribute('data-expand-rows', !!window.htmx);
    let expanded;

    function closeCard(focus = false) {
        if (!expanded) return;
        const { toggle, panel } = expanded;
        expanded = undefined;
        toggle.setAttribute('aria-expanded', 'false');
        toggle.removeAttribute('aria-controls');
        panel.remove();
        if (focus) toggle.focus();
    }

    function resize() {
        closeCard();
        if (wide.matches) {
            document.getElementById('board-filter').before(debut);
            header.append(compare);
            search.querySelector('input').placeholder = 'Search prospects';
        } else {
            perPage.before(debut);
            compare.remove();
            search.querySelector('input').placeholder = 'Name or ID';
        }
    }
    resize();
    wide.addEventListener('change', resize);
    results.addEventListener('htmx:beforeSwap', event => {
        if (event.detail.target === results) closeCard();
    });
    results.addEventListener('htmx:afterSwap', event => {
        if (event.detail.target !== results) return;
        const order = results.querySelector('[data-scout-order]');
        if (order) filters.elements.rank_by.value = order.dataset.scoutOrder;
    });
    results.addEventListener('click', event => {
        const action = event.target.closest('a[data-player-card],button.rank-detail-toggle');
        if (!action || !window.htmx || event.button !== 0 ||
            event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        // Names are normal permalinks. The chevron and the rest of the row toggle details.
        if (action.matches('a') && (!event.detail || event.target.closest('.player-text'))) return;
        event.preventDefault();
        const row = action.closest('li');
        const toggle = row.querySelector('.rank-detail-toggle');
        const link = row.querySelector('a[data-player-card]');
        if (expanded?.toggle === toggle) { closeCard(); return; }
        closeCard();
        const panel = document.createElement('li');
        panel.id = 'scout-inline-' + row.dataset.mlbamId;
        panel.className = 'rank-inline-card';
        panel.setAttribute('aria-label', row.querySelector('.player-text').textContent);
        panel.setAttribute('aria-busy', 'true');
        panel.textContent = 'Loading player card…';
        row.after(panel);
        toggle.setAttribute('aria-controls', panel.id);
        toggle.setAttribute('aria-expanded', 'true');
        expanded = { toggle, panel };
        htmx.ajax('GET', link.href, {target:panel, swap:'innerHTML'}).then(() => {
            if (expanded?.panel !== panel) return;
            if (!panel.querySelector('.scout-detail')) { location.assign(link.href); return; }
            panel.removeAttribute('aria-busy');
            if (row.getBoundingClientRect().bottom > innerHeight * .6) row.scrollIntoView({block:'start'});
        }).catch(() => { if (expanded?.panel === panel) location.assign(link.href); });
    });
    document.addEventListener('keydown', event => {
        if (event.key === 'Escape' && expanded && !document.querySelector('dialog[open]')) closeCard(true);
    });
})();
