"""Environment-driven configuration (prefix MT_)."""
from __future__ import annotations

import os
from dataclasses import dataclass


def _bool(v: str | None, default: bool) -> bool:
    if v is None or v == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def _int(v: str | None, default: int) -> int:
    try:
        return int(v) if v not in (None, "") else default
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    url: str
    user: str
    password: str
    verify_tls: bool
    dhcp_url: str
    dhcp_user: str
    dhcp_password: str
    poll_interval: int
    slow_interval: int
    sample_interval: int
    retention_days: int
    weak_signal: int
    flap_count: int
    flap_window: int
    db_path: str
    names_file: str
    mock: bool
    port: int

    @classmethod
    def from_env(cls) -> "Settings":
        e = os.environ.get
        return cls(
            url=e("MT_URL", "").rstrip("/"),
            user=e("MT_USER", "admin"),
            password=e("MT_PASS", ""),
            verify_tls=_bool(e("MT_VERIFY_TLS"), False),
            dhcp_url=e("MT_DHCP_URL", "").rstrip("/"),
            dhcp_user=e("MT_DHCP_USER", e("MT_USER", "admin")),
            dhcp_password=e("MT_DHCP_PASS", e("MT_PASS", "")),
            poll_interval=max(2, _int(e("MT_POLL_INTERVAL"), 5)),
            slow_interval=max(5, _int(e("MT_SLOW_INTERVAL"), 30)),
            sample_interval=max(2, _int(e("MT_SAMPLE_INTERVAL"), 15)),
            retention_days=max(1, _int(e("MT_RETENTION_DAYS"), 7)),
            weak_signal=_int(e("MT_WEAK_SIGNAL"), -75),
            flap_count=max(2, _int(e("MT_FLAP_COUNT"), 4)),
            flap_window=max(30, _int(e("MT_FLAP_WINDOW"), 300)),
            db_path=e("MT_DB_PATH", "data/wifi.db"),
            names_file=e("MT_NAMES_FILE", "data/names.json"),
            mock=_bool(e("MT_MOCK"), False),
            port=_int(e("PORT"), 8080),
        )
