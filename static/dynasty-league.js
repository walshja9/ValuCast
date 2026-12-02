(() => {
    const board = document.getElementById('league-setup');
    const dialog = document.getElementById('dynasty-league-editor');
    const manual = document.getElementById('dynasty-league-manual');
    if (!dialog || !manual || !board) return;

    const dimensions = ['teams', 'budget', 'roster', 'pslots'];
    const keys = new Set(['preset', 'league_scoring', 'cats', 'pcats', ...dimensions]);
    manual.querySelectorAll('input[name^="pt_"]').forEach(input => keys.add(input.name));
    const filterKeys = ['pool', 'position', 'search', 'rank_by', 'limit'];
    const storageKey = 'vc-league-settings';
    const pendingKey = 'vc-applying-dynasty-league';
    const here = new URL(window.location.href);
    const remember = document.getElementById('forget-dynasty-league');

    const readSaved = () => {
        try {
            const saved = JSON.parse(localStorage.getItem(storageKey));
            if (!saved || typeof saved !== 'object') return null;
            const params = new URLSearchParams();
            if (saved.version === 2 && typeof saved.settings === 'string') {
                for (const [key, value] of new URLSearchParams(saved.settings)) {
                    if (keys.has(key)) params.set(key, value);
                }
            } else {
                // Older visits saved only roster dimensions.
                for (const key of dimensions) {
                    if (!/^[+-]?\d+$/.test(String(saved[key]).trim())) continue;
                    const field = manual.elements.namedItem(key);
                    const value = Math.max(Number(field.min), Math.min(Number(field.max), Number(saved[key])));
                    params.set(key, String(value));
                }
            }
            return params.size ? params : null;
        } catch { return null; }
    };

    const result = new URLSearchParams(here.hash.slice(1));
    if (result.has('league-applied')) {
        const labels = {teams: 'team count', budget: 'budget', roster: 'roster slots', pslots: 'prospect slots'};
        const kept = (result.get('kept') || '').split(',').filter(key => dimensions.includes(key));
        if (kept.length) {
            const status = document.getElementById('league-import-result');
            status.textContent = 'Scoring imported. Kept your existing ' + kept.map(key => labels[key]).join(', ') + '.';
            status.hidden = false;
        }
        try {
            if (!dialog.hasAttribute('data-review') && sessionStorage.getItem(pendingKey)) {
                const params = new URLSearchParams();
                board.querySelectorAll('[data-applied-league]').forEach(input => {
                    if (keys.has(input.name)) params.set(input.name, input.value);
                });
                localStorage.setItem(storageKey, JSON.stringify({version: 2, settings: params.toString()}));
            }
        } catch { /* The URL still carries the choice when browser storage is unavailable. */ }
        here.hash = '';
        history.replaceState(history.state, '', here);
    }
    try { sessionStorage.removeItem(pendingKey); } catch {}
    const saved = readSaved();
    const explicit = [...here.searchParams.keys()].some(key =>
        keys.has(key) || ['league_review', 'league_url', 'rules'].includes(key) || key.startsWith('pt_'));
    if (saved && !explicit) {
        const formats = [...document.querySelectorAll('[data-value-preset]')].map(button => button.dataset.valuePreset);
        if (saved.has('preset') && !formats.includes(saved.get('preset'))) {
            const status = document.getElementById('league-import-result');
            status.textContent = 'Your saved format is unavailable on this board. Showing standard 5×5.';
            status.hidden = false;
        } else {
            for (const [key, value] of saved) here.searchParams.set(key, value);
            window.location.replace(here);
            return;
        }
    }

    remember.hidden = !saved;
    remember.addEventListener('click', () => {
        try { localStorage.removeItem(storageKey); } catch {}
        const clean = new URL('/', window.location.origin);
        clean.searchParams.set('mode', 'dd_dynasty');
        const current = new FormData(board);
        for (const key of filterKeys) {
            if (key !== 'rank_by' && current.get(key)) clean.searchParams.set(key, current.get(key));
        }
        window.location.assign(clean);
    });

    document.getElementById('open-dynasty-league').addEventListener('click', () => dialog.showModal());
    document.getElementById('close-dynasty-league').addEventListener('click', () => dialog.close());
    if (dialog.hasAttribute('data-review')) dialog.showModal();

    manual.addEventListener('change', event => {
        if (event.target.name !== 'league_scoring') return;
        for (const group of manual.querySelectorAll('[data-scoring]')) {
            group.disabled = group.hidden = group.dataset.scoring !== event.target.value;
        }
    });

    const error = document.getElementById('league-rule-error');
    manual.addEventListener('input', () => { error.hidden = true; });
    manual.addEventListener('submit', event => {
        const selection = new FormData(manual);
        let missing;
        if (selection.get('league_scoring') === 'categories') {
            missing = ['cats', 'pcats'].find(key => !selection.has(key));
            error.textContent = 'Choose at least one hitting category and one pitching category.';
        } else if (![...selection].some(([key, value]) => key.startsWith('pt_') && Number(value) !== 0)) {
            missing = manual.querySelector('[name^="pt_"]').name;
            error.textContent = 'Enter at least one nonzero points weight.';
        }
        if (missing) {
            event.preventDefault();
            error.hidden = false;
            manual.querySelector('[name="' + missing + '"]').focus();
        }
    });

    for (const form of document.querySelectorAll('[data-league-submit]')) {
        form.addEventListener('submit', event => {
            if (event.defaultPrevented) return;
            // Search, pool and sort can change without reloading the page.
            const current = new FormData(board);
            for (const key of filterKeys) {
                const previous = form.elements.namedItem(key);
                if (previous) previous.remove();
                if (!current.get(key)) continue;
                const copy = document.createElement('input');
                copy.type = 'hidden';
                copy.name = key;
                copy.value = current.get(key);
                form.append(copy);
            }
            try { sessionStorage.setItem(pendingKey, '1'); } catch {}
        });
    }
})();
