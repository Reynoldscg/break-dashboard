// Break Dashboard — Cloudflare Worker
//
// Replaces the Node server that used to run on each Pi. All Toast API calls,
// token management, and break-status math now happen here. Each Pi sends
// ?loc=<location> on every request; this worker looks up that location's
// Toast credentials (stored as Cloudflare Secrets) and proxies through.

const TOAST_BASE = 'https://ws-api.toasttab.com';
const DEFAULT_THEME = {
  ok:    { fg: '#166534', bg: '#dcfce7' },
  soon:  { fg: '#92400e', bg: '#fef3c7' },
  break: { fg: '#1e40af', bg: '#dbeafe' },
  over:  { fg: '#991b1b', bg: '#fee2e2' },
};
const DEFAULT_MSG = { text: '', fg: '#000000', bg: '#ffffff' };

// ---------------------------------------------------------------------------
// Entrypoint
// ---------------------------------------------------------------------------
export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const path = url.pathname;
    const loc = (url.searchParams.get('loc') || '').toLowerCase().trim();

    try {
      if (path === '/api/data')      return json(await getDashboardData(env, ctx, loc));
      if (path === '/api/raw')       return json(await getRawEntries(env, ctx, loc));
      if (path === '/api/employees') return json(await getEmployeeNames(env, ctx, loc));
      if (path === '/api/messages')  return json(await getMessages(env, loc));
      if (path === '/admin/save' && request.method === 'POST') {
        return json(await saveAdmin(env, loc, await request.json()));
      }
      if (path === '/api/locations') return json({ locations: listLocations(env) });
      // Everything else falls through to the [assets] binding (index.html / admin.html)
      return env.ASSETS.fetch(request);
    } catch (e) {
      return json({ error: e.message || String(e) }, 500);
    }
  },
};

function json(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      'Content-Type': 'application/json',
      'Cache-Control': 'no-store',
      'Access-Control-Allow-Origin': '*',
    },
  });
}

// ---------------------------------------------------------------------------
// Per-location credentials — pulled from Secrets at request time
// ---------------------------------------------------------------------------
// Secret naming convention (all uppercase):
//   TOAST_CLIENT_ID_<LOC>       e.g. TOAST_CLIENT_ID_LOC1
//   TOAST_CLIENT_SECRET_<LOC>
//   TOAST_RESTAURANT_GUID_<LOC>
//   EXCLUDED_NAMES_<LOC>        (optional, comma-separated)
//   ADMIN_PIN                   (single shared PIN across locations)
function credsFor(env, loc) {
  if (!loc) throw new Error('Missing ?loc= parameter');
  const key = loc.toUpperCase().replace(/[^A-Z0-9]/g, '_');
  const clientId     = env[`TOAST_CLIENT_ID_${key}`];
  const clientSecret = env[`TOAST_CLIENT_SECRET_${key}`];
  const restaurantId = env[`TOAST_RESTAURANT_GUID_${key}`];
  if (!clientId || !clientSecret || !restaurantId) {
    throw new Error(`No credentials configured for location "${loc}"`);
  }
  const perLocExcl = env[`EXCLUDED_NAMES_${key}`] || '';
  const globalExcl = env.EXCLUDED_NAMES_GLOBAL || '';
  const excluded = new Set(
    (globalExcl + ',' + perLocExcl).split(',').map(s => s.trim()).filter(Boolean)
  );
  return { clientId, clientSecret, restaurantId, excluded, key };
}

function listLocations(env) {
  const prefix = 'TOAST_CLIENT_ID_';
  return Object.keys(env)
    .filter(k => k.startsWith(prefix))
    .map(k => k.slice(prefix.length).toLowerCase())
    .sort();
}

// ---------------------------------------------------------------------------
// Toast HTTP helper
// ---------------------------------------------------------------------------
async function toastRequest(method, urlPath, body, token, restaurantId) {
  const headers = { 'Content-Type': 'application/json' };
  if (token) headers['Authorization'] = `Bearer ${token}`;
  if (restaurantId) headers['Toast-Restaurant-External-ID'] = restaurantId;

  const res = await fetch(TOAST_BASE + urlPath, {
    method,
    headers,
    body: body ? JSON.stringify(body) : undefined,
    // Workers' fetch is HTTPS-by-default with a real CA bundle, no agent needed
  });

  const raw = await res.text();
  if (!res.ok) {
    throw new Error(`Toast API HTTP ${res.status} (${method} ${urlPath}): ${raw.slice(0, 200) || '(empty body)'}`);
  }
  try { return JSON.parse(raw); }
  catch { throw new Error(`Parse error ${res.status} (${method} ${urlPath}): ${raw.slice(0, 200) || '(empty body)'}`); }
}

