// The full article and its fragment links also work without JavaScript.
(() => {
    const article = document.querySelector('.methodology');
    if (!article) return;

    const sections = article.querySelectorAll('.methodology-sections > section');
    const links = article.querySelectorAll('.methodology-index a');
    const menu = article.querySelector('.methodology-index-compact');
    const label = menu.querySelector('summary span');

    function showTopic() {
        const target = document.getElementById(location.hash.slice(1));
        const section = target?.closest('.methodology-sections > section');
        const topic = section ? section.dataset.topic || section.id : 'overview';
        for (const part of sections) {
            part.hidden = (part.dataset.topic || part.id) !== topic;
        }
        for (const link of links) {
            if (link.hash === '#' + topic) {
                link.setAttribute('aria-current', 'location');
                label.textContent = link.textContent;
            } else {
                link.removeAttribute('aria-current');
            }
        }
        menu.open = false;

        // Player cards link directly to individual terms, sometimes inside a summary.
        if (section) {
            const disclosure = target.closest('details');
            if (disclosure) disclosure.open = true;
            const heading = target === section ? section.querySelector('h2') : target;
            heading.tabIndex = -1;
            heading.focus({preventScroll: true});
            if (target.id === topic) {
                window.scrollTo(0, 0);
            } else {
                target.scrollIntoView({block: 'start'});
            }
        }
    }

    // A second click on the current link doesn't fire hashchange.
    menu.addEventListener('click', event => {
        if (event.target.closest('a')?.hash === location.hash) menu.open = false;
    });
    window.addEventListener('hashchange', showTopic);
    article.classList.add('has-topics');
    showTopic();
})();
