#!/usr/bin/env python3
"""
Break adherence display — pygame framebuffer renderer.
Fetches from the central Cloudflare Worker. The Pi no longer runs a Node
server — it's now a pure display, identified by ?loc=<location>.
"""
import os, sys, time, threading, json, platform
from datetime import datetime
from urllib.request import urlopen, Request

# Cloudflare's bot protection rejects the default Python urllib UA with a 403.
# Send a normal-looking UA so the Worker accepts our requests.
USER_AGENT = 'break-dashboard-pi/1.0 (Raspberry Pi; Python urllib)'

def http_get(url, timeout=10):
    return urlopen(Request(url, headers={'User-Agent': USER_AGENT}), timeout=timeout)

ON_PI = platform.system() == 'Linux'

# Under X11 on the Pi, pygame auto-detects the driver when DISPLAY is set.
# We only hint at hiding the mouse cursor.
if ON_PI:
    os.environ.setdefault('SDL_NOMOUSE', '1')

import pygame

# ── Config ───────────────────────────────────────────────────────────────────
# Read Worker URL and location from environment so we don't bake them in.
# These are set in /home/pi/break-dashboard/.env on each Pi.
def _load_env():
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env')
    try:
        with open(env_path) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith('#') or '=' not in line:
                    continue
                k, v = line.split('=', 1)
                os.environ.setdefault(k.strip(), v.strip())
    except FileNotFoundError:
        pass

_load_env()

DASHBOARD_URL = os.environ.get('DASHBOARD_API_URL', '').rstrip('/')
LOCATION      = os.environ.get('LOCATION', '').strip()
if not DASHBOARD_URL or not LOCATION:
    print('ERROR: DASHBOARD_API_URL and LOCATION must be set in .env', file=sys.stderr)
    sys.exit(1)

API_URL            = f'{DASHBOARD_URL}/api/data?loc={LOCATION}'
REFRESH_SECS       = 60
BREAK_DURATION_MIN = 10

# ── Palette ───────────────────────────────────────────────────────────────────
BG       = (244, 245, 247)
WHITE    = (255, 255, 255)
DARK     = ( 26,  26,  46)
MID_GRAY = (136, 136, 136)
LT_GRAY  = (187, 187, 187)
BORDER   = (224, 224, 232)
HDR_BG   = (249, 249, 251)
ROW_LINE = (240, 240, 245)

OK_BG    = (220, 252, 231); OK_FG    = ( 22, 101,  52)
SOON_BG  = (254, 243, 199); SOON_FG  = (146,  64,  14)
BRK_BG   = (219, 234, 254); BRK_FG   = ( 30,  64, 175)
OVER_BG  = (254, 226, 226); OVER_FG  = (153,  27,  27)
RED      = (220,  38,  38)
BLUE     = ( 37,  99, 235)

# ── Shared state ──────────────────────────────────────────────────────────────
_lock     = threading.Lock()
_workers  = []
_missed   = 0
_updated  = None
_error    = None
_next_ref = time.time() + REFRESH_SECS
_messages = []
_theme    = {
    'ok':    {'fg': '#166534', 'bg': '#dcfce7'},
    'soon':  {'fg': '#92400e', 'bg': '#fef3c7'},
    'break': {'fg': '#1e40af', 'bg': '#dbeafe'},
    'over':  {'fg': '#991b1b', 'bg': '#fee2e2'},
}


def parse_iso(s):
    s = s.replace('+0000', '+00:00').replace('Z', '+00:00')
    return datetime.fromisoformat(s).timestamp()


def fmt_minutes(mins):
    if mins >= 60:
        return f'{mins // 60}h {mins % 60}m'
    return f'{mins}m'


def fetch():
    global _workers, _missed, _updated, _error, _next_ref, _messages, _theme
    try:
        with http_get(API_URL, timeout=10) as r:
            d = json.loads(r.read())
        with _lock:
            _workers  = d.get('workers', [])
            _missed   = d.get('totalMissed', 0)
            _updated  = d.get('updatedAt')
            _messages = [m for m in d.get('messages', []) if m.get('text', '').strip()]
            if d.get('theme'): _theme = {**_theme, **d['theme']}
            _error    = None
    except Exception as e:
        with _lock:
            _error = str(e)
    _next_ref = time.time() + REFRESH_SECS


