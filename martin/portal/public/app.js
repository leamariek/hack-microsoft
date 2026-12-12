/* Star Fleet ops portal. Plain JS, inline SVG charts, no external libraries. */
(function () {
  "use strict";
  var TICK_S = 2.5;
  var COLORS = ["#1f5fbf", "#b3261e", "#1b7a3a", "#6b3fa0", "#9a5b00", "#00727a"];
  var state = null, fetchedAt = 0, lastSource = "";

  function $(id) { return document.getElementById(id); }
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) { return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]; }); }
  function num(x, d) { if (x == null || isNaN(x)) return "n/a"; return Number(x).toLocaleString("en-US", {maximumFractionDigits: d == null ? 0 : d, minimumFractionDigits: d == null ? 0 : d}); }
  function usd(x) { return x == null ? "n/a" : "$" + num(x); }
  function pct(x, d) { return x == null ? "n/a" : num(x * 100, d == null ? 0 : d) + "%"; }
  function mins(t) { return t == null ? "n/a" : num(t * TICK_S / 60, 1) + " min"; }
  function panel(id, title, verdict, howto, body) {
    $(id).innerHTML = "<h2>" + esc(title) + "</h2>" + (verdict ? '<p class="verdict">' + esc(verdict) + "</p>" : "") +
      (howto ? '<p class="howto">How to read this: ' + esc(howto) + "</p>" : "") + body;
  }
  function table(head, rows, right) {
    right = right || [];
    var h = "<tr>" + head.map(function (x, i) { return "<th" + (right.indexOf(i) >= 0 ? ' class="r"' : "") + ">" + esc(x) + "</th>"; }).join("") + "</tr>";
    var b = rows.map(function (r) { return "<tr>" + r.map(function (x, i) { return "<td" + (right.indexOf(i) >= 0 ? ' class="r"' : "") + ">" + x + "</td>"; }).join("") + "</tr>"; }).join("");
    return '<div class="tablewrap"><table>' + h + b + "</table></div>";
  }
  function nums(items) {
    return '<div class="nums">' + items.map(function (it) { return '<div class="num"><span class="lbl">' + esc(it[0]) + '</span><span class="big">' + it[1] + "</span>" + (it[2] ? '<br><span class="muted">' + esc(it[2]) + "</span>" : "") + "</div>"; }).join("") + "</div>";
  }
  function prate(r) { if (!r || r <= 0) return "no loss"; var e = 0.01 / r; return e >= 3 ? "0.01 every " + num(e, 0) + " ticks" : num(r, 3) + " per tick"; }
  function hcolor(h) { return h >= 0.7 ? "#1b7a3a" : h >= 0.4 ? "#9a5b00" : "#b3261e"; }

  /* ------------------------------------------------------------ SVG line chart */
  function chart(opts) {
    var W = 900, H = opts.height || 260, L = 56, R = 14, T = 12, B = 34;
    var xs = [], ys = [];
    opts.series.forEach(function (s) { s.points.forEach(function (p) { xs.push(p[0]); ys.push(p[1]); }); });
    (opts.bands || []).forEach(function (b) { b.points.forEach(function (p) { xs.push(p[0]); ys.push(p[1], p[2]); }); });
    if (!xs.length) return "<p class='muted'>No data yet.</p>";
    var x0 = opts.xMin != null ? opts.xMin : Math.min.apply(null, xs), x1 = opts.xMax != null ? opts.xMax : Math.max.apply(null, xs);
    var y0 = opts.yMin != null ? opts.yMin : Math.min.apply(null, ys), y1 = opts.yMax != null ? opts.yMax : Math.max.apply(null, ys);
    if (x1 === x0) x1 = x0 + 1; if (y1 === y0) y1 = y0 + 1;
    function X(v) { return L + (v - x0) / (x1 - x0) * (W - L - R); }
    function Y(v) { return T + (1 - (v - y0) / (y1 - y0)) * (H - T - B); }
    var g = "";
    for (var i = 0; i <= 4; i++) {
      var yv = y0 + (y1 - y0) * i / 4;
      g += '<line x1="' + L + '" x2="' + (W - R) + '" y1="' + Y(yv) + '" y2="' + Y(yv) + '" stroke="#e1e4e8"/>';
      g += '<text x="' + (L - 6) + '" y="' + (Y(yv) + 4) + '" text-anchor="end">' + (opts.yFmt ? opts.yFmt(yv) : num(yv, 2)) + "</text>";
      var xv = x0 + (x1 - x0) * i / 4;
      g += '<text x="' + X(xv) + '" y="' + (H - 12) + '" text-anchor="middle">' + (opts.xFmt ? opts.xFmt(xv) : "tick " + num(xv)) + "</text>";
    }
    (opts.bands || []).forEach(function (b) {
      var up = b.points.map(function (p) { return X(p[0]) + "," + Y(p[2]); });
      var dn = b.points.slice().reverse().map(function (p) { return X(p[0]) + "," + Y(p[1]); });
      g += '<polygon points="' + up.concat(dn).join(" ") + '" fill="' + b.color + '" opacity="0.18"/>';
    });
    (opts.hlines || []).forEach(function (h) {
      g += '<line x1="' + L + '" x2="' + (W - R) + '" y1="' + Y(h.y) + '" y2="' + Y(h.y) + '" stroke="' + (h.color || "#b3261e") + '" stroke-dasharray="6 4" stroke-width="1.5"/>';
      g += '<text x="' + (W - R - 4) + '" y="' + (Y(h.y) - 4) + '" text-anchor="end" style="fill:' + (h.color || "#b3261e") + ';font-weight:700">' + esc(h.label) + "</text>";
    });
    (opts.vlines || []).forEach(function (v, k) {
      if (v.x < x0 || v.x > x1) return;
      g += '<line x1="' + X(v.x) + '" x2="' + X(v.x) + '" y1="' + T + '" y2="' + (H - B) + '" stroke="' + (v.color || "#4d5663") + '" stroke-dasharray="3 3"/>';
      if (v.label) g += '<text x="' + (X(v.x) + 3) + '" y="' + (T + 12 + (k % 3) * 13) + '" style="fill:' + (v.color || "#4d5663") + ';font-weight:700">' + esc(v.label) + "</text>";
    });
    opts.series.forEach(function (s) {
      if (!s.points.length) return;
      var d = s.points.map(function (p, j) { return (j ? "L" : "M") + X(p[0]).toFixed(1) + " " + Y(p[1]).toFixed(1); }).join("");
      g += '<path d="' + d + '" fill="none" stroke="' + s.color + '" stroke-width="' + (s.width || 2.2) + '"' + (s.dash ? ' stroke-dasharray="' + s.dash + '"' : "") + "/>";
    });
    (opts.dots || []).forEach(function (p) { g += '<circle cx="' + X(p[0]) + '" cy="' + Y(p[1]) + '" r="4" fill="' + (p[2] || "#1f5fbf") + '"/>'; });
    var legend = '<div class="legend">' + opts.series.filter(function (s) { return s.name; }).map(function (s) { return '<span><i style="background:' + s.color + '"></i>' + esc(s.name) + "</span>"; }).join("") + "</div>";
    return legend + '<svg class="chart" viewBox="0 0 ' + W + " " + H + '" role="img" aria-label="' + esc(opts.label || "chart") + '">' + g + "</svg>";
  }
  function spark(hist) {
    var W = 240, H = 44;
    if (!hist || hist.length < 2) return "";
    var x0 = hist[0].tick, x1 = hist[hist.length - 1].tick || x0 + 1;
    var d = hist.map(function (p, j) { return (j ? "L" : "M") + ((p.tick - x0) / Math.max(1, x1 - x0) * W).toFixed(1) + " " + ((1 - p.health) * (H - 4) + 2).toFixed(1); }).join("");
    return '<svg viewBox="0 0 ' + W + " " + H + '" class="chart" style="max-width:240px" aria-label="health history"><rect width="' + W + '" height="' + H + '" fill="#f4f5f7"/><path d="' + d + '" fill="none" stroke="#1f5fbf" stroke-width="2"/></svg>';
  }

  /* ------------------------------------------------------------ panels */
  function render(s) {
    var m = s.meta, now = m.now_tick;
    var labels = ["Fleet status", "Next action", "Launch and weather"];
    $("strip").innerHTML = s.verdicts.strip.map(function (t, i) { return '<div class="s' + i + '"><span class="lbl">' + labels[i] + "</span>" + esc(t) + "</div>"; }).join("");
    $("actions").innerHTML = s.verdicts.list.map(function (v) { return '<li class="u' + v.urgency + '"' + (v.urgency === 0 ? ' style="color:#b3261e"' : "") + '>' + esc(v.text) + "</li>"; }).join("");

    // Fleet
    var deg = s.degradation.satellites;
    var cards = s.fleet.assets.map(function (a) {
      var d = deg[a.assembly_id];
      var rate = d && d.rate_current ? d.rate_current.rate : null;
      return '<div class="card"><h3>' + esc(a.label) + ' <span class="muted">' + esc(a.kind) + "</span></h3>" +
        '<div class="big" style="color:' + hcolor(a.health) + '">' + num(a.health, 2) + ' <span class="muted" style="font-size:1rem">health (1.00 = new)</span></div>' +
        '<div class="bar"><span style="width:' + Math.max(0, Math.min(100, a.health * 100)) + "%;background:" + hcolor(a.health) + '"></span></div>' +
        '<dl class="kv"><dt>Electronics temp</dt><dd>' + num(a.bus_temp_k, 0) + " K <span class='muted'>(slows above 345, lost above 395)</span></dd>" +
        "<dt>Fault flag</dt><dd>" + (a.has_fault ? '<span class="tag t-bad">fault</span>' : '<span class="tag t-ok">none</span>') + "</dd>" +
        "<dt>Where</dt><dd>" + esc(a.node_id) + "</dd>" +
        (rate ? "<dt>Losing</dt><dd>" + prate(rate) + "</dd>" : "") +
        (d ? "<dt>Repairs seen</dt><dd>" + d.n_repairs_seen + "</dd>" : "") +
        "</dl>" + spark(a.history) + "</div>";
    }).join("");
    panel("p-fleet", "Fleet health", s.verdicts.strip[0],
      "each card is one craft. Health runs from 1.00 (new) down; at 0.05 a craft becomes a wreck. The small line is its health history.",
      '<div class="cards">' + cards + "</div>" +
      (s.fleet.gone.length ? "<h3>Gone</h3>" + table(["Craft", "Last tick", "Last health", "What happened"], s.fleet.gone.map(function (g) { return [esc(g.label), num(g.last_tick), num(g.health, 2), esc(g.fate)]; }), [1, 2]) : ""));

    // Degradation
    var series = [], k = 0, repairsV = [];
    Object.keys(deg).forEach(function (id) {
      var a = s.fleet.assets.filter(function (x) { return x.assembly_id === id; })[0];
      if (!a) return;
      series.push({name: a.label, color: COLORS[k++ % COLORS.length], points: a.history.map(function (p) { return [p.tick, p.health]; })});
    });
    (s.repair.rounds || []).forEach(function (r) { repairsV.push({x: r.from, label: "repair", color: "#1b7a3a"}); });
    var segRows = [];
    Object.keys(deg).forEach(function (id) {
      var d = deg[id];
      var segs = d.segments.length > 4 ? [d.segments[0]].concat(d.segments.slice(-3)) : d.segments;
      segs.forEach(function (sg, j) {
        if (d.segments.length > 4 && j === 1) segRows.push([esc(d.label), "...", "", esc((d.segments.length - 4) + " repair cycles hidden"), "", ""]);
        segRows.push([esc(d.label), num(sg.from) + " to " + num(sg.to), num(sg.start_health, 2) + " to " + num(sg.end_health, 2),
          prate(sg.rate),
          num(sg.rate * 1000, 2) + " (" + num(sg.lo * 1000, 2) + " to " + num(sg.hi * 1000, 2) + ")", num(sg.drops)]);
      });
    });
    var acc = Object.keys(deg).map(function (id) { return deg[id]; }).filter(function (d) { return d.acceleration_after_repairs && d.acceleration_after_repairs.ratio; });
    var accTxt = acc.length ? "Decay is speeding up after each repair: from " + prate(acc[0].acceleration_after_repairs.first_rate) +
      " to " + prate(acc[0].acceleration_after_repairs.last_rate) + " (" + num(acc[0].acceleration_after_repairs.ratio, 1) +
      "x faster over " + acc[0].acceleration_after_repairs.segments + " repair cycles, " + esc(acc[0].label) + ")." : "";
    var projRows = [];
    Object.keys(deg).forEach(function (id) {
      var d = deg[id];
      d.projection_if_no_repair.forEach(function (p) {
        if (p.already) { projRows.push([esc(d.label), num(p.threshold, 2), "already below", "", ""]); return; }
        projRows.push([esc(d.label), num(p.threshold, 2), "tick " + num(p.central.tick) + " (" + num(p.central.minutes_from_now, 1) + " min)",
          "tick " + num(p.early.tick) + " to " + num(p.late.tick), pct(p.central.share_of_remaining_match, 1)]);
      });
    });
    var dl = s.degradation.debris_link, sh = s.degradation.shared, rv = s.degradation.revenue_vs_health;
    var anyD = deg[Object.keys(deg)[0]] || {};
    panel("p-decay", "How health wears down",
      accTxt || "Health falls in steps of 0.01; repairs reset it.",
      "lines are health over time; green dashes mark repair rounds. The table splits each craft's history at every repair and gives the loss rate in each stretch, with a 90% range. Rates are written as health lost per 1,000 ticks.",
      chart({series: series, yMin: 0, yMax: 1, hlines: [{y: 0.05, label: "0.05 = wreck"}, {y: 0.5, label: "0.5", color: "#9a5b00"}], vlines: repairsV, label: "health history"}) +
      "<h3>Loss rate between repairs</h3>" + table(["Craft", "Ticks", "Health", "Plain rate", "Per 1,000 ticks (90% range)", "Drops (n)"], segRows, [5]) +
      "<h3>When did the fast wear start?</h3><p>" + (anyD.changepoint ? "Rule: " + esc(anyD.changepoint.rule) + ". " : "") +
      Object.keys(deg).map(function (id) { var c = deg[id].changepoint; return esc(deg[id].label) + ": " + (c.accepted ? "onset at tick " + num(c.onset_tick) : "no clear onset (wear from arrival)"); }).join("; ") + ".</p>" +
      "<h3>Is it the debris?</h3><p>" + esc(dl.verdict) + "</p>" +
      table(["Window (ticks)", "Rate per 1,000 ticks", "90% range", "Drops"], dl.windows.map(function (w) { return [num(w.from) + " to " + num(w.to), num(w.rate * 1000, 2), num(w.lo * 1000, 2) + " to " + num(w.hi * 1000, 2), num(w.drops)]; }), [1, 3]) +
      "<h3>Do the craft wear together?</h3>" + table(["Pair", "Drops at the same tick (within 1)", "Expected by chance", "p-value", "Meaning"], sh.map(function (x) { return [esc(x.pair.join(" + ")), pct(x.matched_share), pct(x.chance_share), x.p_value != null ? num(x.p_value, 3) : "n/a", esc(x.verdict)]; }), [1, 2, 3]) +
      "<p class='howto'>Shared drop times point to one cause hitting the whole orbit at once (debris or a node-wide effect), not separate part failures.</p>" +
      "<h3>Does health drive revenue?</h3><p>" + esc(rv ? rv.verdict : "n/a") + "</p>" +
      "<h3>If repairs stopped now</h3><p class='howto'>Only matters if the tender is lost. Central = today's rate, range = 90% band of that rate. Share = part of the match that is left.</p>" +
      table(["Craft", "Health falls to", "Central", "Range", "Share of match left"], projRows));

    // Repair
    var r = s.repair, pp = r.parts, ro = r.runout;
    panel("p-repair", "Repair plan",
      "Repairs " + r.automatic.status + ". " + (ro ? "Parts at our orbit last until about tick " + num(ro.tick_early) + " to " + num(ro.tick_central) + (ro.after_match_end ? " (past match end)." : " at today's wear rate.") : ""),
      "the repair tender fixes craft using structural parts stored at leo_return. Parts come from scrapping rockets there or flying them up.",
      nums([["Parts in stock", num(pp.stock_now_t, 1) + " t", pp.stock_source + "; in " + num(pp.stock_in_t, 1) + " t, used " + num(pp.used_t, 2) + " t per receipts"],
            ["Parts per 1% of health", num(pp.t_per_health_pct, 3) + " t", "about " + usd(pp.usd_per_health_pct) + " at Earth price"],
            ["Fleet wear right now", num(pp.fleet_loss_pct_per_tick, 2) + "% per tick", "all craft together"],
            ["Parts burn", num(pp.parts_t_per_tick, 3) + " t per tick", "up to " + num(pp.parts_t_per_tick_high, 3) + " if receipts undercount"],
            ["Stock runs out", ro ? "tick " + num(ro.tick_early) + " to " + num(ro.tick_central) : "n/a", ro ? "in " + num(ro.ticks_if_receipts_understate * TICK_S / 60, 1) + " to " + num(ro.minutes_central, 1) + " min" : ""],
            ["Repair rounds left", num(pp.rounds_left, 0), "at " + num(pp.avg_parts_per_round_t, 2) + " t per round"]]) +
      "<p><b>Automatic or manual?</b> " + (r.automatic.status === "BLOCKED" || r.automatic.status === "NO TENDER" ? '<span class="tag t-bad">' + esc(r.automatic.status) + '</span> ' : "") + esc(r.automatic.why) + "</p>" +
      (r.server_reported_structural_parts_t != null ? "<p>The server's own count in the latest failed-repair receipt: <b>" + num(r.server_reported_structural_parts_t, 2) + " t</b> structural parts at leo_return (our own estimate from receipts is " + num(pp.stock_estimate_t, 1) + " t).</p>" : "") +
      (r.failed_repairs && r.failed_repairs.length ? "<h3>Failed repair attempts (latest)</h3>" + table(["Tick", "Server message"], r.failed_repairs.slice(-6).reverse().map(function (f) { return [num(f.tick), esc(f.summary)]; }), [0]) : "") +
      "<p><b>Time between repair rounds so far:</b> " + (r.round_gaps_ticks.length ? r.round_gaps_ticks.map(function (g) { return num(g) + " ticks"; }).join(", ") + ". Shrinking gaps mean the wear is getting faster." : "only one round so far") + "</p>" +
      "<h3>How long a fully repaired craft lasts before it needs work (at today's rate)</h3>" +
      table(["Repair when health reaches", "Ticks between repairs", "Minutes"], Object.keys(r.ticks_between_repairs_if_repairing_at).map(function (k) { var t = r.ticks_between_repairs_if_repairing_at[k]; return [k, num(t, 0), mins(t)]; }), [1, 2]) +
      "<p class='howto'>Telemetry shows " + num(r.restored_health_telemetry, 2) + " of health restored but receipts list only " + num(r.restored_health_receipts, 2) + ", so parts use may be up to " + num(r.receipts_understate_x, 1) + "x the receipt figure. " + esc(r.metals_note) + "</p>" +
      "<h3>Repair receipts</h3>" + table(["Tick", "Craft", "Restored to", "Gain", "Parts"], r.repairs.slice(-12).reverse().map(function (x) { return [num(x.tick), esc(x.label), x.to_pct + "%", "+" + x.gain_pct + "%", num(x.parts_t, 2) + " t"]; }), [0, 2, 3, 4]));

    // Replace vs repair
    var rp = s.replacement;
    panel("p-replace", "Replace or repair?", rp.verdict,
      "the cost of a new satellite flight against what it would earn before wearing out at today's rate, and against keeping the old one repaired. The bottom box shows the deadlines to use only if the repair tender is lost.",
      table(["Satellite", "Flight cost", "New one lasts", "Earns over its life", "Net", "Repair parts for same period", "Break-even wear"],
        rp.plans.map(function (p) { return [esc(p.label), usd(p.cost.total_usd), num(p.new_life_ticks) + " ticks (" + num(p.new_life_minutes, 1) + " min)", usd(p.new_life_revenue_usd),
          '<span class="tag ' + (p.net_usd_replace > 0 ? "t-ok" : "t-bad") + '">' + usd(p.net_usd_replace) + "</span>", usd(p.repair_parts_cost_same_period_usd),
          p.break_even_decay_per_tick ? prate(p.break_even_decay_per_tick) : "n/a"]; }), [1, 3, 4, 5]) +
      "<p class='howto'>Break-even wear: a new satellite pays for itself only if it wears slower than this.</p>" +
      "<h3>Repair tenders are a single point of failure</h3><p>Tenders now: " + (rp.second_tender.tenders || []).map(function (t) { return esc(t.label) + " at " + num(t.health, 2); }).join(", ") + ". A spare tender flight costs about <b>" + usd(rp.second_tender.total_usd) + "</b> (kit " + usd(rp.second_tender.kit_usd) + " + rocket " + usd(rp.second_tender.rocket_usd) + " + fuel " + usd(rp.second_tender.fuel_usd) + ").</p>" +
      "<h3>Only if the tender is lost: replacement deadlines</h3>" +
      table(["Satellite", "Would be a wreck by (no repairs)", "Launch replacement by", "Start building by"], rp.plans.map(function (p) { return [esc(p.label), "tick " + num(p.death_tick_if_no_repair.central) + " (" + num(p.death_tick_if_no_repair.early) + " to " + num(p.death_tick_if_no_repair.late) + ")", "tick " + num(p.if_tender_lost.launch_by_tick), "tick " + num(p.if_tender_lost.start_build_tick)]; })) +
      "<p>" + esc(rp.multi_sat_note) + "</p><h3>Assumptions</h3><ul class='plain'>" + rp.assumptions.map(function (a) { return "<li>" + esc(a) + "</li>"; }).join("") + "</ul>");

    // Coolant
    var c = s.coolant;
    panel("p-coolant", "Coolant leak warnings (Loop A)", c.verdict,
      "each row is one craft. 'After arrival' is how long it had been in orbit when the first leak warning came. The game's own fix is to switch that craft to cooling loop B.",
      table(["Craft", "Type", "Warnings", "First warning, ticks after arrival", "Warning ticks"], Object.keys(c.per_craft).map(function (id) { var p = c.per_craft[id]; return [esc(p.label), esc(p.kind), num(p.count), p.arrived != null ? num(p.ticks[0] - p.arrived) : "n/a", p.ticks.join(", ")]; }), [2, 3]) +
      "<p>Leak speed seen: " + num(c.leak_rate_kpa_per_tick.min, 1) + " to " + num(c.leak_rate_kpa_per_tick.max, 1) + " kPa of pressure lost per tick (latest " + num(c.leak_rate_kpa_per_tick.latest, 1) + ").</p>");

    // Component risk
    var cr = s.component_risk;
    var hz = cr.hazards.filter(function (h) { return h.events > 0 || h.asset_class !== "rocket stage in orbit"; });
    var outRows = cr.outlook.map(function (o) { return [esc(o.label)].concat([100, 250, 500].map(function (h) { var x = o["h" + h]; return pct(x.p_fault) + " / " + pct(x.p_lose_0_1) + " / " + pct(x.p_lost); })); });
    var cj = cr.conjunctions;
    panel("p-risk", "Component failure risk",
      cr.thermal_runaway.verdict,
      "'per 100 ticks' is how many of that fault we expect in 100 ticks on one craft type; the range is a 90% credible interval (a fair range given the little data). n is how many we have seen.",
      table(["Fault", "On", "Seen (n)", "Exposure ticks", "Per 100 ticks", "90% range", "What it means"],
        hz.map(function (h) { return [esc(h.type), esc(h.asset_class), num(h.events), num(h.exposure_ticks), num(h.mean_per_100, 2), num(h.lo_per_100, 2) + " to " + num(h.hi_per_100, 2), esc(h.meaning)]; }), [2, 3, 4, 5]) +
      "<h3>Outlook per craft: fault / loses 0.1 health / lost (no repairs)</h3>" + table(["Craft", "Next 100 ticks", "Next 250 ticks", "Next 500 ticks"], outRows) +
      "<p class='howto'>'Lost' assumes no repairs and adds the chance a debris pass hits. With the tender working, real loss risk is far lower.</p>" +
      "<h3>Debris passes</h3><p>Our satellites dodged <b>" + cj.avoided + "</b> debris passes and were hit by <b>" + cj.hit + "</b> (n = " + cj.passes + "). Chance a pass hits: about " + pct(cj.hit_prob.mean, 1) + " (90% range " + pct(cj.hit_prob.lo, 1) + " to " + pct(cj.hit_prob.hi, 1) + "). Passes come about " + num(cj.passes_per_100_sat_ticks.mean_per_100, 2) + " per 100 satellite-ticks.</p>" +
      "<h3>Empty rockets left in orbit</h3>" + table(["Rocket", "Ticks in orbit", "Overheated?"], cr.thermal_runaway.cases.map(function (x) { return [esc(x.asset), num(x.ticks), x.event ? '<span class="tag t-bad">yes, lost</span>' : '<span class="tag t-ok">no (scrapped)</span>']; }), [1]) +
      (cr.thermal_runaway.weibull ? "<p class='howto'>Weibull fit (n = " + cr.thermal_runaway.weibull.n + ", " + cr.thermal_runaway.weibull.events + " events): median " + num(cr.thermal_runaway.weibull.median_ticks) + " ticks, shape " + num(cr.thermal_runaway.weibull.shape, 2) + ". " + esc(cr.thermal_runaway.weibull.note) + ".</p>" : "") +
      "<p class='howto'>" + esc(cr.prior_note) + "</p>");

    // Launch
    var lr = s.launch_risk, tw = lr.twin;
    panel("p-launch", "Launch risk", lr.data_note,
      "success chance comes from a Beta-Binomial model (start from 'no idea', update with each flight). The twin is our offline flight simulator run with today's mix of wind.",
      nums([["Real flights", lr.live.successes + " of " + lr.live.n, "reached orbit"],
            ["Success chance (real flights)", pct(lr.live.mean), "90% range " + pct(lr.live.lo) + " to " + pct(lr.live.hi)],
            ["Adding the paid test stand run", pct(lr.pooled_with_test_stand.mean), "n = " + lr.pooled_with_test_stand.n],
            ["Twin runs passed", tw.ok ? tw.passed + " of " + tw.runs : "n/a", tw.ok ? "failure rate under " + pct(tw.fail_rate_upper_90, 1) + " (90%)" : ""],
            ["Max-Q worst case", tw.ok ? num(tw.worst_max_q_kpa, 1) + " kPa" : "n/a", "limit 54 kPa (air pressure on the rocket)"],
            ["Peak load worst case", tw.ok ? num(tw.worst_g, 1) + " g" : "n/a", "limit 13 g"],
            ["At stake per flight", usd(lr.value_at_risk_usd), "rocket + fuel + heaviest kit"],
            ["Expected loss per attempt", usd(lr.expected_loss_usd.from_live_posterior), "chance of failure x value at stake"]]) +
      "<p>" + (tw.forced_failure ? "When pushed, the first thing to break is: " + esc(tw.forced_failure.first_mode) + " (at " + tw.forced_failure.first_failing_shear_ms + " m/s wind shear, " + tw.forced_failure.fails_of_10 + " of 10 runs)." : "The twin did not fail even at 400 m/s shear in the stress ladder.") + "</p>" +
      table(["Flight", "Tick", "Result", "Max-Q kPa", "Peak g", "Fuel left t"], lr.flights.map(function (f) { return [esc(f.assembly_label), num(f.tick) + (f.superseded_epoch ? " (rolled back)" : ""), esc(f.outcome), num(f.peak_q_pa / 1000, 1), num(f.peak_g_load, 1), num(f.propellant_remaining_t, 1)]; }), [1, 3, 4, 5]));

    // Weather
    var w = s.weather, wn = w.now;
    var shearPts = w.history.map(function (p) { return [p.tick, p.shear]; });
    var stCode = {clear: 0, caution: 1, scrub: 2};
    var mk = w.markov;
    panel("p-weather", "Launch weather at Spaceport America", w.verdict,
      "the line is wind shear high up (m/s). Above about 22 the pad goes to caution, above about 34 to scrub (no launch). The twin was tested up to 52.",
      nums([["Now", esc(wn.clearance), "shear " + num(wn.wind_shear_ms, 1) + " m/s"],
            ["Clear share of time", pct(w.clear_share), "climate says " + pct(w.climatology_clear) + "; 90% range " + pct(w.clear_share_interval_90[0]) + " to " + pct(w.clear_share_interval_90[1])],
            ["Wait for clear from caution", num(w.expected_wait_ticks.caution, 1) + " ticks", "95% of the time within " + w.wait_p95_from_caution_ticks],
            ["Wait for clear from scrub", num(w.expected_wait_ticks.scrub, 1) + " ticks", "95% of the time within " + w.wait_p95_from_scrub_ticks],
            ["Shear within tested 52 m/s", pct(w.shear_within_tested_share, 1), "max seen " + num(w.shear_max, 0) + " m/s"]]) +
      chart({series: [{name: "wind shear m/s", color: "#1f5fbf", points: shearPts}], yMin: 0, hlines: [{y: 22, label: "caution", color: "#9a5b00"}, {y: 34, label: "scrub", color: "#b3261e"}, {y: 52, label: "twin tested 52", color: "#6b3fa0"}], label: "wind shear"}) +
      "<h3>Chance of the weather state next tick</h3>" +
      table(["From \\ to", "clear", "caution", "scrub", "Seen"], mk.states.map(function (a) { var row = mk.matrix[a]; var n = mk.counts[a]; return [a, pct(row.clear, 1), pct(row.caution, 1), pct(row.scrub, 1), num(n.clear + n.caution + n.scrub)]; }), [1, 2, 3, 4]) +
      "<p class='howto'>" + esc(w.note) + "</p>");

    // Debris
    var db = s.debris;
    panel("p-debris", "Debris by orbit", db.verdict,
      "tonnes of debris and the game's collision-risk figure per orbit, from our debris log. Lower is safer.",
      table(["Orbit", "Debris t", "Collision risk"], db.nodes.map(function (n) { return [(n.node_id === "leo_return" ? "<b>" + esc(n.node_id) + " (ours)</b>" : esc(n.node_id)), num(n.debris_t, 1), num(n.risk_pct, 1) + "%"]; }), [1, 2]) +
      "<h3>Collisions and impacts</h3>" + table(["Tick", "Where", "Debris added", "What"], db.impacts.map(function (i) { return [num(i.tick), esc(i.node_id), i.debris_added_t != null ? num(i.debris_added_t, 1) + " t" : "", esc(i.summary)]; }), [0, 2]) +
      "<p class='howto'>The static catalog (tick " + num(db.catalog_home.tick) + ") listed " + num(db.catalog_home.debris_t, 1) + " t at leo_return; the debris log at tick " + num(db.latest_tick) + " shows far less, so the two sources disagree.</p>");

    // Money
    var mo = s.money;
    panel("p-money", "Money",
      "Earning " + usd(mo.revenue_per_tick_now.total) + " per tick right now (" + usd(mo.revenue_per_minute_now) + " per minute); cash " + usd(mo.cash_now) + ".",
      "cash is what the company holds. Revenue lines are running totals since the start.",
      nums([["Cash now", usd(mo.cash_now), "debt " + usd(mo.credit_debt)],
            ["Change since tick " + num(mo.start_tick), usd(mo.net_since_start), "cash only"],
            ["Compute revenue per tick", usd(mo.revenue_per_tick_now.compute), "last 20 ticks"],
            ["Power beaming revenue per tick", usd(mo.revenue_per_tick_now.beamed), "last 20 ticks"],
            ["Total compute revenue", usd(mo.revenue_total.compute), ""],
            ["Total beaming revenue", usd(mo.revenue_total.beamed), ""]]) +
      chart({series: [{name: "cash", color: "#1f5fbf", points: mo.history.map(function (p) { return [p.tick, p.cash]; })}], yFmt: function (v) { return "$" + num(v / 1e6, 2) + "M"; }, label: "cash", height: 220}) +
      chart({series: [{name: "compute revenue total", color: "#1b7a3a", points: mo.history.map(function (p) { return [p.tick, p.compute]; })}, {name: "beaming revenue total", color: "#9a5b00", points: mo.history.map(function (p) { return [p.tick, p.beamed]; })}], yMin: 0, yFmt: function (v) { return "$" + num(v / 1e3, 0) + "k"; }, label: "revenue", height: 220}));

    $("foot").textContent = "Tick " + num(now) + " of " + num(m.match_end_tick) + " (" + num(m.minutes_left, 0) + " min of match left). 1 tick = 2.5 s = 8.64 sim hours. " +
      num(m.n_pulses) + " telemetry pulses, server epochs " + m.epochs.join(", ") + ". Source: " + lastSource + ".";
  }

  function freshness() {
    if (!state) return;
    var pub = state.meta.published_at || state.meta.generated_at;
    var age = Math.max(0, Date.now() / 1000 - pub);
    var el = $("fresh");
    el.textContent = "Data from tick " + num(state.meta.now_tick) + ", " + (age < 120 ? num(age) + " s" : num(age / 60, 1) + " min") + " ago";
    el.className = "fresh" + (age > 180 ? " stale" : "");
  }

  function load() {
    var urls = ["/api/state", "state.json"];
    (function tryNext(i) {
      if (i >= urls.length) { $("fresh").textContent = "Cannot load data"; $("fresh").className = "fresh stale"; return; }
      fetch(urls[i] + "?t=" + Date.now(), {cache: "no-store", credentials: "same-origin"}).then(function (r) {
        if (!r.ok) throw new Error(r.status);
        return r.json();
      }).then(function (s) {
        if (!s || !s.meta) throw new Error("bad");
        state = s; fetchedAt = Date.now(); lastSource = urls[i];
        try { render(s); } catch (e) { console.error(e); $("fresh").textContent = "Render error: " + e.message; }
        freshness();
      }).catch(function () { tryNext(i + 1); });
    })(0);
  }
  load();
  setInterval(load, 15000);
  setInterval(freshness, 1000);
})();
