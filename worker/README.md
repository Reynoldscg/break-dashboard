# Break Dashboard — Cloudflare Worker

The shared backend for every restaurant's break dashboard. Replaces the Node server that used to run on each Pi.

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

The Pi never sees Toast credentials. They live in Cloudflare Secrets, named per-location.

## One-time setup

### 1. Install Wrangler (Cloudflare's CLI)

Wrangler v4+ is required — v3.x silently fails to upload static assets.

```bash
cd path/to/break-dashboard/worker
npm install
# If `npx wrangler --version` shows 3.x, force-upgrade:
npm install --save-dev wrangler@4
```

### 2. Log in to Cloudflare

```bash
npx wrangler login
```

(Free Cloudflare account is fine — the Worker free tier handles 100k requests/day. 7 Pis polling once a minute = ~10k/day, well under.)

### 3. Create the KV namespace

```bash
npx wrangler kv namespace create STATE
```

Output will look like:
```
🌀 Creating namespace with title "STATE"
✨ Success!
Add the following to your configuration file:
[[kv_namespaces]]
binding = "STATE"
id = "abc123def456..."
```

Copy that `id` value and paste it into `wrangler.toml`, replacing `REPLACE_WITH_KV_ID`.

### 4. Set the shared admin PIN

```bash
npx wrangler secret put ADMIN_PIN
# When prompted, enter a strong PIN (used by all locations)
```

### 5. Add credentials for each location

For each restaurant, set three secrets. Example for a location with slug `loc1`:

```bash
npx wrangler secret put TOAST_CLIENT_ID_LOC1
npx wrangler secret put TOAST_CLIENT_SECRET_LOC1
npx wrangler secret put TOAST_RESTAURANT_GUID_LOC1
```

Wrangler will prompt for the value of each. Repeat for every location, replacing `LOC1` with the location's slug (uppercase, no spaces — use underscores).

Optional per-location excluded names:
```bash
npx wrangler secret put EXCLUDED_NAMES_LOC1
# Enter comma-separated list of names specific to this location
```

### 6. Deploy

```bash
npx wrangler deploy
```

Output will show the public URL, e.g. `https://break-dashboard.<your-subdomain>.workers.dev`.

That's the URL every Pi uses. The Pi's `.env` gets:
```
DASHBOARD_API_URL=https://break-dashboard.<your-subdomain>.workers.dev
LOCATION=loc1
```

## Daily ops

### Add a new restaurant (after initial setup)

```bash
npx wrangler secret put TOAST_CLIENT_ID_LOC2
npx wrangler secret put TOAST_CLIENT_SECRET_LOC2
npx wrangler secret put TOAST_RESTAURANT_GUID_LOC2
# No redeploy needed — the Worker picks up new secrets immediately.
```

Then on the new Pi, set `LOCATION=loc2` in its `.env` and that's it.

### Update the dashboard code

```bash
# Edit src/index.js or public/*.html
npx wrangler deploy
# All 7 Pis pick up the change automatically on their next fetch.
```

### Watch live logs (debug a flaky location)

```bash
npx wrangler tail
```

You'll see every request from every Pi in real time, with the location and any errors.

### Rotate a Toast credential

```bash
npx wrangler secret put TOAST_CLIENT_SECRET_LOC1
# Enter new value
# Worker uses it on the next request — no Pi changes needed
```

### List configured locations

Visit `https://<worker-url>/api/locations` — returns JSON list of every location that has credentials set.

## Gotchas

### Cloudflare bot protection (403 on default user-agents)

Cloudflare blocks generic user-agents like `Python-urllib/X.Y` and UptimeRobot's free-tier crawler from the Worker. Two consequences:

1. **`display.py` sends a custom UA** (`break-dashboard-pi/1.0 ...`) — do not remove the `User-Agent` header from its `urlopen` calls.
2. **UptimeRobot monitors should point at the homepage URL** (`/?loc=<loc>`) rather than `/api/data?loc=<loc>` — Cloudflare serves HTML to any UA but rate-limits API endpoints harder.

### Adding a new location requires no redeploy

Secrets are read live from the env at request time. After `wrangler secret put ...` succeeds, the new location is immediately usable.

## Local development

```bash
npx wrangler dev
```

Runs the Worker on `http://localhost:8787` using your real Cloudflare secrets. Useful for testing changes before deploying.

## File layout

```
worker/
├── wrangler.toml      # Worker config (binding names, KV id, env vars)
├── package.json       # wrangler dependency
├── src/
│   └── index.js       # The Worker code (Toast API, break math, KV state)
└── public/
    ├── index.html     # Dashboard view (served at /?loc=loc1)
    └── admin.html     # Admin view (served at /admin?loc=loc1)
```