def wait_for_server(max_seconds=120):
    # Now waits for internet + Worker reachability instead of the local Node server.
    print(f'Waiting for {DASHBOARD_URL}...')
    deadline = time.time() + max_seconds
    while time.time() < deadline:
        try:
            http_get(API_URL, timeout=5).close()
            print('Worker reachable.')
            return
        except Exception:
            time.sleep(2)
    print(f'ERROR: Worker unreachable within {max_seconds}s — exiting so autostart can relaunch.')
    sys.exit(1)

def fetch_loop():
    while True:
        fetch()
        time.sleep(REFRESH_SECS)


def make_font(size, bold=False):
    try:
        return pygame.font.SysFont('dejavusans', size, bold=bold)
    except Exception:
        return pygame.font.Font(None, size)


def hex_to_rgb(h):
    h = h.lstrip('#')
    return tuple(int(h[i:i+2], 16) for i in (0, 2, 4))

def wrap_text(font, text, max_w):
    words = text.split()
    lines, cur = [], []
    for word in words:
        test = ' '.join(cur + [word])
        if cur and font.size(test)[0] > max_w:
            lines.append(' '.join(cur))
            cur = [word]
        else:
            cur.append(word)
    if cur:
        lines.append(' '.join(cur))
    return lines

def draw_pill(surf, text, bg, fg, font, x, cy, w, h):
    r = pygame.Rect(x, cy - h // 2, w, h)
    pygame.draw.rect(surf, bg, r, border_radius=h // 2)
    ts = font.render(text, True, fg)
    surf.blit(ts, (x + (w - ts.get_width()) // 2, cy - ts.get_height() // 2))


def main():
    pygame.init()

    if ON_PI:
        # (0, 0) + FULLSCREEN → pygame uses the current X11 display resolution
        screen = pygame.display.set_mode((0, 0), pygame.FULLSCREEN)
        W, H = screen.get_size()
    else:
        W, H = 1280, 720  # windowed preview on Mac
        screen = pygame.display.set_mode((W, H))
    pygame.mouse.set_visible(False)

    # Fonts — sized in vh units to match the HTML's clamp(min, Nvh, max) rules
    def clamp_px(min_px, vh_frac, max_px):
        return max(min_px, min(int(H * vh_frac), max_px))

    f_title  = make_font(clamp_px(10, 0.012, 16), bold=True)   # BREAK ADHERENCE
    f_date   = make_font(clamp_px(22, 0.040, 64))              # Wednesday April 22
    f_clock  = make_font(clamp_px(13, 0.020, 30))              # 1:47:24 PM
    f_badge  = make_font(clamp_px(13, 0.018, 24), bold=True)   # 1 Missed Break

    # Compute row dimensions first (they drive the table fonts, like the HTML)
    FOOT_H         = clamp_px(10, 0.012, 16) + int(H * 0.03)
    TABLE_TOP      = int(H * 0.02)
    available_rows = H - TABLE_TOP - FOOT_H
    ROW_H          = available_rows // 16   # 1 header row + 15 data rows
    HDR_H          = ROW_H

    cell_font      = max(13, min(int(ROW_H * 0.30), int(W * 0.016), 40))
    f_hdr    = make_font(max(10, int(cell_font * 0.60)), bold=True)
    f_name   = make_font(int(cell_font * 1.35), bold=True)
    f_pill   = make_font(int(cell_font * 1.15), bold=True)
    f_missed = make_font(int(cell_font * 1.25), bold=True)
    f_foot   = make_font(clamp_px(10, 0.012, 16))

    # HTML body padding: 2vh 2.5vw; grid gap: 0 2vw; .left-col padding-right: 2vw
    BODY_PAD_X = int(W * 0.025)
    BODY_PAD_Y = int(H * 0.02)
    GAP_X      = int(W * 0.02)
    LEFT_PAD_R = int(W * 0.02)

    # Left column is sized to its widest possible date, just like CSS max-content
    widest_date  = f_date.render('Wednesday September 30', True, DARK)
    LEFT_CONTENT = max(int(W * 0.14), widest_date.get_width())
    DIVIDER_X    = BODY_PAD_X + LEFT_CONTENT + LEFT_PAD_R
    RIGHT_X      = DIVIDER_X + GAP_X
    RIGHT_W      = W - RIGHT_X - BODY_PAD_X

    COL_NAME = RIGHT_X + int(RIGHT_W * 0.02)
    COL_PILL = RIGHT_X + int(RIGHT_W * 0.42)
    COL_MISS = RIGHT_X + int(RIGHT_W * 0.86)

    pill_max_w = int(RIGHT_W * 0.40)   # full width at 3h
    pill_min_w = pill_max_w // 3        # 1/3 width at ≤30m

    TOP_Y = BODY_PAD_Y

    # Wait for server then start fetcher
    wait_for_server()
    fetch()
    threading.Thread(target=fetch_loop, daemon=True).start()

    clock = pygame.time.Clock()

    while True:
        for ev in pygame.event.get():
            if ev.type == pygame.QUIT:
                pygame.quit(); sys.exit()
            if ev.type == pygame.KEYDOWN and ev.key == pygame.K_ESCAPE:
                pygame.quit(); sys.exit()

        screen.fill(BG)
        now_ts = time.time()
        now_dt = datetime.now()

        with _lock:
            workers  = list(_workers)
            missed   = _missed
            updated  = _updated
            error    = _error
            nxt      = _next_ref
            messages = list(_messages)
            theme    = dict(_theme)

        # ── Left column ──────────────────────────────────────────────────────
        lx = BODY_PAD_X
        ly = TOP_Y

        s = f_title.render('BREAK ADHERENCE', True, MID_GRAY)
        screen.blit(s, (lx, ly))
        ly += s.get_height() + int(H * 0.012)

        s = f_date.render(now_dt.strftime('%A %B %-d'), True, DARK)
        screen.blit(s, (lx, ly))
        ly += s.get_height() + int(H * 0.006)

        s = f_clock.render(now_dt.strftime('%-I:%M:%S %p'), True, MID_GRAY)
        screen.blit(s, (lx, ly))
        ly += s.get_height() + int(H * 0.05)

        # Missed badge
        badge_text = f'{missed} Missed Break{"s" if missed != 1 else ""}'
        badge_col  = BLUE if missed > 0 else LT_GRAY
        bs  = f_badge.render(badge_text, True, badge_col)
        bw  = bs.get_width() + int(W * 0.022)
        bh  = bs.get_height() + int(H * 0.018)
        br  = pygame.Rect(lx, ly, bw, bh)
        pygame.draw.rect(screen, WHITE, br, border_radius=8)
        pygame.draw.rect(screen, badge_col, br, width=2, border_radius=8)
        screen.blit(bs, (lx + (bw - bs.get_width()) // 2, ly + (bh - bs.get_height()) // 2))
        ly += bh + int(H * 0.015)

        # Manager messages
        msg_w    = LEFT_CONTENT
        msg_padx = int(W * 0.012)
        msg_pady = int(H * 0.010)
        for msg in messages:
            fg_col = hex_to_rgb(msg.get('fg', '#000000'))
            bg_col = hex_to_rgb(msg.get('bg', '#ffffff'))
            lines  = wrap_text(f_name, msg['text'], msg_w - msg_padx * 2)
            line_h = f_name.get_height()
            box_h  = line_h * len(lines) + msg_pady * 2
            box_r  = pygame.Rect(lx, ly, msg_w, box_h)
            pygame.draw.rect(screen, bg_col, box_r, border_radius=10)
            pygame.draw.rect(screen, fg_col, box_r, width=2, border_radius=10)
            for j, line in enumerate(lines):
                ts = f_name.render(line, True, fg_col)
                screen.blit(ts, (lx + msg_padx, ly + msg_pady + j * line_h))
            ly += box_h + int(H * 0.010)

        # Divider
        pygame.draw.line(screen, BORDER, (DIVIDER_X, TOP_Y), (DIVIDER_X, H - BODY_PAD_Y), 1)

        # ── Right column — header ─────────────────────────────────────────────
        pygame.draw.rect(screen, HDR_BG, pygame.Rect(RIGHT_X, TOP_Y, RIGHT_W, HDR_H))
        pygame.draw.line(screen, BORDER, (RIGHT_X, TOP_Y + HDR_H), (RIGHT_X + RIGHT_W, TOP_Y + HDR_H), 1)

        for text, cx in [('EMPLOYEE', COL_NAME), ('TIME UNTIL BREAK', COL_PILL), ('MISSED TODAY', COL_MISS)]:
            s = f_hdr.render(text, True, LT_GRAY)
            screen.blit(s, (cx, TOP_Y + (HDR_H - s.get_height()) // 2))

        # ── Rows ──────────────────────────────────────────────────────────────
        for i, w in enumerate(workers[:15]):
            ry = TOP_Y + HDR_H + i * ROW_H
            cy = ry + ROW_H // 2

            if i > 0:
                pygame.draw.line(screen, ROW_LINE, (RIGHT_X, ry), (RIGHT_X + RIGHT_W, ry), 1)

            # Name
            s = f_name.render(w['name'], True, DARK)
            screen.blit(s, (COL_NAME, cy - s.get_height() // 2))

            # Break pill
            brk_started = w.get('breakStartedAt')
            status      = w.get('status', 'ok')
            pill_h      = int(ROW_H * 0.62)

            if brk_started:
                elapsed   = (now_ts - parse_iso(brk_started)) / 60
                remaining = BREAK_DURATION_MIN - elapsed
                if remaining > 0:
                    pill_text = f'{int(remaining) + 1}m'
                    pbg = hex_to_rgb(theme['break']['bg'])
                    pfg = hex_to_rgb(theme['break']['fg'])
                else:
                    over      = int(elapsed - BREAK_DURATION_MIN)
                    pill_text = f'{over}m over' if over > 0 else 'over'
                    pbg = hex_to_rgb(theme['over']['bg'])
                    pfg = hex_to_rgb(theme['over']['fg'])
                pill_w = pill_min_w
            else:
                mins      = w.get('minutesUntilBreak', 180)
                pill_text = fmt_minutes(mins)
                if status == 'soon':
                    pbg = hex_to_rgb(theme['soon']['bg'])
                    pfg = hex_to_rgb(theme['soon']['fg'])
                else:
                    pbg = hex_to_rgb(theme['ok']['bg'])
                    pfg = hex_to_rgb(theme['ok']['fg'])
                if mins <= 30:
                    pill_w = pill_min_w
                else:
                    ratio  = min(mins - 30, 150) / 150  # 0 at 30m → 1 at 180m
                    pill_w = int(pill_min_w + ratio * (pill_max_w - pill_min_w))

            draw_pill(screen, pill_text, pbg, pfg, f_pill, COL_PILL, cy, pill_w, pill_h)

            # Missed count
            m   = w.get('missedBreaks', 0)
            s   = f_missed.render(str(m), True, RED if m > 0 else LT_GRAY)
            screen.blit(s, (COL_MISS, cy - s.get_height() // 2))

        # ── Footer ────────────────────────────────────────────────────────────
        secs  = max(0, int(nxt - now_ts))
        parts = []
        if updated:
            try:
                ut = datetime.fromtimestamp(parse_iso(updated))
                parts.append(f'Last updated {ut.strftime("%-I:%M:%S %p")}')
            except Exception:
                pass
        parts.append(f'Refresh in {secs}s')
        s = f_foot.render('  ·  '.join(parts), True, LT_GRAY)
        screen.blit(s, (W - s.get_width() - BODY_PAD_X, H - s.get_height() - int(H * 0.02)))

        if error:
            es = f_foot.render(f'Could not load data: {error}', True, OVER_FG)
            screen.blit(es, (RIGHT_X, TOP_Y + 4))

        pygame.display.flip()
        clock.tick(2)


if __name__ == '__main__':
    main()
