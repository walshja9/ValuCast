const selected = new Set();

function beginCompare(trigger) {
    document.getElementById('league-setup').classList.add('discover-comparing');
    if (selected.size === 2) {
        openCompare(trigger);
        return;
    }
    document.getElementById('compare-bar').style.display = 'flex';
    document.getElementById('compare-count').textContent = selected.size ? 'Choose a second player with +' : 'Choose two players with +';
    if (matchMedia('(pointer:fine)').matches) document.getElementById('search-input').focus();
}

function beginMenuCompare(button) {
    const menu = button.closest('details');
    menu.open = false;
    beginCompare(menu.querySelector(':scope > summary'));
}

function syncCompareControls(root = document) {
    root.querySelectorAll('button[data-compare-id]').forEach(button => {
        const active = selected.has(button.dataset.compareId);
        button.classList.toggle('selected', active);
        button.setAttribute('aria-pressed', String(active));
        if (button.dataset.compareName) {
            button.setAttribute('aria-label', active ? 'Remove ' + button.dataset.compareName + ' from compare' : 'Add ' + button.dataset.compareName + ' to compare');
        }
    });
}

function toggleCompare(id) {
    if (selected.has(id)) {
        selected.delete(id);
    } else {
        if (selected.size >= 2) {
            document.getElementById('compare-count').textContent = 'Two players selected. Remove one to choose another.';
            return false;
        }
        selected.add(id);
    }
    syncCompareControls();
    const bar = document.getElementById('compare-bar');
    const count = document.getElementById('compare-count');
    const btn = document.getElementById('compare-btn');
    bar.style.display = selected.size > 0 ? 'flex' : 'none';
    count.textContent = selected.size + ' selected';
    btn.disabled = selected.size !== 2;
    return true;
}

function canFocusCompareButton(button) {
    return button?.isConnected && !button.disabled && !button.closest('details:not([open])') && button.getClientRects().length;
}

function compareDiscovery() {
    const headerButton = document.querySelector('.site-header > button[aria-controls="compare-bar"], #dynasty-compare-action, #board-compare-action');
    return canFocusCompareButton(headerButton) ? headerButton : document.querySelector('.site-nav-research > summary');
}

function clearCompare() {
    document.getElementById('league-setup').classList.remove('discover-comparing');
    selected.clear();
    syncCompareControls();
    document.getElementById('compare-btn').disabled = true;
    document.getElementById('compare-bar').style.display = 'none';
    compareDiscovery()?.focus();
}

const compareDialog = document.getElementById('compare-overlay');
const compareContent = document.getElementById('compare-content');
let compareOpener;

function openCompare(trigger) {
    if (selected.size !== 2 || compareDialog.open) return;
    const [first, second] = selected;
    const params = new URLSearchParams(new FormData(document.getElementById('league-setup')));
    params.set('p1', first);
    params.set('p2', second);

    // A late response can only write to its own opening's result node.
    const result = document.createElement('div');
    result.append(document.getElementById('compare-loading-template').content.cloneNode(true));
    compareContent.replaceChildren(result);
    compareOpener = trigger || document.activeElement;
    compareDialog.showModal();
    const showError = () => {
        if (compareDialog.open && result.isConnected) result.textContent = 'Could not load the comparison. Close it and try again.';
    };
    result.addEventListener('htmx:afterRequest', event => {
        if (event.detail.failed) showError();
    }, {once: true});
    htmx.ajax('GET', '/compare?' + params, {source: result, target: result, swap: 'innerHTML'}).catch(showError);
}

compareDialog.addEventListener('close', () => {
    if (compareDialog.open) return;
    const result = compareContent.firstElementChild;
    if (result) htmx.trigger(result, 'htmx:abort');
    compareContent.replaceChildren();
    const trigger = canFocusCompareButton(compareOpener) ? compareOpener : compareDiscovery();
    trigger?.focus();
    compareOpener = null;
});
