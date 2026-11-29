"""A simulated CAPsMAN environment that emits RouterOS-shaped rows.

Enabled with MT_MOCK=1. Four cAP ax (one is the controller), two SSIDs, a mix of
phones that wander between rooms, IoT that stays put, one flapping doorbell, one
sticky speaker, an intruder with the wrong passphrase, and an AP that drops out
now and then. Everything flows through the same normaliser as real data.
"""
from __future__ import annotations

import random
import time
from datetime import datetime

from .routeros import RawSnapshot

SALEM = "SalemHaven"
SR = "solidrock.network"

APS = [  # (identity, slug, address, is_controller, base_mac)
    ("cAP-Office", "office", "192.168.88.2", True, "D4:01:C3:10:00:00"),
    ("cAP-Living", "living", "192.168.88.11", False, "D4:01:C3:20:00:00"),
    ("cAP-Upstairs", "upstairs", "192.168.88.12", False, "D4:01:C3:30:00:00"),
    ("cAP-Garage", "garage", "192.168.88.13", False, "D4:01:C3:40:00:00"),
]

# Each AP: master 2.4 GHz + master 5 GHz; SalemHaven on both, solidrock.network as slave on both.
def _ifaces(slug: str, ctrl: bool):
    p = "" if ctrl else "cap-"
    return {
        "2g": (f"{p}{slug}-2g", "cfg-salem-2g", None),
        "5g": (f"{p}{slug}-5g", "cfg-salem-5g", None),
        "2g-sr": (f"{p}{slug}-2g-sr", "cfg-sr-2g", f"{p}{slug}-2g"),
        "5g-sr": (f"{p}{slug}-5g-sr", "cfg-sr-5g", f"{p}{slug}-5g"),
    }


CONFIGS = [
    {".id": "*1", "name": "cfg-salem-2g", "ssid": SALEM, "channel.band": "2ghz-ax", "country": "United States"},
    {".id": "*2", "name": "cfg-salem-5g", "ssid": SALEM, "channel.band": "5ghz-ax", "country": "United States"},
    {".id": "*3", "name": "cfg-sr-2g", "ssid": SR, "channel.band": "2ghz-ax", "country": "United States"},
    {".id": "*4", "name": "cfg-sr-5g", "ssid": SR, "channel.band": "5ghz-ax", "country": "United States"},
]

CHANNELS = {"office": ("2412/ax/Ce", "5180/ax/eeeC"), "living": ("2437/ax/Ce", "5500/ax/eeeC"),
            "upstairs": ("2462/ax/eC", "5745/ax/eeeC"), "garage": ("2412/ax/Ce", "5260/ax/eeeC")}

# name, mac, ssid, band preference, home slug, mobility (0 = fixed), typical dBm
CLIENTS = [
    ("Josh iPhone", "A2:11:22:33:44:01", SR, "5g", "office", 0.9, -52),
    ("Josh MacBook Pro", "A2:11:22:33:44:02", SR, "5g", "office", 0.2, -48),
    ("Kate iPhone", "A2:11:22:33:44:03", SALEM, "5g", "living", 0.9, -55),
    ("Kate iPad", "A2:11:22:33:44:04", SALEM, "5g", "upstairs", 0.4, -58),
    ("Pixel 9", "A2:11:22:33:44:05", SALEM, "5g", "upstairs", 0.7, -57),
    ("Living Room TV", "A2:11:22:33:44:10", SALEM, "5g", "living", 0.0, -50),
    ("Apple TV 4K", "A2:11:22:33:44:11", SALEM, "5g", "upstairs", 0.0, -54),
    ("Nest Thermostat", "A2:11:22:33:44:20", SALEM, "2g", "living", 0.0, -61),
    ("Ecobee Sensor", "A2:11:22:33:44:21", SALEM, "2g", "upstairs", 0.0, -68),
    ("Garage Door Opener", "A2:11:22:33:44:22", SALEM, "2g", "garage", 0.0, -63),
    ("Roomba", "A2:11:22:33:44:23", SALEM, "2g", "living", 0.5, -66),
    ("Ring Doorbell", "A2:11:22:33:44:24", SALEM, "2g", "garage", 0.0, -74),   # flaps garage<->living
    ("Sonos Move", "A2:11:22:33:44:25", SALEM, "5g", "upstairs", 0.0, -79),   # sticky, weak
    ("HP Printer", "A2:11:22:33:44:26", SALEM, "2g", "office", 0.0, -59),
    ("Work ThinkPad", "A2:11:22:33:44:30", SR, "5g", "office", 0.3, -51),
    ("Steam Deck", "A2:11:22:33:44:31", SALEM, "5g", "living", 0.6, -60),
]

