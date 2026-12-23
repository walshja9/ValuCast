(() => {
  const host = document.getElementById("rookie-app");
  const ui = host.attachShadow({ mode: "open" });
  ui.append(document.getElementById("rookie-view").content.cloneNode(true));

  const { rows, clubs, urls, keys, lower, qual, season, as_of } = JSON.parse(
    document.getElementById("rookie-season").textContent,
  );
  const snapshot = new Date(as_of + "T00:00:00Z").toLocaleDateString("en-US", {
    month: "short", day: "numeric", year: "numeric", timeZone: "UTC"
  });
  const $ = (id) => ui.getElementById(id),
    esc = (s) => String(s).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;"),
    norm = (s) =>
      s
        .normalize("NFD")
        .replace(/[\u0300-\u036f]/g, "")
        .toLowerCase()
        .replace(/[^a-z0-9]/g, "");
  const mobile = matchMedia("(max-width:870px)"),
    per = 24;
  let byAge = true,
    role = "H",
    chosen = -1,
    pg = 0,
    dir = -1,
    match = [],
    last = null,
    selected = null,
    previousList = null;
  const filters = ["find", "club", "lg", "age", "pos", "cut", "metric"];
  rows.forEach((r, i) => {
    r.idx = i;
    r.key = norm(r.name);
  });
  function fmt(k, x) {
    if (x == null) return "—";
    if (k.includes("%")) return x.toFixed(1) + "%";
    if (["HR", "SB"].includes(k)) return String(x);
    if (["OPS", "ISO", "AVG", "OBP", "SLG"].includes(k)) return x.toFixed(3).replace(/^0\./, ".");
    return x.toFixed(2);
  }
  const pct = (x) => (x == null ? "—" : x > 99.9 ? "99.9+" : x < 0.1 ? "&lt;0.1" : x.toFixed(1));
  const unit = () => (role === "H" ? "PA" : "BF"),
    noun = () => (role === "H" ? "hitters" : "pitchers");
  function reverse() {
    return lower[role].includes($("metric").value);
  }
  function options(id, vs) {
    $(id).replaceChildren(...vs.map((v) => new Option(v, v)));
  }
  for (const [k, name] of Object.entries(clubs)) $("club").add(new Option(k + " · " + name, k));
  for (let j = 16; j <= 25; j++) $("age").add(new Option(j, j));
  function setRoleControls(r) {
    role = r;
    byAge = true;
    for (const x of ["H", "P"]) $(x).setAttribute("aria-pressed", String(x === role));
    options("pos", [
      "All",
      ...new Set(
        rows
          .filter((p) => p.role === role)
          .map((p) => p.pos)
          .sort(),
      ),
    ]);
    options("cut", [1, 25, 50, 75, 100, 125, 150, 175, 200, 250]);
    $("cut").value = qual[role];
    $("volume").textContent = "Min " + unit();
    options("metric", keys[role]);
    dir = -1;
  }
  function switchRole(r) {
    setRoleControls(r);
    chosen = -1;
    update();
  }
  function reset() {
    for (const id of ["find", "club", "age", "lg"]) $(id).value = "";
    previousList = null;
    switchRole(role);
  }
  function update(keepSelection = false) {
    $("missing").hidden = true;
    $("missing").replaceChildren();
    $("back").hidden = !previousList;
    ui.querySelector(".workspace").hidden = false;
    pg = 0;
    const k = $("metric").value,
      query = norm($("find").value),
      min = +$("cut").value;
    match = rows.filter(
      (r) =>
        r.role === role &&
        r.v >= min &&
        (!$("club").value || r.club === $("club").value) &&
        (!$("lg").value || r.lg === $("lg").value) &&
        (!$("age").value || r.age === +$("age").value) &&
        ($("pos").value === "All" || r.pos === $("pos").value) &&
        (r.key.includes(query) || String(r.id) === query),
    );
    showLookup(query);
    if (byAge)
      match.sort(
        (a, b) =>
          (a.pct[k] == null) - (b.pct[k] == null) ||
          dir * (a.pct[k] - b.pct[k]) ||
          b.v - a.v ||
          a.key.localeCompare(b.key) ||
          a.id - b.id,
      );
    else
      match.sort(
        (a, b) =>
          (a.raw[k] == null) - (b.raw[k] == null) ||
          dir * (a.raw[k] - b.raw[k]) ||
          b.v - a.v ||
          a.key.localeCompare(b.key) ||
          a.id - b.id,
      );
    const index = match.findIndex((p) => p.idx === chosen);
    if (keepSelection && index >= 0) pg = Math.floor(index / per);
    else if (index < 0 || index >= per) chosen = match[0]?.idx ?? -1;
    $("order").textContent = dir === 1 ? "↑" : "↓";
    $("order").title = dir === 1 ? "Lowest first" : "Highest first";
    const unique = new Set(match.map((p) => p.id)).size,
      visible = match.filter((p) => p.pct[k] != null).length;
    $("count").innerHTML =
      "<b>" +
      unique +
      " " +
      (unique === 1 ? (role === "H" ? "hitter" : "pitcher") : noun()) +
      '</b><p class="hint">' +
      visible +
      (unique === match.length ? " with percentiles" : " lines with percentiles") +
      (unique === match.length ? "" : " · " + match.length + " lines") +
      "</p>";
    $("hint").innerHTML =
      "<b>" +
      k +
      " · " +
      (reverse() ? "Lower" : "Higher") +
      " is better.</b> " +
      (min < qual[role] ? "Short samples included. " : "") +
      (byAge ? "Sorted by percentile for each player’s age. " : "Sorted by the stat itself. ") +
      "Groups under 20 show a count instead. Filters don’t change percentiles." +
      (role === "P" ? " Starters and relievers share a comparison group." : "");
    $("labels").innerHTML =
      '<span>Player</span><span class="age">Age</span><span>' +
      unit() +
      '</span><button id="raw" aria-pressed="' +
      !byAge +
      '">' +
      k +
      '</button><button id="peer" aria-pressed="' +
      byAge +
      '">Percentile</button>';
    $("peer").onclick = () => {
      dir = byAge ? -dir : -1;
      byAge = true;
      chosen = -1;
      update();
    };
    $("raw").onclick = () => {
      dir = !byAge ? -dir : reverse() ? 1 : -1;
      byAge = false;
      chosen = -1;
      update();
    };
    draw();
  }
  function draw() {
    if (selected !== rows[chosen]) selected = null;
    syncAddress();
    const k = $("metric").value,
      list = match.slice(pg * per, (pg + 1) * per);
    $("table").innerHTML =
      list
        .map(
          (p) =>
            '<button class="row" data-i="' +
            p.idx +
            '" aria-pressed="' +
            (chosen === p.idx) +
            '"><span class="player">' +
            esc(p.name) +
            '<span class="sub">' +
            esc(p.club) +
            " · " +
            esc(p.pos) +
            " · " +
            p.lg +
            '<span class="mobileAge"> · ' +
            p.age +
            " yr</span></span>" +
            (role === "P"
              ? '<span class="role-note">' +
                p.gs +
                (p.gs === 1 ? " start" : " starts") +
                " in " +
                p.g +
                (p.g === 1 ? " game" : " games") +
                "</span>"
              : "") +
            '</span><span class="age">' +
            p.age +
            "</span><span>" +
            p.v +
            '</span><span class="value">' +
            fmt(k, p.raw[k]) +
            "</span>" +
            (p.pct[k] == null
              ? '<span class="reason">' +
                (p.v < qual[role]
                  ? "&lt;" + qual[role] + " " + unit()
                  : p.peers + (p.peers === 1 ? " player" : " players")) +
                "</span>"
              : '<span class="pt">' + pct(p.pct[k]) + "</span>") +
            "</button>",
        )
        .join("") || '<p class="empty">No matches. Try a lower minimum or reset the filters.</p>';
    $("page").textContent = match.length
      ? pg * per + 1 + "–" + (pg * per + list.length) + " of " + match.length
      : "0 players";
    $("prev").disabled = !pg;
    $("next").disabled = (pg + 1) * per >= match.length;
    detail();
  }
  function ball(x) {
    return (
      '<div class="track"><i style="width:' +
      x +
      '%"></i><svg aria-hidden="true" style="left:' +
      x +
      '%" viewBox="0 0 20 20"><circle r="9.4" cx="10" cy="10" fill="#f9f7ed" stroke="#234744"/><path d="M6 3Q11 10 6 17M14 3Q9 10 14 17" fill="none" stroke="#de5654" stroke-width="1.6"/></svg></div>'
    );
  }
  function detail() {
    const p = rows[chosen],
      card = $("card");
    if (!p) {
      card.innerHTML = "<h3>No player selected</h3>";
      return;
    }
    const k = $("metric").value,
      got = p.pct[k] != null,
      cut = qual[role],
      U = unit(),
      small = p.v < cut;
    const facts =
      role === "H"
        ? [p.v + " PA", p.hits + (p.hits === 1 ? " hit" : " hits"), p.bb + " BB", p.k + " K"]
        : [p.v + " BF", p.ip + " IP", p.gs + " GS / " + p.g + " G", p.k + " K", p.bb + " BB"];
    let html =
      '<div class="between"><span class="eyebrow">' +
      esc(p.club) +
      " · " +
      p.lg +
      " · " +
      (role === "H" ? "Hitting" : "Pitching") +
      '</span><span class="shield">Ungraded</span><button class="close" id="close">Close</button></div><h2>' +
      esc(p.name) +
      '</h2><p class="hint">' +
      esc(clubs[p.club]) +
      (p.pos && p.pos !== "—" ? " · Roster " + esc(p.pos) : "") +
      " · Age " +
      p.age +
      '</p><div class="facts">' +
      facts.map((f) => "<span>" + f + "</span>").join("") +
      "</div>";
    const cohort = p.peers + " " + p.lg + " " + noun() + " age " + p.age;
    html +=
      '<div class="scope"><strong>' +
      (got
        ? (p.places[k][1] > 1 ? "Tied for " : "") + "#" + p.places[k][0] + " in " + k + " among " + cohort
        : "Percentiles unavailable") +
      "</strong><p>" +
      (got
        ? "Includes everyone with at least " + cut + " " + U + ", even outside these filters."
        : small
          ? "Only " + p.v + " " + U + " here. The minimum is " + cut + " " + U + "."
          : cohort + " qualified. At least 20 are needed.") +
      "</p></div>";
    html += '<div class="stat col"><span>Stat</span><span></span><span>Pctl</span><span>Value</span></div>';
    for (const m of keys[role])
      html +=
        '<div class="stat ' +
        (m === k ? "pick" : "") +
        '"><span>' +
        m +
        "</span>" +
        (p.pct[m] != null ? ball(p.pct[m]) : "<div></div>") +
        "<b>" +
        pct(p.pct[m]) +
        "</b><span>" +
        fmt(m, p.raw[m]) +
        "</span></div>";
    html +=
      '<p class="explain">' +
      (got
        ? "<strong>Higher percentiles mean stronger results.</strong> Lower " +
          (role === "H" ? "strikeout rates help hitters." : "BB%, ERA, WHIP and HR/9 help pitchers.")
        : "<strong>Raw stats only.</strong> A dash in the value column means the rate is undefined.") +
      " " +
      (role === "P" ? "Starters and relievers are compared together." : "Counts reflect playing time.") +
      "</p>";
    if (p.sig)
      html +=
        '<details class="signing"><summary>International signing</summary><p>' +
        esc(p.sig.org) +
        " · " +
        p.sig.date +
        "</p><p>Reported bonus · " +
        esc(p.sig.price) +
        (p.sig.different ? " (reports differ on the amount)" : "") +
        "</p><p>" +
        p.sig.sources
          .map(
            (s) =>
              '<a target="_blank" rel="noopener noreferrer" href="' +
              urls[s] +
              '">' +
              (s ? "MLB" : "Associated Press") +
              " ↗</a>",
          )
          .join(" · ") +
        "</p></details>";
    const others = rows.filter((r) => r.id === p.id && r !== p);
    if (others.length)
      html +=
        '<div class="explain">Other ' + season + ' lines<br>' +
        others
          .map(
            (r) =>
              '<button class="other-line" data-alt="' +
              r.idx +
              '">' +
              r.lg +
              " · " +
              (r.role === "P" ? "Pitching" : "Hitting") +
              " · " +
              r.v +
              (r.role === "H" ? " PA" : " BF") +
              "</button>",
          )
          .join(" ") +
        "</div>";
    html +=
      '<div class="actions"><button class="export" id="export">Share graphic</button><button id="copy">Copy link</button></div>';
    html += '<p><a href="/prospects/development?a=' + p.id + p.role + 'R">Compare development trends →</a></p>';
    card.innerHTML = html;
    for (const b of card.querySelectorAll("[data-alt]"))
      b.onclick = () => openLine(rows[Number(b.dataset.alt)]);
    $("export").onclick = () => share(p, k);
    $("copy").onclick = async (e) => {
      const button = e.currentTarget;
      const u = cardUrl(p, k);
      try {
        await navigator.clipboard.writeText(u.href);
        button.textContent = "Copied";
      } catch {
        window.prompt("Copy this card link", u.href);
      }
    };
    $("close").onclick = closeCard;
  }
  function closeCard() {
    $("side").classList.remove("shown");
    document.body.style.overflow = "";
    $("card").removeAttribute("role");
    $("card").removeAttribute("aria-modal");
    for (const el of [
      ...ui.querySelectorAll(".title,.tools,.board,footer,#lookup,#back"),
      ...document.querySelectorAll(".site-header,.site-footer"),
    ])
      el.inert = false;
    if (last?.isConnected) last.focus({ preventScroll: true });
  }
  $("table").onclick = (e) => {
    const b = e.target.closest("button[data-i]");
    if (!b) return;
    chosen = +b.dataset.i;
    selected = rows[chosen];
    syncAddress();
    last = b;
    for (const t of $("table").children) t.setAttribute("aria-pressed", String(t === b));
    detail();
    if (mobile.matches) {
      for (const el of [
        ...ui.querySelectorAll(".title,.tools,.board,footer,#lookup,#back"),
        ...document.querySelectorAll(".site-header,.site-footer"),
      ])
        el.inert = true;
      $("side").classList.add("shown");
      document.body.style.overflow = "hidden";
      $("card").setAttribute("role", "dialog");
      $("card").setAttribute("aria-modal", "true");
      $("card").scrollTop = 0;
      $("close").focus();
    }
  };
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !$("sharing").open && $("side").classList.contains("shown")) closeCard();
  });
  $("side").onclick = (e) => {
    if (e.target === $("side")) closeCard();
  };
  mobile.addEventListener("change", closeCard);
  for (const x of ["H", "P"])
    $(x).onclick = () => {
      if (x !== role) switchRole(x);
    };
  for (const x of ["lg", "club", "age", "pos", "cut"]) $(x).onchange = () => update();
  $("find").oninput = () => update();
  $("reset").onclick = reset;
  $("metric").onchange = () => {
    dir = byAge ? -1 : reverse() ? 1 : -1;
    if (!selected) chosen = -1;
    update(Boolean(selected));
  };
  $("order").onclick = () => {
    dir *= -1;
    chosen = -1;
    update();
  };
  for (const x of ["prev", "next"])
    $(x).onclick = () => {
      pg += x === "next" ? 1 : -1;
      chosen = match[pg * per].idx;
      draw();
      ui.querySelector(".board").scrollIntoView({ block: "start" });
    };

  function showLookup(q) {
    const container = $("lookup");
    container.hidden = q.length < 2;
    if (container.hidden) {
      container.replaceChildren();
      return;
    }
    const entries = rows
      .filter((p) => p.key.includes(q) || String(p.id) === q)
      .sort((a, b) => (a.key !== q) - (b.key !== q) || a.key.localeCompare(b.key) || a.id - b.id);
    if (entries.length === 1 && match.length === 1) {
      container.hidden = true;
      container.replaceChildren();
      return;
    }
    container.innerHTML =
      "<strong>Across all filters · " +
      entries.length +
      " matching " +
      (entries.length === 1 ? "line" : "lines") +
      '</strong><div class="options">' +
      entries
        .map(
          (p) =>
            '<button data-line="' +
            p.idx +
            '">' +
            esc(p.name) +
            " · " +
            esc(p.club) +
            " · " +
            p.lg +
            " · Age " +
            p.age +
            " · " +
            p.v +
            (p.role === "P" ? " BF" : " PA") +
            "</button>",
        )
        .join("") +
      "</div>";
  }
  $("lookup").onclick = (e) => {
    const b = e.target.closest("[data-line]");
    if (b) openLine(rows[+b.dataset.line]);
  };
  const linkKeys = ["player", "lg", "role", "metric"];
  // A list's automatic first row is not an explicit request for that player's permalink.
  function cardUrl(p, metric) {
    const url = new URL(location.href);
    url.hash = new URLSearchParams({ player: p.id, lg: p.lg, role: p.role, metric });
    return url;
  }
  function syncAddress() {
    const url = selected ? cardUrl(selected, $("metric").value) : new URL(location.href);
    if (!selected && location.hash) {
      const params = new URLSearchParams(location.hash.slice(1));
      if (linkKeys.some((key) => params.has(key)) ||
          (params.has("find") && params.get("find") !== $("find").value)) url.hash = "";
    }
    if (url.href !== location.href) history.replaceState(history.state, "", url);
  }
  function listState() {
    const values = Object.fromEntries(filters.map((id) => [id, $(id).value]));
    return { role, values, dir, byAge, chosen, selected };
  }
  $("back").onclick = () => {
    const saved = previousList;
    if (!saved) return;
    previousList = null;
    setRoleControls(saved.role);
    for (const id of filters) $(id).value = saved.values[id];
    ({ dir, byAge, chosen, selected } = saved);
    update(true);
    $("find").focus({ preventScroll: true });
  };
  function openLine(p, metric, fromUrl = false) {
    closeCard();
    const before = listState();
    if (role !== p.role) {
      setRoleControls(p.role);
      if (before.values.pos === p.pos) $("pos").value = p.pos;
      if (keys[role].includes(before.values.metric)) $("metric").value = before.values.metric;
    }
    // Crossing a filter boundary must not silently discard the whole list.
    for (const id of ["club", "age", "lg"]) {
      if ($(id).value && $(id).value !== String(p[id])) $(id).value = "";
    }
    if ($("pos").value !== p.pos) $("pos").value = "All";
    if (+$("cut").value > p.v) $("cut").value = 1;
    if (metric) $("metric").value = metric;
    if (fromUrl) {
      $("find").value = p.name;
      $("lg").value = p.lg;
    } else {
      const query = norm($("find").value);
      if (!p.key.includes(query) && String(p.id) !== query) $("find").value = "";
      if (before.role !== role || filters.some((id) => before.values[id] !== $(id).value))
        previousList ??= before;
    }
    chosen = p.idx;
    selected = p;
    update(true);
    const row = ui.querySelector('#table [data-i="' + p.idx + '"]');
    if (row) row.click();
  }

  function unavailable(lines) {
    // No default player or share actions while resolving a bad link.
    chosen = -1;
    match = [];
    $("table").replaceChildren();
    $("card").replaceChildren();
    $("lookup").hidden = true;
    $("back").hidden = true;
    ui.querySelector(".workspace").hidden = true;
    const notice = $("missing");
    notice.hidden = false;
    const title = document.createElement("h2");
    title.textContent = lines.length ? "That " + season + " line is unavailable" : "Player not found";
    const note = document.createElement("p");
    note.textContent = lines.length
      ? "Choose an available line for " + lines[0].name + "."
      : "We couldn’t find this player in the " + season + " Rookie Ball snapshot. Try searching by name.";
    notice.replaceChildren(title, note);
    for (const p of lines) {
      const button = document.createElement("button");
      button.textContent = [p.name, p.club, p.lg, p.role === "H" ? "Hitting" : "Pitching",
        p.v + (p.role === "H" ? " PA" : " BF")].join(" · ");
      button.onclick = () => openLine(p, null, true);
      notice.append(button);
    }
    const clear = document.createElement("button");
    clear.textContent = "Show leaderboard";
    clear.onclick = reset;
    notice.append(clear);
  }
  function linked() {
    if (modal.open) modal.close();
    closeCard();
    previousList = selected = null;
    chosen = -1;
    setRoleControls("H");
    for (const id of ["find", "club", "age", "lg"]) $(id).value = "";
    const params = new URLSearchParams(location.hash.slice(1));
    if (linkKeys.some((key) => params.has(key))) {
      const lines = rows.filter((p) => String(p.id) === params.get("player"));
      const metric = params.get("metric");
      const picks = lines.filter((p) =>
        (!params.has("lg") || params.get("lg") === p.lg) &&
        (!params.has("role") || params.get("role") === p.role) &&
        (!params.has("metric") || keys[p.role].includes(metric)));
      const ambiguous = linkKeys.some((key) => params.getAll(key).length > 1);
      if (ambiguous || !picks.length) return unavailable(ambiguous ? [] : lines);
      // Global search may provide just an ID. Only pick from that player's matching lines.
      const best = picks.sort((a, b) => b.v / qual[b.role] - a.v / qual[a.role])[0];
      openLine(best, metric, true);
      return;
    }
    if (params.has("find")) $("find").value = params.get("find").slice(0, 96);
    update();
  }
  window.addEventListener("hashchange", linked);

  // Render the selected league line locally. Only the measured statistics appear.
  function drawGraphic(p, k) {
    const ctx = $("graphic").getContext("2d");
    const cream = "#f6f3ea",
      muted = "#b2c9ca",
      mint = "#83ebbc",
      dark = "#122126",
      red = "#f85d5d";
    const pitcher = p.role === "P",
      limit = qual[p.role],
      unit = pitcher ? "BF" : "PA";
    const shown = p.pct[k] != null,
      group = p.lg + " " + (pitcher ? "pitchers" : "hitters") + " age " + p.age;
    function box(x, y, w, h, color) {
      ctx.fillStyle = color;
      ctx.fillRect(x, y, w, h);
    }
    function text(t, x, y, n, color = cream, weight = 600, align = "left", max = 965, face = "Public Sans") {
      ctx.textAlign = align;
      ctx.fillStyle = color;
      do {
        ctx.font = weight + " " + n + 'px "' + face + '", Arial, sans-serif';
        n--;
      } while (n > 18 && ctx.measureText(t).width > max);
      ctx.fillText(t, x, y, max);
    }
    function path(color, w, points) {
      ctx.strokeStyle = color;
      ctx.lineWidth = w;
      ctx.beginPath();
      points.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
      ctx.stroke();
    }
    const bg = ctx.createLinearGradient(0, 0, 850, 1250);
    bg.addColorStop(0, "#203d40");
    bg.addColorStop(0.63, dark);
    bg.addColorStop(1, "#101c20");
    box(0, 0, 1080, 1350, bg);
    box(0, 0, 1080, 10, mint);
    ctx.save();
    ctx.globalAlpha = 0.16;
    ctx.translate(954, 75);
    ctx.rotate(Math.PI / 4);
    for (let i = 0; i < 5; i++) {
      const n = 114 + 17 * i;
      ctx.lineWidth = 2;
      ctx.strokeStyle = mint;
      ctx.strokeRect(-n, -n, n * 2, n * 2);
    }
    ctx.restore();
    ctx.setLineDash([6, 2]);
    path(red, 7, [
      [55, 57],
      [75, 96],
      [95, 57],
    ]);
    ctx.setLineDash([]);
    text("ValuCast", 112, 94, 48, cream, 800, "left", 400, "Bricolage Grotesque");
    text("ROOKIE BALL   /   " + season, 1024, 89, 29, mint, 700, "right");
    text(p.name, 54, 204, 84, cream, 800, "left", 970, "Bricolage Grotesque");
    text([clubs[p.club], pitcher ? "Pitching" : "Hitting", p.lg, "Age " + p.age].join("  ·  "), 58, 260, 33, muted, 550);
    box(55, 304, 970, 178, "#264542");
    box(55, 304, 7, 178, mint);
    text(k + "    " + fmt(k, p.raw[k]), 86, 389, 66, cream, 800, "left", 575, "Bricolage Grotesque");
    text(p.v + " " + unit, 991, 385, 45, mint, 700, "right", 290);
    const tied = shown && p.places[k][1] > 1;
    text(
      shown
        ? (tied ? "Tied for " : "") + "#" + p.places[k][0] + " in " + k + " among " + p.peers + " " + group
        : p.v < limit
          ? "Short sample · Fewer than " + limit + " " + unit
          : "Small group · " + p.peers + " qualified, 20 needed",
      87,
      447,
      33,
      cream,
      550,
      "left",
      902,
    );
    text(
      pitcher
        ? p.ip + " IP    /    " + p.gs + " GS in " + p.g + " G    /    " + p.k + " K    /    " + p.bb + " BB"
        : p.hits +
            (p.hits === 1 ? " hit    /    " : " hits    /    ") +
            p.raw.HR +
            " HR    /    " +
            p.raw.SB +
            " SB    /    " +
            p.bb +
            " BB    /    " +
            p.k +
            " K",
      56,
      548,
      34,
      cream,
      650,
    );
    text("STAT", 56, 616, 25, muted);
    text(shown ? "AGE PERCENTILE" : "PERCENTILES WITHHELD", 805, 616, 25, muted, 600, "right");
    text("RESULT", 1024, 616, 25, muted, 600, "right");
    const metrics = [k, ...keys[p.role].filter((m) => m !== k)];
    metrics.forEach((m, i) => {
      const y = 677 + i * (pitcher ? 73 : 56);
      const c = m === k ? mint : cream;
      text(m, 56, y, 34, c, 680);
      text(fmt(m, p.raw[m]), 1024, y, 36, c, 700, "right", 174);
      const q = p.pct[m];
      if (q == null) {
        box(243, y - 14, 465, 2, "#425459");
        text("—", 805, y, 29, muted, 500, "right");
        return;
      }
      box(243, y - 17, 465, 9, "#40585d");
      box(243, y - 17, q * 4.65, 9, m === k ? mint : "#87c6bd");
      const x = 243 + q * 4.65;
      ctx.beginPath();
      ctx.arc(x, y - 12, 14, 0, Math.PI * 2);
      ctx.fillStyle = cream;
      ctx.fill();
      for (const side of [-1, 1]) {
        ctx.beginPath();
        ctx.strokeStyle = "#d3454d";
        ctx.lineWidth = 2.3;
        ctx.moveTo(x + side * 6, y - 22);
        ctx.quadraticCurveTo(x + side * 1, y - 12, x + side * 6, y - 2);
        ctx.stroke();
      }
      text(pct(q).replace("&lt;", "<"), 805, y, 31, c, 700, "right", 75);
    });
    box(55, 1161, 970, 2, "#496163");
    text(
      shown
        ? "Same age and league · Minimum " + limit + " " + unit + " · Higher percentile is better."
        : "Season results only · A dash means the rate or comparison is unavailable.",
      55,
      1208,
      27,
      muted,
      500,
    );
    text(
      pitcher
        ? "Starters and relievers together. No VC Scout grade."
        : "Ungraded player · These results describe one season.",
      55,
      1250,
      27,
      muted,
      500,
    );
    text("valucast.app", 55, 1312, 32, mint, 700);
    text("MiLB regular season  ·  " + snapshot, 1024, 1311, 25, muted, 500, "right", 704);
  }
  let objectUrl, renderRequest = 0;
  const modal = $("sharing");
  $("cancel").onclick = () => modal.close();
  modal.onclose = () => {
    if (objectUrl) URL.revokeObjectURL(objectUrl);
    objectUrl = null;
    $("send").onclick = null;
  };
  async function share(p, k) {
    const version = ++renderRequest;
    const save = $("save"),
      send = $("send");
    send.hidden = true;
    save.removeAttribute("href");
    $("shareNote").textContent = "Preparing image…";
    modal.showModal();
    if (document.fonts)
      await Promise.allSettled(
        ['800 84px "Bricolage Grotesque"', '600 32px "Public Sans"'].map((f) => document.fonts.load(f)),
      );
    if (!modal.open || renderRequest !== version) return;
    drawGraphic(p, k);
    $("graphic").setAttribute("aria-label", p.name + " · " + season + " " + p.lg + " · " + k + " " + fmt(k, p.raw[k]));
    $("graphic").toBlob((blob) => {
      if (!modal.open || renderRequest !== version) return;
      if (!blob) {
        $("shareNote").textContent = "PNG unavailable. Close and try again.";
        return;
      }
      const filename = "ValuCast-" + norm(p.name) + "-" + p.lg + "-" + p.role + "-" + season + ".png";
      objectUrl = URL.createObjectURL(blob);
      save.href = objectUrl;
      save.download = filename;
      $("shareNote").textContent = "";
      if (!navigator.canShare || !navigator.share || !window.File) return;
      const files = [new File([blob], filename, { type: "image/png" })];
      if (navigator.canShare({ files })) {
        send.hidden = false;
        send.onclick = async () => {
          try {
            await navigator.share({ files });
          } catch (e) {
            if (e.name !== "AbortError") $("shareNote").textContent = "Use Download PNG to save this image.";
          }
        };
      }
    }, "image/png");
  }

  linked();
})();
