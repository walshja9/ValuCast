(() => {
    const board = document.getElementById('league-setup');
    const dialog = document.getElementById('dynasty-league-editor');
    const form = document.getElementById('dynasty-league-manual');
    const preset = form.elements.preset;
    const dimensions = ['teams', 'budget', 'roster', 'pslots'];
    board.querySelectorAll('[data-open-league]').forEach(button => {
        button.addEventListener('click', () => {
            // Desktop category edits, imports and saved settings may have refreshed the board.
            const current = new FormData(board);
            for (const field of dimensions) form.elements[field].value = current.get(field);
            preset.value = current.get('preset') || '5x5';
            dialog.showModal();
            (button.dataset.openLeague === 'budget' ? form.elements.teams : preset).focus();
        });
    });
    document.getElementById('close-dynasty-league').addEventListener('click', () => dialog.close());
    preset.addEventListener('change', () => form.requestSubmit());
    form.addEventListener('formdata', event => {
        const current = new FormData(board);
        for (const field of ['position', 'pool', 'search', 'limit', 'rank_by', 'cats', 'pcats']) {
            for (const value of current.getAll(field)) {
                if (value) event.formData.append(field, value);
            }
        }
        const settings = {};
        for (const field of [...dimensions, 'preset']) settings[field] = event.formData.get(field);
        try { localStorage.setItem('vc-league-settings', JSON.stringify(settings)); } catch {}
    });
    board.addEventListener('change', event => {
        if (event.target.name === 'position') {
            document.getElementById('dynasty-filter-selection').textContent =
                event.target.value ? ' · ' + event.target.value : '';
        }
    });
})();
