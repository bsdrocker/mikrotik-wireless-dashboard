// Hand-rolled SVG charts: signal-over-time (line, coloured by AP) and a dwell timeline (bars per AP).
import { apColor, fmtDur, fmtRate, fmtTime, h } from "./util.js";

const NS = "http://www.w3.org/2000/svg";
const svgEl = (tag, attrs = {}) => { const e = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v); return e; };

function niceTimeTicks(t0, t1, n = 6) {
  const span = t1 - t0;
  const steps = [60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400];
  const step = steps.find((s) => span / s <= n) || 86400 * Math.ceil(span / n / 86400);
  const ticks = [];
  for (let t = Math.ceil(t0 / step) * step; t <= t1; t += step) ticks.push(t);
  return ticks;
}

function tickLabel(t, span) {
  const d = new Date(t * 1000);
  if (span > 86400 * 2) return d.toLocaleDateString([], { month: "short", day: "numeric" }) + " " + d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

/** samples: [{ts, ap, iface, signal, tx_rate, rx_rate}] sorted by ts. */
export function signalChart(container, samples, { t0, t1, gap = 60, weak = -75, apNames = {}, events = [] } = {}) {
  container.innerHTML = "";
  container.classList.add("chart");
  const W = Math.max(320, container.clientWidth - 16), H = 220;
  const m = { l: 44, r: 12, t: 12, b: 26 };
  const iw = W - m.l - m.r, ih = H - m.t - m.b;
  const yMin = -95, yMax = -30;
  const x = (t) => m.l + ((t - t0) / (t1 - t0)) * iw;
  const y = (v) => m.t + ((yMax - v) / (yMax - yMin)) * ih;
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: "img", "aria-label": "Signal strength over time" });

  const grid = svgEl("g", { class: "grid" });
  const axis = svgEl("g", { class: "axis" });
  for (const v of [-40, -50, -60, -70, -80, -90]) {
    grid.appendChild(svgEl("line", { x1: m.l, x2: W - m.r, y1: y(v), y2: y(v) }));
    const tx = svgEl("text", { x: m.l - 6, y: y(v) + 4, "text-anchor": "end" }); tx.textContent = v; axis.appendChild(tx);
  }
  const span = t1 - t0;
  for (const t of niceTimeTicks(t0, t1)) {
    const tx = svgEl("text", { x: x(t), y: H - 8, "text-anchor": "middle" }); tx.textContent = tickLabel(t, span); axis.appendChild(tx);
    axis.appendChild(svgEl("line", { x1: x(t), x2: x(t), y1: H - m.b, y2: H - m.b + 4 }));
  }
  axis.appendChild(svgEl("line", { x1: m.l, x2: W - m.r, y1: H - m.b, y2: H - m.b }));
  svg.appendChild(grid);
  // thresholds
  const thr = svgEl("g", { class: "thr" });
  for (const [v, label] of [[-67, "good"], [weak, "weak"]]) {
    thr.appendChild(svgEl("line", { x1: m.l, x2: W - m.r, y1: y(v), y2: y(v) }));
    const tx = svgEl("text", { x: W - m.r - 2, y: y(v) - 3, "text-anchor": "end" }); tx.textContent = `${label} ${v}`; thr.appendChild(tx);
  }
  svg.appendChild(thr);
  svg.appendChild(axis);

  // series segments: break on AP change or time gap
  const series = svgEl("g", { class: "series" });
  const pts = samples.filter((s) => s.signal != null && s.ts >= t0 && s.ts <= t1);
  let seg = [];
  const flush = () => {
    if (seg.length === 0) return;
    const color = apColor(seg[0].ap);
    if (seg.length === 1) {
      series.appendChild(svgEl("circle", { cx: x(seg[0].ts), cy: y(seg[0].signal), r: 2.5, fill: color }));
    } else {
      const d = seg.map((p, i) => `${i ? "L" : "M"}${x(p.ts).toFixed(1)},${y(p.signal).toFixed(1)}`).join("");
      series.appendChild(svgEl("path", { d, stroke: color }));
    }
    seg = [];
  };
  for (let i = 0; i < pts.length; i++) {
    const p = pts[i], prev = pts[i - 1];
    if (prev && (p.ap !== prev.ap || p.ts - prev.ts > gap)) flush();
    seg.push(p);
  }
  flush();
  // signals the router logged at connect / roam / disconnect time, as points (history before sampling began)
  for (const e of events) {
    const sigv = e.signal ?? e.prev_signal;
    const ap = e.kind === "disconnect" ? e.from_ap : e.to_ap;
    if (sigv == null || !ap || e.ts < t0 || e.ts > t1) continue;
    if (pts.some((p) => Math.abs(p.ts - e.ts) < gap)) continue;
    const c = svgEl("circle", { cx: x(e.ts), cy: y(sigv), r: 2.5, fill: apColor(ap), opacity: 0.8 });
    c.appendChild(svgEl("title")).textContent = `${fmtTime(e.ts)} ${e.kind}: ${sigv} dBm on ${apNames[ap] || ap}`;
    series.appendChild(c);
  }
  svg.appendChild(series);

  // event markers along the baseline (roams / disconnects)
  const evg = svgEl("g", { class: "ev" });
  for (const e of events) {
    if (e.ts < t0 || e.ts > t1) continue;
    const kind = e.kind;
    if (!["roam", "switch", "disconnect", "reconnect", "connect", "reject"].includes(kind)) continue;
    const color = kind === "roam" || kind === "switch" ? "var(--accent)" : kind === "connect" ? "var(--good)" : kind === "reject" ? "var(--critical)" : "var(--serious)";
    const mk = svgEl("path", { d: `M${x(e.ts)},${H - m.b - 1} l-4,7 l8,0 z`, fill: color, class: "marker" });
    mk.appendChild(svgEl("title")).textContent = `${fmtTime(e.ts)} ${kind}${e.detail ? ": " + e.detail : ""}`;
    evg.appendChild(mk);
  }
  svg.appendChild(evg);

  // hover layer
  const hover = svgEl("g", { class: "hover", visibility: "hidden" });
  const vline = svgEl("line", { y1: m.t, y2: H - m.b }); hover.appendChild(vline);
  const dot = svgEl("circle", { r: 4.5 }); hover.appendChild(dot);
  svg.appendChild(hover);
  const tip = document.createElement("div"); tip.className = "tooltip"; tip.style.display = "none";
  container.appendChild(svg); container.appendChild(tip);
  const overlay = svgEl("rect", { x: m.l, y: m.t, width: iw, height: ih, fill: "transparent" });
  svg.appendChild(overlay);
  overlay.addEventListener("mousemove", (ev) => {
    if (!pts.length) return;
    const rect = svg.getBoundingClientRect();
    const sx = (ev.clientX - rect.left) * (W / rect.width);
    const t = t0 + ((sx - m.l) / iw) * (t1 - t0);
    let best = pts[0], bd = Infinity;
    for (const p of pts) { const d = Math.abs(p.ts - t); if (d < bd) { bd = d; best = p; } }
    const px = x(best.ts), py = y(best.signal);
    vline.setAttribute("x1", px); vline.setAttribute("x2", px);
    dot.setAttribute("cx", px); dot.setAttribute("cy", py); dot.setAttribute("fill", apColor(best.ap));
    hover.setAttribute("visibility", "visible");
    tip.style.display = "block";
    tip.style.left = `${(px / W) * rect.width}px`; tip.style.top = `${(py / H) * rect.height}px`;
    tip.innerHTML = `<b>${best.signal} dBm</b> · ${h(apNames[best.ap] || best.ap)}<br><span style="opacity:.8">${fmtTime(best.ts, true)} · ${h(best.iface || "")}<br>↓ ${fmtRate(best.tx_rate)} · ↑ ${fmtRate(best.rx_rate)}</span>`;
  });
  overlay.addEventListener("mouseleave", () => { hover.setAttribute("visibility", "hidden"); tip.style.display = "none"; });
}

