"""Thin async client for the RouterOS v7 REST API plus value parsers.

Every `fetch_*` returns the raw list-of-dicts RouterOS gives us; normalisation
into dashboard objects happens in collector.py so the mock source can feed the
same code path.
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx

log = logging.getLogger("routeros")

Row = dict[str, Any]


@dataclass
class RawSnapshot:
    """Everything one collection cycle pulled from the controller."""

    identity: str = ""
    resource: Row = field(default_factory=dict)
    controller_address: str = ""
    caps: list[Row] = field(default_factory=list)          # /interface/wifi/capsman/remote-cap
    radios: list[Row] = field(default_factory=list)        # /interface/wifi/radio
    interfaces: list[Row] = field(default_factory=list)    # /interface/wifi
    configurations: list[Row] = field(default_factory=list)  # /interface/wifi/configuration
    channels: list[Row] = field(default_factory=list)      # /interface/wifi/channel
    monitors: dict[str, Row] = field(default_factory=dict)  # name -> /interface/wifi/monitor once
    registrations: list[Row] = field(default_factory=list)  # /interface/wifi/registration-table
    leases: list[Row] = field(default_factory=list)        # /ip/dhcp-server/lease (optional)
    logs: list[Row] = field(default_factory=list)          # /log entries with a wifi topic
    errors: list[str] = field(default_factory=list)


class RouterOSError(Exception):
    pass


class RouterOS:
    def __init__(self, url: str, user: str, password: str, verify_tls: bool = False, timeout: float = 8.0):
        if not url:
            raise RouterOSError("MT_URL is not set")
        self.base = url.rstrip("/") + "/rest"
        self.host = re.sub(r"^https?://", "", url).split("/")[0]
        self._client = httpx.AsyncClient(
            base_url=self.base,
            auth=(user, password),
            verify=verify_tls,
            timeout=timeout,
            headers={"Accept": "application/json"},
        )

    async def close(self) -> None:
        await self._client.aclose()

    HINTS = (
        ("not allowed", "RouterOS refused the request: the user's group needs policy=read,web,api,rest-api "
                        "(/user/group set <group> policy=read,web,api,rest-api)"),
    )

    def _explain(self, exc: Exception, path: str) -> RouterOSError:
        msg = str(exc)
        if "SSL" in msg or "handshake" in msg.lower() or "certificate" in msg.lower():
            return RouterOSError(
                f"TLS handshake with {self.host} failed: the www-ssl service has no certificate attached. "
                "Assign one (/certificate add ... ; /ip service set www-ssl certificate=...) or use http:// on a trusted LAN")
        if isinstance(exc, httpx.ConnectError):
            return RouterOSError(f"cannot connect to {self.host}: {msg}")
        if isinstance(exc, httpx.TimeoutException):
            return RouterOSError(f"timeout talking to {self.host} ({path})")
        return RouterOSError(f"{path}: {type(exc).__name__}: {msg}")

    def _check(self, r: httpx.Response, path: str) -> None:
        if r.status_code == 401:
            raise RouterOSError("authentication failed (check MT_USER / MT_PASS)")
        if r.status_code >= 400:
            detail = ""
            try:
                detail = r.json().get("detail", "")
            except Exception:
                detail = r.text[:200]
            for needle, hint in self.HINTS:
                if needle in detail:
                    raise RouterOSError(hint)
            raise RouterOSError(f"{path}: HTTP {r.status_code} {detail}")

    async def get(self, path: str, params: dict | None = None) -> list[Row]:
        try:
            r = await self._client.get(path, params=params)
        except httpx.HTTPError as exc:
            raise self._explain(exc, path) from exc
        if r.status_code == 404:
            return []
        self._check(r, path)
        data = r.json()
        return [data] if isinstance(data, dict) else data

    async def post(self, path: str, body: dict) -> list[Row]:
        try:
            r = await self._client.post(path, json=body)
        except httpx.HTTPError as exc:
            raise self._explain(exc, path) from exc
        self._check(r, path)
        data = r.json()
        return [data] if isinstance(data, dict) else data

    # ----- individual tables --------------------------------------------------

    async def identity(self) -> str:
        rows = await self.get("/system/identity")
        return rows[0].get("name", "") if rows else ""

    async def resource(self) -> Row:
        rows = await self.get("/system/resource")
        return rows[0] if rows else {}

    async def remote_caps(self) -> list[Row]:
        return await self.get("/interface/wifi/capsman/remote-cap")

    async def radios(self) -> list[Row]:
        return await self.get("/interface/wifi/radio")

    async def interfaces(self) -> list[Row]:
        return await self.get("/interface/wifi")

    async def configurations(self) -> list[Row]:
        return await self.get("/interface/wifi/configuration")

    async def channels(self) -> list[Row]:
        return await self.get("/interface/wifi/channel")

    async def monitor(self, names: list[str]) -> dict[str, Row]:
        """`/interface/wifi/monitor <names> once` – gives live channel + state."""
        out: dict[str, Row] = {}
        if not names:
            return out
        try:
            rows = await self.post("/interface/wifi/monitor", {"numbers": ",".join(names), "once": True})
        except Exception as exc:  # monitor is best-effort; the rest of the snapshot is still useful
            log.debug("monitor failed: %s", exc)
            return out
        for name, row in zip(names, rows):
            out[row.get("name") or name] = row
        return out

    async def registrations(self) -> list[Row]:
        return await self.get("/interface/wifi/registration-table")

    async def leases(self) -> list[Row]:
        return await self.get("/ip/dhcp-server/lease")

    async def logs(self) -> list[Row]:
        rows = await self.get("/log", params={".proplist": ".id,time,topics,message"})
        return [r for r in rows if _is_wifi_topic(r.get("topics"))]


def _is_wifi_topic(topics: str | None) -> bool:
    t = topics or ""
    return "wifi" in t or "wireless" in t or "caps" in t


class RouterOSSource:
    """Collects a RawSnapshot from a controller (and optionally a DHCP router)."""

    def __init__(self, settings):
        self.s = settings
        self.ctrl = RouterOS(settings.url, settings.user, settings.password, settings.verify_tls)
        self.dhcp = None
        if settings.dhcp_url:
            self.dhcp = RouterOS(settings.dhcp_url, settings.dhcp_user, settings.dhcp_password, settings.verify_tls)
        self._slow: RawSnapshot | None = None
        self._slow_at = 0.0

    async def close(self) -> None:
        await self.ctrl.close()
        if self.dhcp:
            await self.dhcp.close()

    async def fetch(self, now: float, slow_due: bool) -> RawSnapshot:
        snap = RawSnapshot(controller_address=self.ctrl.host)
        if slow_due or self._slow is None:
            await self._fetch_slow(snap)
            self._slow = snap
        else:
            prev = self._slow
            snap.identity, snap.resource = prev.identity, prev.resource
            snap.caps, snap.radios, snap.interfaces = prev.caps, prev.radios, prev.interfaces
            snap.configurations, snap.channels, snap.monitors, snap.leases = (
                prev.configurations, prev.channels, prev.monitors, prev.leases)
        regs, logs = await asyncio.gather(self.ctrl.registrations(), self.ctrl.logs(), return_exceptions=True)
        if isinstance(regs, Exception):
            raise regs
        snap.registrations = regs
        if isinstance(logs, Exception):
            snap.errors.append(f"log: {logs}")
        else:
            snap.logs = logs
        return snap

    async def _fetch_slow(self, snap: RawSnapshot) -> None:
        c = self.ctrl
        results = await asyncio.gather(
            c.identity(), c.resource(), c.remote_caps(), c.radios(), c.interfaces(),
            c.configurations(), c.channels(), return_exceptions=True,
        )
        names = ["identity", "resource", "caps", "radios", "interfaces", "configurations", "channels"]
        for name, res in zip(names, results):
            if isinstance(res, Exception):
                if name in ("identity", "interfaces"):
                    raise res
                snap.errors.append(f"{name}: {res}")
                continue
            setattr(snap, name, res)
        snap.monitors = await c.monitor([i["name"] for i in snap.interfaces if "name" in i])
        leases: list[Row] = []
        try:
            leases = await c.leases()          # controller may not run DHCP at all; that's fine
        except Exception as exc:
            log.debug("controller leases unavailable: %s", exc)
        if self.dhcp:
            try:
                leases = leases + await self.dhcp.leases()
            except Exception as exc:
                snap.errors.append(f"DHCP router {self.dhcp.host}: {exc}")
        snap.leases = leases


# ----- value parsers -----------------------------------------------------------

_DUR = re.compile(r"(\d+)([wdhms])")
_DUR_MULT = {"w": 604800, "d": 86400, "h": 3600, "m": 60, "s": 1}


def parse_duration(v: str | None) -> int:
    """'1d2h3m4s' -> seconds. Also handles '00:05:12' and '1d 00:05:12'."""
    if not v:
        return 0
    v = v.strip()
    total = 0
    if ":" in v:
        days = 0
        if "d" in v:
            d, _, v = v.partition("d")
            days = int(d.strip() or 0)
        parts = [int(p) for p in v.strip().split(":")]
        while len(parts) < 3:
            parts.insert(0, 0)
        return days * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]
    for num, unit in _DUR.findall(v):
        total += int(num) * _DUR_MULT[unit]
    return total


def parse_signal(v: str | None) -> int | None:
    """'-55', '-55@HT20-7', '-55dBm' -> -55"""
    if v is None:
        return None
    m = re.match(r"\s*(-?\d+)", str(v))
    return int(m.group(1)) if m else None


def parse_rate_mbps(v: str | None) -> float | None:
    """'866.7Mbps', '1.2Gbps', '54' -> Mbps float"""
    if not v:
        return None
    m = re.match(r"\s*([\d.]+)\s*([GMk]?)", str(v))
    if not m:
        return None
    n = float(m.group(1))
    unit = m.group(2)
    if unit == "G":
        n *= 1000
    elif unit == "k":
        n /= 1000
    elif not unit and n >= 100000:  # RouterOS 7.2x returns plain bits per second ("72200000")
        n /= 1_000_000
    return round(n, 1)


def parse_pair(v: str | None) -> tuple[int, int]:
    """'1234,5678' -> (1234, 5678) (tx, rx)"""
    if not v:
        return (0, 0)
    parts = str(v).split(",")
    try:
        return (int(parts[0]), int(parts[1]) if len(parts) > 1 else 0)
    except ValueError:
        return (0, 0)


def truthy(v) -> bool:
    return str(v).lower() in ("true", "yes", "1")


def band_label(v: str | None) -> str:
    """'5ghz-ax' -> '5 GHz', '2ghz-ax' -> '2.4 GHz', '6ghz-ax' -> '6 GHz'"""
    if not v:
        return ""
    v = v.lower()
    if v.startswith("2"):
        return "2.4 GHz"
    if v.startswith("5"):
        return "5 GHz"
    if v.startswith("6"):
        return "6 GHz"
    return v


def band_from_channel(ch: str | None) -> str:
    """monitor channel like '5180/ax/eeeC' or '2412/ax/Ce' -> band label"""
    if not ch:
        return ""
    m = re.match(r"(\d{4})", ch)
    if not m:
        return ""
    f = int(m.group(1))
    if f < 3000:
        return "2.4 GHz"
    if f < 5900:
        return "5 GHz"
    return "6 GHz"


_MAC = r"(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}"
# 7.2x:  MAC@iface(SSID) connected, signal strength -58, channel 5785/ax/Ce
#        MAC@iface(SSID) disconnected, didn't switch to better AP in time (steering), signal strength -74, channel ...
#        MAC@iface(SSID) roamed to MAC@iface2(SSID), signal strength -67, channel 5300/ax/Ce/D
# older: MAC@iface connected, signal -58
_LOG = re.compile(
    rf"^(?P<mac>{_MAC})@(?P<iface>[^\s(]+)(?:\((?P<ssid>[^)]*)\))?\s+(?P<action>[a-z\-]+)"
    rf"(?:\s+to\s+(?P<mac2>{_MAC})@(?P<iface2>[^\s(,]+)(?:\((?P<ssid2>[^)]*)\))?)?"
    rf"(?:,\s*(?P<detail>.*))?$"
)
_CAPS = re.compile(
    r"^(?:(?P<pre>disconnected|provision)\s+)?(?P<identity>[^@\s]+)@(?P<addr>\S+?)(?:,\s*(?P<detail>.*?))?(?:\s+(?P<post>joined|radio\s+\S+))?$"
)

ACTION_KIND = {"connected": "connect", "disconnected": "disconnect", "roamed": "roam",
               "rejected": "reject", "failed": "reject", "denied": "reject"}


def cap_identity(v: str | None) -> str:
    """'cap-salemhaven02@F4:1E:57:C7:F6:98%*7' -> 'cap-salemhaven02'"""
    return (v or "").split("@")[0].strip()


def _split_detail(detail: str) -> tuple[str, int | None, str]:
    """Pull 'signal strength -NN' and 'channel ...' out of the trailing detail text."""
    sig = None
    channel = ""
    sm = re.search(r"signal(?: strength)?\s+(-?\d+)", detail)
    if sm:
        sig = int(sm.group(1))
        detail = re.sub(r",?\s*signal(?: strength)?\s+-?\d+", "", detail)
    cm = re.search(r"channel\s+(\S+)", detail)
    if cm:
        channel = cm.group(1)
        detail = re.sub(r",?\s*channel\s+\S+", "", detail)
    return detail.strip(" ,"), sig, channel


def parse_wifi_log(message: str) -> dict | None:
    """Parse a client line from the wifi package log (topic wireless,info / wifi,info)."""
    m = _LOG.match(message.strip())
    if not m:
        return None
    detail, sig, channel = _split_detail(m.group("detail") or "")
    action = m.group("action")
    return {
        "mac": m.group("mac").upper().replace("-", ":"),
        "iface": m.group("iface"),
        "ssid": m.group("ssid") or "",
        "action": action,
        "kind": ACTION_KIND.get(action, "log-other"),
        "to_iface": m.group("iface2") or "",
        "to_ssid": m.group("ssid2") or "",
        "detail": detail,
        "signal": sig,
        "channel": channel,
    }


def parse_caps_log(message: str) -> dict | None:
    """CAPsMAN lines (topic caps,info):
      'disconnected cap-salemhaven03@F4:1E:57:C7:F6:9C%*7, connection interrupted'
      'cap-salemhaven03@F4:1E:57:C7:F6:9C%*7 joined'
      'provision cap-salemhaven03@F4:1E:57:C7:F6:9C%*7 radio F4:1E:57:C7:F6:9D'
    """
    msg = message.strip()
    m = _CAPS.match(msg)
    if not m or "@" not in msg:
        return None
    identity = m.group("identity")
    if m.group("pre") == "disconnected":
        return {"identity": identity, "kind": "ap-down", "detail": m.group("detail") or "disconnected"}
    if m.group("post") == "joined":
        return {"identity": identity, "kind": "ap-up", "detail": "joined CAPsMAN"}
    if m.group("pre") == "provision":
        return {"identity": identity, "kind": "log-other", "detail": msg}
    return {"identity": identity, "kind": "log-other", "detail": msg}


def parse_log_time(v: str | None, now: datetime) -> datetime:
    """RouterOS log times: '18:20:15' (today), 'nov/28 18:20:15', '2026-11-28 18:20:15'."""
    if not v:
        return now
    v = v.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%b/%d %H:%M:%S", "%b/%d/%Y %H:%M:%S", "%H:%M:%S"):
        try:
            dt = datetime.strptime(v, fmt)
        except ValueError:
            continue
        if fmt == "%H:%M:%S":
            dt = dt.replace(year=now.year, month=now.month, day=now.day)
        elif fmt == "%b/%d %H:%M:%S":
            dt = dt.replace(year=now.year)
        return dt
    return now