// ---------------------------------------------------------------------------
// Token cache (KV, keyed by location)
// ---------------------------------------------------------------------------
async function getToken(env, ctx, loc, creds) {
  const kvKey = `token:${loc}`;
  const cached = await env.STATE.get(kvKey, { type: 'json' });
  if (cached && cached.expiresAt > Date.now() + 60_000) {
    return cached.token;
  }
  const res = await toastRequest('POST', '/authentication/v1/authentication/login', {
    clientId: creds.clientId,
    clientSecret: creds.clientSecret,
    userAccessType: 'TOAST_MACHINE_CLIENT',
  }, null, null);
  const t = res.token || res;
  const ttlSeconds = Math.max(120, (t.expiresIn || 3600) - 60);
  const entry = { token: t.accessToken, expiresAt: Date.now() + ttlSeconds * 1000 };
  // Store with KV TTL just under the Toast expiry — KV requires minimum 60s
  ctx.waitUntil(env.STATE.put(kvKey, JSON.stringify(entry), { expirationTtl: ttlSeconds }));
  return t.accessToken;
}

// ---------------------------------------------------------------------------
// Employee/job cache (KV, 24h TTL per location)
// ---------------------------------------------------------------------------
async function getReferenceData(env, ctx, loc, creds) {
  const kvKey = `ref:${loc}`;
  const cached = await env.STATE.get(kvKey, { type: 'json' });
  if (cached) return cached;

  const token = await getToken(env, ctx, loc, creds);
  const [employees, jobs] = await Promise.all([
    toastRequest('GET', '/labor/v1/employees', null, token, creds.restaurantId),
    toastRequest('GET', '/labor/v1/jobs',      null, token, creds.restaurantId),
  ]);
  const employeeMap = {};
  for (const e of (employees || [])) {
    employeeMap[e.guid] = `${e.firstName || ''} ${e.lastName || ''}`.trim() || 'Unknown';
  }
  const jobMap = {};
  for (const j of (jobs || [])) {
    jobMap[j.guid] = j.title || 'Unknown';
  }
  const ref = { employees: employeeMap, jobs: jobMap };
  ctx.waitUntil(env.STATE.put(kvKey, JSON.stringify(ref), { expirationTtl: 24 * 3600 }));
  return ref;
}

// ---------------------------------------------------------------------------
// Time entries (no cache — we want freshness, and the Pi is the only caller)
// ---------------------------------------------------------------------------
function todayBusinessDate() {
  const now = new Date();
  // Convert UTC → Pacific (America/Los_Angeles).
  // Workers don't ship full ICU data; Intl with timeZone works for the
  // current date conversion which is all we need.
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/Los_Angeles',
    year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', hour12: false,
  }).formatToParts(now);
  const get = (t) => parts.find(p => p.type === t).value;
  let yyyy = get('year'), mm = get('month'), dd = get('day');
  const hh = parseInt(get('hour'));
  if (hh < 4) {
    // Before 4 AM Pacific, business day is still "yesterday"
    const yesterday = new Date(now.getTime() - 24 * 3600_000);
    const yParts = new Intl.DateTimeFormat('en-US', {
      timeZone: 'America/Los_Angeles',
      year: 'numeric', month: '2-digit', day: '2-digit',
    }).formatToParts(yesterday);
    yyyy = yParts.find(p => p.type === 'year').value;
    mm   = yParts.find(p => p.type === 'month').value;
    dd   = yParts.find(p => p.type === 'day').value;
  }
  return `${yyyy}${mm}${dd}`;
}

async function fetchTimeEntries(env, ctx, loc, creds) {
  const token = await getToken(env, ctx, loc, creds);
  return await toastRequest(
    'GET',
    `/labor/v1/timeEntries?businessDate=${todayBusinessDate()}&includeMissedBreaks=true`,
    null,
    token,
    creds.restaurantId,
  );
}

// ---------------------------------------------------------------------------
// Break-status math (lifted from server.js — same logic, no behavior change)
// ---------------------------------------------------------------------------
function computeBreakStatus(entry, now, breakIntervalHrs) {
  const shiftStart = new Date(entry.inDate);
  const hoursWorked = (now - shiftStart.getTime()) / 3_600_000;
  const breaks = entry.breaks || [];

  const completedBreaks = breaks.filter(b => b.outDate);
  const breaksTaken = completedBreaks.length;
  const onBreak = breaks.some(b => b.inDate && !b.outDate);

  const breakStartHours = completedBreaks
    .map(b => (new Date(b.inDate).getTime() - shiftStart.getTime()) / 3_600_000)
    .sort((a, b) => a - b);

  const breaksDue = Math.floor(hoursWorked / breakIntervalHrs);
  let missedBreaks = 0;
  for (let i = 1; i <= breaksDue; i++) {
    const windowEnd = i * breakIntervalHrs;
    const takenInWindow = breakStartHours.filter(h => h <= windowEnd).length;
    if (takenInWindow < i) missedBreaks++;
  }

  let minutesUntilBreak = null;
  if (!onBreak) {
    const allBreaks = breaks.filter(b => b.inDate);
    const lastBreakInMs = allBreaks.length > 0
      ? Math.max(...allBreaks.map(b => new Date(b.inDate).getTime()))
      : shiftStart.getTime();
    const hoursSinceRef = (now - lastBreakInMs) / 3_600_000;
    const nextBreakAt = (Math.floor(hoursSinceRef / breakIntervalHrs) + 1) * breakIntervalHrs;
    minutesUntilBreak = Math.round((nextBreakAt - hoursSinceRef) * 60);
  }

  let status = 'ok';
  if (onBreak) status = 'on-break';
  else if (minutesUntilBreak <= 30) status = 'soon';

  return { hoursWorked, breaksTaken, missedBreaks, minutesUntilBreak, onBreak, status };
}

