"""Dump the raw REST tables the dashboard reads, so parsing can be checked against a real device.

    MT_URL=https://192.168.88.2 MT_USER=dashboard MT_PASS=... python -m app.probe > probe.json

Share the output (MACs are fine to redact) if something on the dashboard looks wrong.
"""
from __future__ import annotations

import asyncio
import json
import sys

from .config import Settings
from .routeros import RouterOS


async def main() -> int:
    s = Settings.from_env()
    if not s.url:
        print("set MT_URL / MT_USER / MT_PASS", file=sys.stderr)
        return 2
    r = RouterOS(s.url, s.user, s.password, s.verify_tls)
    out: dict = {}
    for name, coro in [
        ("identity", r.identity()), ("resource", r.resource()), ("remote_caps", r.remote_caps()), ("radios", r.radios()),
        ("interfaces", r.interfaces()), ("configurations", r.configurations()), ("channels", r.channels()),
        ("registrations", r.registrations()), ("leases", r.leases()),
    ]:
        try:
            out[name] = await coro
        except Exception as exc:
            out[name] = {"error": f"{type(exc).__name__}: {exc}"}
    try:
        names = [i["name"] for i in out.get("interfaces", []) if isinstance(i, dict) and "name" in i]
        out["monitor"] = await r.monitor(names)
    except Exception as exc:
        out["monitor"] = {"error": str(exc)}
    try:
        logs = await r.logs()
        out["logs_tail"] = logs[-40:]
    except Exception as exc:
        out["logs_tail"] = {"error": str(exc)}
    await r.close()
    json.dump(out, sys.stdout, indent=2)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
