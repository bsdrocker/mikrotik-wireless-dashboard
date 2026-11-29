# MikroTik Wireless Dashboard

A live dashboard for a MikroTik **CAPsMAN (wifi package / 802.11ax)** environment. It polls the
controller's REST API, keeps history in SQLite, and serves a single-page UI with:

- **Overview** – every AP (controller + CAPs) with state, board, version, per-radio band/channel/SSIDs
  and a dot per client coloured by signal quality; an SSID table; an issues panel; recent activity.
- **Clients** – searchable/sortable table: name (DHCP hostname / comment / your alias), SSID, AP + radio,
  band, signal with quality, TX/RX rate, connection time, traffic. Click a row for a detail drawer.
- **Journey** – per-client roaming history: the hop path (AP → AP with time and signal at each handoff),
  a *time-on-each-AP* timeline, a signal-strength chart coloured by AP, and the event log with the
  disconnect reason RouterOS logged. An *All activity* view shows roams by path, the most mobile
  clients, drops, auth failures and a filterable timeline.

Issues are detected continuously: AP offline, radio/SSID interface not running, client flapping
(≥ N roams in a window), repeated drops, authentication failures (wrong passphrase), weak signal,
unauthorized associations, controller unreachable.

```
┌──────────────┐  REST /rest/...   ┌───────────────────────────┐   SSE /api/stream   ┌──────────┐
│ CAPsMAN      │ ───────────────►  │ collector (FastAPI)       │ ──────────────────► │ browser  │
│ (cAP ax)     │  every 5 s        │  normalise → diff → events│   REST /api/...     │ UI       │
└──────────────┘                   │  SQLite: events, samples  │                     └──────────┘
```

## 1. Prepare the controller

On the cAP ax that runs CAPsMAN (RouterOS 7.x, `wifi` package):

```routeros
/user/group add name=dashboard policy=read,web,api,rest-api
/user add name=dashboard group=dashboard password="<strong password>"
```

The dashboard only reads. `rest-api` alone is **not** enough on RouterOS 7.25: the REST endpoint also
checks the legacy `api` and `web` policies and otherwise answers `std failure: not allowed (9)`.

`www-ssl` needs a certificate before it will complete a TLS handshake. A self-signed server
certificate cannot be created on its own (`sign` fails with *CA not found*), so make a tiny local CA:

```routeros
/ip/service enable www-ssl
/certificate add name=local-ca common-name=my-ca key-usage=key-cert-sign,crl-sign days-valid=3650
/certificate sign local-ca
/certificate add name=web common-name=<router-hostname> key-usage=tls-server
/certificate sign web ca=local-ca
/ip/service set www-ssl certificate=web
```

Leave `MT_VERIFY_TLS=false` (private CA), or use `http://` in `MT_URL` on a trusted LAN.

Hostnames come from `/ip/dhcp-server/lease`. If DHCP runs on another router, point `MT_DHCP_URL`
(+ user/pass) at it. Friendly names can also be set per MAC in `data/names.json`:

```json
{ "A2:11:22:33:44:01": "Josh iPhone", "A2:11:22:33:44:24": "Ring Doorbell" }
```

The file is re-read whenever it changes. The `comment` on a registration-table entry is used too.

## 2. Run it

### Docker (recommended)

```bash
cp .env.example .env     # edit MT_URL / MT_USER / MT_PASS
docker compose up -d --build
```

Open <http://localhost:8080>.

### On an existing compose host (macvlan, like the rest of your services)

```bash
sudo mkdir -p /opt/appdata/wifi-dashboard/data
sudo git clone <this repo> /opt/appdata/wifi-dashboard/src      # or rsync the checkout there
sudo cp /opt/appdata/wifi-dashboard/src/.env.example /opt/appdata/wifi-dashboard/.env
sudo chmod 600 /opt/appdata/wifi-dashboard/.env                   # then fill in MT_URL / MT_PASS / MT_DHCP_* / DASH_*
sudo chown -R 1000:1000 /opt/appdata/wifi-dashboard/data          # the container runs as uid 1000
```

Append the service block from [`deploy/docker-compose.macvlan.yml`](deploy/docker-compose.macvlan.yml)
to the host's `docker-compose.yml` (adjust `ipv4_address` to a free address on `container_net`), then:

```bash
sudo docker compose up -d --build wifi-dashboard
sudo docker compose logs -f wifi-dashboard
```

The container is read-only, runs as uid 1000, keeps IPv6 off, and only writes to `/data` (SQLite + names.json).
It listens on port 8080 at its macvlan address, e.g. `http://192.168.34.72:8080`. Put it behind
nginx-proxy-manager (proxy host → `192.168.34.72:8080`, *Websockets Support* on, so the live SSE stream
is not buffered) and set `DASH_USER` / `DASH_PASS` in `.env`: the dashboard has no other login.

To update later: `git pull` (or rsync) in `src`, then `docker compose up -d --build wifi-dashboard`.

### Locally

```bash
uv venv && uv pip install -e .      # or: python -m venv .venv && .venv/bin/pip install -e .
set -a; source .env; set +a
.venv/bin/uvicorn app.main:app --port 8080
```

### Demo / development without a router

```bash
MT_MOCK=1 .venv/bin/uvicorn app.main:app --port 8080 --reload
```

`MT_MOCK=1` simulates four cAP ax (one controller), two SSIDs, phones that wander between rooms, a
flapping doorbell, a sticky speaker, an intruder with a bad passphrase, and an AP that drops out
periodically. It exercises exactly the same parsing/diffing code as real data.

## 3. Configuration

All settings are environment variables (see `.env.example`):

