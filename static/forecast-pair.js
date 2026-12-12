// Delegation works for in-place cards as well as full pages. No board reload or repricing.
document.addEventListener('click', event => {
    const choice = event.target.closest('button[data-pick-feed]');
    if (!choice) return;
    const card = choice.closest('.forecast-pair');
    if (!card) return;
    event.stopPropagation();
    card.dataset.projectionSource = choice.dataset.pickFeed;
    for (const item of card.querySelectorAll('[data-pick-feed]')) {
        item.setAttribute('aria-pressed', item === choice ? 'true' : 'false');
    }
});
document.documentElement.dataset.forecastSwitch = '';
