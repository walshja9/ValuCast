(() => {
    const panel = document.getElementById('scout-personal-lists');
    if (!panel) return;
    const key = 'vc.scout.personalLists.v1';
    const fields = Object.fromEntries(Array.from(panel.querySelectorAll('[data-field]'), el => [el.dataset.field, el]));
    const status = panel.querySelector('[data-status]');
    const repair = panel.querySelector('[data-list-repair]');
    let directory, loading;
    const fold = text => text.normalize('NFKD').replace(/\p{M}/gu, '').trim().toLowerCase();
    const validId = id => typeof id === 'string' && /^[1-9]\d*$/.test(id);
    const blank = () => ({selected: '', lists: []});
    function option(value, label) { return new Option(label, value); }

    function recover(state) {
        const recovered = blank();
        if (!Array.isArray(state?.lists)) return recovered;
        for (const item of state.lists) {
            if (typeof item?.name !== 'string' || !item.name.trim() || !Array.isArray(item.ids)) continue;
            recovered.lists.push({name: item.name, ids: item.ids.filter(validId)});
        }
        if (recovered.lists.some(item => item.name === state.selected)) recovered.selected = state.selected;
        return recovered;
    }
    let damaged;
    function read() {
        const raw = localStorage.getItem(key);
        let state;
        try { state = raw === null ? blank() : JSON.parse(raw); } catch { /* Offer an explicit repair below. */ }
        if (typeof state?.selected !== 'string' || !Array.isArray(state.lists) ||
            !state.lists.every(item => typeof item?.name === 'string' && item.name.trim() &&
                Array.isArray(item.ids) && item.ids.every(validId)) ||
            (state.selected && !state.lists.some(item => item.name === state.selected))) {
            damaged = {raw, recovered: recover(state)};
            repair.hidden = false;
            throw new Error('Some lists could not be read. Choose Repair saved lists to recover them.');
        }
        damaged = undefined;
        repair.hidden = true;
        repair.open = false;
        return state;
    }
    async function repairLists() {
        if (damaged === undefined) return;
        try {
            // Recheck the exact value in case a second tab repaired or replaced it.
            if (localStorage.getItem(key) !== damaged.raw) {
                await openPanel();
                return;
            }
            const state = damaged.recovered;
            localStorage.setItem(key, JSON.stringify(state));
            await openPanel();
            if (!status.textContent) status.textContent = state.lists.length ?
                'Saved lists repaired. Check your players before making changes.' : 'Lists reset. Create a new list to get started.';
        } catch { status.textContent = 'This browser could not repair your lists.'; }
    }
    function selected(state) { return state.lists.find(item => item.name === state.selected); }
    function change(update) {
        try {
            const state = read();
            const message = update(state);
            localStorage.setItem(key, JSON.stringify(state));
            render(state);
            status.textContent = message || '';
            return true;
        } catch (error) {
            status.textContent = error.message || 'This browser could not save your lists.';
            return false;
        }
    }
    function render(state) {
        const list = selected(state);
        fields.list.replaceChildren(option('', 'Choose a list'), ...state.lists.map(item => option(item.name, item.name)));
        fields.list.value = state.selected;
        if (!state.lists.length) panel.querySelector('[data-new-list]').open = true;
        panel.querySelector('[data-list-content]').hidden = !list;
        panel.querySelector('[data-list-editor]').hidden = !list || !directory;
        if (list && !list.ids.length) panel.querySelector('[data-list-editor]').open = true;
        panel.querySelector('[data-delete-box]').open = false;
        const tbody = panel.querySelector('tbody');
        tbody.replaceChildren();
        if (!list) return;
        panel.querySelector('[data-list-heading]').textContent = list.name;
        panel.querySelector('[data-empty]').hidden = Boolean(list.ids.length);
        panel.querySelector('table').hidden = !list.ids.length;
        for (const id of list.ids) {
            const player = directory?.players.get(id);
            const tr = tbody.insertRow();
            const name = tr.insertCell();
            if (player) {
                const link = document.createElement('a');
                link.href = panel.dataset.card.replace(/\/0$/, '/' + id);
                link.textContent = player.name;
                name.append(link);
            } else {
                name.textContent = 'MLB ID ' + id + (directory ? ' · outside this Scout edition' : '');
            }
            tr.insertCell().textContent = player?.rank ? '#' + player.rank : '—';
            tr.insertCell().textContent = player?.grade ? Number(player.grade).toFixed(2) : '—';
            const remove = document.createElement('button');
            remove.type = 'button';
            remove.dataset.remove = id;
            remove.textContent = '×';
            remove.title = 'Remove ' + (player?.name || id);
            remove.setAttribute('aria-label', 'Remove ' + (player?.name || id));
            tr.insertCell().append(remove);
        }
    }
    async function loadDirectory() {
        // Always request the same public export, independent of list names, IDs or search text.
        const response = await fetch(panel.dataset.directory, {credentials: 'same-origin'});
        if (!response.ok) throw new Error('The Scout player directory is unavailable. Reopen My lists to retry.');
        const [header, ...rows] = window.ValuCastCSV.parse(await response.text());
        const columns = ['mlbam_id', 'name', 'scout_rank', 'grade'].map(field => header?.indexOf(field) ?? -1);
        if (columns.includes(-1) || !rows.length) throw new Error('The Scout player directory is unavailable.');
        const players = new Map(), names = new Map();
        for (const row of rows) {
            const [id, name, rank, grade] = columns.map(index => row[index]);
            if (!validId(id) || !name || players.has(id)) throw new Error('The Scout directory contains an invalid player ID.');
            const player = {id, name, rank, grade};
            players.set(id, player);
            const normalized = fold(name);
            if (!names.has(normalized)) names.set(normalized, []);
            names.get(normalized).push(id);
        }
        return {players, names};
    }
    async function openPanel() {
        panel.hidden = false;
        document.body.dataset.scoutPersonalView = '';
        panel.querySelector('h2').focus();
        try {
            render(read());
            if (!directory) {
                status.textContent = 'Loading the Scout player directory…';
                loading ||= loadDirectory().finally(() => { loading = null; });
                directory = await loading;
                render(read());
            }
            status.textContent = '';
        } catch (error) {
            status.textContent = error.message;
        }
    }
    function closePanel() {
        panel.hidden = true;
        delete document.body.dataset.scoutPersonalView;
        document.querySelector('.rank-tools > summary')?.focus();
    }
    function revealTools() {
        const button = document.querySelector('[data-open-personal-lists]');
        if (button) button.hidden = false;
    }
    revealTools();
    document.addEventListener('htmx:afterSwap', revealTools);
    document.addEventListener('click', e => {
        const button = e.target.closest('[data-open-personal-lists]');
        if (button) {
            button.closest('details').open = false;
            openPanel();
        }
    });
    window.addEventListener('storage', event => {
        if (event.key !== key && event.key !== null) return;
        if (!panel.hidden) {
            try { render(read()); } catch (error) { status.textContent = error.message; }
        }
    });
    function resolve(id, name) {
        id = id.trim();
        const normalized = fold(name);
        if (id) {
            const player = directory.players.get(id);
            if (!player) throw new Error('unknown MLB ID');
            if (normalized && fold(player.name) !== normalized) throw new Error('ID and name disagree');
            return id;
        }
        const matches = directory.names.get(normalized) || [];
        if (matches.length !== 1) throw new Error(matches.length ? 'ambiguous name; use an MLB ID' : 'unknown player name');
        return matches[0];
    }
    function addPlayers(state, listName, ids) {
        const list = selected(state);
        if (!list || list.name !== listName) throw new Error('The selected list changed. Choose the file again.');
        const known = new Set(list.ids);
        const initial = known.size;
        for (const id of ids) known.add(id);
        list.ids = [...known];
        return known.size - initial;
    }
    fields.list.addEventListener('change', () => change(state => { state.selected = fields.list.value; }));
    fields.player.addEventListener('input', () => {
        const query = fold(fields.player.value);
        const matches = [];
        if (directory && query.length >= 2) {
            for (const player of directory.players.values()) {
                if (fold(player.name).includes(query) || player.id.startsWith(query)) {
                    matches.push(option(player.id, player.name + ' · ' + player.id));
                    if (matches.length === 12) break;
                }
            }
        }
        panel.querySelector('datalist').replaceChildren(...matches);
    });
    function addOne() {
        if (!directory) return;
        const value = fields.player.value.trim();
        try {
            const id = validId(value) ? resolve(value, '') : resolve('', value);
            if (change(state => addPlayers(state, fields.list.value, [id]) ?
                'Added ' + directory.players.get(id).name + '.' : 'This player is already on the list.')) {
                fields.player.value = '';
                fields.player.focus();
            }
        } catch (error) { status.textContent = error.message; }
    }
    function createList() {
        const name = fields.name.value.trim();
        if (!name) { status.textContent = 'Enter a list name.'; fields.name.focus(); return; }
        if (change(state => {
            if (state.lists.some(item => fold(item.name) === fold(name))) throw new Error('A list with that name already exists.');
            state.lists.push({name, ids: []});
            state.selected = name;
            return 'Created ' + name + '.';
        })) {
            fields.name.value = '';
            panel.querySelector('[data-new-list]').open = false;
        }
    }
    panel.addEventListener('click', e => {
        const button = e.target.closest('button');
        if (!button) return;
        if (button.dataset.remove) {
            const id = button.dataset.remove;
            change(state => {
                const list = selected(state);
                if (list?.name !== fields.list.value) throw new Error('Choose a list first.');
                list.ids = list.ids.filter(existing => existing !== id);
                return 'Player removed.';
            });
        } else if (button.dataset.action === 'back') {
            change(state => { state.selected = ''; });
            closePanel();
        } else if (button.dataset.action === 'repair') repairLists();
        else if (button.dataset.action === 'create') createList();
        else if (button.dataset.action === 'add') addOne();
        else if (button.dataset.action === 'delete') {
            const name = fields.list.value;
            change(state => {
                state.lists = state.lists.filter(list => list.name !== name);
                state.selected = state.lists[0]?.name || '';
                return 'Deleted ' + name + '.';
            });
        }
    });
    for (const [field, action] of [[fields.name, createList], [fields.player, addOne]]) {
        field.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); action(); } });
    }
    fields.csv.addEventListener('change', async () => {
        const file = fields.csv.files[0], listName = fields.list.value;
        if (!file || !directory) return;
        fields.csv.value = '';
        try {
            const [header, ...rows] = window.ValuCastCSV.parse(await file.text());
            const headers = (header || []).map(h => fold(h).replace(/[^a-z0-9]/g, ''));
            const idHeader = ['mlbamid', 'mlbam', 'mlbid', 'playerid'].find(h => headers.includes(h));
            const idCol = headers.indexOf(idHeader);
            const nameCol = headers.findIndex(h => ['name', 'player', 'playername'].includes(h));
            if (idCol === -1 && nameCol === -1) throw new Error('Use a header named mlbam_id or name.');
            if (!rows.length) throw new Error('The CSV contains a header but no players.');
            const ids = [], examples = [];
            let skipped = 0;
            rows.forEach((row, index) => {
                try {
                    if (row.length !== header.length) throw new Error('unexpected number of columns');
                    ids.push(resolve(row[idCol] || '', row[nameCol] || ''));
                } catch (error) {
                    skipped++;
                    if (examples.length < 3) examples.push('Row ' + (index + 2) + ': ' + error.message);
                }
            });
            change(state => {
                const n = addPlayers(state, listName, ids);
                const context = examples.length ? ' ' + examples.join('. ') + '.' : '';
                return 'Added ' + n + '. Duplicates: ' + (ids.length - n) + '. Skipped: ' + skipped + '.' + context;
            });
        } catch (error) { status.textContent = error.message; }
    });
    // Restore the selection on explicit open so shared and filtered URLs always open their board.
})();
