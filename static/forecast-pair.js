// Delegation works for in-place cards as well as full pages. No board reload or repricing.
document.addEventListener('click', event => {
    const choice = event.target.closest('button[data-pick-feed]');
    if (!choice) return;
    const card = choice.closest('.forecast-pair');
    if (!card) return;
    event.stopPropagation();
    const feed = choice.dataset.pickFeed;
    card.dataset.projectionSource = feed;
    card.closest('.player-detail')?.querySelectorAll('[data-read-feed]:not([data-only-read])').forEach(read => {
        read.hidden = feed !== 'both' && read.dataset.readFeed !== feed;
    });
    const share = card.closest('.player-detail')?.querySelector(
        'a[href^="/dynasty/player-card/"], a[href^="/redraft/player-card/"]'
    );
    if (share) {
        const url = new URL(share.href);
        if (feed === 'steamer') url.searchParams.delete('forecast');
        else url.searchParams.set('forecast', feed === 'valucast' ? 'hp' : 'both');
        share.setAttribute('href', url.pathname + url.search + url.hash);
    }
    for (const item of card.querySelectorAll('[data-pick-feed]')) {
        item.setAttribute('aria-pressed', item === choice ? 'true' : 'false');
    }
});
document.documentElement.dataset.forecastSwitch = '';
