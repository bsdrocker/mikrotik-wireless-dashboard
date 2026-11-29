import { ago, apColor, apDot, bandHtml, debounce, el, fmtBps, fmtBytes, fmtDate, fmtDur, fmtRate, fmtTime, h, qualityOf, seedApColors, signalHtml } from "./util.js";
import { dwellChart, signalChart } from "./charts.js";

const state = {
  snap: null,
  view: "overview",
  known: new Map(),               // mac -> known client row (names for offline clients)
  clients: { q: "", ssid: "", ap: "", band: "", sort: "name", dir: 1 },
  journey: { mac: null, hours: 6, kinds: new Set(["roam", "conn", "infra", "auth"]), ap: "", data: null, all: [] },
  drawer: { mac: null, hours: 6, data: null, showLog: false },
};

// ---------------------------------------------------------------- helpers
const nameOf = (mac) => {
  const live = state.snap?.clients.find((c) => c.mac === mac);
  if (live?.name) return live.name;
  const k = state.known.get(mac);
  return k?.name || k?.hostname || mac;
};
const apName = (id) => state.snap?.aps.find((a) => a.id === id)?.name || id || "?";
const apNames = () => Object.fromEntries((state.snap?.aps || []).map((a) => [a.id, a.name]));
const sevIcon = { critical: "!", serious: "!", warning: "!", info: "i" };
const api = async (url) => { const r = await fetch(url); if (!r.ok) throw new Error(`${url}: ${r.status}`); return r.json(); };

async function loadKnown() {
  try { (await api("/api/clients")).forEach((k) => state.known.set(k.mac, k)); } catch { /* offline */ }
}

// ---------------------------------------------------------------- live feed
let lastSnapAt = 0;
function connect() {
  const es = new EventSource("/api/stream");
  es.addEventListener("snapshot", (e) => {
    state.snap = JSON.parse(e.data);
    lastSnapAt = Date.now();
    seedApColors(state.snap.aps);
    renderHeader();
    render();
  });
  es.onerror = () => { setLive("down", "stream disconnected · retrying"); };
}
function setLive(cls, text) { const l = el("live"); l.className = `live ${cls}`; el("live-text").textContent = text; }
function renderHeader() {
  const s = state.snap.status;
  el("ctrl-name").textContent = state.snap.controller ? `· ${state.snap.controller}${s.mock ? " (mock)" : ""}` : "";
  if (!s.ok) setLive("down", `controller unreachable · ${h(s.error || "")}`);
  else if (s.warnings && s.warnings.length) setLive("stale", `live · ${state.snap.clients.length} clients · ${h(s.warnings[0])}`);
  else setLive("", `live · ${state.snap.clients.length} clients · updated ${ago(state.snap.ts)}`);
}
setInterval(() => {
  if (!state.snap) return;
  if (Date.now() - lastSnapAt > state.snap.status.poll_interval * 1000 * 4) setLive("stale", `stale · last update ${ago(state.snap.ts)}`);
  else if (state.snap.status.ok && !(state.snap.status.warnings || []).length) el("live-text").textContent = `live · ${state.snap.clients.length} clients · updated ${ago(state.snap.ts)}`;
}, 2000);

// ---------------------------------------------------------------- routing
function setView(v, push = true) {
  state.view = v;
  if (state.drawer.mac && v !== "clients") closeDrawer();
  document.querySelectorAll("nav.tabs button").forEach((b) => b.classList.toggle("active", b.dataset.view === v));
  document.querySelectorAll("section.view").forEach((s) => s.classList.toggle("active", s.id === `view-${v}`));
  if (push) history.replaceState(null, "", `#${v}${v === "journey" && state.journey.mac ? "/" + state.journey.mac : ""}`);
  render();
}
document.querySelectorAll("nav.tabs button").forEach((b) => b.addEventListener("click", () => setView(b.dataset.view)));
function routeFromHash() {
  const [v, mac] = location.hash.replace("#", "").split("/");
  if (v === "journey" && mac) state.journey.mac = mac.toUpperCase();
  setView(["overview", "clients", "journey"].includes(v) ? v : "overview", false);
}

// theme toggle: auto -> dark -> light
const themeBtn = el("theme");
function applyTheme() {
  const t = localStorage.getItem("theme") || "auto";
  if (t === "auto") document.documentElement.removeAttribute("data-theme"); else document.documentElement.dataset.theme = t;
  themeBtn.textContent = t === "auto" ? "◐" : t === "dark" ? "●" : "○";
  themeBtn.title = `Theme: ${t}`;
}
themeBtn.addEventListener("click", () => {
  const t = localStorage.getItem("theme") || "auto";
  localStorage.setItem("theme", t === "auto" ? "dark" : t === "dark" ? "light" : "auto");
  applyTheme();
});
applyTheme();

function render() {
  if (!state.snap) return;
  if (state.view === "overview") renderOverview();
  else if (state.view === "clients") renderClients();
  else renderJourney();
  if (state.drawer.mac) refreshDrawer();
}

