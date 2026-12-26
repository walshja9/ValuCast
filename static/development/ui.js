const $ = (s) => document.getElementById(s),
  esc = (s) =>
    String(s)
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;");
// colors: the dark download graphic. inks: the page, in the reader's theme.
const colors = ["#75e4be", "#ffb679"],
  inks = ["var(--accent-green)", "var(--hot)"],
  mark = (i) => '<i class="' + (i ? "b" : "") + '"></i>',
  tag = (t, v) => "<" + t + ">" + v + "</" + t + ">";
const examples = [
  ["803285PS", "813989PS"],
  ["815888HS", "811965HS"],
  ["825412HR", "837836HR"],
];
const periods = [
  "Full season",
  "First 5",
  "Last 5",
  "Apr–Jun",
  "Jul–Sep",
  "Last level",
];
const unit = (p) => (p.role === "P" ? "BF" : "PA"),
  date = (x) =>
    x
      ? new Date(x.day + "T12:00:00Z").toLocaleDateString("en-US", {
          month: "short",
          day: "numeric",
          timeZone: "UTC",
        })
      : "—",
  dates = (a) =>
    a.length
      ? date(a[0]) + (a.length > 1 ? " – " + date(a.at(-1)) : "")
      : "No games";
const level = (a) => {
    const ls = a
      .filter((g, i) => !i || g.level !== a[i - 1].level)
      .map((g) => g.level);
    return (
      (ls.length > 5 ? ls.slice(0, 2).concat("…", ls.slice(-2)) : ls).join(
        " → ",
      ) || "—"
    );
  },
  ip = (n) => Math.floor(n / 3) + ["", "⅓", "⅔"][n % 3];
const normalize = (t) =>
  String(t)
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]/g, "");
const asset = (f) => "/prospects/development/" + f;
let catalog,
  lookup,
  logs = new Map(),
  players,
  pitch,
  metric = 0,
  metrics,
  period = 0,
  span = 5,
  stats,
  side,
  idx,
  limit;
function periodLog(a, p = period) {
  if (!a.length) return [];
  if (p === 5) {
    let j = a.length - 1;
    while (j > 0 && a[j - 1].level === a[j].level) j--;
    return a.slice(j);
  }
  return [
    a,
    a.slice(0, 5),
    a.slice(-5),
    a.filter((x) => x.day < "2026-07"),
    a.filter((x) => x.day >= "2026-07"),
  ][p];
}
function total(a) {
  const sum = (k) => a.reduce((n, g) => n + g[k], 0),
    div = (n, d) => (d ? n / d : null);
  const o = sum("out"),
    k = sum("k"),
    bb = sum("bb"),
    v = sum(pitch ? "bf" : "pa"),
    ab = sum("ab"),
    hits = sum("h"),
    tb = sum("tb"),
    free = bb + sum("hbp"),
    den = ab + free + sum("sf");
  const line = {
    a,
    Games: a.length,
    K: k,
    BB: bb,
    HR: sum("hr"),
    H: hits,
    [pitch ? "BF" : "PA"]: v,
    "K%": div(100 * k, v),
    "BB%": div(100 * bb, v),
  };
  if (pitch)
    return {
      ...line,
      IP: ip(o),
      "K−BB%": div(100 * (k - bb), v),
      "K/9": div(k * 27, o),
      "BB/9": div(bb * 27, o),
      ERA: div(27 * sum("er"), o),
      WHIP: div(3 * (bb + hits), o),
    };
  return {
    ...line,
    R: sum("r"),
    SB: sum("sb"),
    OBP: div(hits + free, den),
    SLG: div(tb, ab),
    AVG: div(hits, ab),
    OPS: div((hits + free) * ab + tb * den, den * ab),
    ISO: div(tb - hits, ab),
  };
}
function fmt(v, m = metrics[metric]) {
  if (v == null || (typeof v === "number" && !Number.isFinite(v))) return "—";
  if (typeof v === "string") return v;
  const digit = m.includes("%")
    ? 1
    : ["OPS", "AVG", "OBP", "SLG", "ISO"].includes(m)
      ? 3
      : ["ERA", "WHIP", "K/9", "BB/9"].includes(m)
        ? 2
        : 0;
  let s = (
    (Math.sign(v) * Math.round((Math.abs(v) + 1e-10) * 10 ** digit)) /
    10 ** digit
  ).toFixed(digit);
  return (
    (digit === 3 ? s.replace(/^0\./, ".") : s) + (m.includes("%") ? "%" : "")
  );
}
const value = (t, m) => (t?.a.length ? fmt(t[m], m) : "—"),
  titleOf = (p) => p.short || p.name;
