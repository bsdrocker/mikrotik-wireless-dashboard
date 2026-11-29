"""SQLite persistence: known clients/APs, journey events, signal samples."""
from __future__ import annotations

import os
import sqlite3
import threading
import time
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
  mac TEXT PRIMARY KEY,
  name TEXT, hostname TEXT, comment TEXT, ip TEXT,
  first_seen REAL, last_seen REAL,
  last_iface TEXT, last_ap TEXT, last_ssid TEXT, last_band TEXT, last_signal INTEGER,
  online INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS aps (
  id TEXT PRIMARY KEY,
  name TEXT, address TEXT, board TEXT, version TEXT, base_mac TEXT,
  first_seen REAL, last_seen REAL, state TEXT, online INTEGER DEFAULT 0, is_controller INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  mac TEXT,
  kind TEXT NOT NULL,
  from_iface TEXT, from_ap TEXT, to_iface TEXT, to_ap TEXT,
  ssid TEXT, band TEXT, signal INTEGER, prev_signal INTEGER,
  detail TEXT, source TEXT, log_id TEXT, severity TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS idx_events_mac_ts ON events(mac, ts);
CREATE UNIQUE INDEX IF NOT EXISTS idx_events_log ON events(log_id) WHERE log_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS samples (
  ts REAL NOT NULL, mac TEXT NOT NULL, iface TEXT, ap TEXT,
  signal INTEGER, tx_rate REAL, rx_rate REAL
);
CREATE INDEX IF NOT EXISTS idx_samples_mac_ts ON samples(mac, ts);
CREATE INDEX IF NOT EXISTS idx_samples_ts ON samples(ts);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
"""


def _rows(cur) -> list[dict[str, Any]]:
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


class Store:
    def __init__(self, path: str):
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.executescript(SCHEMA)
        self._db.commit()

    # ----- kv ---------------------------------------------------------------
    def get_kv(self, key: str, default: str | None = None) -> str | None:
        with self._lock:
            r = self._db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return r[0] if r else default

    def set_kv(self, key: str, value: str) -> None:
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO kv(key,value) VALUES(?,?)", (key, value))
            self._db.commit()

    # ----- clients / aps ------------------------------------------------------
    def upsert_client(self, c: dict, now: float, online: bool) -> None:
        with self._lock:
            self._db.execute(
                """INSERT INTO clients(mac,name,hostname,comment,ip,first_seen,last_seen,last_iface,last_ap,
                       last_ssid,last_band,last_signal,online)
                   VALUES(:mac,:name,:hostname,:comment,:ip,:now,:now,:iface,:ap,:ssid,:band,:signal,:online)
                   ON CONFLICT(mac) DO UPDATE SET
                     name=COALESCE(NULLIF(excluded.name,''),clients.name),
                     hostname=COALESCE(NULLIF(excluded.hostname,''),clients.hostname),
                     comment=COALESCE(NULLIF(excluded.comment,''),clients.comment),
                     ip=COALESCE(NULLIF(excluded.ip,''),clients.ip),
                     last_seen=excluded.last_seen, last_iface=excluded.last_iface, last_ap=excluded.last_ap,
                     last_ssid=excluded.last_ssid, last_band=excluded.last_band, last_signal=excluded.last_signal,
                     online=excluded.online""",
                {"mac": c["mac"], "name": c.get("name") or "", "hostname": c.get("hostname") or "",
                 "comment": c.get("comment") or "", "ip": c.get("ip") or "", "now": now,
                 "iface": c.get("iface"), "ap": c.get("ap"), "ssid": c.get("ssid"), "band": c.get("band"),
                 "signal": c.get("signal"), "online": 1 if online else 0},
            )

    def mark_offline(self, macs: Iterable[str]) -> None:
        macs = list(macs)
        if not macs:
            return
        with self._lock:
            self._db.executemany("UPDATE clients SET online=0 WHERE mac=?", [(m,) for m in macs])

    def known_clients(self) -> list[dict]:
        with self._lock:
            return _rows(self._db.execute("SELECT * FROM clients ORDER BY online DESC, last_seen DESC"))

    def upsert_ap(self, ap: dict, now: float) -> None:
        with self._lock:
            self._db.execute(
                """INSERT INTO aps(id,name,address,board,version,base_mac,first_seen,last_seen,state,online,is_controller)
                   VALUES(:id,:name,:address,:board,:version,:base_mac,:now,:now,:state,:online,:is_controller)
                   ON CONFLICT(id) DO UPDATE SET name=excluded.name,
                     address=COALESCE(NULLIF(excluded.address,''),aps.address),
                     board=COALESCE(NULLIF(excluded.board,''),aps.board),
                     version=COALESCE(NULLIF(excluded.version,''),aps.version),
                     base_mac=COALESCE(NULLIF(excluded.base_mac,''),aps.base_mac),
                     last_seen=CASE WHEN excluded.online=1 THEN excluded.last_seen ELSE aps.last_seen END,
                     state=excluded.state, online=excluded.online, is_controller=excluded.is_controller""",
                {"id": ap["id"], "name": ap.get("name"), "address": ap.get("address") or "",
                 "board": ap.get("board") or "", "version": ap.get("version") or "", "base_mac": ap.get("base_mac") or "",
                 "now": now, "state": ap.get("state"), "online": 1 if ap.get("online") else 0,
                 "is_controller": 1 if ap.get("is_controller") else 0},
            )

    def known_aps(self) -> list[dict]:
        with self._lock:
            return _rows(self._db.execute("SELECT * FROM aps ORDER BY is_controller DESC, name"))

    # ----- events -------------------------------------------------------------
    def add_event(self, ev: dict) -> int | None:
        cols = ["ts", "mac", "kind", "from_iface", "from_ap", "to_iface", "to_ap", "ssid", "band", "signal",
                "prev_signal", "detail", "source", "log_id", "severity"]
        row = {c: ev.get(c) for c in cols}
        with self._lock:
            try:
                cur = self._db.execute(
                    f"INSERT INTO events({','.join(cols)}) VALUES({','.join(':' + c for c in cols)})", row)
            except sqlite3.IntegrityError:  # duplicate log id
                return None
            return cur.lastrowid

    def events(self, limit: int = 200, mac: str | None = None, kind: str | None = None,
               since: float | None = None, ap: str | None = None, before_id: int | None = None) -> list[dict]:
        q = "SELECT * FROM events WHERE 1=1"
        args: list[Any] = []
        if mac:
            q += " AND mac=?"; args.append(mac)
        if kind:
            kinds = kind.split(",")
            q += f" AND kind IN ({','.join('?' * len(kinds))})"; args += kinds
        if since:
            q += " AND ts>=?"; args.append(since)
        if ap:
            q += " AND (from_ap=? OR to_ap=?)"; args += [ap, ap]
        if before_id:
            q += " AND id<?"; args.append(before_id)
        q += " ORDER BY ts DESC, id DESC LIMIT ?"; args.append(limit)
        with self._lock:
            return _rows(self._db.execute(q, args))

    def count_events(self, mac: str, kinds: list[str], since: float) -> int:
        with self._lock:
            r = self._db.execute(
                f"SELECT COUNT(*) FROM events WHERE mac=? AND ts>=? AND kind IN ({','.join('?' * len(kinds))})",
                [mac, since, *kinds]).fetchone()
        return int(r[0])

    def roam_stats(self, since: float) -> dict[str, dict]:
        """Per-MAC counts of roams / disconnects / rejects since `since`."""
        with self._lock:
            rows = self._db.execute(
                """SELECT mac, kind, COUNT(*) n FROM events WHERE ts>=? AND mac IS NOT NULL
                   AND kind IN ('roam','switch','disconnect','reconnect','reject') GROUP BY mac, kind""",
                (since,)).fetchall()
            steer = self._db.execute(
                """SELECT mac, COUNT(*) FROM events WHERE ts>=? AND kind='disconnect' AND detail LIKE '%steering%'
                   GROUP BY mac""", (since,)).fetchall()
        out: dict[str, dict] = {}
        for mac, kind, n in rows:
            out.setdefault(mac, {})[kind] = n
        for mac, n in steer:
            out.setdefault(mac, {})["steer"] = n
        return out

    # ----- samples ------------------------------------------------------------
    def add_samples(self, rows: list[tuple]) -> None:
        if not rows:
            return
        with self._lock:
            self._db.executemany(
                "INSERT INTO samples(ts,mac,iface,ap,signal,tx_rate,rx_rate) VALUES(?,?,?,?,?,?,?)", rows)

    def samples(self, mac: str, since: float, until: float | None = None) -> list[dict]:
        q = "SELECT ts,iface,ap,signal,tx_rate,rx_rate FROM samples WHERE mac=? AND ts>=?"
        args: list[Any] = [mac, since]
        if until:
            q += " AND ts<=?"; args.append(until)
        q += " ORDER BY ts"
        with self._lock:
            return _rows(self._db.execute(q, args))

    def commit(self) -> None:
        with self._lock:
            self._db.commit()

    def prune(self, retention_days: int) -> None:
        cutoff = time.time() - retention_days * 86400
        with self._lock:
            self._db.execute("DELETE FROM samples WHERE ts<?", (cutoff,))
            self._db.execute("DELETE FROM events WHERE ts<?", (cutoff,))
            self._db.commit()
