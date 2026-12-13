(() => {
    const visit = document.currentScript.dataset;
    const cards = document.querySelectorAll(".rankings-card[data-edition]");
    const key = board => "vc.rankings.lastVisit.v1." + board;
    function lastVisit(board) {
        const stamp = localStorage.getItem(key(board)) || "";
        if (!/^\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?\+00:00)?$/.test(stamp)) return NaN;
        const time = Date.parse(stamp);
        return Number.isFinite(time) && new Date(time).toISOString().slice(0, 10) === stamp.slice(0, 10) ? time : NaN;
    }
    function refresh() {
        if (document.visibilityState !== "visible") return;
        try {
            if (visit.board) {
                const prior = lastVisit(visit.board);
                if (!Number.isFinite(prior) || Date.parse(visit.edition) > prior) {
                    localStorage.setItem(key(visit.board), visit.edition);
                }
            }
            for (const card of cards) {
                const prior = lastVisit(card.dataset.board);
                card.querySelector("[data-new-edition]").hidden = !(Date.parse(card.dataset.edition) > prior);
            }
        } catch { /* Dates and board links also work when browser storage is unavailable. */ }
    }
    refresh();
    window.addEventListener("pageshow", refresh);
    window.addEventListener("storage", refresh);
    document.addEventListener("visibilitychange", refresh);
})();