function buttons(id, labels, current, fn) {
  $(id).innerHTML = "";
  labels.forEach((s, i) => {
    let b = document.createElement("button");
    b.textContent = s;
    b.setAttribute("aria-pressed", i === current);
    b.onclick = () => {
      fn(i);
      if ($(id).children[i]) $(id).children[i].focus({ preventScroll: true });
    };
    $(id).append(b);
  });
}
// Only a selected pair loads game logs. A card link keeps its player in place.
let slots = [null, null];

function pick(i) {
  side = i;
  const other = slots[1 - i];
  $("type").value = other?.role || "";
  $("type").hidden = Boolean(other);
  $("pickTitle").textContent = other
    ? "Choose a " + (other.role === "P" ? "pitcher" : "hitter")
    : "Choose a prospect";
  $("gamesOnly").checked = false;
  $("pool").value = $("query").value = $("team").value = "";
  search();
  $("picker").showModal();
  $("query").focus();
}
function search() {
  let q = normalize($("query").value),
    team = $("team").value,
    kind = $("pool").value;
  let list = catalog.filter(
    (p) =>
      (!$("type").value || p.role === $("type").value) &&
      (!team || team === p.club) &&
      (!kind || p.key.endsWith(kind)) &&
      (!$("gamesOnly").checked || p.n) &&
      (!q || p.filter.includes(q)),
  );
  let box = $("results");
  box.innerHTML = "";
  box.scrollTop = 0;
  $("count").textContent =
    list.length +
    " matches · " +
    (list.length ? "Select a player" : "Try a different name or filter");
  let count = 0;
  function show() {
    box.querySelector(".load")?.remove();
    for (let p of list.slice(count, count + 50)) {
      let b = document.createElement("button");
      b.disabled = p.id === slots[1 - side]?.id;
      b.innerHTML =
        "<span>" +
        (p.n ? p.n + " games" : "No logs") +
        "</span>" +
        esc(p.name) +
        "<small>" +
        esc(
          [
            p.club,
            p.pos || (p.role === "H" ? "Hitter" : "Pitcher"),
            p.rook
              ? "Rookie Ball"
              : p.rank
                ? "Scout #" + p.rank
                : "Scout · unranked",
            p.levels.join("/"),
            p.id,
          ]
            .filter(Boolean)
            .join(" · "),
        ) +
        "</small>";
      b.onclick = () => {
        const pair = slots.map((x) => x?.key);
        pair[side] = p.key;
        $("picker").close();
        pairUp(pair, true, side);
      };
      box.append(b);
    }
    count += 50;
    if (count < list.length) {
      let more = document.createElement("button");
      more.className = "load";
      more.textContent = "More players";
      more.onclick = show;
      box.append(more);
    }
  }
  show();
}
function surname(name) {
  const words = name.trim().split(/\s+/);
  if (words.length > 1 && /^(jr\.?|sr\.?|ii|iii|iv|v)$/i.test(words.at(-1)))
    words.pop();
  let k = words.length - 1;
  while (
    k > 1 &&
    /^(de|del|la|las|los|le|van|von|den|da|dos|el|san|santa)$/i.test(
      words[k - 1],
    )
  )
    k--;
  return words.slice(k).join(" ");
}
let generation = 0;
function resetControls() {
  metric = period = 0;
  span = pitch ? 5 : 10;
  $("window").value = span;
}
async function pairUp(pair, reset = true, chosenSlot = null) {
  const ticket = ++generation;
  const opener = document.activeElement;
  const replacing = !$("ready").hidden;
  let [a, b] = pair.map((key) => lookup.get(key));
  let note = pair.some((key) => key && !lookup.has(key))
    ? "A player in this link is unavailable. Choose a replacement."
    : "";
  if (a && b && (a.id === b.id || a.role !== b.role)) {
    note = a.id === b.id ? "Choose two different players." : "Choose two hitters or two pitchers.";
    b = null;
  }
  if (!a || !b) {
    slots = [a, b];
    const query = new URLSearchParams();
    slots.forEach((p, i) => {
      const other = slots[1 - i];
      const button = $(i ? "second" : "first");
      const label = other ? (other.role === "P" ? "pitcher" : "hitter") : "prospect";
      const title = p ? p.name : "Choose a " + label;
      const detail = p
        ? [p.club, p.pos, p.rook ? "Rookie Ball" : "VC Scout"].filter(Boolean).join(" · ")
        : "Name or MLB ID";
      button.innerHTML = '<strong>' + esc(title) + '</strong><small>' + esc(detail) +
        '</small><span aria-hidden="true">' + (p ? "Change" : "Search") + '</span>';
      button.setAttribute("aria-label", p ? "Change " + p.name : title + (i ? " (second player)" : " (first player)"));
      button.setAttribute("aria-haspopup", "dialog");
      button.onclick = () => pick(i);
      if (p) query.set(i ? "b" : "a", p.key);
    });
    $("loading").hidden = true;
    $("start").hidden = false;
    $("examples").hidden = Boolean(a || b) || !$("preset").childElementCount;
    $("clear").hidden = !a && !b;
    $("selectionNote").textContent = note;
    $("selectionNote").hidden = !note;
    history.replaceState(null, "", location.pathname + (query.size ? "?" + query : ""));
    return;
  }
  const isPitcher = a.role === "P";
  $("share").disabled = true;
  if (!$("start").hidden) {
    $("selectionNote").textContent = "Loading game logs…";
    $("selectionNote").hidden = false;
  }
  try {
    await Promise.all(
      [a, b].map(async (p) => {
        if (logs.has(p.key)) return;
        const games = await loadJSON("games/" + p.key);
        if (games.length !== p.n) throw new Error("Game count changed");
        logs.set(p.key, games);
      }),
    );
  } catch (e) {
    if (ticket === generation) {
      const box = players ? "warning" : $("start").hidden ? "loading" : "selectionNote";
      $(box).hidden = false;
      $(box).textContent =
        "Could not load that pair. Reload the page to try again.";
    }
    return;
  }
  if (ticket !== generation) return;
  // Leave direct links alone and respect users who moved on while logs loaded.
  const restoreFocus = chosenSlot !== null && document.activeElement === opener;
  slots = [a, b];
  $("start").hidden = true;
  $("share").hidden = false;
  $("ready").hidden = false;
  $("loading").hidden = true;
  pitch = isPitcher;
  players = [a, b].map((p, i) => ({
    ...p,
    color: colors[i],
    ink: inks[i],
    short: surname(p.name),
    log: logs.get(p.key),
  }));
  if (players[0].short === players[1].short)
    players.forEach(
      (p) =>
        (p.short =
          players[0].name === players[1].name
            ? p.club + " " + p.short + (a.club === b.club ? " " + p.id : "")
            : p.name),
    );
  metrics = pitch
    ? ["K−BB%", "K%", "BB%", "K/9"]
    : ["OPS", "OBP", "SLG", "ISO", "K%", "BB%"];
  $("window").innerHTML = (pitch ? [1, 3, 5] : [1, 5, 10, 20])
    .map(
      (n) =>
        '<option value="' +
        n +
        '">' +
        (n === 1 ? "Each game" : "Rolling " + n + " games") +
        "</option>",
    )
    .join("");
  if (reset) resetControls();
  else $("window").value = span;
  $("names").innerHTML = players
    .map(
      (p, i) =>
        '<button aria-haspopup="dialog">' +
        mark(i) +
        esc(p.name) +
        "<b>⌄</b><small>" +
        esc(
          [
            p.club,
            p.pos,
            p.age && "Age " + p.age,
            p.rook ? "Rookie Ball" : null,
            p.n ? level(p.log) : "No 2026 logs",
          ]
            .filter(Boolean)
            .join(" · "),
        ) +
        "</small></button>",
    )
    .join("<em>vs</em>");
  const nameButtons = $("names").querySelectorAll("button");
  nameButtons.forEach((button, i) => {
    button.setAttribute("aria-label", players[i].name + (i ? ", change second player" : ", change first player"));
    button.onclick = () => pick(i);
  });
  const angels = players.every((p) => p.club === "LAA");
  document.querySelector(".hero").classList.toggle("neutral", !angels);
  $("title").textContent =
    (angels ? "Los Angeles Angels" : "Prospect comparison") +
    "  /  2026 " +
    (pitch ? "Pitching" : "Hitting");
  $("swap").onclick = () => pairUp([b.key, a.key], false);
  history.replaceState(null, "", "?a=" + a.key + "&b=" + b.key);
  document.title = a.name + " vs. " + b.name + " | ValuCast";
  fixed();
  refresh();
  if (restoreFocus) {
    (replacing ? nameButtons[chosenSlot] : $("names")).focus();
  }
}
function rows(ms, sets) {
  return ms
    .map(
      (m) =>
        '<tr class="' +
        (metrics[metric] === m ? "selected" : "") +
        '"><td>' +
        m +
        "</td>" +
        sets.map((t) => tag("td", value(t, m))).join("") +
        "</tr>",
    )
    .join("");
}
function refresh() {
  idx = null;
  buttons("periods", periods, period, (i) => {
    period = i;
    refresh();
  });
  buttons("metrics", metrics, metric, (i) => {
    metric = i;
    refresh();
  });
  stats = players.map((p) => total(periodLog(p.log)));
  $("period").textContent = periods[period];
  $("comparison").textContent = pitch
    ? "Pitching comparison"
    : "Hitting comparison";
  $("lines").setAttribute(
    "aria-label",
    pitch ? "Pitching statistics" : "Hitting statistics",
  );
  $("lines").innerHTML =
    "<thead><tr><th>2026 MiLB</th>" +
    players.map((p, i) => tag("th", mark(i) + esc(titleOf(p)))).join("") +
    "</tr></thead><tbody>" +
    rows(
      pitch
        ? [
            "Games",
            "BF",
            "IP",
            "K",
            "BB",
            "K%",
            "BB%",
            "K−BB%",
            "K/9",
            "BB/9",
            "ERA",
            "WHIP",
          ]
        : [
            "Games",
            "PA",
            "H",
            "HR",
            "R",
            "SB",
            "AVG",
            "OBP",
            "SLG",
            "OPS",
            "ISO",
            "K%",
            "BB%",
          ],
      stats,
    ) +
    "</tbody>";
  const m = metrics[metric];
  $("countNotes").textContent = players
    .flatMap((p) => p.counts.map((c) => p.short + " · " + c))
    .join("\n");
  $("warning").hidden = false;
  $("warning").textContent = players
    .flatMap((p, i) =>
      !p.n
        ? [
            p.name +
              " · " +
              (p.absence || "No 2026 games for this board and role."),
          ]
        : !stats[i].a.length
          ? [p.name + " has no games in this period."]
          : p.flags.length
            ? [p.name + " · " + p.flags.join(" ")]
            : [],
    )
    .join("\n");
  if (players.every((p) => p.fcl) && stats.every((t) => t.a.length))
    $("warning").textContent =
      "Both pitchers were released in July. Clubs shown are their 2026 FCL teams.";
  $("insight").innerHTML =
    "<strong>" +
    periods[period] +
    " · " +
    m +
    "</strong>" +
    players
      .map(
        (p, i) =>
          esc(titleOf(p)) +
          " · " +
          dates(stats[i].a) +
          " · " +
          level(stats[i].a) +
          " · " +
          value(stats[i], m),
      )
      .join("<br>");
  $("reset").disabled = !period && !metric && span === (pitch ? 5 : 10);
  $("share").disabled = stats.some((t) => !t.a.length || t[m] == null);
  $("chartnote").textContent =
    "Game number for each player. " +
    (period ? "Bright points end in this period. " : "") +
    "Select a point to see the dates and levels. Rolling windows can span a level change.";
  draw();
}
function fixed() {
  const mset = pitch ? ["K%", "BB%", "K−BB%"] : ["K%", "BB%", "OPS"];
  $("definitions").textContent =
    "Chance of reaching each milestone in at least one MLB season from 2027–32. " +
    (pitch
      ? "Part-time is 50+ innings. Full-time is 120+ innings. Impact also requires an ERA at least 10% below league average."
      : "Part-time is 300+ PA. Full-time is 450+ PA. Impact also requires an OPS at least 10% above league average.") +
    " Impact counts toward the other two. The 0–100 grade averages the unrounded probabilities. Unranked and Rookie Ball lines show dashes. Draft-year grades use draft pick, age and school type.";
  $("forecast").innerHTML =
    "<table><thead><tr><th>Player</th><th>Rank</th><th>Grade</th><th>Part-time+</th><th>Full-time+</th><th>Impact</th></tr></thead><tbody>" +
    players
      .map((p, i) => {
        const href = p.rook
          ? "/prospects/rookie-ball#player=" +
            p.id +
            "&role=" +
            p.role +
            "&lg=" +
            p.levels[0]
          : "/scout/players/" +
            p.id +
            "?view_role=" +
            (pitch ? "pitcher" : "hitter");
        return (
          '<tr><td><a target="_blank" rel="noopener" href="' +
          href +
          '">' +
          esc(p.short) +
          "</a>" +
          (p.draft ? " *" : "") +
          "</td><td>" +
          (p.rank ? "#" + p.rank : "—") +
          "</td><td>" +
          (p.grade?.toFixed(2) ?? "—") +
          "</td>" +
          (p.odds || [null, null, null])
            .map((o) =>
              tag(
                "td",
                o == null
                  ? "—"
                  : o +
                      '%<span class="scale"><u style="width:' +
                      o +
                      "%;background:" +
                      p.ink +
                      '"></u></span>',
              ),
            )
            .join("") +
          "</tr>"
        );
      })
      .join("") +
    "</tbody></table><p>Select a name to open the player card. Changing the period leaves the Scout forecast unchanged." +
    (players.some((p) => p.draft) ? " * Draft-year grade." : "") +
    (players.some((p) => !p.rank) ? " Dashes indicate an ungraded role." : "") +
    "</p>";
  const n = pitch ? 5 : 10;
  $("five").textContent = "First " + n + " vs. last " + n;
  $("changes").innerHTML = players
    .map((p, i) => {
      let a = total(p.log.slice(0, n)),
        b = total(p.log.slice(-n)),
        volume = unit(p);
      return (
        "<div><b>" +
        mark(i) +
        esc(p.name) +
        "</b>" +
        (p.n < 2 * n
          ? "<p>Needs " + 2 * n + " games for separate samples.</p>"
          : "<p>" +
            level(a.a) +
            " vs. " +
            level(b.a) +
            " · " +
            a[volume] +
            " vs. " +
            b[volume] +
            " " +
            volume +
            "</p><table><tr><th>Rate</th><th>First " +
            n +
            "</th><th>Last " +
            n +
            "</th><th>Change</th></tr>" +
            mset
              .map((k) => {
                let d = b[k] - a[k];
                return (
                  "<tr><td>" +
                  k +
                  "</td><td>" +
                  value(a, k) +
                  "</td><td>" +
                  value(b, k) +
                  "</td><td>" +
                  (a[k] == null || b[k] == null
                    ? "—"
                    : (d > 0 ? "+" : "") +
                      d.toFixed(k.includes("%") ? 1 : 3) +
                      (k.includes("%") ? " pts" : "")) +
                  "</td></tr>"
                );
              })
              .join("") +
            "</table>") +
        "</div>"
      );
    })
    .join("");
  $("note").textContent =
    "Small samples can move sharply. Changes use unrounded rates and may include different levels.";
  const cols = pitch
    ? ["IP", "BF", "K", "BB", "K−BB%"]
    : ["PA", "HR", "SB", "OPS", "BB%"];
  $("levelstats").innerHTML = players
    .map(
      (p) =>
        "<h3>" +
        esc(p.name) +
        "</h3>" +
        (!p.n
          ? "No game logs"
          : "<table><tr><th>Level</th><th>G</th>" +
            cols.map((m) => tag("th", m)).join("") +
            "</tr>" +
            p.levels
              .map((l) => {
                const t = total(p.log.filter((g) => g.level === l));
                return (
                  "<tr><td>" +
                  l +
                  "</td><td>" +
                  t.Games +
                  "</td>" +
                  cols.map((m) => tag("td", value(t, m))).join("") +
                  "</tr>"
                );
              })
              .join("") +
            "</table>"),
    )
    .join("");
  $("logtitle").textContent =
    "Game logs · " + (players[0].n + players[1].n) + " records";
  $("logbody").innerHTML = players
    .map(
      (p) =>
        "<table><caption>" +
        esc(p.name) +
        "</caption><tr><th>No.</th><th>Date</th><th>Level</th>" +
        cols.map((m) => tag("th", m)).join("") +
        "</tr>" +
        p.log
          .map(
            (g, i) =>
              "<tr><td>" +
              (i + 1) +
              "</td><td>" +
              date(g) +
              "</td><td>" +
              g.level +
              "</td>" +
              cols.map((m) => tag("td", value(total([g]), m))).join("") +
              "</tr>",
          )
          .join("") +
        "</table>",
    )
    .join("");
  $("math").textContent = pitch
    ? "BF means batters faced. Strikeout and walk percentages use BF. K−BB% subtracts walks from strikeouts before dividing. Per-nine rates use recorded outs."
    : "PA means plate appearances. K% and BB% use PA. OBP uses hits, walks and hit-by-pitches over at-bats, walks, hit-by-pitches and sacrifice flies. SLG uses total bases per at-bat. OPS adds unrounded OBP and SLG. ISO is extra bases per at-bat.";
  $("sources").innerHTML = players
    .map(
      (p) =>
        '<a href="https://www.milb.com/player/' +
        p.id +
        '" target="_blank" rel="noopener">' +
        esc(p.name) +
        " on MiLB</a>",
    )
    .join(" · ");
}