/** Dwell timeline: one row per AP, bars where the client sat on that AP, event ticks. */
export function dwellChart(container, samples, events, { t0, t1, gap = 60, apOrder = [], apNames = {}, nowTs } = {}) {
  container.innerHTML = "";
  container.classList.add("chart", "dwell");
  const rowsSet = new Set(apOrder);
  samples.forEach((s) => s.ap && rowsSet.add(s.ap));
  events.forEach((e) => { if (e.from_ap) rowsSet.add(e.from_ap); if (e.to_ap) rowsSet.add(e.to_ap); });
  const rows = [...rowsSet];
  const rowH = 26, labelW = 120;
  const W = Math.max(320, container.clientWidth - 16);
  const m = { l: labelW, r: 12, t: 6, b: 24 };
  const H = m.t + rows.length * rowH + m.b;
  const iw = W - m.l - m.r;
  const x = (t) => m.l + Math.max(0, Math.min(1, (t - t0) / (t1 - t0))) * iw;
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: "img", "aria-label": "Time spent on each access point" });
  const axis = svgEl("g", { class: "axis" });
  const span = t1 - t0;
  for (const t of niceTimeTicks(t0, t1)) {
    axis.appendChild(svgEl("line", { x1: x(t), x2: x(t), y1: m.t, y2: H - m.b, class: "", stroke: "var(--grid)" }));
    const tx = svgEl("text", { x: x(t), y: H - 7, "text-anchor": "middle" }); tx.textContent = tickLabel(t, span); axis.appendChild(tx);
  }
  svg.appendChild(axis);
  rows.forEach((ap, i) => {
    const yy = m.t + i * rowH;
    const lbl = svgEl("text", { x: m.l - 10, y: yy + rowH / 2 + 4, "text-anchor": "end", class: "lbl" });
    lbl.textContent = (apNames[ap] || ap).slice(0, 18); svg.appendChild(lbl);
    svg.appendChild(svgEl("rect", { x: m.l - 6 - 7, y: yy + rowH / 2 - 4, width: 0, height: 0 }));
    svg.appendChild(svgEl("circle", { cx: m.l - 4, cy: yy + rowH / 2, r: 3, fill: apColor(ap) }));
    svg.appendChild(svgEl("line", { x1: m.l, x2: W - m.r, y1: yy + rowH, y2: yy + rowH, stroke: "var(--grid)" }));
  });
  // intervals from samples
  const pts = samples.filter((s) => s.ap && s.ts >= t0 - gap && s.ts <= t1);
  const intervals = [];
  let cur = null;
  for (const p of pts) {
    if (cur && cur.ap === p.ap && p.ts - cur.end <= gap) { cur.end = p.ts; cur.n++; cur.sum += p.signal ?? 0; }
    else { if (cur) intervals.push(cur); cur = { ap: p.ap, start: p.ts, end: p.ts, n: 1, sum: p.signal ?? 0 }; }
  }
  if (cur) intervals.push(cur);
  // extend the last interval to "now" if the client is still online on that AP
  if (intervals.length && nowTs && nowTs - intervals[intervals.length - 1].end <= gap) intervals[intervals.length - 1].end = nowTs;
  // intervals from the router's own event log: between two events the client sat on the previous event's AP
  const evs = events.filter((e) => ["connect", "roam", "switch", "reconnect", "disconnect"].includes(e.kind)).sort((a, b) => a.ts - b.ts);
  let open = null;
  const closeAt = (t) => { if (open) { open.end = Math.max(open.start, t); if (open.end - open.start > 0) intervals.push(open); open = null; } };
  for (const e of evs) {
    if (e.ts < t0 - 86400 * 7) continue;
    if (open && e.from_ap && e.from_ap !== open.ap) { /* log says it came from elsewhere; trust the log */ open.ap = open.ap; }
    closeAt(e.ts);
    if (e.kind === "disconnect") continue;
    if (e.to_ap) open = { ap: e.to_ap, start: e.ts, end: e.ts, n: e.signal != null ? 1 : 0, sum: e.signal ?? 0, fromLog: true };
  }
  if (open) { open.end = nowTs || t1; if (open.end > open.start) intervals.push(open); }
  // the first event's from_ap tells us where the client was before the window's first event
  if (evs.length && evs[0].from_ap && evs[0].ts > t0) intervals.push({ ap: evs[0].from_ap, start: t0, end: evs[0].ts, n: 0, sum: 0, fromLog: true, open: true });
  const tip = document.createElement("div"); tip.className = "tooltip"; tip.style.display = "none";
  for (const iv of intervals) {
    const i = rows.indexOf(iv.ap);
    const x0 = x(Math.max(iv.start, t0)), x1 = x(iv.end);
    const r = svgEl("rect", { class: "bar", x: x0, y: m.t + i * rowH + 6, width: Math.max(2, x1 - x0), height: rowH - 12, fill: apColor(iv.ap), opacity: iv.open ? 0.45 : 1 });
    r.addEventListener("mousemove", (ev) => {
      const rect = svg.getBoundingClientRect();
      tip.style.display = "block";
      tip.style.left = `${ev.clientX - rect.left}px`; tip.style.top = `${((m.t + i * rowH) / H) * rect.height}px`;
      tip.innerHTML = `<b>${h(apNames[iv.ap] || iv.ap)}</b> · ${iv.open ? "at least " : ""}${fmtDur(iv.end - iv.start)}<br><span style="opacity:.8">${fmtTime(iv.start, true)} → ${fmtTime(iv.end)}${iv.n ? ` · ${iv.fromLog ? "" : "avg "}${Math.round(iv.sum / iv.n)} dBm` : ""}</span>`;
    });
    r.addEventListener("mouseleave", () => { tip.style.display = "none"; });
    svg.appendChild(r);
  }
  // events as ticks on the destination row
  const evg = svgEl("g", { class: "ev" });
  for (const e of events) {
    if (e.ts < t0 || e.ts > t1) continue;
    const ap = e.to_ap || e.from_ap; const i = rows.indexOf(ap); if (i < 0) continue;
    const color = e.kind === "roam" || e.kind === "switch" ? "var(--ink)" : e.kind === "disconnect" || e.kind === "reconnect" ? "var(--serious)" : e.kind === "reject" ? "var(--critical)" : null;
    if (!color) continue;
    const ln = svgEl("line", { x1: x(e.ts), x2: x(e.ts), y1: m.t + i * rowH + 2, y2: m.t + i * rowH + rowH - 2, stroke: color });
    ln.appendChild(svgEl("title")).textContent = `${fmtTime(e.ts)} ${e.kind}${e.detail ? ": " + e.detail : ""}`;
    evg.appendChild(ln);
  }
  svg.appendChild(evg);
  container.appendChild(svg); container.appendChild(tip);
}