// ---------------------------------------------------------------- overview
function renderOverview() {
  const s = state.snap;
  const apsOnline = s.aps.filter((a) => a.online).length;
  const radios = s.interfaces.filter((i) => !i.master && !i.disabled);
  const radiosUp = radios.filter((i) => i.running).length;
  const weak = s.clients.filter((c) => c.signal != null && c.signal <= s.status.thresholds.weak).length;
  const sev = (k) => s.issues.filter((i) => i.severity === k).length;
  const issuesTone = sev("critical") ? "critical" : sev("serious") ? "serious" : sev("warning") ? "warning" : "good";
  const bands = {};
  s.clients.forEach((c) => { bands[c.band || "?"] = (bands[c.band || "?"] || 0) + 1; });

  const tiles = `
    <div class="tiles">
      <div class="card tile"><div class="label">Access points</div><div class="value num">${apsOnline}<small>/ ${s.aps.length} online</small></div><div class="sub">${s.aps.filter((a) => a.is_controller).map((a) => a.name).join(", ") || "–"} is CAPsMAN</div></div>
      <div class="card tile"><div class="label">Radios</div><div class="value num">${radiosUp}<small>/ ${radios.length} running</small></div><div class="sub">${s.interfaces.filter((i) => i.running).length} SSID interfaces up</div></div>
      <div class="card tile"><div class="label">Clients</div><div class="value num">${s.clients.length}</div><div class="sub">${Object.entries(bands).map(([b, n]) => `${n} on ${b}`).join(" · ") || "none"}</div></div>
      <div class="card tile"><div class="label">SSIDs</div><div class="value num">${s.ssids.length}</div><div class="sub">${s.ssids.map((x) => h(x.name)).join(" · ")}</div></div>
      <div class="card tile"><div class="label">Issues <span class="badge ${issuesTone}"><span class="sw"></span>${s.issues.length ? issuesTone : "healthy"}</span></div><div class="value num">${s.issues.length}</div><div class="sub">${weak} weak-signal client${weak === 1 ? "" : "s"}</div></div>
    </div>`;

  const issues = s.issues.length ? `
    <div class="card" style="margin-bottom:16px"><div class="card-h"><h2>Issues</h2><span class="muted small">${s.issues.length} open</span></div>
      ${s.issues.map((i) => `<div class="issue ${i.mac ? "clickable" : ""}" ${i.mac ? `data-mac="${h(i.mac)}"` : ""}>
        <span class="sev ${i.severity}" title="${i.severity}">${sevIcon[i.severity]}</span>
        <div><div class="t">${h(i.title)} <span class="muted small">· ${i.severity}</span></div><div class="d">${h(i.detail)}</div></div>
      </div>`).join("")}
    </div>` : "";

  const apCards = s.aps.map((a) => {
    const ifs = s.interfaces.filter((i) => i.ap === a.id);
    const masters = ifs.filter((i) => !i.master);
    const rows = masters.map((mst) => {
      const slaves = ifs.filter((i) => i.master === mst.name);
      const group = [mst, ...slaves];
      const clients = s.clients.filter((c) => group.some((g) => g.name === c.iface));
      const ssids = group.filter((g) => g.ssid).map((g) => `<span class="ssidn" title="${h(g.name)}">${h(g.ssid)}</span>${g.running ? "" : ` <span class="badge critical"><span class="sw"></span>down</span>`}`).join(" <span class='muted'>·</span> ");
      const st = mst.disabled ? "disabled" : mst.running ? "" : "down";
      return `<div class="radio-row">
        <div>${bandHtml(mst.band || "?")}</div>
        <div><div>${ssids || `<span class="muted">${h(mst.name)}</span>`}</div><div class="chan mono">${h(mst.channel || mst.name)}${mst.tx_power ? ` · ${h(mst.tx_power)} dBm` : ""}</div></div>
        <div class="dots" title="${clients.length} clients">${clients.map((c) => `<i class="q-${qualityOf(c.signal)}" title="${h(c.name || c.mac)} ${c.signal} dBm"></i>`).join("")}</div>
        <div style="display:flex;align-items:center;gap:8px"><span class="num ink2 small">${clients.length}</span><span class="st ${st}" title="${mst.state}"></span></div>
      </div>`;
    }).join("");
    const tone = !a.online ? "critical" : "good";
    return `<div class="card ap ${a.online ? "" : "offline"}">
      <div class="card-h">
        <div style="flex:1"><div class="title">${apDot(a.id)}${h(a.name)}${a.is_controller ? ' <span class="badge">CAPsMAN</span>' : ""}</div>
          <div class="meta">${[a.board, a.version, a.address || a.transport].filter(Boolean).map(h).join(" · ")}${a.base_mac ? ` · <span class="mono">${h(a.base_mac)}</span>` : ""}</div></div>
        <span class="badge ${tone}"><span class="sw"></span>${a.online ? (a.is_controller ? "controller" : "online") : h(a.state === "missing" ? "missing" : `offline · ${a.state}`)}</span>
      </div>
      <div class="kpi">
        <div><b class="num">${a.clients}</b><span>clients</span></div>
        ${Object.entries(a.bands || {}).map(([b, n]) => `<div><b class="num">${n}</b><span>${h(b)}</span></div>`).join("")}
        <div><b class="num">${masters.length}</b><span>radios</span></div>
        ${a.uptime ? `<div><b>${fmtDur(a.uptime, true)}</b><span>uptime</span></div>` : ""}
        ${a.connected_time ? `<div><b>${fmtDur(a.connected_time, true)}</b><span>on CAPsMAN</span></div>` : ""}
        ${a.last_seen && !a.online ? `<div><b>${ago(a.last_seen)}</b><span>last seen</span></div>` : ""}
      </div>
      ${rows || '<div class="empty small">no radios reported</div>'}
    </div>`;
  }).join("");

  const ssidTable = `<div class="card"><div class="card-h"><h2>SSIDs</h2></div>
    <table><thead><tr><th>SSID</th><th>Access points</th><th class="right">Radios</th><th class="right">Clients</th><th>By band</th></tr></thead><tbody>
    ${s.ssids.map((x) => `<tr>
      <td class="cname">${h(x.name)}</td>
      <td>${x.aps.map((a) => `<span class="nowrap">${apDot(a)}${h(apName(a))}</span>`).join(" &nbsp; ")}</td>
      <td class="right num">${x.running}<span class="muted">/${x.interfaces}</span></td>
      <td class="right num"><b>${x.clients}</b></td>
      <td class="small ink2">${Object.entries(x.bands).map(([b, n]) => `${n} × ${h(b)}`).join(" · ") || "–"}</td>
    </tr>`).join("") || '<tr><td colspan="5" class="empty">No SSIDs found</td></tr>'}
    </tbody></table></div>`;

  const recent = `<div class="card"><div class="card-h"><h2>Recent activity</h2><span class="spacer"></span><a href="#journey" data-view="journey" class="small">All activity →</a></div>
    <ul class="timeline">${s.events.filter((e) => e.kind !== "log-other").slice(0, 10).map(eventLi).join("") || '<li class="empty">Nothing yet</li>'}</ul></div>`;

  el("view-overview").innerHTML = tiles + issues + `<div class="grid-aps">${apCards}</div>` + `<div class="grid-2">${ssidTable}${recent}</div>`;
  el("view-overview").querySelectorAll(".issue[data-mac]").forEach((n) => n.addEventListener("click", () => openDrawer(n.dataset.mac)));
  el("view-overview").querySelector('a[data-view="journey"]')?.addEventListener("click", (e) => { e.preventDefault(); state.journey.mac = null; setView("journey"); });
  bindTimeline(el("view-overview"));
}

