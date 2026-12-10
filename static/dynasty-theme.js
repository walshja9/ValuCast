(() => {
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

})();