let axis, series;
function graph(w, h, print = false) {
  const m = metrics[metric],
    z = print ? 1.65 : 1,
    l = 40 * z,
    r = w - 17 * z,
    topY = 32 * z,
    bt = h - 28 * z;
  const sets = players.map((p) => {
    let subset = new Set(periodLog(p.log));
    return p.log.map((g, i) => {
      const t = i + 1 >= span ? total(p.log.slice(i + 1 - span, i + 1)) : null;
      return { n: i + 1, g, t, v: t?.[m], lit: subset.has(g) };
    });
  });
  const max = Math.max(...sets.map((a) => a.length)),
    vals = sets
      .flat()
      .map((x) => x.v)
      .filter((v) => v != null);
  if (!vals.length) return "";
  const min = Math.min(0, ...vals),
    peak = Math.max(0, ...vals);
  const step =
    [0.05, 0.1, 0.2, 0.25, 0.5, 1, 2, 5, 10, 15, 20, 25, 40, 50, 75, 100].find(
      (d) => (peak - min) / d <= 5,
    ) || 100;
  const lo = step * Math.floor(min / step),
    hi = step * Math.max(min === 0 ? 1 : 0, Math.ceil(peak / step));
  const x = (n) => l + ((r - l) * (n - span)) / Math.max(1, max - span),
    y = (v) => bt - ((bt - topY) * (v - lo)) / (hi - lo);
  const text = (a, b, str, anchor = "middle", color = print ? "#aec3c7" : "var(--muted)", size = 11) =>
    `<text x="${a}" y="${b}" text-anchor="${anchor}" fill="${color}" font-family="Arial,sans-serif" font-size="${z * size}">${esc(str)}</text>`;
  const line = (a, b, c, d, col, dash = "none") =>
    `<line x1="${a}" y1="${b}" x2="${c}" y2="${d}" stroke="${col}" stroke-dasharray="${dash}" stroke-width="${z}"/>`;
  let svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" aria-hidden="true">`;
  for (let v = lo; v < hi + 0.00001; v += step)
    svg +=
      line(l, y(v), r, y(v), print ? "#324950" : "var(--line)") +
      text(
        l - 6 * z,
        y(v) + 4 * z,
        Number(v.toFixed(2)) + (m.includes("%") ? "%" : ""),
        "end",
      );
  let ticks = new Set(
    Array.from({ length: 6 }, (_, j) =>
      Math.round(span + ((max - span) * j) / 5),
    ),
  );
  ticks.forEach((n) => (svg += text(x(n), bt + 19 * z, n)));
  let taken = [];
  sets.forEach((arr, i) => {
    const color = (print ? colors : inks)[i],
      radius = arr.length > 60 ? 2.1 : 3.6;
    let current = [];
    function paint() {
      if (!current.length) return;
      const coords = current.map((pt) => x(pt.n) + "," + y(pt.v)).join(" ");
      if (current.length > 1)
        svg += `<polyline fill="none" stroke="${color}" opacity="${current[0].lit ? 1 : 0.35}" stroke-width="${z * (max > 65 ? 1.8 : 2.5)}" stroke-linejoin="round" points="${coords}"/>`;
      current = [];
    }
    arr.forEach((pt, j) => {
      if (j && pt.n >= span && arr[j - 1].g.level !== pt.g.level) {
        const a = x(pt.n),
          prev = taken.filter((t) => t.i === i).at(-1);
        const b = Math.max(
            l + 29 * z,
            Math.min(r - 29 * z, a),
            prev ? prev.b + 60 * z : 0,
          ),
          over = b > r - 28 * z;
        svg += line(a, topY - 3, a, bt, print ? color + "77" : `color-mix(in srgb, ${color} 47%, transparent)`, 4 * z + " " + 4 * z);
        if (!over) {
          svg += text(
            b,
            (i ? 26 : 12) * z,
            "G" + pt.n + " → " + pt.g.level,
            "middle",
            color,
            11,
          );
          taken.push({ i, b });
        }
      }
      if (pt.v == null) {
        paint();
        return;
      }
      if (current.length && current[0].lit !== pt.lit) {
        current.push(pt);
        paint();
      }
      current.push(pt);
    });
    paint();
    for (let pt of arr) {
      if (pt.v == null) continue;
      let a = x(pt.n),
        b = y(pt.v),
        d = (pt.lit ? radius : 1.8) * z;
      let shape = i
        ? `rect x="${a - d * 0.84}" y="${b - d * 0.84}" width="${d * 1.68}" height="${d * 1.68}" transform="rotate(45 ${a} ${b})"`
        : `circle cx="${a}" cy="${b}" r="${d}"`;
      svg += `<${shape} fill="${color}" opacity="${pt.lit ? 1 : 0.45}" stroke="${print ? "#102328" : "var(--surface)"}" stroke-width="${z * 0.65}"/>`;
    }
  });
  if (!print) {
    axis = { x, y, l, r, max };
    series = sets;
    svg += '<g id="cursor"></g>';
  }
  return svg + "</svg>";
}
function inspect(n) {
  if (!axis) return;
  idx = n;
  const { x, y } = axis,
    m = metrics[metric];
  $("readoutTitle").textContent =
    (n ? "Through game " + n : "At period end") +
    " · " +
    span +
    " game" +
    (span === 1 ? "" : "s") +
    " · " +
    m;
  let cursor = n
    ? '<line x1="' +
      x(n) +
      '" x2="' +
      x(n) +
      '" y1="29" y2="90%" stroke="var(--line-strong)" stroke-dasharray="3 3"/>'
    : "";
  $("hover").innerHTML = players
    .map((p, i) => {
      let pt = n ? series[i][n - 1] : series[i].filter((pt) => pt.lit).at(-1),
        t = pt?.t;
      if (n && pt?.v != null)
        cursor +=
          '<circle cx="' +
          x(n) +
          '" cy="' +
          y(pt.v) +
          '" fill="none" r="6" stroke="' +
          p.ink +
          '" stroke-width="2"/>';
      let status = t
        ? dates(t.a) + " · " + level(t.a)
        : !pt
          ? n
            ? "No game " + n
            : "No games here"
          : "Needs " + span + " games";
      return (
        '<div><div class="heading">' +
        mark(i) +
        esc(p.short) +
        '<b style="margin-left:auto;color:' +
        p.ink +
        '">' +
        (t ? value(t, m) : "—") +
        "</b></div><span>" +
        status +
        "</span><span>" +
        (t
          ? pitch
            ? t.K + " K · " + t.BB + " BB · " + t.BF + " BF · " + t.IP + " IP"
            : t.PA + " PA · " + t.H + " H · " + t.HR + " HR · " + t.SB + " SB"
          : "") +
        "</span></div>"
      );
    })
    .join("");
  $("cursor").innerHTML = cursor;
  $("plot").setAttribute("aria-valuenow", n || axis.max);
  $("plot").setAttribute(
    "aria-valuetext",
    $("readoutTitle").textContent + " " + $("hover").innerText,
  );
}
function draw() {
  const el = $("plot");
  axis = null;
  el.innerHTML =
    graph(el.clientWidth, el.clientHeight) ||
    '<div class="noTrend">No complete window for this metric. Try a shorter window or another player.</div>';
  if (!axis) {
    for (const attr of ["role", "tabindex", "aria-label", "aria-describedby",
      "aria-valuemin", "aria-valuemax", "aria-valuenow", "aria-valuetext"]) {
      el.removeAttribute(attr);
    }
    idx = null;
    $("chartnote").hidden = true;
    $("readoutTitle").textContent = "";
    $("hover").innerHTML = "";
    return;
  }
  $("chartnote").hidden = false;
  el.setAttribute("role", "slider");
  el.tabIndex = 0;
  el.setAttribute("aria-label", pitch ? "Inspect outing" : "Inspect game");
  el.setAttribute("aria-describedby", "chartnote");
  el.setAttribute("aria-valuemin", span);
  el.setAttribute("aria-valuemax", axis.max);
  inspect(idx);
}
function scrub(e) {
  if (!axis) return;
  let { l, r, max } = axis;
  inspect(
    Math.min(
      max,
      Math.max(
        span,
        Math.round(
          span +
            ((e.clientX - $("plot").getBoundingClientRect().left - l) *
              (max - span)) /
              (r - l),
        ),
      ),
    ),
  );
}
function start() {
  const q = new URLSearchParams(location.search);
  const [a, b] = ["a", "b"].map((param) => {
    const key = q.get(param);
    if (!key || !/^\d+$/.test(key)) return key;
    return catalog.find((p) => p.id === Number(key) && !p.rook)?.key || key;
  });
  for (const pair of examples) {
    const [left, right] = pair.map((key) => lookup.get(key));
    if (!left?.n || !right?.n || left.role !== right.role || left.id === right.id) continue;
    const link = document.createElement("a");
    link.href = "?a=" + left.key + "&b=" + right.key;
    const clubs = [...new Set([left.club, right.club].filter(Boolean))].join(" / ");
    link.innerHTML = "<small>" + (left.rook ? "Rookie Ball" : left.role === "P" ? "Pitchers" : "Hitters") +
      "</small><strong>" + esc(left.name) + " <span>vs.</span> " + esc(right.name) +
      "</strong><small>" + esc(clubs) + "</small>";
    $("preset").append(link);
  }

  $("team").innerHTML =
    '<option value="">All clubs</option>' +
    [...new Set(catalog.map((p) => p.club))]
      .sort()
      .map((c) => "<option>" + esc(c) + "</option>")
      .join("");
  for (let id of ["query", "type", "team", "pool", "gamesOnly"]) $(id).oninput = search;
  $("dismiss").onclick = () => $("picker").close();
  $("query").onkeydown = (e) => {
    if (e.key === "Enter" && !e.isComposing) {
      e.preventDefault();
      $("results").querySelector("button:not(:disabled)")?.click();
    }
  };
  $("window").onchange = (e) => {
    span = +e.target.value;
    refresh();
  };
  $("reset").onclick = () => {
    resetControls();
    refresh();
    $("periods").firstElementChild.focus({ preventScroll: true });
  };
  $("plot").onpointermove = scrub;
  $("plot").onpointerdown = (e) => {
    if (!axis) return;
    $("plot").setPointerCapture(e.pointerId);
    scrub(e);
  };
  $("plot").onpointerleave = (e) => {
    if (e.pointerType === "mouse") inspect(null);
  };
  $("plot").onkeydown = (e) => {
    if (!axis) return;
    let n = idx || axis.max;
    let action = {
      ArrowLeft: Math.max(span, n - 1),
      ArrowRight: Math.min(axis.max, n + 1),
      ArrowDown: Math.max(span, n - 1),
      ArrowUp: Math.min(axis.max, n + 1),
      Home: span,
      End: axis.max,
      Escape: null,
    };
    if (Object.hasOwn(action, e.key)) {
      e.preventDefault();
      inspect(action[e.key]);
    }
  };
  pairUp([a, b]);
  new ResizeObserver(() => {
    if (players) draw();
  }).observe($("plot"));
}
async function loadJSON(path) {
  const response = await fetch(asset(path));
  if (!response.ok) throw new Error("Unable to load " + path);
  return response.json();
}
async function init() {
  catalog = (await loadJSON("players")).index;
  catalog.forEach((p) => (p.filter = normalize(p.name) + p.id));
  catalog.sort(
    (a, b) =>
      (a.rank || 99999) - (b.rank || 99999) ||
      b.n - a.n ||
      a.name.localeCompare(b.name),
  );
  lookup = new Map(catalog.map((p) => [p.key, p]));
  start();
}
init().catch((e) => {
  console.error(e);
  $("loading").hidden = false;
  $("loading").textContent =
    "Could not load the comparison. Reload the page to try again.";
});