// ---------------------------------------------------------------- clients
function renderClients() {
  const root = el("view-clients");
  const s = state.snap;
  if (!root.dataset.ready) {
    root.innerHTML = `
      <div class="filters">
        <input id="cf-q" placeholder="Search name, MAC, IP…" autocomplete="off">
        <select id="cf-ssid"><option value="">All SSIDs</option></select>
        <select id="cf-ap"><option value="">All APs</option></select>
        <div class="seg" id="cf-band"><button data-v="" class="active">All bands</button><button data-v="2.4 GHz">2.4 GHz</button><button data-v="5 GHz">5 GHz</button><button data-v="6 GHz">6 GHz</button></div>
        <span class="spacer"></span><span class="muted small" id="cf-count"></span>
      </div>
      <div class="card"><table id="ctable"><thead><tr>
        <th class="sortable" data-k="name">Client</th><th class="sortable" data-k="ssid">SSID</th><th class="sortable" data-k="ap">AP · radio</th>
        <th class="sortable" data-k="band">Band</th><th class="sortable" data-k="signal">Signal</th><th class="sortable right" data-k="tx_rate">Rate ↓ / ↑</th>
        <th class="sortable right" data-k="uptime">Connected</th><th class="sortable right" data-k="bytes">Traffic ↓ / ↑</th></tr></thead><tbody></tbody></table></div>`;
    root.dataset.ready = "1";
    el("cf-q").addEventListener("input", debounce((e) => { state.clients.q = e.target.value.toLowerCase(); renderClients(); }, 120));
    el("cf-ssid").addEventListener("change", (e) => { state.clients.ssid = e.target.value; renderClients(); });
    el("cf-ap").addEventListener("change", (e) => { state.clients.ap = e.target.value; renderClients(); });
    el("cf-band").querySelectorAll("button").forEach((b) => b.addEventListener("click", () => {
      state.clients.band = b.dataset.v; el("cf-band").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b)); renderClients();
    }));
    root.querySelectorAll("th.sortable").forEach((th) => th.addEventListener("click", () => {
      const k = th.dataset.k;
      if (state.clients.sort === k) state.clients.dir *= -1; else { state.clients.sort = k; state.clients.dir = k === "signal" || k === "tx_rate" || k === "uptime" || k === "bytes" ? -1 : 1; }
      renderClients();
    }));
  }
  // keep selects populated
  const fill = (sel, values, cur) => {
    const keep = sel.value;
    sel.innerHTML = `<option value="">${sel.id === "cf-ssid" ? "All SSIDs" : "All APs"}</option>` + values.map((v) => `<option value="${h(v.id)}">${h(v.name)}</option>`).join("");
    sel.value = values.some((v) => v.id === keep) ? keep : "";
    if (sel.value !== cur) sel.value = cur;
  };
  fill(el("cf-ssid"), s.ssids.map((x) => ({ id: x.name, name: x.name })), state.clients.ssid);
  fill(el("cf-ap"), s.aps.map((a) => ({ id: a.id, name: a.name })), state.clients.ap);

  const f = state.clients;
  let rows = s.clients.filter((c) =>
    (!f.q || `${c.name} ${c.mac} ${c.ip} ${c.hostname}`.toLowerCase().includes(f.q)) &&
    (!f.ssid || c.ssid === f.ssid) && (!f.ap || c.ap === f.ap) && (!f.band || c.band === f.band));
  const key = (c) => f.sort === "bytes" ? c.bytes_tx + c.bytes_rx : f.sort === "name" ? (c.name || "~" + c.mac).toLowerCase() : f.sort === "ap" ? `${apName(c.ap)} ${c.iface}` : c[f.sort];
  rows.sort((a, b) => { const x = key(a), y = key(b); return (x == null ? 1 : y == null ? -1 : x < y ? -1 : x > y ? 1 : 0) * f.dir; });
  root.querySelectorAll("th.sortable").forEach((th) => { th.querySelector(".arrow")?.remove(); if (th.dataset.k === f.sort) th.insertAdjacentHTML("beforeend", `<span class="arrow">${f.dir > 0 ? "▲" : "▼"}</span>`); });
  el("cf-count").textContent = `${rows.length} of ${s.clients.length} clients`;
  el("ctable").querySelector("tbody").innerHTML = rows.map((c) => `
    <tr class="clickable ${state.drawer.mac === c.mac ? "selected" : ""}" data-mac="${h(c.mac)}">
      <td><div class="cname">${h(c.name || c.hostname || c.mac)}</div><div class="cmac mono">${h(c.mac)}${c.ip ? ` · ${h(c.ip)}` : ""}</div></td>
      <td>${h(c.ssid)}</td>
      <td><div class="nowrap">${apDot(c.ap)}${h(apName(c.ap))}</div><div class="cmac mono">${h(c.iface)}</div></td>
      <td class="nowrap">${bandHtml(c.band)}${c.proto ? ` <span class="muted small">${h(c.proto)}</span>` : ""}</td>
      <td>${signalHtml(c.signal)}</td>
      <td class="right num nowrap">${fmtRate(c.tx_rate)} <span class="muted">/</span> ${fmtRate(c.rx_rate)}</td>
      <td class="right num">${fmtDur(c.uptime, true)}</td>
      <td class="right num nowrap">${fmtBytes(c.bytes_tx)} <span class="muted">/</span> ${fmtBytes(c.bytes_rx)}<div class="cmac">${fmtBps(c.tx_bps)} <span class="muted">/</span> ${fmtBps(c.rx_bps)} now</div></td>
    </tr>`).join("") || `<tr><td colspan="8" class="empty">No clients match</td></tr>`;
  el("ctable").querySelectorAll("tr[data-mac]").forEach((tr) => tr.addEventListener("click", () => openDrawer(tr.dataset.mac)));
}

