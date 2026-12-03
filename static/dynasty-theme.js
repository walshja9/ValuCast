(() => {
    const root = document.documentElement;
    const key = 'vc-dynasty-theme';
    let theme = 'night';
    try {
        if (localStorage.getItem(key) === 'day') theme = 'day';
    } catch { /* Private browsing can make storage unavailable. */ }

    function apply(next) {
        root.dataset.vcTheme = next;
        document.querySelector('meta[name="theme-color"]')?.setAttribute('content', next === 'day' ? '#f7f5ef' : '#15191c');
    }

    apply(theme);
    document.addEventListener('DOMContentLoaded', () => {
        const toggle = document.getElementById('vc-theme-toggle');
        if (!toggle) return;
        toggle.hidden = false;
        toggle.setAttribute('aria-pressed', String(theme === 'day'));
        toggle.addEventListener('click', () => {
            theme = root.dataset.vcTheme === 'night' ? 'day' : 'night';
            apply(theme);
            toggle.setAttribute('aria-pressed', String(theme === 'day'));
            try { localStorage.setItem(key, theme); } catch { /* Still works for this visit. */ }
        });
    });
})();