INTRUDER = "F6:9A:00:DE:AD:01"

DISCONNECT_REASONS = [
    "", "", "",                                              # plain 802.11r roam, no reason logged
    "didn't switch to better AP in time (steering)",
    "connection lost",
]


class _Client:
    def __init__(self, spec, now):
        self.name, self.mac, self.ssid, self.band, self.home, self.mobility, self.base = spec
        self.ap = self.home
        self.signal = float(self.base)
        self.connected_at = now - random.randint(60, 6 * 3600)
        self.online = True
        self.target: str | None = None
        self.offline_until = 0.0
        self.tx = random.randint(10_000_000, 2_000_000_000)
        self.rx = random.randint(10_000_000, 9_000_000_000)

    def iface(self, is_ctrl):
        key = self.band if self.ssid == SALEM else f"{self.band}-sr"
        return _ifaces(self.ap, is_ctrl)[key][0]


class MockSource:
    def __init__(self, settings):
        self.s = settings
        now = time.time()
        self.clients = [_Client(c, now) for c in CLIENTS]
        self.logs: list[dict] = []
        self._log_seq = 0x1000
        self.garage_down_until = 0.0
        self.next_garage_outage = now + 150
        self.next_intruder = now + 45
        self.last_tick = now
        self.ctrl_slugs = {slug: ctrl for _, slug, _, ctrl, _ in APS}
        self.doorbell_flip = now + 30

    async def close(self):
        pass

    # ----- simulation step ------------------------------------------------------
    def _log(self, now, msg, topics="wireless,info"):
        self._log_seq += 1
        self.logs.append({".id": f"*{self._log_seq:X}", "time": datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S"),
                          "topics": topics, "message": msg})
        self.logs = self.logs[-400:]

    def _step(self, now):
        dt = max(0.1, now - self.last_tick)
        self.last_tick = now
        garage_down = now < self.garage_down_until
        if now >= self.next_garage_outage and not garage_down:
            self.garage_down_until = now + 40
            self.next_garage_outage = now + random.randint(300, 480)
            self._log(now, "disconnected cAP-Garage@D4:01:C3:40:00:00%*7, connection interrupted", "caps,info")
            garage_down = True
        if garage_down:
            for c in self.clients:
                if c.ap == "garage" and c.online:
                    self._drop(c, now, "connection lost")
                    c.offline_until = now + 3

        for c in self.clients:
            if not c.online:
                if now >= c.offline_until:
                    c.ap = c.target or c.home
                    if c.ap == "garage" and garage_down:
                        c.ap = "living"
                    c.target = None
                    c.signal = float(c.base) + random.uniform(-4, 4)
                    c.online = True
                    c.connected_at = now
                    self._log(now, f"{c.mac}@{c.iface(self.ctrl_slugs[c.ap])}({c.ssid}) connected, signal strength {int(c.signal)}, channel {self._chan(c)}")
                continue

            # traffic
            c.tx += int(random.expovariate(1 / 30000) * dt)
            c.rx += int(random.expovariate(1 / 120000) * dt)

            if c.name == "Ring Doorbell":
                if now >= self.doorbell_flip:
                    self.doorbell_flip = now + random.randint(25, 60)
                    new = "living" if c.ap == "garage" else "garage"
                    if not (new == "garage" and garage_down):
                        self._roam(c, now, new, "received deauth: sending station leaving (3)")
                c.signal = -74 + random.uniform(-4, 4)
                continue
            if c.name == "Sonos Move":
                c.signal = max(-88, min(-72, c.signal + random.uniform(-1.5, 1.5)))
                continue

            # wandering phones: pick a destination occasionally
            if c.target is None and c.mobility > 0 and random.random() < c.mobility * dt / 90:
                choices = [s for _, s, _, _, _ in APS if s != c.ap and not (s == "garage" and garage_down)]
                c.target = random.choice(choices)
            if c.target:
                c.signal -= random.uniform(0.8, 2.5) * dt / 5 * 5   # walking away
                if c.signal < random.uniform(-80, -70):
                    self._roam(c, now, c.target, random.choice(DISCONNECT_REASONS))
                    c.target = None
            else:
                c.signal += (c.base - c.signal) * 0.08 + random.uniform(-1.2, 1.2)
            # rare genuine drop
            if random.random() < 0.0008 * dt:
                self._drop(c, now, random.choice(["connection lost", "received deauth: sending station leaving (3)"]))
                c.offline_until = now + random.randint(8, 40)

        if now >= self.next_intruder:
            self.next_intruder = now + random.randint(90, 240)
            self._log(now, f"{INTRUDER}@cap-living-2g(SalemHaven) rejected, authentication failed")
            self._log(now, f"{INTRUDER}@cap-living-2g(SalemHaven) rejected, authentication failed")

    def _chan(self, c):
        return CHANNELS[c.ap][0 if c.band == "2g" else 1]

    def _drop(self, c, now, reason):
        self._log(now, f"{c.mac}@{c.iface(self.ctrl_slugs[c.ap])}({c.ssid}) disconnected, {reason}, signal strength {int(c.signal)}, channel {self._chan(c)}")
        c.online = False

    def _roam(self, c, now, new_ap, reason):
        old = f"{c.mac}@{c.iface(self.ctrl_slugs[c.ap])}({c.ssid})"
        if "steering" in reason:   # a steering kick is logged as disconnect + fresh connect, not as a roam
            self._drop(c, now, reason)
            c.online = True
        c.ap = new_ap
        c.signal = float(c.base) + random.uniform(-6, 2)
        c.connected_at = now
        new = f"{c.mac}@{c.iface(self.ctrl_slugs[c.ap])}({c.ssid})"
        if "steering" in reason:
            self._log(now, f"{new} connected, signal strength {int(c.signal)}, channel {self._chan(c)}")
        else:
            self._log(now, f"{old} roamed to {new}, signal strength {int(c.signal)}, channel {self._chan(c)}")

    # ----- RouterOS-shaped output ------------------------------------------------
    async def fetch(self, now: float, slow_due: bool) -> RawSnapshot:
        self._step(now)
        garage_down = now < self.garage_down_until
        snap = RawSnapshot(identity="cAP-Office", controller_address="192.168.88.2")
        snap.resource = {"version": "7.25.2 (stable)", "board-name": "cAP ax", "uptime": "12d4h11m2s",
                         "cpu-load": "7", "free-memory": "90112000", "total-memory": "268435456"}
        snap.configurations = CONFIGS
        for idx, (ident, slug, addr, ctrl, bmac) in enumerate(APS):
            down = slug == "garage" and garage_down
            if not ctrl:
                snap.caps.append({".id": f"*{idx}", "common-name": "", "identity": ident, "serial": f"HJ40A{idx:05d}",
                                  "address": f"{bmac}%vlan255", "base-mac": bmac, "version": "7.25.2",
                                  "board-name": "cAPGi-5HaxD2HaxD", "state": "Disconnected" if down else "Ok",
                                  "uptime": "5d7h", "connected-time": "9h20m"})
            ifs = _ifaces(slug, ctrl)
            for band in ("2g", "5g"):
                rmac = bmac[:-2] + ("01" if band == "2g" else "02")
                snap.radios.append({".id": f"*{idx}{band}", "radio-mac": rmac, "hw-type": "QCA6018",
                                    "bands": "2ghz-g:20mhz,2ghz-n:20mhz,20/40mhz,2ghz-ax:20mhz,20/40mhz" if band == "2g"
                                    else "5ghz-a:20mhz,5ghz-n:20mhz,20/40mhz,5ghz-ac:20mhz,20/40mhz,20/40/80mhz,5ghz-ax:20mhz,20/40mhz,20/40/80mhz",
                                    "interface": ifs[band][0], **({"local": "true"} if ctrl else {"cap": f"{ident}@{bmac}%*7"})})
            for key, (name, cfg, master) in ifs.items():
                cfgrow = next(c for c in CONFIGS if c["name"] == cfg)
                row = {".id": f"*{idx}{key}", "name": name, "configuration": cfg, "configuration.ssid": cfgrow["ssid"],
                       "configuration.mode": "ap", "mac-address": bmac[:-2] + ("01" if key.startswith("2g") else "02"),
                       "disabled": "false", "inactive": "false", "bound": "true", "master": "false" if master else "true",
                       # CAP-operated interfaces report running=false on the controller (traffic processing on CAP)
                       "running": "true" if ctrl and not down else "false"}
                if master:
                    row["master-interface"] = master
                else:
                    row["radio-mac"] = bmac[:-2] + ("01" if key.startswith("2g") else "02")
                    row["channel.band"] = cfgrow["channel.band"]
                if not ctrl:
                    row[".about"] = f"operated by CAP {bmac}%vlan255, traffic processing on CAP"
                    if not master:
                        row["cap"] = f"{ident}@{bmac}%*7"
                snap.interfaces.append(row)
                ch = CHANNELS[slug][0 if key.startswith("2g") else 1]
                if not down:
                    snap.monitors[name] = {"state": "running", "channel": ch, "registered-peers": "0",
                                           "authorized-peers": "0", "tx-power": "14" if key.startswith("2g") else "21"}
        for c in self.clients:
            snap.leases.append({"mac-address": c.mac, "address": f"192.168.88.{100 + CLIENTS.index(next(s for s in CLIENTS if s[1] == c.mac))}",
                                "host-name": c.name.replace(" ", "-"), "status": "bound"})
            if not c.online:
                continue
            is5 = c.band == "5g"
            sig = int(round(c.signal))
            rate = max(6.0, (2400 if is5 else 574) * (1 - (abs(sig) - 40) / 55)) if sig > -90 else 6.0
            snap.registrations.append({
                ".id": f"*R{CLIENTS.index(next(s for s in CLIENTS if s[1] == c.mac))}",
                "interface": c.iface(self.ctrl_slugs[c.ap]), "ssid": c.ssid, "mac-address": c.mac,
                "uptime": _dur(now - c.connected_at), "signal": str(sig),
                "tx-rate": str(int(rate * random.uniform(0.8, 1.0) * 1e6)), "rx-rate": str(int(rate * random.uniform(0.7, 1.0) * 1e6)),
                "tx-bits-per-second": str(int(random.expovariate(1 / 40000))), "rx-bits-per-second": str(int(random.expovariate(1 / 200000))),
                "band": ("5ghz-ax" if random.random() < 0.7 else "5ghz-ac") if is5 else ("2ghz-ax" if random.random() < 0.3 else "2ghz-n"),
                "authorized": "true", "mfp": "true",
                "bytes": f"{c.tx},{c.rx}", "packets": f"{c.tx // 900},{c.rx // 1100}", "last-activity": "0ms",
                "auth-type": "wpa3-psk",
            })
        snap.logs = list(self.logs)
        return snap


def _dur(sec: float) -> str:
    sec = int(sec)
    d, sec = divmod(sec, 86400)
    h, sec = divmod(sec, 3600)
    m, s = divmod(sec, 60)
    out = ""
    if d:
        out += f"{d}d"
    if h or d:
        out += f"{h}h"
    if m or h or d:
        out += f"{m}m"
    return out + f"{s}s"