// ---------------------------------------------------------------- events -> timeline items
function describe(e) {
  const n = e.mac ? `<span class="link" data-mac="${h(e.mac)}">${h(nameOf(e.mac))}</span>` : "";
  const sig = (v) => (v == null ? "" : `${v} dBm`);
  const delta = e.prev_signal != null && e.signal != null ? `<span class="sig-delta">${sig(e.prev_signal)} → ${sig(e.signal)}</span>` : e.signal != null ? `<span class="sig-delta">${sig(e.signal)}</span>` : "";
  const ifs = e.from_iface || e.to_iface ? `<span class="mono muted">${h(e.from_iface || "")}${e.from_iface && e.to_iface ? " → " : ""}${h(e.to_iface || "")}</span>` : "";
  switch (e.kind) {
    case "roam": return { ic: "roam", sym: "⇄", title: `${n} roamed ${apDot(e.from_ap)}${h(apName(e.from_ap))} → ${apDot(e.to_ap)}${h(apName(e.to_ap))}`, detail: [ifs, e.band ? h(e.band) : "", e.detail ? h(e.detail) : ""].filter(Boolean).join(" · "), extra: delta };
    case "switch": return { ic: "roam", sym: "⇅", title: `${n} switched radio on ${apDot(e.to_ap)}${h(apName(e.to_ap))}`, detail: [ifs, e.band ? `now ${h(e.band)}` : "", e.detail ? h(e.detail) : ""].filter(Boolean).join(" · "), extra: delta };
    case "connect": return { ic: "connect", sym: "+", title: `${n} connected to ${apDot(e.to_ap)}${h(apName(e.to_ap))}`, detail: [h(e.ssid || ""), h(e.band || ""), `<span class="mono muted">${h(e.to_iface || "")}</span>`].filter(Boolean).join(" · "), extra: delta };
    case "disconnect": { const steer = (e.detail || "").includes("steering"); return { ic: steer ? "warning" : "disconnect", sym: steer ? "⤳" : "–", title: `${n} ${steer ? "kicked by steering from" : "disconnected from"} ${apDot(e.from_ap)}${h(apName(e.from_ap))}`, detail: [e.detail ? h(e.detail) : "no reason logged", `<span class="mono muted">${h(e.from_iface || "")}</span>`].join(" · "), extra: e.prev_signal != null ? `<span class="sig-delta">last ${sig(e.prev_signal)}</span>` : "" }; }
    case "reconnect": return { ic: "reconnect", sym: "↻", title: `${n} reconnected on ${apDot(e.to_ap)}${h(apName(e.to_ap))}`, detail: [`session restarted between polls`, e.detail ? h(e.detail) : ""].filter(Boolean).join(" · "), extra: delta };
    case "reject": case "log-reject": return { ic: "reject", sym: "✕", title: `${n} rejected on ${apDot(e.to_ap)}${h(apName(e.to_ap))} <span class="mono muted">${h(e.to_iface || "")}</span>`, detail: h(e.detail || ""), extra: "" };
    case "log-other": return { ic: "", sym: "·", title: `router log`, detail: h(e.detail || ""), extra: "", dim: true };
    case "ap-down": return { ic: "critical", sym: "!", title: `${apDot(e.to_ap)}${h(apName(e.to_ap))} went offline`, detail: h(e.detail || ""), extra: "" };
    case "ap-up": return { ic: "connect", sym: "✓", title: `${apDot(e.to_ap)}${h(apName(e.to_ap))} back online`, detail: h(e.detail || ""), extra: "" };
    case "iface-down": return { ic: "warning", sym: "!", title: `${h(e.to_iface)} stopped on ${apDot(e.to_ap)}${h(apName(e.to_ap))}`, detail: h(e.detail || ""), extra: "" };
    case "iface-up": return { ic: "connect", sym: "✓", title: `${h(e.to_iface)} running on ${apDot(e.to_ap)}${h(apName(e.to_ap))}`, detail: h(e.detail || ""), extra: "" };
    default: return { ic: "", sym: "·", title: h(e.kind), detail: h(e.detail || ""), extra: "" };
  }
}
function eventLi(e) {
  const d = describe(e);
  return `<li class="${d.dim ? "dim" : ""}"><div class="when"><b>${fmtTime(e.ts)}</b>${fmtDate(e.ts)} · ${ago(e.ts)}</div><div class="ic ${d.ic}">${d.sym}</div>
    <div class="what"><b>${d.title}</b> ${d.extra}<div class="d">${d.detail}</div></div></li>`;
}
function bindTimeline(root) {
  root.querySelectorAll(".timeline .link[data-mac]").forEach((n) => n.addEventListener("click", (e) => { e.stopPropagation(); openDrawer(n.dataset.mac); }));
}