// ---------------------------------------------------------------------------
// Top-level: assemble dashboard data
// ---------------------------------------------------------------------------
async function getDashboardData(env, ctx, loc) {
  const creds = credsFor(env, loc);
  const breakIntervalHrs = parseFloat(env.BREAK_INTERVAL_HOURS || '3');

  const [entries, ref, state] = await Promise.all([
    fetchTimeEntries(env, ctx, loc, creds),
    getReferenceData(env, ctx, loc, creds),
    getMessages(env, loc),
  ]);

  const now = Date.now();
  const workers = [];
  let totalMissed = 0;

  for (const entry of (entries || [])) {
    const name = ref.employees[entry.employeeReference?.guid] || 'Unknown';
    if (creds.excluded.has(name)) continue;

    const isClockedIn = entry.outDate === null;
    const refTime = isClockedIn ? now : new Date(entry.outDate).getTime();
    const { hoursWorked, missedBreaks, minutesUntilBreak, status } = computeBreakStatus(entry, refTime, breakIntervalHrs);
    totalMissed += missedBreaks;

    if (isClockedIn) {
      const job = ref.jobs[entry.jobReference?.guid] || '';
      const activeBreak = (entry.breaks || []).find(b => b.inDate && !b.outDate);
      workers.push({
        name,
        job,
        shiftStart: entry.inDate,
        hoursWorked: Math.round(hoursWorked * 10) / 10,
        minutesUntilBreak,
        missedBreaks,
        status,
        breakStartedAt: activeBreak ? activeBreak.inDate : null,
      });
    }
  }

  workers.sort((a, b) => {
    if (a.minutesUntilBreak === null) return 1;
    if (b.minutesUntilBreak === null) return -1;
    return a.minutesUntilBreak - b.minutesUntilBreak;
  });

  return {
    location: loc,
    workers,
    totalMissed,
    updatedAt: new Date().toISOString(),
    messages: state.messages,
    theme: state.theme,
  };
}

async function getRawEntries(env, ctx, loc) {
  const creds = credsFor(env, loc);
  const [entries, ref] = await Promise.all([
    fetchTimeEntries(env, ctx, loc, creds),
    getReferenceData(env, ctx, loc, creds),
  ]);
  return (entries || []).filter(e => e.outDate === null).map(e => ({
    name: ref.employees[e.employeeReference?.guid] || 'Unknown',
    inDate: e.inDate,
    breaks: e.breaks || [],
  }));
}

async function getEmployeeNames(env, ctx, loc) {
  const creds = credsFor(env, loc);
  const ref = await getReferenceData(env, ctx, loc, creds);
  return Object.values(ref.employees).sort();
}

// ---------------------------------------------------------------------------
// Messages + theme (KV, keyed by location)
// ---------------------------------------------------------------------------
async function getMessages(env, loc) {
  if (!loc) return { messages: [{ ...DEFAULT_MSG }, { ...DEFAULT_MSG }], theme: DEFAULT_THEME };
  const kvKey = `msg:${loc}`;
  const cached = await env.STATE.get(kvKey, { type: 'json' });
  if (cached) {
    return {
      messages: cached.messages || [{ ...DEFAULT_MSG }, { ...DEFAULT_MSG }],
      theme: { ...DEFAULT_THEME, ...(cached.theme || {}) },
    };
  }
  return { messages: [{ ...DEFAULT_MSG }, { ...DEFAULT_MSG }], theme: DEFAULT_THEME };
}

async function saveAdmin(env, loc, body) {
  if (!loc) throw new Error('Missing ?loc= parameter');
  if (body.pin !== env.ADMIN_PIN) {
    return { error: 'Incorrect PIN', status: 403 };
  }
  const hex = /^#[0-9a-f]{6}$/i;
  const messages = (body.messages || []).slice(0, 2).map(m => ({
    text: String(m.text || '').slice(0, 300),
    fg: hex.test(m.fg) ? m.fg : '#000000',
    bg: hex.test(m.bg) ? m.bg : '#ffffff',
  }));
  while (messages.length < 2) messages.push({ ...DEFAULT_MSG });

  const theme = {};
  for (const key of ['ok', 'soon', 'break', 'over']) {
    const t = body.theme && body.theme[key];
    if (t && hex.test(t.fg) && hex.test(t.bg)) theme[key] = { fg: t.fg, bg: t.bg };
    else theme[key] = DEFAULT_THEME[key];
  }

  await env.STATE.put(`msg:${loc}`, JSON.stringify({ messages, theme }));
  return { ok: true };
}
