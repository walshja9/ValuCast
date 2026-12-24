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
    const savedViewsKey = 'vc.scout.savedViews.v1';

    function initSavedViews() {
        const box = document.querySelector('#rank-tools .scout-saved-views');
        if (!box || box.dataset.ready) return;
        const editor = box.querySelector('[data-view-save]');
        const input = editor.querySelector('[name="view_name"]');
        const save = editor.querySelector('[data-view-submit]');
        const status = box.querySelector('[role="status"]');
        function readViews() {
            const raw = localStorage.getItem(savedViewsKey);
            let stored;
            try { stored = raw === null ? [] : JSON.parse(raw); } catch { /* Repair below. */ }
            const valid = (Array.isArray(stored) ? stored : []).filter(view =>
                typeof view?.name === 'string' && view.name.trim() && typeof view.query === 'string');
            if (!Array.isArray(stored) || valid.length !== stored.length) {
                input.disabled = save.disabled = true;
                const reset = document.createElement('button');
                reset.type = 'button';
                reset.textContent = 'Reset damaged views';
                reset.addEventListener('click', () => {
                    if (!confirm('Reset unreadable views on this device? Readable views will be kept.')) return;
                    try {
                        if (localStorage.getItem(savedViewsKey) === raw)
                            localStorage.setItem(savedViewsKey, JSON.stringify(valid));
                        location.reload();
                    } catch { status.textContent = 'This browser could not repair your views.'; }
                });
                status.replaceChildren('Some saved views could not be read.', reset);
                return null;
            }
            return valid;
        }
        let views;
        box.dataset.ready = 'true';
        box.hidden = false;
        try { views = readViews(); } catch {
            input.disabled = save.disabled = true;
            status.textContent = 'This browser has disabled saved views.';
            return;
        }
        if (!views) return;
        function render() {
            const list = box.querySelector('ul');
            list.replaceChildren();
            for (const view of views) {
                const item = document.createElement('li');
                const link = document.createElement('a');
                const url = new URL(box.dataset.listPath, location.origin);
                url.search = view.query;
                link.href = url.href;
                link.textContent = view.name;
                const remove = document.createElement('button');
                remove.type = 'button';
                remove.textContent = 'Remove';
                remove.setAttribute('aria-label', 'Remove saved view ' + view.name);
                remove.addEventListener('click', () => {
                    persist(current => current.filter(entry => entry.name !== view.name), 'Removed ' + view.name + '.');
                    input.focus();
                });
                item.append(link, remove);
                list.append(item);
            }
        }
        function persist(change, message) {
            try {
                const current = readViews();
                if (!current) return false;
                const next = change(current);
                if (!next) return false;
                localStorage.setItem(savedViewsKey, JSON.stringify(next));
                views = next;
            } catch {
                status.textContent = 'This browser could not save your changes.';
                return false;
            }
            render();
            status.textContent = message;
            return true;
        }
        // The Tools menu lives inside the filter form. Naming a view must never
        // submit that form or change the board's search.
        for (const type of ['input', 'change']) editor.addEventListener(type, event => event.stopPropagation());
        input.addEventListener('keydown', event => {
            if (event.key !== 'Enter' || event.isComposing) return;
            event.preventDefault();
            event.stopPropagation();
            save.click();
        });
        save.addEventListener('click', () => {
            const name = input.value.trim();
            if (!name) {
                status.textContent = 'Enter a view name.';
                input.focus();
                return;
            }
            const query = new URL(box.dataset.viewUrl, location.origin).search;
            const saved = persist(current => {
                if (current.some(view => view.name === name)) {
                    status.textContent = 'Choose a different view name.';
                    input.focus();
                    return null;
                }
                return [...current, {name, query}];
            }, 'Saved ' + name + ' on this device.');
            if (saved) input.value = '';
        });
        render();
    }
    initSavedViews();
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
    document.addEventListener('htmx:afterSwap', event => {
        initSavedViews();
        if (event.detail.target !== results) return;
        const order = results.querySelector('[data-scout-order]');
        if (order) {
            filters.elements.rank_by.value = order.dataset.scoutOrder;
            const heading = document.querySelector('.rank-heading h1');
            heading.textContent = heading.dataset[order.dataset.scoutOrder] || heading.dataset.default;
        }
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
