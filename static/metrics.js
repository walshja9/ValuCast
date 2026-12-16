/* First-party interaction counts. Same-origin beacon, so the
   site's CSP is untouched. No identifiers are read or sent from here — the
   server manages the anonymous vc_vid cookie; this file never touches it. */
(function () {
    "use strict";
    function send(metric, target) {
        try {
            var body = JSON.stringify({ metric: metric, target: target || null });
            if (navigator.sendBeacon) {
                navigator.sendBeacon(
                    "/metrics/event",
                    new Blob([body], { type: "application/json" })
                );
            }
        } catch (e) { /* metrics must never break the page */ }
    }
    // Only a small set of event names leaves the browser. No terms, IDs,
    // filter settings or interaction timestamps go into the payload.
    var searchTimer;
    document.addEventListener("input", function (ev) {
        if (!ev.isTrusted || ev.target.id !== "search-input") return;
        clearTimeout(searchTimer);
        if (ev.isComposing || !ev.target.value.trim()) return;
        searchTimer = setTimeout(function () {
            if (ev.target.isConnected && ev.target.value.trim()) send("player_search");
        }, 600);
    });
    document.addEventListener("change", function (ev) {
        var field = ev.target;
        if (!ev.isTrusted || !field.form || field.form.id !== "league-setup") return;
        if (field.id === "board-sort" || field.id === "prospect-preset" ||
            /^(position|pool|rank_by|callups|universe|limit|mode|forecast|source|format|role|state|org|level|eta|availability|rank_move|draft_year|age_min|age_max|rank_min|rank_max|preset)$/.test(field.name)) {
            send("board_filter");
        }
    }, true);
    // A reader can stay on one board. Count once after 30 visible seconds
    // with a trusted interaction. Never send a periodic heartbeat.
    var elapsed = 0, started = null, readingTimer, done = false;
    function updateReading() {
        if (done) return;
        if (document.hidden) {
            clearTimeout(readingTimer);
            if (started !== null) elapsed += performance.now() - started;
            started = null;
        } else if (started === null) {
            started = performance.now();
            readingTimer = setTimeout(function () {
                if (document.hidden || done) return;
                done = true;
                send("active_30s");
            }, Math.max(0, 30000 - elapsed));
        }
    }
    function beginReading(ev) {
        if (!ev.isTrusted || document.hidden) return;
        ["pointerdown", "keydown", "wheel", "touchstart"].forEach(function (name) {
            document.removeEventListener(name, beginReading, true);
        });
        document.addEventListener("visibilitychange", updateReading);
        updateReading();
    }
    ["pointerdown", "keydown", "wheel", "touchstart"].forEach(function (name) {
        document.addEventListener(name, beginReading, {capture: true, passive: true});
    });

    /* Central share-surface recognition (review F4): any internal link to a
       /share-card page or PNG, a /player-card page or PNG, or a /share/ PNG
       counts as a share_card click without per-template tagging. */
    var SHARE_PATH = /(\/share-card(\.png)?$)|(\/player-card\/)|(^\/share\/)/;
    document.addEventListener("click", function (ev) {
        if (!ev.isTrusted || !ev.target || !ev.target.closest) { return; }
        var tagged = ev.target.closest("[data-metric]");
        if (tagged) {
            send(tagged.getAttribute("data-metric"), tagged.hostname || null);
            return;
        }
        // Scout uses an in-page card link. Board names navigate to full cards.
        // Count the request to open, without collecting the destination.
        var card = ev.target.closest("a[data-player-card], a.player-name-link");
        if (card && card.origin === location.origin &&
            /^\/(scout\/players|player)\//.test(card.pathname)) {
            send("card_open");
            return;
        }
        // Observe the actual expansion after the row or chevron handler.
        // Ignore closes, automatic deep links, and controls within the row.
        var row = ev.target.closest("tr.player-row");
        var toggle = row && row.querySelector(".detail-toggle");
        if (toggle && toggle.getAttribute("aria-expanded") === "false") {
            setTimeout(function () {
                if (toggle.isConnected && toggle.getAttribute("aria-expanded") === "true") {
                    send("card_open");
                }
            }, 0);
        }
        var link = ev.target.closest("a[href]");
        if (!link || !link.hostname) { return; }
        if (link.hostname === window.location.hostname) {
            if (SHARE_PATH.test(link.pathname)) {
                send("share_card", null);
            }
            return;
        }
        if (link.protocol === "http:" || link.protocol === "https:") {
            send("outbound", link.hostname);
        }
    }, true);
})();