| Variable | Default | Meaning |
|---|---|---|
| `MT_URL` | – | `https://<capsman-ip>` (or `http://`) |
| `MT_USER` / `MT_PASS` | `admin` / – | RouterOS user with `read,rest-api` |
| `MT_VERIFY_TLS` | `false` | Verify the controller's certificate |
| `MT_DHCP_URL` / `MT_DHCP_USER` / `MT_DHCP_PASS` | – | Optional second router for DHCP leases (hostnames) |
| `MT_POLL_INTERVAL` | `5` | Seconds between registration-table and log polls |
| `MT_SLOW_INTERVAL` | `30` | Seconds between AP / radio / interface / lease refreshes |
| `MT_SAMPLE_INTERVAL` | `15` | Seconds between stored signal samples per client |
| `MT_RETENTION_DAYS` | `7` | History kept in SQLite |
| `MT_WEAK_SIGNAL` | `-75` | dBm threshold for the weak-signal issue |
| `MT_FLAP_COUNT` / `MT_FLAP_WINDOW` | `4` / `300` | Roams within the window that count as flapping |
| `MT_DB_PATH` | `data/wifi.db` | SQLite file |
| `MT_NAMES_FILE` | `data/names.json` | Optional MAC → name aliases |
| `MT_MOCK` | `0` | Simulate instead of polling |
| `PORT` | `8080` | Listen port |
| `DASH_USER` / `DASH_PASS` | – | If set, the whole UI/API requires HTTP basic auth (`/api/health` stays open) |
| `TZ` | system | Timezone of the routers' clocks; **set it in Docker**, images default to UTC |

## 4. How the journey is built

RouterOS has no roaming history, so the dashboard derives it:

1. The **registration table** on the controller is polled every `MT_POLL_INTERVAL`. Each client's
   interface → AP mapping comes from `/interface/wifi/radio` (`cap` + `interface`), so CAP-provisioned
   interfaces are attributed to the right physical AP.
2. Between two polls: new MAC → **connect**; MAC gone → **disconnect**; interface changed to another AP
   → **roam**; to another radio on the same AP → **switch** (band change); uptime reset on the same
   interface → **reconnect** (a drop that happened between polls).
3. The controller's own log is the primary source. RouterOS 7.2x logs under the `wireless,info` topic:
   `MAC@iface(SSID) connected, signal strength -58, channel 5785/ax/Ce`,
   `MAC@iface(SSID) disconnected, <reason>, …` and, best of all,
   `MAC@iface(SSID) roamed to MAC@iface2(SSID), signal strength -67, channel …`. These become
   `connect` / `disconnect` (with reason, e.g. *didn't switch to better AP in time (steering)*) /
   `roam` events with exact timestamps. `caps,info` lines (`… joined`, `disconnected …, connection
   interrupted`) become AP up/down events. On the first poll the router's existing log history
   (up to its memory-log size, 1000 lines by default) is imported so the journey is populated at once.
   Poll-detected transitions are only recorded when the log did not report them.
4. A signal **sample** per client is stored every `MT_SAMPLE_INTERVAL`; it drives the signal chart and
   the time-on-AP timeline.

### Keeping more history on the router

The memory log holds 1000 lines; the dashboard polls it every few seconds so nothing is lost while it
runs, but a bigger buffer survives dashboard restarts better:

```routeros
/system logging action set memory memory-lines=5000
```

## 5. Adding SSIDs / APs

Nothing to configure. New CAPs appear as soon as CAPsMAN binds them; new SSIDs (e.g. `SalemHaven Guest`,
`SalemHaven IOT`) appear as soon as a configuration with that SSID is provisioned. APs that were seen
before but are missing now are shown as *missing* until they come back.

## 6. REST API

| Endpoint | Returns |
|---|---|
| `GET /api/snapshot` | Current normalised state (APs, interfaces, SSIDs, clients, issues, recent events) |
| `GET /api/stream` | Server-Sent Events: a `snapshot` event per poll |
| `GET /api/events?hours=&kind=&mac=&ap=&limit=` | Journey events (`roam,switch,connect,disconnect,reconnect,log-reject,ap-down,…`) |
| `GET /api/clients` | Every client ever seen |
| `GET /api/clients/{mac}?hours=` | Client + samples + events for the window |
| `GET /api/aps` | Every AP ever seen |
| `GET /api/health` | Poll status |

## 7. If something looks wrong against your device

The REST field names were written from the RouterOS 7 `wifi` package documentation and verified
against the mock; your firmware may differ slightly (e.g. CAP interface naming, `monitor` output).
Dump what your controller actually returns and compare:

```bash
set -a; source .env; set +a
.venv/bin/python -m app.probe > probe.json
```

Tests: `.venv/bin/python -m unittest discover -s tests`.

## 8. Troubleshooting the connection

| Symptom (shown in the header / `/api/health`) | Cause | Fix on the router |
|---|---|---|
| `TLS handshake ... failed: the www-ssl service has no certificate attached` | `www-ssl` is enabled but has no certificate, so the handshake aborts | `/certificate add name=web common-name=<router-hostname> key-usage=tls-server`, `/certificate sign web`, `/ip service set www-ssl certificate=web` — or use `http://` in `MT_URL` on a trusted LAN |
| `RouterOS refused the request: the user's group needs policy=…` | Group is missing `read`, `rest-api`, `api` or `web` (`std failure: not allowed (9)`) | `/user/group set dashboard policy=read,web,api,rest-api` |
| `authentication failed` | Wrong user/password, or the user has an `address=` restriction | `/user print detail` |
| `cannot connect` / `timeout` | Service disabled or firewalled | `/ip service print`, check `address=` on `www`/`www-ssl` and input firewall rules |
