(() => {
    const board = document.getElementById('rankings-container');
    const form = document.getElementById('league-setup');
    const notice = document.getElementById('board-request-error');
    const detailText = notice.querySelector('[data-board-detail]');
    const retry = document.createElement('button');
    retry.type = 'button';
    retry.textContent = 'Retry';
    if (board) board.before(notice);
    let currentRequest = null;
    let failedPath = '';
    let retrying = false;
    let submittedFields = '';

    function boardRead(detail) {
        if (!board || !form || detail.target !== board || detail.requestConfig?.verb !== 'get') return '';
        const path = detail.pathInfo?.finalRequestPath;
        if (!path) return '';
        const url = new URL(path, location.href);
        // Accept only the board's own filter endpoint (also used by sorting and paging).
        if (url.origin !== location.origin || url.pathname !== form.getAttribute('hx-get')) return '';
        return url.pathname + url.search;
    }

    function clearFailure() {
        currentRequest = null;
        failedPath = '';
        retrying = false;
        notice.hidden = true;
        retry.remove();
        retry.removeAttribute('aria-disabled');
    }
    // A filter can change before its debounced request has started.
    const fields = () => new URLSearchParams(new FormData(form)).toString();
    for (const name of ['input', 'change']) form?.addEventListener(name, () => {
        if (fields() !== submittedFields) clearFailure();
    }, true);
    document.body.addEventListener('htmx:beforeRequest', event => {
        const detail = event.detail;
        const path = boardRead(detail);
        if (!path) return;
        // Leaving the search box can fire change for the same text already submitted by input.
        if (path === failedPath && detail.requestConfig.triggeringEvent?.type === 'change') {
            event.preventDefault();
            return;
        }
        if (detail.elt !== retry) clearFailure();
        submittedFields = fields();
        currentRequest = detail.xhr;
    });
    document.body.addEventListener('htmx:beforeSwap', event => {
        const detail = event.detail;
        if (boardRead(detail)) {
            if (detail.xhr !== currentRequest) event.preventDefault();
        } else if (detail.xhr.status === 503 && detail.target?.id === 'rankings-container') {
            detail.shouldSwap = true;
            detail.isError = false;
        }
    });
    for (const name of ['htmx:responseError', 'htmx:sendError', 'htmx:timeout']) {
        document.body.addEventListener(name, ({detail}) => {
            const path = boardRead(detail);
            if (!path) return htmxFailureNotice();
            if (detail.xhr !== currentRequest) return;
            failedPath = path;
            retrying = false;
            retry.removeAttribute('aria-disabled');
            // The app supplies a more specific readiness message with some 503s.
            const message = detail.xhr.status === 503 && new DOMParser()
                .parseFromString(detail.xhr.responseText, 'text/html').querySelector('.notice[role="alert"]');
            detailText.textContent = message ? message.textContent : '';
            detailText.hidden = !message;
            if (!retry.isConnected) notice.append(retry);
            notice.hidden = false;
        });
    }
    retry.addEventListener('click', () => {
        if (!failedPath || retrying) return;
        retrying = true;
        retry.setAttribute('aria-disabled', 'true');
        // The saved URL already contains the exact submitted query, including repeated keys.
        htmx.ajax('GET', failedPath, {source: retry, target: board, swap: 'innerHTML'}).catch(() => {});
    });
    document.body.addEventListener('htmx:afterSwap', ({detail}) => {
        if (detail.target !== board || detail.xhr !== currentRequest) return;
        const returnFocus = retrying && document.activeElement === retry;
        clearFailure();
        if (returnFocus) {
            if (!board.hasAttribute('tabindex')) board.tabIndex = -1;
            board.focus({preventScroll: true});
        }
    });
})();