// ---------------------------------------------------------------- client panel (drawer + journey)
function clientFacts(c, known) {
  const online = !!state.snap.clients.find((x) => x.mac === c.mac);
  return `<div class="kv">
    <div><span>Status</span><b>${online ? `<span class="badge good"><span class="sw"></span>online</span>` : `<span class="badge"><span class="sw"></span>offline · ${ago(known?.last_seen)}</span>`}</b></div>
    <div><span>Access point</span><b>${apDot(c.ap || known?.last_ap)}${h(apName(c.ap || known?.last_ap))}</b></div>
    <div><span>Radio</span><b class="mono">${h(c.iface || known?.last_iface || "–")}</b></div>
    <div><span>SSID · band</span><b>${h(c.ssid || known?.last_ssid || "–")} ${bandHtml(c.band || known?.last_band)}</b></div>
    <div><span>Signal</span><b>${online ? signalHtml(c.signal) : `last ${known?.last_signal ?? "–"} dBm`}</b></div>
    ${online ? `<div><span>Rate ↓ / ↑</span><b class="num">${fmtRate(c.tx_rate)} / ${fmtRate(c.rx_rate)}</b></div>
    <div><span>Connected</span><b>${fmtDur(c.uptime)}</b></div>
    <div><span>Traffic ↓ / ↑</span><b class="num">${fmtBytes(c.bytes_tx)} / ${fmtBytes(c.bytes_rx)}</b></div>
    <div><span>Live ↓ / ↑</span><b class="num">${fmtBps(c.tx_bps)} / ${fmtBps(c.rx_bps)}</b></div>` : ""}
    <div><span>IP</span><b class="mono">${h(c.ip || known?.ip || "–")}</b></div>
    <div><span>Hostname</span><b>${h(c.hostname || known?.hostname || "–")}</b></div>
    ${c.auth_type ? `<div><span>Auth</span><b>${h(c.auth_type)}${c.mfp ? " · MFP" : ""}${c.proto ? ` · 802.11${h(c.proto)}` : ""}</b></div>` : ""}
    ${c.vlan ? `<div><span>VLAN</span><b>${h(c.vlan)}</b></div>` : ""}
  </div>`;
}

const MAX_HOPS = 24;
function pathHtml(events, hours) {
  let roams = events.filter((e) => ["roam", "switch", "connect", "disconnect", "reconnect"].includes(e.kind)).sort((a, b) => a.ts - b.ts);
  if (!roams.length) return `<div class="path"><span class="muted small">No roams or reconnects in the last ${hours}h.</span></div>`;
  const parts = [];
  if (roams.length > MAX_HOPS) {
    parts.push(`<span class="muted small" style="margin-right:6px">${roams.length - MAX_HOPS} earlier hops hidden ·</span>`);
    roams = roams.slice(-MAX_HOPS);
  }
  let curAp = roams[0].from_ap || roams[0].to_ap;
  let since = null;
  parts.push(`<span class="hop">${apDot(curAp)}<b>${h(apName(curAp))}</b><span>before ${fmtTime(roams[0].ts)}</span></span>`);
  for (const e of roams) {
    if (e.kind === "disconnect") { parts.push(`<span class="arr bad">✕<small>${fmtTime(e.ts)}</small></span><span class="hop"><b class="muted">offline</b><span>${h(e.detail || "")}</span></span>`); curAp = null; continue; }
    const to = e.to_ap;
    const bad = e.kind === "reconnect" || (e.detail || "").includes("lost");
    parts.push(`<span class="arr ${bad ? "bad" : ""}">${e.kind === "switch" ? "⇅" : "→"}<small>${fmtTime(e.ts)}${e.prev_signal != null ? ` · ${e.prev_signal} dBm` : ""}</small></span>`);
    parts.push(`<span class="hop">${apDot(to)}<b>${h(apName(to))}</b><span>${h(e.band || "")}${e.signal != null ? ` · ${e.signal} dBm` : ""}</span></span>`);
    curAp = to; since = e.ts;
  }
  return `<div class="path">${parts.join("")}</div>`;
}

