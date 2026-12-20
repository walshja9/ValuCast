(() => {
  "use strict";
  const root = document.querySelector("#history");
  const evidence = JSON.parse(
    document.getElementById("scout-history").textContent,
  );
  const $ = (selector) => root.querySelector(selector);
  const all = (selector) => [...root.querySelectorAll(selector)];
  const fmt = (n) => n.toLocaleString("en-US");
  function item(tag, text, className) {
    const el = document.createElement(tag);
    el.textContent = text ?? "";
    if (className) el.className = className;
    return el;
  }
  const pct = (x) => Math.round(100 * x) + "%",
    fixed = (x) => x.toFixed(4),
    interval = (x) => fixed(x.lo) + " to " + fixed(x.hi);
  let role = 0,
    chosen = 9;
  const titles = ["Hitters", "Pitchers"],
    thresholds = ["300 plate appearances", "50 innings"];
  const label = (j) =>
    [
      "Lowest",
      "9th highest",
      "8th highest",
      "7th highest",
      "6th highest",
      "5th highest",
      "4th highest",
      "3rd highest",
      "2nd highest",
      "Highest",
    ][j];
  const narrow = window.matchMedia("(max-width:710px)");
  function positionFocus() {
    const box = $("#focus");
    if (narrow.matches) $("#comparison button[aria-pressed=true]").after(box);
    else $(".readout").prepend(box);
  }
  narrow.addEventListener("change", positionFocus);
  function selectGroup(j, clicked = false) {
    chosen = j;
    const [a, b] = evidence[role].bins[j];
    all("#comparison button").forEach((row, i) =>
      row.setAttribute("aria-pressed", String(9 - i === j)),
    );
    const focus = $("#focus"),
      scores = item("div", "", "pairScore");
    for (const [title, n, c] of [
      ["We predicted", a, "estimate"],
      ["Reached it", b, "observed"],
    ]) {
      const tile = item("div", "", c);
      tile.append(item("span", title), item("strong", pct(n)));
      scores.append(tile);
    }
    const desc = label(j) + " chance";
    focus.replaceChildren(
      item("div", titles[role] + " · " + desc, "tag"),
      scores,
      item(
        "p",
        !a || !b
          ? "For this group, the average prediction rounds to " +
              pct(a) +
              " and the share that reached " +
              thresholds[role] +
              " rounds to " +
              pct(b) +
              "."
          : "Scout gave these " +
              titles[role].toLowerCase() +
              " an average " +
              pct(a) +
              " chance. In " +
              pct(b) +
              " of those cases, the player reached " +
              thresholds[role] +
              " in an MLB season within six years.",
      ),
    );
    positionFocus();
    if (clicked && narrow.matches) focus.scrollIntoView({ block: "nearest" });
  }
  function draw() {
    const d = evidence[role];
    $("#bat").setAttribute("aria-pressed", String(!role));
    $("#arm").setAttribute("aria-pressed", String(!!role));
    $("#question").textContent =
      "We tested Scout on past seasons. Using stats available at the end of each year, could Scout predict which " +
      titles[role].toLowerCase() +
      " would reach " +
      thresholds[role] +
      " in an MLB season within six years?";
    $("#example").textContent =
      "Scout came close for the " +
      titles[role].toLowerCase() +
      " with the highest chances. In the next group down, Scout predicted " +
      pct(d.bins[8][0]) +
      " would get there. " +
      pct(d.bins[8][1]) +
      " did.";
    $("#sample").textContent =
      fmt(d.diff.n) +
      " predictions for " +
      fmt(d.diff.people) +
      " " +
      titles[role].toLowerCase() +
      ". Some players appear in more than one year. We’ll check our 2027 predictions after 2032.";
    $("#interpret").textContent =
      "Say ten " +
      titles[role].toLowerCase() +
      " each have a 70% chance of reaching " +
      thresholds[role] +
      " in an MLB season within six years. Scout expects about seven to get there. The odds can’t tell you which seven.";
    $("#scope").textContent =
      "A grade of 70 doesn’t mean a 70% chance. Scout averages the chances of a part-time, full-time and impact season. This chart checks only the part-time mark.";
    $("#limit").textContent = role
      ? "For pitchers, we couldn’t tell whether Scout beat an earlier version that also used performance stats. Using just the most recent season worked slightly better than using several."
      : "For hitters, Scout also beat an earlier version that used performance stats. Using just the most recent season worked about as well as using several.";
    const chart = $("#comparison");
    $(".readout").prepend($("#focus"));
    chart.replaceChildren();
    for (let j = 9; j >= 0; j--) {
      const [a, b] = d.bins[j],
        row = item("button", "", "bucket"),
        rail = item("span", "", "track");
      rail.setAttribute("aria-hidden", "true");
      for (const [v, c] of [
        [a, "estMark"],
        [b, "obsMark"],
      ]) {
        const mark = item("i", "", c);
        mark.style.width = pct(v);
        rail.append(mark);
      }
      row.setAttribute(
        "aria-label",
        label(j) + ", average forecast " + pct(a) + ", actual " + pct(b),
      );
      row.setAttribute("aria-controls", "focus");
      row.append(
        item("span", label(j)),
        rail,
        item("b", pct(a), "estimate"),
        item("b", pct(b), "observed"),
      );
      row.onclick = () => selectGroup(j, true);
      chart.append(row);
    }
    selectGroup(chosen);
    showScores();
  }
  function table(head, values) {
    const t = item("table", "", "table"),
      row = t.createTHead().insertRow();
    head.forEach((x) => {
      let th = item("th", x);
      th.scope = "col";
      row.append(th);
    });
    const body = t.createTBody();
    for (const line of values) {
      const tr = body.insertRow();
      line.forEach((x) => tr.append(item("td", x)));
    }
    return t;
  }
  function showScores() {
    const d = evidence[role],
      k = +$("#historicalGoal").value,
      m = d.scores[k],
      diff = d.comparisons[k],
      result = $("#evidence");
    $("#roleTitle").textContent =
      titles[role] + " · " + (k ? "Secondary check" : "Primary test");
    result.replaceChildren(
      table(
        ["Model", "Forecasts", "Brier", "Log loss"],
        [
          ["With stats", fmt(m.clean.n), fixed(m.clean.b), fixed(m.clean.loss)],
          ["Basic", fmt(m.base.n), fixed(m.base.b), fixed(m.base.loss)],
        ],
      ),
      item(
        "p",
        "Log loss changed by " +
          fixed(diff.change) +
          " across " +
          fmt(diff.people) +
          " players (95% interval " +
          interval(diff) +
          "). A negative number means adding performance stats helped.",
        "hint",
      ),
    );
    if (k) {
      result.append(
        item(
          "p",
          "This was a secondary comparison. The chart above always shows the first milestone. Only that milestone has results by year, level and predicted chance.",
          "note",
        ),
      );
      return;
    }
    const prev = d.previous,
      one = d.single;
    result.append(
      item("h3", "Against other models"),
      item(
        "p",
        "Compared with the earlier model that used performance, log loss changed by " +
          fixed(prev.change) +
          " (95% interval " +
          interval(prev) +
          ") across " +
          fmt(prev.n) +
          " shared forecasts. " +
          (role
            ? "The interval includes zero, so the advantage is uncertain."
            : "The interval favors the newer method."),
      ),
      item(
        "p",
        "Compared with using the latest season alone, the multi-season model had " +
          fixed(one.change) +
          " higher log loss (95% interval " +
          interval(one) +
          "). " +
          (role
            ? "The latest season alone did slightly better."
            : "The interval includes zero."),
      ),
    );
    for (const [name, values] of [
      ["By year", d.years],
      ["By level", d.levels],
    ]) {
      result.append(
        item("h3", name),
        item(
          "p",
          "Change in log loss compared with the basic model. If the range includes zero, we can’t tell which did better.",
          "hint",
        ),
        table(
          ["Group", "Forecasts", "Change", "95% interval"],
          values.map((x) => [x.group, fmt(x.n), fixed(x.change), interval(x)]),
        ),
      );
    }
  }
  for (const [i, d] of evidence.entries()) {
    let tile = item("div");
    tile.append(
      item("strong", titles[i]),
      item("b", d.gain + " lower"),
      item("span", "Log loss for a part-time season vs. the basic model"),
      item("span", fmt(d.diff.n) + " forecasts"),
    );
    $("#highlights").append(tile);
  }
  $("#bat").onclick = () => {
    role = 0;
    draw();
  };
  $("#arm").onclick = () => {
    role = 1;
    draw();
  };
  $("#historicalGoal").onchange = showScores;
  draw();

  for (const el of all("[hidden]")) el.hidden = false;
})();
