# Deploy Break Dashboard to a Raspberry Pi Zero 2W

Per-location install plan. The Pi is now display-only — all Toast API work happens in the [Cloudflare Worker](./worker/README.md). Set up the Worker first, then deploy Pis using these steps.

## Architecture summary

- **Worker** (one, shared across all locations) holds Toast credentials and proxies API calls.
- **Pi** (one per restaurant) runs only X11 + pygame, fetches from `https://<worker-url>/api/data?loc=<location>`.
- **Hardware watchdog** on the Pi auto-reboots if the kernel hangs.

## Per-Location Information to Collect

Before starting each new Pi install, gather:

| Item | Source | Example |
|---|---|---|
| Restaurant name | Owner | "Your Restaurant Name" |
| Location slug (lowercase, no spaces) | You decide | `loc1` |
| Hostname | You decide | `breakdash-loc1` |
| WiFi SSID + password | On-site staff | — |
| Toast credentials | Add as Worker secrets (see [worker/README.md](./worker/README.md)) | — |

`ADMIN_PIN` is a single shared value stored as a Worker secret. Pick a strong value when you run `wrangler secret put ADMIN_PIN`.

---

## Step 1 — Flash Pi OS Lite

Use Raspberry Pi Imager on your Mac:
- OS: **Raspberry Pi OS Lite (64-bit)**
- Click the gear icon (Advanced options) and set:
  - **Hostname:** `breakdash-<location>` (e.g., `breakdash-loc1`)
  - **Enable SSH** with username `pi` and a strong password
  - **WiFi:** SSID + password for the restaurant
  - **Locale:** US, `America/Los_Angeles` timezone
- Write to SD card

## Step 2 — First boot & SSH access

1. Insert SD card, plug in power
2. Wait ~2 minutes for first boot
3. From your Mac, find the Pi's IP on the local network (router admin page, or `arp -a | grep raspberry`)
4. SSH in: `ssh pi@<local-ip>`

## Step 3 — Install Tailscale

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
```

Click the printed URL on your Mac to authenticate. Note the assigned Tailscale IP.

## Step 4 — Configure auto-login to tty1

```bash
sudo raspi-config
```

Navigate: **System Options → Boot / Auto Login → Console Autologin**, then exit. Don't reboot yet.

## Step 5 — Install required packages

The Pi no longer needs Node — only the display stack:

```bash
sudo apt update
sudo apt install -y \
  xserver-xorg \
  xinit \
  x11-xserver-utils \
  openbox \
  unclutter \
  python3-pygame \
  fonts-dejavu-core \
  watchdog
```

| Package | Purpose |
|---|---|
| `xserver-xorg` | X11 display server |
| `xinit` | Provides `startx` |
| `x11-xserver-utils` | Provides `xset` (disable screen blanking) |
| `openbox` | Lightweight window manager |
| `unclutter` | Hides idle mouse cursor |
| `python3-pygame` | Display renderer |
| `fonts-dejavu-core` | DejaVu Sans for pygame |
| `watchdog` | Hardware watchdog daemon (recovers from kernel hangs) |

## Step 6 — Copy display.py + .env template

From your Mac:

```bash
scp path/to/break-dashboard/display.py pi@<tailscale-ip>:~/break-dashboard/display.py
```

(You only need `display.py` now — `server.js`, `index.html`, `admin.html` are served by the Worker.)

## Step 7 — Create `.env` for this location

On the Pi:

```bash
mkdir -p ~/break-dashboard
nano ~/break-dashboard/.env
```

Paste, replacing values:

```
DASHBOARD_API_URL=https://break-dashboard.<your-subdomain>.workers.dev
LOCATION=loc1
```

That's it. Two lines. No Toast credentials on the Pi.

## Step 8 — Configure auto-start of the display

```bash
# ~/.bash_profile — startx on tty1 only
cat > ~/.bash_profile << 'EOF'
if [ "$(tty)" = "/dev/tty1" ]; then
  startx -- -nocursor
fi
EOF

# ~/.xinitrc — launches openbox
cat > ~/.xinitrc << 'EOF'
exec openbox-session
EOF
chmod +x ~/.xinitrc

# ~/.config/openbox/autostart — waits for internet, runs pygame in restart loop
mkdir -p ~/.config/openbox
cat > ~/.config/openbox/autostart << 'EOF'
xset s off
xset s noblank
xset -dpms
unclutter -idle 0 &

while true; do
  until ping -c 1 -W 5 1.1.1.1 > /dev/null 2>&1; do
    sleep 2
  done
  python3 /home/pi/break-dashboard/display.py
  sleep 5
