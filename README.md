# Break Dashboard

![Break Dashboard screenshot](Mock.png)


A break-tracking dashboard for restaurants using the Toast POS. Each location runs a small Raspberry Pi connected to a back-of-house monitor. The Pi just renders — a single shared Cloudflare Worker handles authentication and proxies the Toast API.

## What it shows

- Every clocked-in employee, sorted by minutes until their next required break
- How many breaks they've taken so far
- How many breaks they've missed (per the configured interval — default 3 hours)
- Who's currently on break and for how long
- Two configurable banner messages with color theming (set per-location via `/admin`)

## Architecture

```
Each Pi (display only)          Cloudflare Worker            Toast POS API
  ┌─────────────────┐          ┌──────────────────┐         ┌──────────────┐
  │ display.py      │  HTTPS   │ /api/data        │  HTTPS  │ /labor/v1/   │
  │ ?loc=loc1       │ ───────► │   ?loc=loc1      │ ──────► │   timeEntries│
  │                 │          │   (looks up      │         │              │
  │ Browser admin   │ ───────► │    creds for     │         │ /auth/login  │
  │ ?loc=loc1       │          │    that loc)     │         │              │
  └─────────────────┘          └──────────────────┘         └──────────────┘
                                       │
                                       ▼
                               Workers KV (state)
                               • token cache (per loc)
                               • employee/job cache (per loc)
                               • messages + theme (per loc)
```

Pis never see Toast credentials. They live in Cloudflare Worker Secrets, named per-location.

## Repo layout

```
break-dashboard/
├── README.md                    # This file
├── .env.example                 # Template for the Pi-side .env (URL + LOCATION)
├── .gitignore
├── DEPLOYMENT.md                # Pi-side install guide (per location)
├── display.py                   # Pygame renderer that runs on each Pi
├── index.html                   # Standalone HTML dashboard (browser preview)
├── admin.html                   # Standalone HTML admin page (browser preview)
└── worker/                      # Cloudflare Worker (the backend for every Pi)
    ├── README.md                # Worker setup & ops guide
    ├── wrangler.toml            # Worker config
    ├── package.json
    ├── src/index.js             # Toast API client, break math, KV state
    └── public/
        ├── index.html           # Dashboard view served at /?loc=<location>
        └── admin.html           # Admin view served at /admin?loc=<location>
```

## Getting started

1. **Set up the Worker** — follow [`worker/README.md`](./worker/README.md). One-time setup: create a KV namespace, set the `ADMIN_PIN` secret, then add Toast credentials per location.
2. **Deploy a Pi** — follow [`DEPLOYMENT.md`](./DEPLOYMENT.md). Each Pi just needs the Worker URL and its location slug in a two-line `.env`.

## Daily use

Each location is identified by a `?loc=<slug>` query parameter on the Worker URL.

| Page | URL | Who uses it |
| --- | --- | --- |
| Dashboard | `https://<worker-url>/?loc=<slug>` | The Pi (kiosk display) |
| Admin | `https://<worker-url>/admin?loc=<slug>` | Managers, from any browser |

The admin page lets you set two banner messages and tweak the color theme for each status (`ok` / `soon` / `on-break` / `overdue`). It's gated by `ADMIN_PIN`, which is shared across all locations and set as a Worker secret during setup.

## License

MIT — see [LICENSE](./LICENSE).
