// Show separate links. Never insert ungraded players into the board or its export.
(() => {
  const input = document.getElementById("search-input");
  const box = document.getElementById("rookie-matches");
  if (!input || !box) return;
  let controller,
    timer,
    version = 0;
  function refresh() {
    clearTimeout(timer);
    controller?.abort();
    const term = input.value.trim();
    const ticket = ++version;
    box.hidden = true;
    box.replaceChildren();
    if (term.length < 2) return;
    timer = setTimeout(async () => {
      controller = new AbortController();
      try {
        const params = new URLSearchParams({ q: term });
        const response = await fetch(box.dataset.url + "/search?" + params, { signal: controller.signal });
        if (!response.ok) return;
        const data = await response.json();
        if (!data.total || ticket !== version || input.value.trim() !== term) return;
        const title = document.createElement("strong");
        title.textContent = "Rookie ball · " + data.total + " ungraded · " + data.as_of;
        box.append(title);
        for (const p of data.players) {
          const link = document.createElement("a");
          link.href = box.dataset.url + "#player=" + p.id;
          link.textContent =
            p.name +
            " · " +
            p.club +
            " " +
            p.pos +
            " · " +
            p.leagues.join("/") +
            " · age " +
            p.age;
          box.append(link);
        }
        if (data.total > data.players.length) {
          const link = document.createElement("a");
          link.href = box.dataset.url + "#find=" + encodeURIComponent(term);
          link.textContent = "See all " + data.total + " matches";
          box.append(link);
        }
        box.hidden = false;
      } catch {
        // Optional lookup. The normal board search works independently.
      }
    }, 220);
  }
  input.addEventListener("input", refresh);
  window.addEventListener("pageshow", refresh);
  window.addEventListener("popstate", refresh);
  refresh();
})();