function renderClientPanel(root, mac, data, hours, { showLog, onHours, onLog }) {
  const c = data.client; const known = data.known;
  const now = state.snap.ts; const t0 = now - hours * 3600;
  const evs = data.events.filter((e) => showLog || e.kind !== "log-other");
  const roamCount = data.events.filter((e) => e.kind === "roam" || e.kind === "switch").length;
  const steerCount = data.events.filter((e) => e.kind === "disconnect" && (e.detail || "").includes("steering")).length;
  const dropCount = data.events.filter((e) => e.kind === "disconnect" || e.kind === "reconnect").length - steerCount;
  root.innerHTML = `
    ${clientFacts(c, known)}
    <div class="sub-h">Journey · last ${hours}h
      <span class="pill">${roamCount} roam${roamCount === 1 ? "" : "s"}</span><span class="pill ${steerCount >= 3 ? "hot" : ""}">${steerCount} steering kick${steerCount === 1 ? "" : "s"}</span><span class="pill ${dropCount >= 3 ? "hot" : ""}">${dropCount} drop${dropCount === 1 ? "" : "s"}</span>
      <span class="spacer"></span>
      <div class="seg" id="pnl-hours">${[1, 6, 24, 168].map((hh) => `<button data-h="${hh}" class="${hh === hours ? "active" : ""}">${hh === 168 ? "7d" : hh + "h"}</button>`).join("")}</div>
    </div>
    ${pathHtml(data.events, hours)}
    <div class="sub-h">Time on each AP</div><div id="pnl-dwell"></div>
    <div class="sub-h">Signal strength <span class="muted" style="text-transform:none;letter-spacing:0;font-weight:400">· dBm, coloured by AP</span></div><div id="pnl-signal"></div>
    <div class="legend" id="pnl-legend"></div>
    <div class="sub-h">Events <span class="spacer"></span><label class="chk"><input type="checkbox" id="pnl-log" ${showLog ? "checked" : ""}> show unparsed log lines</label></div>
    <ul class="timeline">${evs.map(eventLi).join("") || '<li class="empty">No events in this window</li>'}</ul>`;
  const apsUsed = [...new Set([...data.samples.map((s) => s.ap), ...data.events.flatMap((e) => [e.from_ap, e.to_ap])].filter(Boolean))];
  el("pnl-legend").innerHTML = apsUsed.map((a) => `<span>${apDot(a)}${h(apName(a))}</span>`).join("");
  const gap = Math.max(60, (state.snap.status.poll_interval || 5) * 6);
  dwellChart(el("pnl-dwell"), data.samples, data.events, { t0, t1: now, gap, apNames: apNames(), apOrder: apsUsed, nowTs: c.iface ? now : null });
  signalChart(el("pnl-signal"), data.samples, { t0, t1: now, gap, weak: state.snap.status.thresholds.weak, apNames: apNames(), events: data.events });
  el("pnl-hours").querySelectorAll("button").forEach((b) => b.addEventListener("click", () => onHours(+b.dataset.h)));
  el("pnl-log").addEventListener("change", (e) => onLog(e.target.checked));
  bindTimeline(root);
}

// ---------------------------------------------------------------- drawer
const drawer = el("drawer"), scrim = el("scrim");
scrim.addEventListener("click", closeDrawer);
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrawer(); });
function closeDrawer() { state.drawer.mac = null; drawer.classList.remove("open"); scrim.classList.remove("open"); if (state.view === "clients") renderClients(); }
async function openDrawer(mac) {
  state.drawer.mac = mac; state.drawer.data = null;
  drawer.innerHTML = `<div class="card-h"><h2>${h(nameOf(mac))}</h2><span class="mono muted small">${h(mac)}</span><span class="spacer"></span>
    <button class="icon-btn" id="dr-journey" title="Open in Journey">⇄</button><button class="icon-btn" id="dr-close" title="Close">✕</button></div><div id="dr-body"><div class="empty">Loading…</div></div>`;
  drawer.classList.add("open"); scrim.classList.add("open");
  el("dr-close").addEventListener("click", closeDrawer);
  el("dr-journey").addEventListener("click", () => { state.journey.mac = mac; closeDrawer(); setView("journey"); });
  if (state.view === "clients") renderClients();
  await refreshDrawer(true);
}
let drawerBusy = false;
async function refreshDrawer(force = false) {
  const mac = state.drawer.mac; if (!mac || drawerBusy) return;
  drawerBusy = true;
  try {
    const data = await api(`/api/clients/${mac}?hours=${state.drawer.hours}`);
    if (state.drawer.mac !== mac) return;
    state.drawer.data = data;
    drawer.querySelector("h2").textContent = data.client.name || data.client.hostname || mac;
    renderClientPanel(el("dr-body"), mac, data, state.drawer.hours, {
      showLog: state.drawer.showLog,
      onHours: (hh) => { state.drawer.hours = hh; refreshDrawer(true); },
      onLog: (v) => { state.drawer.showLog = v; renderClientPanel(el("dr-body"), mac, data, state.drawer.hours, { showLog: v, onHours: (hh) => { state.drawer.hours = hh; refreshDrawer(true); }, onLog: (x) => { state.drawer.showLog = x; refreshDrawer(true); } }); },
    });
  } catch (e) {
    if (force) el("dr-body").innerHTML = `<div class="empty">${h(e.message)}</div>`;
  } finally { drawerBusy = false; }
}

// ---------------------------------------------------------------- journey
function renderJourney() {
  const root = el("view-journey");
  const s = state.snap;
  if (!root.dataset.ready) {
    root.innerHTML = `<div class="journey">
      <div class="card"><div class="card-h"><h2>Clients</h2><span class="spacer"></span><input id="jq" placeholder="filter…" style="width:110px;height:26px;padding:2px 8px;border:1px solid var(--border-strong);border-radius:6px;background:var(--surface)"></div>
        <div class="clist" id="jlist"></div></div>
      <div class="stack" id="jmain"></div></div>`;
    root.dataset.ready = "1";
    el("jq").addEventListener("input", debounce(() => renderJourneyList(), 100));
  }
  renderJourneyList();
  if (state.journey.mac) renderJourneyClient(); else renderJourneyAll();
}

function renderJourneyList() {
  const s = state.snap; const q = (el("jq").value || "").toLowerCase();
  const since = s.ts - 3600;
  const recent = {};
  s.events.forEach((e) => { if (e.mac && e.ts >= since && (e.kind === "roam" || e.kind === "switch")) recent[e.mac] = (recent[e.mac] || 0) + 1; });
  const flapping = new Set(s.issues.filter((i) => i.kind === "flapping").map((i) => i.mac));
  const online = new Set(s.clients.map((c) => c.mac));
  const all = new Map();
  s.clients.forEach((c) => all.set(c.mac, { mac: c.mac, name: c.name || c.hostname || c.mac, ap: c.ap, signal: c.signal, online: true, last: s.ts }));
  state.known.forEach((k) => { if (!all.has(k.mac)) all.set(k.mac, { mac: k.mac, name: k.name || k.hostname || k.mac, ap: k.last_ap, signal: k.last_signal, online: false, last: k.last_seen }); });
  const rows = [...all.values()].filter((c) => !q || `${c.name} ${c.mac}`.toLowerCase().includes(q))
    .sort((a, b) => (b.online - a.online) || ((recent[b.mac] || 0) - (recent[a.mac] || 0)) || a.name.localeCompare(b.name));
  el("jlist").innerHTML = `<div class="row ${!state.journey.mac ? "selected" : ""}" data-mac=""><span class="online-dot" style="background:var(--accent)"></span><div class="n"><b>All activity</b><span>${s.events.length} recent events</span></div></div>` +
    rows.map((c) => `<div class="row ${state.journey.mac === c.mac ? "selected" : ""}" data-mac="${h(c.mac)}">
      <span class="online-dot ${c.online ? "" : "off"}"></span>
      <div class="n"><b>${h(c.name)}</b><span>${c.online ? `${apDot(c.ap)}${h(apName(c.ap))} · ${c.signal} dBm` : `offline · ${ago(c.last)}`}</span></div>
      <div class="cnt">${flapping.has(c.mac) ? '<span class="pill hot">flapping</span>' : ""}${recent[c.mac] ? `<span class="pill" title="roams in the last hour">${recent[c.mac]} ⇄</span>` : ""}</div>
    </div>`).join("");
  el("jlist").querySelectorAll(".row").forEach((r) => r.addEventListener("click", () => {
    state.journey.mac = r.dataset.mac || null; state.journey.data = null;
    history.replaceState(null, "", `#journey${state.journey.mac ? "/" + state.journey.mac : ""}`);
    renderJourney();
  }));
}

let journeyBusy = false;
async function renderJourneyClient() {
  const mac = state.journey.mac; const main = el("jmain");
  if (!main.dataset.mac || main.dataset.mac !== mac) {
    main.dataset.mac = mac;
    main.innerHTML = `<div class="card"><div class="card-h"><h2 style="text-transform:none;letter-spacing:0;font-size:16px;color:var(--ink)">${h(nameOf(mac))}</h2><span class="mono muted small">${h(mac)}</span></div><div id="jbody"><div class="empty">Loading…</div></div></div>`;
  }
  if (journeyBusy) return; journeyBusy = true;
  try {
    const data = await api(`/api/clients/${mac}?hours=${state.journey.hours}`);
    if (state.journey.mac !== mac) return;
    state.journey.data = data;
    main.querySelector("h2").textContent = data.client.name || data.client.hostname || mac;
    const rerender = () => renderClientPanel(el("jbody"), mac, data, state.journey.hours, {
      showLog: state.journey.showLog,
      onHours: (hh) => { state.journey.hours = hh; journeyBusy = false; renderJourneyClient(); },
      onLog: (v) => { state.journey.showLog = v; rerender(); },
    });
    rerender();
  } catch (e) { el("jbody").innerHTML = `<div class="empty">${h(e.message)}</div>`; }
  finally { journeyBusy = false; }
}

const KIND_GROUPS = { roam: ["roam", "switch"], conn: ["connect", "disconnect", "reconnect"], infra: ["ap-down", "ap-up", "iface-down", "iface-up"], auth: ["reject"], log: ["log-other"] };
let allBusy = false;
async function renderJourneyAll() {
  const main = el("jmain"); const s = state.snap;
  if (main.dataset.mac !== "__all") {
    main.dataset.mac = "__all";
    main.innerHTML = `<div class="card"><div class="card-h"><h2>Activity</h2>
        <div class="seg" id="ja-hours">${[1, 6, 24, 168].map((hh) => `<button data-h="${hh}" class="${hh === state.journey.hours ? "active" : ""}">${hh === 168 ? "7d" : hh + "h"}</button>`).join("")}</div>
        <select id="ja-ap" style="height:28px;border:1px solid var(--border-strong);border-radius:6px;background:var(--surface);padding:0 6px"><option value="">All APs</option></select>
        <span class="spacer"></span>
        ${Object.entries({ roam: "Roams", conn: "Connect / drop", infra: "AP & radio", auth: "Auth failures", log: "Router log" }).map(([k, l]) => `<label class="chk"><input type="checkbox" data-k="${k}" ${state.journey.kinds.has(k) ? "checked" : ""}> ${l}</label>`).join("")}
      </div>
      <div class="card-b" id="ja-summary"></div>
      <ul class="timeline" id="ja-list"></ul></div>`;
    el("ja-hours").querySelectorAll("button").forEach((b) => b.addEventListener("click", () => { state.journey.hours = +b.dataset.h; el("ja-hours").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b)); renderJourneyAll(); }));
    el("ja-ap").addEventListener("change", (e) => { state.journey.ap = e.target.value; renderJourneyAll(); });
    main.querySelectorAll('input[data-k]').forEach((cb) => cb.addEventListener("change", () => { cb.checked ? state.journey.kinds.add(cb.dataset.k) : state.journey.kinds.delete(cb.dataset.k); renderJourneyAll(); }));
  }
  const sel = el("ja-ap"); const keep = state.journey.ap;
  sel.innerHTML = `<option value="">All APs</option>` + s.aps.map((a) => `<option value="${h(a.id)}" ${a.id === keep ? "selected" : ""}>${h(a.name)}</option>`).join("");
  if (allBusy) return; allBusy = true;
  try {
    const kinds = [...state.journey.kinds].flatMap((k) => KIND_GROUPS[k]);
    const qs = new URLSearchParams({ hours: state.journey.hours, limit: 400, kind: kinds.join(",") });
    if (state.journey.ap) qs.set("ap", state.journey.ap);
    const evs = kinds.length ? await api(`/api/events?${qs}`) : [];
    state.journey.all = evs;
    // summary: roams per AP pair + busiest roamers
    const pairs = {}; const per = {};
    evs.filter((e) => e.kind === "roam").forEach((e) => { const k = `${e.from_ap}→${e.to_ap}`; pairs[k] = (pairs[k] || 0) + 1; per[e.mac] = (per[e.mac] || 0) + 1; });
    const topPairs = Object.entries(pairs).sort((a, b) => b[1] - a[1]).slice(0, 6);
    const topMacs = Object.entries(per).sort((a, b) => b[1] - a[1]).slice(0, 5);
    const drops = evs.filter((e) => e.kind === "disconnect" || e.kind === "reconnect").length;
    const rejects = evs.filter((e) => e.kind === "reject").length;
    el("ja-summary").innerHTML = `<div class="grid-2">
      <div><div class="small muted" style="margin-bottom:6px">Roams by path · last ${state.journey.hours}h</div>
        ${topPairs.map(([k, n]) => { const [f, t] = k.split("→"); return `<div class="nowrap" style="display:flex;gap:8px;align-items:center;margin:3px 0"><span class="num" style="width:26px;text-align:right;font-weight:600">${n}</span>${apDot(f)}${h(apName(f))} <span class="muted">→</span> ${apDot(t)}${h(apName(t))}</div>`; }).join("") || '<span class="muted small">no roams</span>'}</div>
      <div><div class="small muted" style="margin-bottom:6px">Most mobile clients · ${drops} drops · ${rejects} auth failures</div>
        ${topMacs.map(([m, n]) => `<div style="display:flex;gap:8px;align-items:center;margin:3px 0"><span class="num" style="width:26px;text-align:right;font-weight:600">${n}</span><span class="link" data-mac="${h(m)}" style="cursor:pointer;color:var(--accent)">${h(nameOf(m))}</span></div>`).join("") || '<span class="muted small">no roams</span>'}</div>
    </div>`;
    el("ja-summary").querySelectorAll(".link[data-mac]").forEach((n) => n.addEventListener("click", () => { state.journey.mac = n.dataset.mac; renderJourney(); }));
    el("ja-list").innerHTML = evs.map(eventLi).join("") || '<li class="empty">No events in this window</li>';
    bindTimeline(el("ja-list"));
  } catch (e) { el("ja-list").innerHTML = `<li class="empty">${h(e.message)}</li>`; }
  finally { allBusy = false; }
}

// ---------------------------------------------------------------- boot
window.addEventListener("hashchange", routeFromHash);
loadKnown().then(() => { routeFromHash(); connect(); });
setInterval(loadKnown, 60000);
