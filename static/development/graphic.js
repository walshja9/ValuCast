async function graphic() {
  const c = document.createElement("canvas");
  c.width = 1080;
  c.height = 1350;
  const g = c.getContext("2d"),
    cream = "#fff9ec",
    muted = "#b7ced0",
    green = colors[0],
    edge = "#2a4148";
  const rect = (x, y, w, h, color) => {
    g.fillStyle = color;
    g.fillRect(x, y, w, h);
  };
  function text(
    str,
    x,
    y,
    size,
    color = cream,
    align = "left",
    weight = 650,
    face = "Archivo",
    max = 990,
  ) {
    g.font = weight + " " + size + "px " + face + ",Arial";
    g.fillStyle = color;
    g.textAlign = align;
    g.fillText(str, x, y, max);
  }
  const m = metrics[metric],
    art = $("art"),
    angels = players.every((p) => p.club === "LAA"),
    rookOnly = players.every((p) => p.rook);
  await Promise.all([
    document.fonts.ready,
    document.fonts.load("400 60px Anton"),
    document.fonts.load("700 25px Archivo"),
    art.decode(),
  ]);
  rect(0, 0, 1080, 1350, "#0b1b21");
  g.drawImage(art, 0, 0, 282, 65, 0, 0, 282, 65);
  if (angels) {
    g.drawImage(art, 708, 0, 372, 279, 708, 0, 372, 279);
    let fade = g.createLinearGradient(708, 0, 767, 0);
    fade.addColorStop(0, "#0b1b21");
    fade.addColorStop(1, "#0b1b2100");
    rect(708, 0, 62, 279, fade);
  } else {
    g.save();
    g.translate(958, 141);
    g.rotate(Math.PI / 4);
    g.strokeStyle = "#26434a";
    g.lineWidth = 3;
    for (let i = 55; i < 215; i += 22) g.strokeRect(-i, -i, 2 * i, 2 * i);
    g.restore();
  }
  text("PROSPECT COMPARISON", 301, 52, 24, muted, "left", 720);
  text(
    angels
      ? "LOS ANGELES ANGELS"
      : rookOnly
        ? "ROOKIE BALL"
        : [...new Set(players.map((p) => p.club))].join("  /  ") +
          "   ·   " +
          (pitch ? "PITCHING" : "HITTING"),
    48,
    109,
    35,
    green,
    "left",
    850,
  );
  const title = players.map((p) => p.short.toUpperCase()).join("  vs  ");
  text(title, 45, 202, 82, cream, "left", 400, "Anton", angels ? 646 : 956);
  text(
    "2026 MiLB   /   " +
      periods[period] +
      "   /   " +
      stats.map((t) => t.Games).join(" vs. ") +
      " games",
    48,
    252,
    25,
    muted,
    "left",
    650,
    "Archivo",
    655,
  );
  rect(0, 277, 1080, 2, edge);
  const xs = [249, 831];
  players.forEach((p, i) => {
    const x = xs[i],
      v = stats[i];
    text(
      p.name.toUpperCase(),
      x,
      336,
      40,
      p.color,
      "center",
      400,
      "Anton",
      440,
    );
    text(
      [p.club, p.pos, p.age && "Age " + p.age, level(v.a)]
        .filter(Boolean)
        .join(" · "),
      x,
      377,
      23,
      muted,
      "center",
      570,
      "Archivo",
      444,
    );
    text(
      pitch
        ? v.IP + " IP  ·  " + v.BF + " BF"
        : v.PA + " PA   ·   " + v.HR + " HR   ·   " + v.SB + " SB",
      x,
      413,
      25,
      cream,
      "center",
    );
  });
  text("WORKLOAD", 540, 413, 18, muted, "center");
  let ms = pitch ? ["K/9", "K%", "BB%", "K−BB%"] : ["AVG", "OBP", "SLG", "OPS"];
  if (!ms.includes(m)) ms[0] = m;
  ms.forEach((k, i) => {
    let y = 465 + 53 * i;
    if (k === m) rect(38, y - 38, 1004, 52, "#1b373b");
    rect(38, y - 39, 1004, 1, edge);
    text(k, 540, y, 26, k === m ? cream : muted, "center", 750);
    stats.forEach((t, j) =>
      text(value(t, k), xs[j], y, 34, players[j].color, "center", 800),
    );
  });
  rect(38, 639, 1004, 1, edge);
  const chart = graph(1000, 260, true);
  text(m + " BY GAME", 46, 687, 30, cream, "left", 800);
  text(
    span === 1 ? "Single games" : "Rolling " + span + " games",
    1032,
    687,
    24,
    muted,
    "right",
  );
  if (chart) {
    const img = new Image();
    img.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(chart);
    await img.decode();
    g.drawImage(img, 38, 699);
  } else
    text("Not enough games for this window.", 540, 840, 27, muted, "center");
  const warn = players.some((p) => p.flags.length && !p.fcl);
  text(
    warn
      ? "Game totals or stats differ by source. See the comparison for details."
      : players.some((p) => p.counts.length)
        ? pitch
          ? "Game numbers count credited pitching appearances."
          : "Game numbers count batting logs only."
        : players.some((p) => p.fcl)
          ? "FCL clubs shown for released players reflect their 2026 appearances."
          : period
            ? "Bright points end in the selected period. The chart covers all of 2026."
            : "Game numbers follow each player’s schedule. Markers show level changes.",
    46,
    984,
    22,
    muted,
    "left",
    500,
  );
  rect(0, 1012, 1080, 193, "#142a30");
  const rookie = players.every((p) => !p.rank);
  text(
    rookie
      ? "2026   /   SELECTED SAMPLE"
      : "VC SCOUT   /   2027–32 MLB OUTLOOK",
    45,
    1056,
    29,
    green,
    "left",
    800,
  );
  const heads = rookie
      ? pitch
        ? ["K", "BB", "ERA", "WHIP"]
        : ["HITS", "K", "BB", "ISO"]
      : ["RANK", "GRADE", "FULL-TIME+", "IMPACT"],
    cx = [418, 601, 807, 969];
  heads.forEach((h, i) => text(h, cx[i], 1101, 21, muted, "center", 750));
  players.forEach((p, i) => {
    const y = 1141 + i * 45;
    text(
      p.short + (p.draft ? " *" : ""),
      48,
      y,
      30,
      p.color,
      "left",
      770,
      "Archivo",
      264,
    );
    const vals = rookie
      ? heads.map((k) => value(stats[i], k === "HITS" ? "H" : k))
      : p.rank
        ? ["#" + p.rank, p.grade.toFixed(2), p.odds[1] + "%", p.odds[2] + "%"]
        : ["—", "—", "—", "—"];
    vals.forEach((s, j) => text(s, cx[j], y, 30, cream, "center", 750));
  });
  const line1 = rookie
    ? "These results describe the selected minor league games. No Scout grade."
    : pitch
      ? "Full-time+ means 120+ IP in an MLB season. Impact also requires an ERA"
      : "Full-time+ means 450+ PA in an MLB season. Impact also requires an OPS";
  const line2 = rookie
    ? "Sample size, age and level matter when comparing players."
    : (pitch ? "at least 10% below" : "at least 10% above") +
      " league average." +
      (players.some((p) => p.draft) ? " * Draft-year grade." : "") +
      (players.some((p) => !p.rank)
        ? " Dashes mean ungraded."
        : " Grades are out of 100.");
  text(line1, 46, 1241, 23, muted, "left", 500);
  text(line2, 46, 1271, 23, muted, "left", 500);
  rect(46, 1293, 988, 1, edge);
  text("valucast.app", 46, 1330, 26, green, "left", 800);
  text(
    "MiLB game logs  ·  ValuCast  ·  " +
      document.querySelector(".priv").textContent,
    1034,
    1330,
    21,
    muted,
    "right",
    570,
  );
  return c;
}
function altText() {
  return (
    "2026 MiLB · " +
    periods[period] +
    ". " +
    stats
      .map((t, i) => {
        let p = players[i];
        return (
          p.name +
          ", " +
          p.club +
          ", " +
          level(t.a) +
          ", " +
          dates(t.a) +
          ", " +
          t.Games +
          " games, " +
          t[unit(p)] +
          " " +
          unit(p) +
          ". " +
          (pitch
            ? ["IP", "K", "BB", "K/9", "K%", "BB%", "K−BB%"]
            : ["AVG", "OBP", "SLG", "OPS", "HR", "SB", "ISO", "K%", "BB%"]
          )
            .map((k) => k + " " + value(t, k))
            .join(", ") +
          ". " +
          (p.rank
            ? "VC Scout #" +
              p.rank +
              ", grade " +
              p.grade +
              ", full-time or better " +
              p.odds[1] +
              "%, impact " +
              p.odds[2] +
              "% in 2027–32."
            : "Ungraded.") +
          " " +
          [...p.flags, ...p.counts].join(" ")
        );
      })
      .join(" ") +
    " Chart shows " +
    metrics[metric] +
    " over " +
    span +
    " games at a time."
  );
}
$("share").onclick = async () => {
  const btn = $("share");
  btn.disabled = true;
  try {
    const version = generation,
      selection = players,
      settings = [metric, period, span].join();
    const canvas = await graphic();
    if (
      version !== generation ||
      selection !== players ||
      settings !== [metric, period, span].join()
    )
      return;
    if ($("save").href.startsWith("blob:")) URL.revokeObjectURL($("save").href);
    $("preview").src = canvas.toDataURL();
    $("save").href = URL.createObjectURL(
      await new Promise((resolve) => canvas.toBlob(resolve)),
    );
    $("preview").alt = $("alt").value = altText();
    $("alt").hidden = true;
    $("copy").textContent = "Copy alt text";
    $("save").download =
      "ValuCast-" +
      players.map((p) => normalize(p.short)).join("-") +
      "-" +
      periods[period].replaceAll(" ", "-") +
      "-" +
      normalize(metrics[metric]) +
      "-" +
      span +
      ".png";
    $("dialog").showModal();
  } catch (e) {
    console.error(e);
    alert("Unable to draw the share graphic. Reload the page and try again.");
  } finally {
    btn.disabled = stats.some((t) => !t.a.length || t[metrics[metric]] == null);
  }
};
$("copy").onclick = async () => {
  try {
    await navigator.clipboard.writeText($("alt").value);
    $("copy").textContent = "Copied";
  } catch {
    $("alt").hidden = false;
    $("alt").select();
  }
};
$("close").onclick = () => $("dialog").close();
$("dialog").onclick = (e) => {
  if (e.target === $("dialog")) $("dialog").close();
};