done &
EOF
```

## Step 9 — Disable WiFi power management

Without this, the Pi's radio sleeps during idle and drops off the network.

```bash
sudo bash -c 'echo -e "[connection]\nwifi.powersave = 2" > /etc/NetworkManager/conf.d/wifi-powersave-off.conf'
sudo systemctl restart NetworkManager
```

## Step 10 — Enable hardware watchdog

Reduces GPU memory (frees ~48MB for the rest of the system) and enables the BCM watchdog timer:

```bash
sudo bash -c 'echo gpu_mem=16 >> /boot/firmware/config.txt'
sudo bash -c 'echo dtparam=watchdog=on >> /boot/firmware/config.txt'

sudo bash -c 'cat > /etc/watchdog.conf << EOF
watchdog-device = /dev/watchdog
watchdog-timeout = 15
interval = 10
max-load-1 = 24
EOF'

sudo systemctl enable watchdog
```

If the kernel hangs for more than 15 seconds, the watchdog chip hard-resets the Pi — no physical intervention needed.

## Step 11 — Add cron jobs (daily reboot + network watchdog)

```bash
(crontab -l 2>/dev/null; echo '0 4 * * * sudo reboot'; echo '*/5 * * * * ping -c 3 -W 5 8.8.8.8 > /dev/null 2>&1 || sudo reboot') | crontab -
```

Three layers of recovery now in place:
- **Hardware watchdog** — recovers from full kernel hangs
- **5-minute network watchdog** — reboots if internet is unreachable
- **4 AM daily reboot** — clears any accumulated state overnight

## Step 12 — Add UptimeRobot monitor

Free blackbox monitoring — alerts you by email if the location goes dark.

1. Sign up at [uptimerobot.com](https://uptimerobot.com) (free, 50 monitors)
2. **Add New Monitor** → HTTP(s)
3. URL: `https://break-dashboard.<your-subdomain>.workers.dev/?loc=<location>`
   (Use the homepage URL, not `/api/data` — Cloudflare's bot protection blocks UptimeRobot's free-tier UA on API endpoints.)
4. Interval: 5 minutes
5. Add your email as the alert contact

You get an email within 5 minutes if anything breaks the user-visible dashboard.

## Step 13 — First reboot and verification

```bash
sudo reboot
```

After ~60 seconds the dashboard should appear on the connected monitor. From your Mac, verify:

```bash
# Worker is reachable from outside (test the public URL directly)
curl -s "https://break-dashboard.<your-subdomain>.workers.dev/api/data?loc=loc1" | python3 -m json.tool | head -20

# Pi processes are healthy
ssh pi@<tailscale-ip> "ps aux | grep -E 'Xorg|openbox|python3 /home' | grep -v grep"
```

---

## Files Created on Each Pi

| File | Purpose |
|---|---|
| `~/break-dashboard/.env` | Worker URL + location slug (2 lines) |
| `~/break-dashboard/display.py` | pygame renderer |
| `~/.bash_profile` | Auto-startx on tty1 |
| `~/.xinitrc` | Launch openbox |
| `~/.config/openbox/autostart` | Wait for internet + run pygame in restart loop |
| `/etc/NetworkManager/conf.d/wifi-powersave-off.conf` | Keep WiFi radio awake |
| `/etc/watchdog.conf` | Hardware watchdog config |
| `crontab` (user pi) | Daily 4 AM reboot + 5-min network watchdog |
| `/boot/firmware/config.txt` | `gpu_mem=16`, `dtparam=watchdog=on` |

---

## Troubleshooting

### Dashboard shows "Could not load data"

The Worker, not the Pi, is the source of truth. From your Mac:
```bash
curl -s "https://break-dashboard.<your-subdomain>.workers.dev/api/data?loc=<location>"
```

If this returns an error, check Worker logs:
```bash
cd worker && npx wrangler tail
```

Common Worker errors:
- `No credentials configured for location "<loc>"` — secrets weren't set for that location, see [worker/README.md](./worker/README.md)
- `Toast API HTTP 401` — credential rotation happened; re-run `wrangler secret put`

### Pi is offline (Tailscale shows it as offline)

The hardware watchdog should auto-recover within 15 seconds for kernel hangs. If it stays offline >5 minutes, the cron watchdog will reboot it. If it's still offline after 10 minutes, the WiFi may have dropped to a state that survives reboots — physical intervention may be needed.

---

## Verification Checklist

- [ ] Worker URL responds: `curl https://<worker-url>/api/data?loc=<location>` returns JSON with workers
- [ ] Worker URL admin page loads: `https://<worker-url>/admin?loc=<location>` accepts the configured `ADMIN_PIN`
- [ ] Physical monitor shows the dashboard with correct date/time/workers
- [ ] After `sudo reboot`, dashboard comes back automatically within 60 seconds
- [ ] Tailscale device shared with your team's account
- [ ] `EXCLUDED_NAMES_<LOC>` secret refined for any location-specific accounts
- [ ] Hardware watchdog is running: `systemctl status watchdog` shows active
- [ ] UptimeRobot monitor for this location is green
