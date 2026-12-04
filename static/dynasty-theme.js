(() => {
    const root = document.documentElement;
    const themeKey = 'vc-dynasty-theme';
    try {
        root.dataset.vcTheme = localStorage.getItem(themeKey) === 'day' ? 'day' : 'night';
    } catch { /* The server renders Night when storage is unavailable. */ }

    // Capture resource errors, including lazy images inserted by HTMX.
    document.addEventListener('error', event => {
        if (event.target.matches?.('.mlb-headshot img, .mlb-team-mark img')) event.target.hidden = true;
    }, true);

    document.addEventListener('keydown', event => {
        const search = document.getElementById('search-input');
        if (!search || event.ctrlKey || event.metaKey || event.altKey || document.querySelector('dialog[open]')) return;
        if (event.key === '/' && !event.target.isContentEditable && !event.target.closest('input, textarea, select')) {
            event.preventDefault();
            search.focus();
        }
    });

    document.addEventListener('DOMContentLoaded', () => {
        const appearance = document.querySelector('.vc-appearance');
        const toggle = document.getElementById('vc-theme-toggle');
        function syncTheme() {
            const color = getComputedStyle(document.body).backgroundColor;
            document.querySelector('meta[name="theme-color"]')?.setAttribute('content', color);
            toggle?.setAttribute('aria-pressed', String(root.dataset.vcTheme === 'day'));
        }
        syncTheme();
        if (!appearance || !toggle) return;
        toggle.addEventListener('click', () => {
            const theme = root.dataset.vcTheme === 'night' ? 'day' : 'night';
            root.dataset.vcTheme = theme;
            try { localStorage.setItem(themeKey, theme); } catch { /* Still works for this visit. */ }
            syncTheme();
        });
        appearance.hidden = false;
    });
})();
