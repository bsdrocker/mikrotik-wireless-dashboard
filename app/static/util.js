// Small formatting + DOM helpers shared by the views.

export const h = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

export function fmtBytes(n) {
  if (n == null) return "–";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0; let v = n;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return `${v < 10 && i > 0 ? v.toFixed(1) : Math.round(v)} ${u[i]}`;
}

export function fmtBps(bps) {
  if (bps == null) return "–";
  if (bps >= 1e9) return `${(bps / 1e9).toFixed(1)} Gbps`;
  if (bps >= 1e6) return `${(bps / 1e6).toFixed(1)} Mbps`;
  if (bps >= 1e3) return `${Math.round(bps / 1e3)} kbps`;
  return `${bps} bps`;
}

export function fmtRate(mbps) {
  if (mbps == null) return "–";
  return mbps >= 1000 ? `${(mbps / 1000).toFixed(1)} Gbps` : `${Math.round(mbps)} Mbps`;
}

export function fmtDur(sec, short = false) {
  if (sec == null) return "–";
  sec = Math.max(0, Math.round(sec));
  const d = Math.floor(sec / 86400), hh = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  if (d) return short ? `${d}d ${hh}h` : `${d}d ${hh}h ${m}m`;
  if (hh) return short ? `${hh}h ${m}m` : `${hh}h ${m}m`;
  if (m) return short ? `${m}m` : `${m}m ${s}s`;
  return `${s}s`;
}

export function ago(ts, now = Date.now() / 1000) {
  if (!ts) return "never";
  const d = Math.max(0, now - ts);
  if (d < 5) return "just now";
  if (d < 60) return `${Math.round(d)}s ago`;
  if (d < 3600) return `${Math.round(d / 60)}m ago`;
  if (d < 86400) return `${Math.floor(d / 3600)}h ${Math.round((d % 3600) / 60)}m ago`;
  return `${Math.floor(d / 86400)}d ago`;
}

export function fmtTime(ts, withDate = false) {
  const d = new Date(ts * 1000);
  const t = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  if (!withDate) return t;
  const today = new Date(); const sameDay = d.toDateString() === today.toDateString();
  return sameDay ? t : `${d.toLocaleDateString([], { month: "short", day: "numeric" })} ${t}`;
}

export function fmtDate(ts) {
  const d = new Date(ts * 1000);
  return d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
}

export const qualityOf = (sig) => sig == null ? "unknown" : sig >= -60 ? "excellent" : sig >= -67 ? "good" : sig >= -74 ? "fair" : sig >= -80 ? "weak" : "poor";
export const qualityBars = { excellent: 5, good: 4, fair: 3, weak: 2, poor: 1, unknown: 0 };

export function signalHtml(sig, { label = true } = {}) {
  const q = qualityOf(sig);
  const n = qualityBars[q];
  const bars = [1, 2, 3, 4, 5].map((i) => `<i class="${i <= n ? "on" : ""}"></i>`).join("");
  return `<span class="sig q-${q}" title="${q}"><span class="sigbars">${bars}</span><span class="db num">${sig == null ? "–" : sig + " dBm"}</span>${label ? `<span class="ql">${q}</span>` : ""}</span>`;
}

export function bandHtml(b) { return b ? `<span class="band">${h(b)}</span>` : ""; }

// Stable categorical colour per AP: first-seen order, never re-assigned.
const SLOTS = ["--s1", "--s2", "--s3", "--s4", "--s5", "--s6", "--s7", "--s8"];
const apSlots = new Map();
export function apColor(id) {
  if (!id) return "var(--muted)";
  if (!apSlots.has(id)) apSlots.set(id, SLOTS[apSlots.size % SLOTS.length]);
  return `var(${apSlots.get(id)})`;
}
export function seedApColors(aps) { aps.forEach((a) => apColor(a.id)); }
export const apDot = (id) => `<span class="apdot" style="background:${apColor(id)}"></span>`;

export function el(id) { return document.getElementById(id); }

export function debounce(fn, ms) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }
