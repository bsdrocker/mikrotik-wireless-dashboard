"""Polling loop: raw RouterOS rows -> normalised snapshot -> diff -> events, samples, issues.

Journey events come from two sources, merged:
  * the controller's own log (`wireless,info`): connected / disconnected (with reason) / roamed-to lines
    carry exact timestamps, the SSID, the new AP's signal and channel. These are authoritative.
  * registration-table diffs between polls: used when the log has nothing for that transition
    (older firmware, log flooded, or an event between polls the router didn't log).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import datetime
from typing import Any, Callable

from .config import Settings
from .routeros import (RawSnapshot, band_from_channel, band_label, cap_identity, parse_caps_log, parse_duration,
                       parse_log_time, parse_pair, parse_rate_mbps, parse_signal, parse_wifi_log, truthy)
from .store import Store

log = logging.getLogger("collector")

# Signal quality bands (dBm). Shared with the UI via /api/snapshot -> status.thresholds
QUALITY = [(-60, "excellent"), (-67, "good"), (-74, "fair"), (-80, "weak"), (-200, "poor")]
ONLINE_CAP_STATES = {"ok", "bound", "running", "connected"}


def quality(signal: int | None) -> str:
    if signal is None:
        return "unknown"
    for floor, name in QUALITY:
        if signal >= floor:
            return name
    return "poor"


def _key(s: str | None) -> str:
    return (s or "").strip().lower()


def _proto(band: str | None) -> str:
    """'5ghz-ax' -> 'ax', '2ghz-n' -> 'n'"""
    if not band or "-" not in band:
        return ""
    return band.split("-", 1)[1].split(":")[0]


class Collector:
    def __init__(self, settings: Settings, store: Store, source):
        self.s = settings
        self.store = store
        self.source = source
        self.snapshot: dict[str, Any] = {"ts": 0, "aps": [], "interfaces": [], "ssids": [], "clients": [],
                                         "issues": [], "events": [], "status": {"ok": False, "error": "starting"}}
        self._prev_clients: dict[str, dict] = {}
        self._prev_ap_online: dict[str, bool] = {}
        self._prev_iface_running: dict[str, bool] = {}
        self._last_sample: dict[str, float] = {}
        self._last_slow = 0.0
        self._last_prune = 0.0
        self._seen_log_ids: set[str] = set()
        self._log_bootstrapped = False
        self._recent_log: dict[str, list[dict]] = {}      # mac -> log events seen in the last few polls
        self._iface_ap: dict[str, str] = {}
        self._names: dict[str, str] = {}
        self._names_mtime = 0.0
        self._listeners: list[Callable[[dict], None]] = []
        self._first = True
        self.error: str | None = None
        self.last_ok = 0.0
        self.imported_history = 0

    # ----- pub/sub for SSE ---------------------------------------------------------
    def subscribe(self, cb: Callable[[dict], None]) -> Callable[[], None]:
        self._listeners.append(cb)
        return lambda: self._listeners.remove(cb)

    def _publish(self) -> None:
        for cb in list(self._listeners):
            try:
                cb(self.snapshot)
            except Exception:
                pass

    # ----- main loop -------------------------------------------------------------
    async def run(self) -> None:
        while True:
            t0 = time.time()
            try:
                await self.tick()
                self.error = None
                self.last_ok = t0
            except Exception as exc:
                self.error = f"{type(exc).__name__}: {exc}" if not str(exc).startswith(("TLS", "RouterOS", "cannot", "timeout", "authentication")) else str(exc)
                log.warning("poll failed: %s", self.error)
                self.snapshot["status"] = self._status(time.time())
                self.snapshot["issues"] = self._issues(self.snapshot.get("aps", []), self.snapshot.get("interfaces", []),
                                                       self.snapshot.get("clients", []), time.time())
                self._publish()
            elapsed = time.time() - t0
            await asyncio.sleep(max(0.5, self.s.poll_interval - elapsed))

    async def tick(self) -> None:
        now = time.time()
        slow_due = now - self._last_slow >= self.s.slow_interval
        raw: RawSnapshot = await self.source.fetch(now, slow_due)
        if slow_due:
            self._last_slow = now
        self._load_names()
        snap = self.normalise(raw, now)
        self._diff(snap, now)
        snap["issues"] = self._issues(snap["aps"], snap["interfaces"], snap["clients"], now)
        snap["events"] = self.store.events(limit=60)
        snap["status"] = self._status(now, raw.errors)
        self.snapshot = snap
        self.store.commit()
        if now - self._last_prune > 3600:
            self.store.prune(self.s.retention_days)
            self._last_prune = now
        self._first = False
        self._publish()

    def _status(self, now: float, errors: list[str] | None = None) -> dict:
        return {
            "ok": self.error is None,
            "error": self.error,
            "warnings": errors or [],
            "last_ok": self.last_ok,
            "now": now,
            "poll_interval": self.s.poll_interval,
            "mock": self.s.mock,
            "source": "mock" if self.s.mock else self.s.url,
            "thresholds": {"weak": self.s.weak_signal, "quality": QUALITY},
            "imported_history": self.imported_history,
        }

    def _load_names(self) -> None:
        p = self.s.names_file
        if not p or not os.path.exists(p):
            return
        try:
            m = os.path.getmtime(p)
            if m != self._names_mtime:
                with open(p) as f:
                    self._names = {k.upper(): v for k, v in json.load(f).items()}
                self._names_mtime = m
        except Exception as exc:
            log.warning("names file: %s", exc)

    # ----- normalisation -----------------------------------------------------------
    def normalise(self, raw: RawSnapshot, now: float) -> dict:
        controller = raw.identity or "CAPsMAN"
        aps: dict[str, dict] = {}

        def new_ap(id_, **kw) -> dict:
            d = {"id": id_, "name": id_, "address": "", "transport": "", "board": "", "version": "", "base_mac": "",
                 "serial": "", "state": "", "online": True, "is_controller": False, "radios": [], "interfaces": [],
                 "clients": 0, "uptime": 0, "connected_time": 0}
            d.update(kw)
            aps[id_] = d
            return d

        new_ap(controller, address=raw.controller_address, board=raw.resource.get("board-name", ""),
               version=raw.resource.get("version", ""), uptime=parse_duration(raw.resource.get("uptime")),
               state="controller", is_controller=True)

        alias: dict[str, str] = {_key(controller): controller}
        for cap in raw.caps:
            ident = cap.get("identity") or cap.get("name") or cap.get("common-name") or cap.get("base-mac") or "cap"
            state = (cap.get("state") or "").strip()
            online = state.lower() in ONLINE_CAP_STATES or state == "" and not truthy(cap.get("disabled"))
            addr = cap.get("address", "") or ""
            transport = ""
            if "%" in addr:                       # layer-2 CAPsMAN: 'MAC%vlan255'
                transport = f"L2 via {addr.split('%', 1)[1]}"
                addr = ""
            else:
                addr = addr.split("/")[0]
            if ident == controller:
                ap = aps[controller]
                ap["state"] = f"controller · {state}" if state else "controller"
            else:
                ap = aps.get(ident) or new_ap(ident)
                ap.update(address=addr, transport=transport, board=cap.get("board-name") or cap.get("board", ""),
                          version=cap.get("version", ""), base_mac=(cap.get("base-mac") or "").upper(),
                          serial=cap.get("serial", ""), state=state or "unknown", online=online,
                          uptime=parse_duration(cap.get("uptime")), connected_time=parse_duration(cap.get("connected-time")))
            for k in (cap.get("identity"), cap.get("name"), cap.get("common-name"), cap.get("base-mac")):
                if k:
                    alias[_key(k)] = ap["id"]

        def resolve_cap(v: str | None) -> str | None:
            """radio/interface `cap` field -> AP id (creates a placeholder for CAPs not in remote-cap)."""
            if not v:
                return None
            ident = cap_identity(v)
            ap_id = alias.get(_key(ident)) or alias.get(_key(v))
            if not ap_id:
                ap_id = new_ap(ident, state="unknown")["id"]
                alias[_key(ident)] = ap_id
            return ap_id

        iface_ap: dict[str, str] = {}
        rmac_ap: dict[str, str] = {}
        rmac_band: dict[str, str] = {}
        for r in raw.radios:
            ap_id = controller if truthy(r.get("local")) or not r.get("cap") else resolve_cap(r.get("cap"))
            rmac = (r.get("radio-mac") or "").upper()
            if r.get("interface"):
                iface_ap[r["interface"]] = ap_id
            if rmac:
                rmac_ap[rmac] = ap_id
                rmac_band[rmac] = band_label((r.get("bands") or "").split(",")[0])
            aps[ap_id]["radios"].append({"radio_mac": rmac, "interface": r.get("interface", ""),
                                        "bands": r.get("bands", ""), "hw": r.get("hw-type", ""),
                                        "inactive": truthy(r.get("inactive"))})

        cfg_by_name = {c.get("name"): c for c in raw.configurations}
        chan_by_name = {c.get("name"): c for c in raw.channels}

        def cfg_val(iface: dict, key: str, sub: str) -> str:
            v = iface.get(f"{key}.{sub}")
            if v:
                return v
            cfg = cfg_by_name.get(iface.get("configuration"))
            if cfg:
                if cfg.get(f"{key}.{sub}"):
                    return cfg[f"{key}.{sub}"]
                if key == "configuration" and cfg.get(sub):
                    return cfg[sub]
                if key == "channel":
                    ch = chan_by_name.get(cfg.get("channel"))
                    if ch and ch.get(sub):
                        return ch[sub]
            if key == "channel":
                ch = chan_by_name.get(iface.get("channel"))
                if ch and ch.get(sub):
                    return ch[sub]
            return ""

        interfaces: dict[str, dict] = {}
        rows = sorted(raw.interfaces, key=lambda i: bool(i.get("master-interface")))  # masters first
        for i in rows:
            name = i.get("name")
            if not name:
                continue
            master = i.get("master-interface") or ""
            rmac = (i.get("radio-mac") or "").upper()
            ap_id = (resolve_cap(i.get("cap")) if i.get("cap") else None) or iface_ap.get(name) \
                or (interfaces[master]["ap"] if master in interfaces else None) or iface_ap.get(master) \
                or rmac_ap.get(rmac) or controller
            mon = raw.monitors.get(name) or {}
            channel = mon.get("channel", "") or (raw.monitors.get(master) or {}).get("channel", "")
            band = band_from_channel(channel) or band_label(cfg_val(i, "channel", "band")) or rmac_band.get(rmac, "") \
                or (interfaces[master]["band"] if master in interfaces else "")
            disabled = truthy(i.get("disabled"))
            inactive = truthy(i.get("inactive"))
            mon_state = (mon.get("state") or "").lower()
            # CAP-operated interfaces report running=false on the controller; monitor has the truth
            running = mon_state == "running" if mon_state else truthy(i.get("running"))
            state = "disabled" if disabled else ("running" if running else (mon_state or ("inactive" if inactive else "down")))
            ssid = cfg_val(i, "configuration", "ssid")
            iface = {"name": name, "ap": ap_id, "master": master, "radio_mac": rmac, "band": band, "channel": channel,
                     "ssid": ssid, "running": running, "disabled": disabled, "inactive": inactive,
                     "bound": truthy(i.get("bound")), "state": state, "clients": 0,
                     "tx_power": mon.get("tx-power", ""), "mac": (i.get("mac-address") or "").upper(),
                     "peers": int(mon.get("registered-peers") or 0) if mon else None,
                     "about": i.get(".about", ""), "vlan": i.get("datapath.vlan-id", "")}
            interfaces[name] = iface
            aps[ap_id]["interfaces"].append(name)
        self._iface_ap = {**iface_ap, **{n: i["ap"] for n, i in interfaces.items()}}

        lease_by_mac: dict[str, dict] = {}
        for l in raw.leases:
            for m in {(l.get("mac-address") or "").upper(), (l.get("active-mac-address") or "").upper()} - {""}:
                if m not in lease_by_mac or l.get("status") == "bound":
                    lease_by_mac[m] = l

        clients: list[dict] = []
        for r in raw.registrations:
            mac = (r.get("mac-address") or "").upper()
            if not mac:
                continue
            iname = r.get("interface", "")
            iface = interfaces.get(iname)
            ssid = r.get("ssid") or (iface["ssid"] if iface else "")
            if iface and not iface["ssid"] and ssid:
                iface["ssid"] = ssid
            ap_id = iface["ap"] if iface else iface_ap.get(iname, controller)
            band = band_label(r.get("band")) or (iface["band"] if iface else "")
            if iface and not iface["band"] and band:
                iface["band"] = band
            sig = parse_signal(r.get("signal") if r.get("signal") is not None else r.get("signal-strength"))
            tx_b, rx_b = parse_pair(r.get("bytes"))
            lease = lease_by_mac.get(mac, {})
            hostname = lease.get("host-name", "") or ""
            comment = r.get("comment", "") or lease.get("comment", "") or ""
            c = {"mac": mac, "name": self._names.get(mac) or comment or hostname or "", "hostname": hostname,
                 "comment": comment, "ip": lease.get("address", "") or lease.get("active-address", "") or "",
                 "iface": iname, "ap": ap_id, "ssid": ssid, "band": band, "proto": _proto(r.get("band")),
                 "signal": sig, "quality": quality(sig),
                 "tx_rate": parse_rate_mbps(r.get("tx-rate")), "rx_rate": parse_rate_mbps(r.get("rx-rate")),
                 "tx_bps": int(r.get("tx-bits-per-second") or 0), "rx_bps": int(r.get("rx-bits-per-second") or 0),
                 "uptime": parse_duration(r.get("uptime")), "bytes_tx": tx_b, "bytes_rx": rx_b,
                 "authorized": truthy(r.get("authorized", "true")), "auth_type": r.get("auth-type", ""),
                 "mfp": truthy(r.get("mfp")), "vlan": r.get("vlan-id", ""), "last_activity": r.get("last-activity", "")}
            clients.append(c)
            if iface:
                iface["clients"] += 1
            if ap_id in aps:
                aps[ap_id]["clients"] += 1

        ssids: dict[str, dict] = {}
        for i in interfaces.values():
            if not i["ssid"]:
                continue
            s = ssids.setdefault(i["ssid"], {"name": i["ssid"], "interfaces": 0, "running": 0, "clients": 0,
                                             "bands": {}, "aps": set(), "vlan": i["vlan"]})
            s["interfaces"] += 1
            s["running"] += 1 if i["running"] else 0
            if i["band"]:
                s["bands"].setdefault(i["band"], 0)
            s["aps"].add(i["ap"])
        for c in clients:
            if not c["ssid"]:
                continue
            s = ssids.setdefault(c["ssid"], {"name": c["ssid"], "interfaces": 0, "running": 0, "clients": 0, "bands": {}, "aps": set(), "vlan": ""})
            s["clients"] += 1
            if c["band"]:
                s["bands"][c["band"]] = s["bands"].get(c["band"], 0) + 1
        for s in ssids.values():
            s["aps"] = sorted(s["aps"])

        for ap in aps.values():
            ap["bands"] = {}
        for c in clients:
            if c["ap"] in aps and c["band"]:
                aps[c["ap"]]["bands"][c["band"]] = aps[c["ap"]]["bands"].get(c["band"], 0) + 1

        ap_list = sorted(aps.values(), key=lambda a: (not a["is_controller"], a["name"].lower()))
        present = {a["id"] for a in ap_list}
        for k in self.store.known_aps():
            if k["id"] not in present:
                ap_list.append({"id": k["id"], "name": k["name"], "address": k["address"], "transport": "", "board": k["board"],
                                "version": k["version"], "base_mac": k["base_mac"], "serial": "", "state": "missing",
                                "online": False, "is_controller": False, "radios": [], "interfaces": [], "clients": 0,
                                "uptime": 0, "connected_time": 0, "bands": {}, "last_seen": k["last_seen"]})

        return {
            "ts": now,
            "controller": controller,
            "aps": ap_list,
            "interfaces": sorted(interfaces.values(), key=lambda i: (i["ap"].lower(), i["band"], i["name"])),
            "ssids": sorted(ssids.values(), key=lambda s: s["name"].lower()),
            "clients": sorted(clients, key=lambda c: (c["name"] or "~" + c["mac"]).lower()),
            "raw_logs": raw.logs,
        }

    # ----- diffing -> events / samples ---------------------------------------------------
    def _diff(self, snap: dict, now: float) -> None:
        self._ingest_logs(snap.pop("raw_logs", []), now)
        cur = {c["mac"]: c for c in snap["clients"]}
        prev = self._prev_clients
        window = 3 * self.s.poll_interval + 10

        for ap in snap["aps"]:
            was = self._prev_ap_online.get(ap["id"])
            if was is not None and was != ap["online"] and not self._recent_ap_event(ap["id"], now, window):
                self.store.add_event({"ts": now, "kind": "ap-up" if ap["online"] else "ap-down", "to_ap": ap["id"],
                                      "detail": f"{ap['name']} is {'back online' if ap['online'] else 'offline'} ({ap['state']})",
                                      "source": "poll", "severity": "info" if ap["online"] else "critical"})
            self._prev_ap_online[ap["id"]] = ap["online"]
            self.store.upsert_ap(ap, now)

        for i in snap["interfaces"]:
            was = self._prev_iface_running.get(i["name"])
            if was is not None and was != i["running"] and not i["disabled"]:
                self.store.add_event({"ts": now, "kind": "iface-up" if i["running"] else "iface-down", "to_iface": i["name"],
                                      "to_ap": i["ap"], "ssid": i["ssid"], "band": i["band"],
                                      "detail": f"{i['name']} ({i['ssid'] or 'no ssid'}, {i['band'] or '?'}) {'running' if i['running'] else 'stopped'}",
                                      "source": "poll", "severity": "info" if i["running"] else "serious"})
            self._prev_iface_running[i["name"]] = i["running"]

        samples: list[tuple] = []
        for mac, c in cur.items():
            p = prev.get(mac)
            if p is None:
                if not self._first and not self._logged(mac, now, window, "connected", "roamed"):
                    self.store.add_event({"ts": now, "mac": mac, "kind": "connect", "to_iface": c["iface"], "to_ap": c["ap"],
                                          "ssid": c["ssid"], "band": c["band"], "signal": c["signal"],
                                          "detail": "", "source": "poll", "severity": "info"})
            elif p["iface"] != c["iface"]:
                if not self._logged(mac, now, window, "roamed", "connected"):
                    kind = "roam" if p["ap"] != c["ap"] else "switch"
                    self.store.add_event({"ts": now, "mac": mac, "kind": kind, "from_iface": p["iface"], "from_ap": p["ap"],
                                          "to_iface": c["iface"], "to_ap": c["ap"], "ssid": c["ssid"], "band": c["band"],
                                          "signal": c["signal"], "prev_signal": p["signal"], "detail": "",
                                          "source": "poll", "severity": "info"})
            elif p["uptime"] > c["uptime"] + self.s.poll_interval:
                if not self._logged(mac, now, window, "connected", "roamed", "disconnected"):
                    self.store.add_event({"ts": now, "mac": mac, "kind": "reconnect", "from_iface": p["iface"], "from_ap": p["ap"],
                                          "to_iface": c["iface"], "to_ap": c["ap"], "ssid": c["ssid"], "band": c["band"],
                                          "signal": c["signal"], "prev_signal": p["signal"], "detail": "session restarted between polls",
                                          "source": "poll", "severity": "warning"})
            self.store.upsert_client(c, now, online=True)
            if now - self._last_sample.get(mac, 0) >= self.s.sample_interval:
                samples.append((now, mac, c["iface"], c["ap"], c["signal"], c["tx_rate"], c["rx_rate"]))
                self._last_sample[mac] = now

        gone = [m for m in prev if m not in cur]
        for mac in gone:
            p = prev[mac]
            if not self._logged(mac, now, window, "disconnected"):
                self.store.add_event({"ts": now, "mac": mac, "kind": "disconnect", "from_iface": p["iface"], "from_ap": p["ap"],
                                      "ssid": p["ssid"], "band": p["band"], "prev_signal": p["signal"],
                                      "detail": "", "source": "poll", "severity": "info"})
        self.store.mark_offline(gone)
        self.store.add_samples(samples)

        if any(not c["name"] for c in cur.values()):
            known = {k["mac"]: k for k in self.store.known_clients()}
            for c in cur.values():
                if not c["name"]:
                    k = known.get(c["mac"], {})
                    c["name"] = k.get("name") or k.get("hostname") or ""
        self._prev_clients = cur

    def _logged(self, mac: str, now: float, window: float, *actions: str) -> bool:
        """True if the router's log already reported one of `actions` for this MAC recently.

        The matching log entry is consumed, so one logged transition suppresses exactly one poll-detected one."""
        evs = self._recent_log.get(mac, [])
        for e in evs:
            if e["action"] in actions and now - e["seen"] <= window:
                evs.remove(e)
                return True
        return False

    def _recent_ap_event(self, ap_id: str, now: float, window: float) -> bool:
        return any(e["action"] == "cap" and now - e["seen"] <= window for e in self._recent_log.get(f"ap:{ap_id}", []))

    def _ingest_logs(self, rows: list[dict], now: float) -> None:
        """Turn new wifi/caps log lines into events (deduped by RouterOS log id).

        On the first poll after startup the router's existing log history is imported with its own
        timestamps so the journey view is populated immediately.
        """
        nowdt = datetime.fromtimestamp(now)
        ids_now = set()
        imported = 0
        for r in rows:
            lid = r.get(".id")
            if not lid or lid in self._seen_log_ids:
                if lid:
                    ids_now.add(lid)
                continue
            ids_now.add(lid)
            self._seen_log_ids.add(lid)
            historical = not self._log_bootstrapped
            ts = parse_log_time(r.get("time"), nowdt).timestamp()
            if ts > now + 60 or ts < now - 30 * 86400:
                ts = now
            msg = r.get("message", "")
            topics = r.get("topics", "") or ""
            parsed = parse_wifi_log(msg)
            if parsed:
                ev = self._client_log_event(parsed, ts, lid)
                if self.store.add_event(ev) is not None:
                    imported += historical
                if not historical:
                    self._recent_log.setdefault(parsed["mac"], []).append({"seen": now, "action": parsed["action"]})
                continue
            cap = parse_caps_log(msg) if "caps" in topics or "@" in msg else None
            if cap:
                ap_id = self._ap_by_identity(cap["identity"])
                ev = {"ts": ts, "kind": cap["kind"], "to_ap": ap_id, "detail": f"{cap['identity']}: {cap['detail']}",
                      "source": "log", "log_id": lid,
                      "severity": "critical" if cap["kind"] == "ap-down" else "info"}
                if self.store.add_event(ev) is not None:
                    imported += historical
                if not historical and cap["kind"] != "log-other":
                    self._recent_log.setdefault(f"ap:{ap_id}", []).append({"seen": now, "action": "cap"})
                continue
            self.store.add_event({"ts": ts, "kind": "log-other", "detail": msg, "source": "log", "log_id": lid, "severity": "info"})
        if not self._log_bootstrapped and imported:
            self.imported_history = imported
            log.info("imported %d historical log events from the controller", imported)
        self._log_bootstrapped = True
        if len(self._seen_log_ids) > 5000:
            self._seen_log_ids &= ids_now
        for key in list(self._recent_log):
            self._recent_log[key] = [e for e in self._recent_log[key] if now - e["seen"] < 3 * self.s.poll_interval + 15]
            if not self._recent_log[key]:
                del self._recent_log[key]

    def _ap_by_identity(self, ident: str) -> str:
        for a in self.snapshot.get("aps", []):
            if _key(a["id"]) == _key(ident) or _key(a["name"]) == _key(ident):
                return a["id"]
        return ident

    def _client_log_event(self, p: dict, ts: float, lid: str) -> dict:
        kind = p["kind"]
        from_ap = self._iface_ap.get(p["iface"])
        ev = {"ts": ts, "mac": p["mac"], "kind": kind, "source": "log", "log_id": lid, "signal": p["signal"],
              "detail": p["detail"], "severity": "info"}
        band = band_from_channel(p["channel"])
        if kind == "roam":
            to_ap = self._iface_ap.get(p["to_iface"])
            if to_ap == from_ap and to_ap is not None:
                ev["kind"] = "switch"
            ev.update(from_iface=p["iface"], from_ap=from_ap, to_iface=p["to_iface"], to_ap=to_ap,
                      ssid=p["to_ssid"] or p["ssid"], band=band)
        elif kind == "connect":
            ev.update(to_iface=p["iface"], to_ap=from_ap, ssid=p["ssid"], band=band)
        elif kind == "disconnect":
            ev.update(from_iface=p["iface"], from_ap=from_ap, ssid=p["ssid"], band=band, prev_signal=p["signal"], signal=None)
            d = p["detail"].lower()
            ev["severity"] = "warning" if ("lost" in d or "steering" in d or "timeout" in d) else "info"
        elif kind == "reject":
            ev.update(to_iface=p["iface"], to_ap=from_ap, ssid=p["ssid"], severity="warning", detail=p["detail"] or p["action"])
        else:
            ev.update(to_iface=p["iface"], to_ap=from_ap, ssid=p["ssid"], detail=f"{p['action']} {p['detail']}".strip())
        return ev

    # ----- issues ------------------------------------------------------------------------
    def _issues(self, aps: list[dict], interfaces: list[dict], clients: list[dict], now: float) -> list[dict]:
        issues: list[dict] = []
        if self.error:
            issues.append({"severity": "critical", "kind": "poll", "title": "Controller unreachable",
                           "detail": self.error, "since": self.last_ok})
        for ap in aps:
            if not ap["online"]:
                issues.append({"severity": "critical", "kind": "ap-down", "title": f"{ap['name']} offline",
                               "detail": f"CAP state: {ap['state']}", "ap": ap["id"]})
        for i in interfaces:
            if not i["running"] and not i["disabled"]:
                issues.append({"severity": "serious", "kind": "iface-down", "title": f"{i['name']} not running",
                               "detail": f"{i['ssid'] or 'no ssid'} · {i['band'] or '?'} on {i['ap']} ({i['state']})",
                               "ap": i["ap"], "iface": i["name"]})
        names = {c["mac"]: c for c in clients}
        flap = self.store.roam_stats(now - self.s.flap_window)
        ten = self.store.roam_stats(now - 600)
        hour = self.store.roam_stats(now - 3600)
        flagged: set[str] = set()
        for mac, st in flap.items():
            roams = st.get("roam", 0) + st.get("switch", 0)
            if roams >= self.s.flap_count:
                c = names.get(mac, {})
                flagged.add(mac)
                issues.append({"severity": "serious", "kind": "flapping", "title": f"{c.get('name') or mac} is flapping",
                               "detail": f"{roams} roams in the last {self.s.flap_window // 60} min"
                                         + (f" · now on {c['ap']}" if c else " · currently offline"),
                               "mac": mac, "ap": c.get("ap")})
        for mac, st in hour.items():
            roams = st.get("roam", 0) + st.get("switch", 0)
            if mac not in flagged and roams >= self.s.flap_count * 5:
                c = names.get(mac, {})
                issues.append({"severity": "warning", "kind": "roamer", "title": f"{c.get('name') or mac} roams excessively",
                               "detail": f"{roams} roams in the last hour" + (f" · now on {c['ap']}" if c else " · currently offline"),
                               "mac": mac, "ap": c.get("ap")})
        for mac, st in ten.items():
            c = names.get(mac, {})
            label = c.get("name") or mac
            if st.get("steer", 0) >= 3:
                issues.append({"severity": "warning", "kind": "steering", "title": f"{label} ignores band/AP steering",
                               "detail": f"kicked {st['steer']}× in the last 10 min (didn't switch to a better AP in time)",
                               "mac": mac, "ap": c.get("ap")})
            drops = st.get("disconnect", 0) - st.get("steer", 0) + st.get("reconnect", 0)
            if drops >= 3:
                issues.append({"severity": "warning", "kind": "unstable", "title": f"{label} keeps dropping",
                               "detail": f"{drops} disconnects in the last 10 min", "mac": mac, "ap": c.get("ap")})
            if st.get("reject", 0) >= 1:
                issues.append({"severity": "warning", "kind": "auth", "title": f"Authentication failures from {label}",
                               "detail": f"{st['reject']} rejected attempts in the last 10 min (wrong passphrase?)", "mac": mac})
        for c in clients:
            if c["signal"] is not None and c["signal"] <= self.s.weak_signal:
                issues.append({"severity": "warning", "kind": "weak", "title": f"{c['name'] or c['mac']} has weak signal",
                               "detail": f"{c['signal']} dBm on {c['ap']} · {c['band']} · {c['ssid']}",
                               "mac": c["mac"], "ap": c["ap"]})
            if not c["authorized"]:
                issues.append({"severity": "warning", "kind": "unauthorized", "title": f"{c['name'] or c['mac']} not authorized",
                               "detail": f"associated to {c['iface']} but not authorized", "mac": c["mac"], "ap": c["ap"]})
        order = {"critical": 0, "serious": 1, "warning": 2, "info": 3}
        issues.sort(key=lambda x: (order.get(x["severity"], 9), x["title"]))
        return issues
