(() => {
    'use strict';

    const root = document.getElementById('clubs');
    const clubs = JSON.parse(document.getElementById('club-data').textContent);
    const code = Object.keys(clubs)[0];
    const club = clubs[code];
    const views = { rotation: 'Rotation', lineup: 'Lineup', bullpen: 'Bullpen', depth: 'Depth chart' };
    const query = new URLSearchParams(location.search);
    const find = id => root.querySelector('#' + id);
    const player = id => Object.hasOwn(club.players, id) ? club.players[id] : null;
    const sideOf = pos => ['SP', 'RP', 'P', 'CP'].includes(pos) ? 'P' : 'H';
    const initialOrder = () => club.lineup.map(([pos, id]) => [pos, id ? String(id) : '']);
    let order = initialOrder();
    let view = Object.hasOwn(views, query.get('view')) ? query.get('view') : 'lineup';
    let source = ['hp', 'valucast'].includes(query.get('source') || query.get('forecast')) ? 'hp' : 'steamer';
    let index = 0;
    let reserve = '';
    const list = find('list');
    const panel = find('panel');

    // Keep dynamic content as text, including player names, roles and notes.
    function element(tag, text, className) {
        const el = document.createElement(tag);
        if (text != null) el.textContent = text;
        if (className) el.className = className;
        return el;
    }

    function button(text, action, id) {
        const b = element('button', text);
        b.type = 'button';
        if (id) b.id = id;
        b.onclick = action;
        return b;
    }

    function format(key, value) {
        if (!Number.isFinite(value)) return '—';
        if (['AVG', 'OBP', 'SLG', 'OPS'].includes(key)) return value.toFixed(3).replace(/^0/, '');
        if (['ERA', 'WHIP', 'K_9'].includes(key)) return value.toFixed(2);
        return value.toFixed(['PA', 'IP'].includes(key) ? 1 : 0);
    }

    function roster() {
        const d = club.depth;
        if (view === 'lineup') return order;
        if (view === 'rotation') return (d.SP || []).map(id => ['SP', String(id)]);
        if (view === 'bullpen') {
            const closers = new Set((d.CP || []).map(String));
            const arms = new Set([...closers, ...(d.P || []).map(String), ...(d.RP || []).map(String)]);
            return [...arms].map(id => [closers.has(id) ? 'CP' : 'P', id]);
        }
        return Object.entries(d).flatMap(([pos, ids]) => ids.map(id => [pos, String(id)]));
    }

    function selectPlayer(id, side) {
        const rows = roster();
        reserve = '';
        index = rows.findIndex(([pos, key]) => key === id && (!side || sideOf(pos) === side));
        if (index >= 0) return;
        if (view === 'lineup' && player(id)?.H) reserve = id;
        index = Math.max(0, rows.findIndex(([, key]) => key));
    }

    function selection() {
        if (reserve) return ['H', reserve];
        const [pos, id] = roster()[index] || ['', ''];
        return [sideOf(pos), id];
    }

    function locationFor(team) {
        const url = new URL(find('club').form.action);
        url.searchParams.set('club', team);
        url.searchParams.set('view', view);
        url.searchParams.set('source', source);
        return url;
    }

    function updateLink() {
        const [side, id] = selection();
        const url = locationFor(code);
        if (id) url.searchParams.set('player', id);
        if (player(id)?.H && player(id)?.P) url.searchParams.set('side', side);
        history.replaceState(history.state, '', url);
    }

    function badges(forecast) {
        const label = forecast?.source === 'prior' ? 'Model baseline'
            : forecast?.source === 'partial' ? 'MiLB only' : '';
        return [label, forecast?.conditional ? 'Conditional' : ''].filter(Boolean).join(' · ');
    }

    function makeTable(labels, className) {
        const table = element('table', null, className);
        const row = table.createTHead().insertRow();
        for (const label of labels) {
            const th = element('th', label);
            th.scope = 'col';
            row.append(th);
        }
        table.createTBody();
        return table;
    }

    function selectRow(i) {
        index = i;
        reserve = '';
        render(true);
    }

    function renderDepth() {
        const count = Object.keys(club.players).length;
        const table = makeTable(['Pos', 'Players'], 'depth');
        const [activeSide, activeId] = selection();
        let i = 0;
        for (const [pos, ids] of Object.entries(club.depth)) {
            const row = table.tBodies[0].insertRow();
            const th = element('th', pos);
            th.scope = 'row';
            row.append(th);
            const cell = row.insertCell();
            const side = sideOf(pos);
            const volume = side === 'H' ? 'PA' : 'IP';
            if (!ids.length) cell.textContent = 'No listing';
            ids.forEach((value, j) => {
                const id = String(value);
                const person = player(id);
                const f = person[side];
                const rowIndex = i++;
                const b = button(null, () => selectRow(rowIndex));
                Object.assign(b.dataset, {depth: pos, id, side});
                b.setAttribute('aria-pressed', String(id === activeId && side === activeSide));
                b.append(element('span', j + 1), person.name + ' ',
                    element('span', format(volume, f?.[source]?.[volume]) + ' ' + volume));
                if (badges(f)) b.append(element('span', 'H+P · ' + badges(f), 'tag'));
                cell.append(b, ' ');
            });
        }
        list.append(element('h2', 'Position depth'),
            element('p', count + ' players in chart order. Select a name to compare both forecasts.'), table);
    }

    function renderRoster() {
        const hit = view === 'lineup';
        const rotation = view === 'rotation';
        const rows = roster();
        const keys = hit ? ['PA', 'HR', 'SB', 'OPS']
            : rotation ? ['GS', 'IP', 'K', 'ERA'] : ['IP', 'K', 'SV', 'ERA'];
        const sub = hit ? 'Edit the batting order or inspect a reserve.'
            : rotation ? 'Starters and depth in club order.' : 'All listed relievers, including pitchers also in the rotation.';
        const heading = element('div', null, 'line');
        heading.append(element('h2', views[view]));
        if (hit) heading.append(button('Reset lineup', () => {
            order = initialOrder();
            selectPlayer();
            render();
            find('resetOrder').focus({preventScroll: true});
        }, 'resetOrder'));
        const table = makeTable([hit ? 'Batter' : 'Pitcher', ...keys]);
        rows.forEach(([pos, id], i) => {
            const p = player(id);
            const f = p?.[hit ? 'H' : 'P'];
            const selected = !reserve && index === i;
            const row = table.tBodies[0].insertRow();
            row.classList.toggle('active', selected);
            const role = hit ? pos : rotation ? (i > 4 ? 'SP · Depth' : 'SP') : pos === 'CP' ? 'Listed closer' : 'Relief';
            const dual = !hit && p?.positions.includes('SP') && p.positions.some(x => ['P','RP','CP'].includes(x));
            const tag = element('span', dual ? role + ' · Dual role' : role, 'tag');
            if (badges(f)) tag.append(element('em', ' · H+P · ' + badges(f)));
            const prefix = view === 'bullpen' ? '' : (i + 1) + '. ';
            const b = button(prefix + (p?.name || 'Open slot'), () => selectRow(i));
            b.append(tag);
            Object.assign(b.dataset, {row: i, id});
            b.setAttribute('aria-pressed', String(selected));
            row.insertCell().append(b);
            for (const key of keys) {
                const cell = row.insertCell();
                cell.dataset.stat = key;
                cell.textContent = format(key, f?.[source]?.[key]);
            }
        });
        list.append(heading, element('p', sub + ' Select a name to compare both forecasts.'), table);
        if (!hit) return;
        const regular = new Set(order.map(([, id]) => id));
        const subs = Object.entries(club.players)
            .filter(([id, p]) => !regular.has(id) && p.H)
            .sort(([, a], [, b]) => a.name.localeCompare(b.name));
        if (subs.length) {
            const label = element('label', 'Inspect a reserve');
            label.htmlFor = 'reserve';
            const select = element('select', null, 'wide');
            select.id = label.htmlFor;
            select.add(new Option('Return to lineup', ''));
            for (const [id, p] of subs) select.add(new Option(p.name + ' · ' + p.positions.join(' / '), id));
            select.value = reserve;
            select.onchange = () => { reserve = select.value; render(true); };
            list.append(label, select);
        }
        list.append(element('p', 'Lineup edits leave projected playing time unchanged.', 'thin'));
    }

    function editLineup() {
        const [pos, id] = order[index];
        const used = new Set(order.filter((_, i) => i !== index).map(([, key]) => key));
        const actions = element('div', null, 'edit');
        const select = element('select');
        select.id = 'pick';
        select.setAttribute('aria-label', 'Choose a hitter for ' + pos);
        select.add(new Option('Open slot', ''));
        for (const key of (club.depth[pos] || []).map(String)) {
            const option = new Option(player(key).name + (used.has(key) ? ' · in lineup' : ''), key);
            option.disabled = used.has(key);
            select.add(option);
        }
        select.value = id;
        select.onchange = () => {
            if (select.value && used.has(select.value)) return;
            order[index][1] = select.value;
            render();
            find('pick').focus({preventScroll: true});
        };
        actions.append(select);
        for (const [key, j] of [['up', -1], ['down', 1]]) {
            const move = button(j < 0 ? '↑' : '↓', () => {
                if (!order[index + j]) return;
                [order[index], order[index + j]] = [order[index + j], order[index]];
                index += j;
                render();
                find(find(key).disabled ? 'pick' : key).focus({preventScroll: true});
            }, key);
            move.disabled = !order[index + j];
            move.setAttribute('aria-label', 'Move ' + key);
            actions.append(move);
        }
        panel.append(actions);
    }

    function comparison(f, hit) {
        const keys = hit ? ['PA','R','HR','RBI','SB','AVG','OBP','SLG','OPS']
            : ['G','GS','IP','W','K','QS','SV','HLD','ERA','WHIP','K_9'];
        const table = makeTable(['2027', 'Steamer', 'ValuCast H+P'], 'compare');
        table.setAttribute('aria-label', hit ? '2027 hitting projections' : '2027 pitching projections');
        table.tHead.rows[0].cells[1].dataset.feed = 'steamer';
        table.tHead.rows[0].cells[2].dataset.feed = 'hp';
        for (const key of keys) {
            const row = table.tBodies[0].insertRow();
            row.dataset.stat = key;
            const th = element('th', key.replace('_', '/'));
            th.scope = 'row';
            row.append(th);
            for (const src of ['steamer', 'hp']) {
                const stats = f[src];
                let value = stats?.[key];
                if (key === 'K_9' && value == null && stats?.IP > 0 && stats.K != null) {
                    value = stats.K * 9 / stats.IP;
                }
                const cell = row.insertCell();
                cell.dataset.feed = src;
                cell.textContent = format(key, value);
            }
        }
        panel.append(table);
    }

    // The controls change only the example below the paired forecasts.
    function scenario(f, hit) {
        const h = f.hp;
        const volume = hit ? 'PA' : 'IP';
        if (!(h?.[volume] > 0)) return;
        const missedMode = hit && f.healthy > 0 && f.per_game > 0;
        const startMode = !hit && h.GS > 0 && (f.starter_ip ?? h.IP) > 0 && view !== 'bullpen';
        const per9 = !hit && Number.isFinite(h.K_9) ? h.K_9 : null;
        const box = element('section', null, 'scenario');
        const heading = element('div', null, 'line');
        const reset = button('Reset', () => {
            for (const input of box.querySelectorAll('input')) input.value = input.defaultValue;
            update();
        }, 'undo');
        heading.append(element('h3', 'What if his workload changes?'), reset);
        const totals = element('div', null, 'group');
        totals.id = 'numbers';
        totals.setAttribute('aria-live', 'polite');
        box.append(heading, element('p', 'Try a different H+P scenario. Only the totals below change.', 'thin'), totals);
        function slider(id, name, outputId, min, max, step, value) {
            const label = element('label', name, 'rate');
            label.htmlFor = id;
            const out = element('output');
            out.id = outputId;
            out.setAttribute('for', id);
            label.append(out);
            const input = element('input');
            Object.assign(input, {id, type: 'range', min, max, step, defaultValue: value});
            input.oninput = update;
            box.append(label, input);
        }
        if (missedMode) {
            slider('slider', 'Extra games missed', 'amt', 0, Math.ceil(f.healthy / f.per_game), 1, f.missed || 0);
        } else if (startMode) {
            const max = Math.max(225, Math.ceil(h.IP / 5) * 5);
            slider('miss', 'Missed starts', 'lost', 0, Math.ceil(h.GS), 1, 0);
            slider('limit', 'Innings limit', 'limits', 0, max, 5, max);
        } else {
            slider('slider', volume + ' change', 'amt', -100, 50, 5, 0);
        }
        if (per9 !== null) slider('nine', 'Strikeouts per nine', 'per9', 0, Math.max(20, Math.ceil(per9)), .01, per9.toFixed(2));
        panel.append(box);
        function update() {
            let n = h[volume];
            if (missedMode) {
                const missed = find('slider').valueAsNumber;
                find('amt').textContent = missed;
                if (missed !== (f.missed || 0)) n = Math.max(0, f.healthy - f.per_game * missed);
            } else if (startMode) {
                const missed = find('miss').valueAsNumber;
                const cap = find('limit').valueAsNumber;
                find('lost').textContent = missed;
                find('limits').textContent = cap === Number(find('limit').max) ? 'None' : cap + ' IP';
                n = Math.min(cap, h.IP - Math.min(1, missed / h.GS) * (f.starter_ip ?? h.IP));
            } else {
                const change = find('slider').valueAsNumber;
                find('amt').textContent = (change > 0 ? '+' : '') + change + '%';
                n *= 1 + change / 100;
            }
            n = Math.max(0, n);
            let rate = per9;
            if (rate !== null) {
                const input = find('nine');
                if (input.valueAsNumber !== Number(input.defaultValue)) rate = input.valueAsNumber;
                find('per9').textContent = rate.toFixed(2);
            }
            totals.replaceChildren();
            for (const key of (hit ? ['PA','HR','SB'] : ['IP','K','BB'])) {
                // The published count and rate were rounded independently. Reset restores the count exactly.
                const value = key === volume ? n : key === 'K' && rate !== null && rate !== per9 ? n * rate / 9
                    : Number.isFinite(h[key]) ? h[key] * n / h[volume] : null;
                const tile = element('div');
                tile.append(element('small', key), element('b', format(key, value)));
                totals.append(tile);
            }
        }
        update();
    }

    function detail() {
        const [side, id] = selection();
        const p = player(id);
        const f = p?.[side];
        const hit = side === 'H';
        const edit = view === 'lineup' && !reserve && order.length > 0;
        const place = edit ? 'Batting ' + (index + 1) + ' · ' + order[index][0]
            : reserve ? 'Reserve' : hit ? 'Batting' : 'Pitching';
        const heading = element('div', null, 'name');
        heading.append(element('h2', p?.name || 'Open slot'));
        if (f?.href) {
            const url = new URL(f.href, location.origin);
            if (url.origin === location.origin && !url.pathname.startsWith('//')) {
                url.searchParams.set('forecast', source);
                const link = element('a', 'Player card ↗');
                Object.assign(link, {id: 'card-link', href: url.pathname + url.search + url.hash, target: '_blank', rel: 'noopener'});
                heading.append(link);
            }
        }
        panel.replaceChildren(element('div', code + ' · ' + place, 'eyebrow'), heading);
        if (edit) editLineup();
        if (p) panel.append(element('p', p.positions.join(' / ') + (f?.role ? ' · ' + f.role : ''), 'thin'));
        if (f) {
            if (badges(f)) {
                const note = element('div', null, 'note');
                note.append(element('b', 'H+P · ' + badges(f)));
                if (f.source === 'prior') note.append(' No recent MLB or affiliated minor league sample is available.');
                if (f.source === 'partial') note.append(' H+P translates his minor league record.');
                if (f.conditional) note.append(' This workload assumes he is available in the listed role.');
                panel.append(note);
            }
            comparison(f, hit);
            if (!hit && f.starter_ip > 0 && f.relief_ip > 0) {
                panel.append(element('p', 'H+P innings · ' + format('IP', f.starter_ip) +
                    ' starting · ' + format('IP', f.relief_ip) + ' in relief', 'thin'));
            }
            if (f.note) panel.append(element('p', 'H+P · ' + f.note, 'thin'));
            scenario(f, hit);
        } else {
            panel.append(element('p', edit ? 'Choose an available player from this position.' : 'No projection for this role.'));
        }
        const back = element('a', '↑ Back to ' + views[view].toLowerCase());
        Object.assign(back, {id: 'back', href: '#tools'});
        panel.append(back);
    }

    function render(scroll = false) {
        root.dataset.source = source;
        for (const b of root.querySelectorAll('button[data-view]')) b.setAttribute('aria-pressed', b.dataset.view === view);
        for (const b of root.querySelectorAll('button[data-source]')) b.setAttribute('aria-pressed', b.dataset.source === source);
        list.replaceChildren(element('div', (source === 'hp' ? 'ValuCast H+P' : 'Steamer') + ' · 2027', 'eyebrow'));
        if (view === 'depth') renderDepth(); else renderRoster();
        detail();
        updateLink();
        if (scroll) {
            panel.focus({preventScroll: true});
            if (innerWidth <= 905 || panel.getBoundingClientRect().top < 0) panel.scrollIntoView({block: 'start'});
        }
    }

    find('club').value = code;
    find('club').onchange = e => location.assign(locationFor(e.target.value));
    for (const b of root.querySelectorAll('button[data-view]')) {
        b.onclick = () => {
            view = b.dataset.view;
            selectPlayer();
            render();
        };
    }
    for (const b of root.querySelectorAll('button[data-source]')) {
        b.onclick = () => {
            source = b.dataset.source;
            render();
        };
    }
    selectPlayer(query.get('player'), query.get('side'));
    render();
})();
