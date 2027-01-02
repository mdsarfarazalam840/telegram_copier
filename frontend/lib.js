// Pure helpers for the copy-desk dashboard. No DOM, no network - unit-tested.

export const DEFAULT_SETTINGS = {
  repo: 'mdsarfarazalam840/telegram_copier',
  token: '',
  intervalMs: 15000,
};

export function normalizeSettings(raw) {
  const value = raw && typeof raw === 'object' ? raw : {};
  const repo = String(value.repo || DEFAULT_SETTINGS.repo).trim().replace(/^\/+|\/+$/g, '');
  const rawAuth = value.token;
  const token = rawAuth === undefined ? '' : String(rawAuth).trim();
  const intervalMs = Math.min(120000, Math.max(5000, Number(value.intervalMs) || DEFAULT_SETTINGS.intervalMs));
  return { repo: repo || DEFAULT_SETTINGS.repo, token, intervalMs };
}

export function feedUrl(repo) {
  return `https://raw.githubusercontent.com/${repo}/copier-feed/feed.json`;
}

export function runsUrl(repo, perPage = 30) {
  return `https://api.github.com/repos/${repo}/actions/runs?per_page=${perPage}`;
}

export function formatNumber(value) {
  if (value === null || value === undefined || value === '' || Number.isNaN(Number(value))) return '—';
  return Number(value).toLocaleString('en-US');
}

export function relativeTime(iso, now = Date.now()) {
  const then = Date.parse(iso || '');
  if (Number.isNaN(then)) return '—';
  const diff = Math.max(0, now - then);
  const s = Math.round(diff / 1000);
  if (s < 10) return 'just now';
  if (s < 60) return `${s}s ago`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m}m ago`;
  const h = Math.round(m / 60);
  if (h < 48) return `${h}h ago`;
  return `${Math.round(h / 24)}d ago`;
}

export function humanDuration(ms) {
  if (!Number.isFinite(ms) || ms < 0) return '—';
  const totalMinutes = Math.floor(ms / 60000);
  if (totalMinutes < 1) return `${Math.max(1, Math.round(ms / 1000))}s`;
  const h = Math.floor(totalMinutes / 60);
  const m = totalMinutes % 60;
  if (h === 0) return `${m}m`;
  return m === 0 ? `${h}h` : `${h}h ${m}m`;
}

const RUN_STATES = new Set(['in_progress', 'queued', 'pending', 'waiting', 'requested', 'completed']);

/** Normalise a GitHub Actions run into the small shape the page renders. */
export function normalizeRun(raw) {
  const run = raw && typeof raw === 'object' ? raw : {};
  const status = RUN_STATES.has(run.status) ? run.status : 'completed';
  const active = status !== 'completed';
  const conclusion = run.conclusion || null;
  let state = 'completed';
  if (active) state = status === 'in_progress' ? 'running' : 'queued';
  else if (conclusion === 'success') state = 'ok';
  else if (conclusion === 'cancelled' || conclusion === 'skipped') state = 'skipped';
  else state = 'failed';
  return {
    id: run.id,
    name: run.name || '',
    workflow: run.path || '',
    state,
    status,
    conclusion,
    createdAt: run.created_at || '',
    updatedAt: run.updated_at || '',
    runStartedAt: run.run_started_at || run.created_at || '',
    url: run.html_url || '',
    event: run.event || '',
  };
}

/** Keep only the copier-loop and watchdog runs, newest first. */
export function splitRuns(payload) {
  const list = Array.isArray(payload?.workflow_runs) ? payload.workflow_runs : [];
  const all = list.map(normalizeRun).sort((a, b) => Date.parse(b.createdAt) - Date.parse(a.createdAt));
  const isCopier = (r) => /copier-loop/i.test(r.workflow) || /copier loop/i.test(r.name);
  const isWatchdog = (r) => /copier-watchdog/i.test(r.workflow) || /watchdog/i.test(r.name);
  return {
    copier: all.filter(isCopier),
    watchdog: all.filter(isWatchdog),
  };
}

/** The headline state of the whole desk. */
export function deskState({ feed, copierRuns, error }) {
  if (error && !feed) return { word: 'Unreachable', tone: 'bad', sub: error };
  const stats = feed?.stats || null;
  const latest = (copierRuns && copierRuns[0]) || null;
  if (latest && latest.state === 'running') {
    return { word: 'Copying', tone: 'live', sub: 'a copier run is in progress' };
  }
  if (latest && latest.state === 'queued') {
    return { word: 'Waiting', tone: 'warm', sub: 'next run is queued behind the current one' };
  }
  if (latest && latest.state === 'failed') {
    return { word: 'Halted', tone: 'bad', sub: 'the last copier run failed' };
  }
  if (stats && stats.halted) {
    return { word: 'Flood wait', tone: 'warm', sub: `telegram asked to wait ${stats.flood_wait_seconds || '?'}s` };
  }
  if (feed?.updated_at) {
    return { word: 'Sleeping', tone: 'quiet', sub: `last pass ${relativeTime(feed.updated_at)}` };
  }
  return { word: 'Waiting', tone: 'quiet', sub: 'no feed yet — the copier publishes after its first pass' };
}

export function itemsFromFeed(feed) {
  const items = Array.isArray(feed?.items) ? feed.items.slice() : [];
  return items.filter((it) => it && it.id !== undefined && it.source !== undefined);
}

export function filterItems(items, { query = '', source = '' } = {}) {
  const q = query.trim().toLowerCase();
  return items.filter((it) => {
    if (source && String(it.source) !== String(source)) return false;
    if (!q) return true;
    const hay = `${it.source || ''} ${it.preview || ''} ${it.id} ${it.kind || ''}`.toLowerCase();
    return hay.includes(q);
  });
}

export function sourceTally(items) {
  const tally = new Map();
  for (const it of items) {
    const key = String(it.source ?? 'unknown');
    tally.set(key, (tally.get(key) || 0) + 1);
  }
  return [...tally.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
}

/**
 * Which items are new compared to the previous render - used to animate rows in
 * and to flash the counter, without replaying every row on each poll.
 */
export function newItemKeys(previous, current) {
  const seen = previous instanceof Set ? previous : new Set((previous || []).map(itemKey));
  return new Set((current || []).map(itemKey).filter((k) => !seen.has(k)));
}

export function itemKey(it) {
  return `${it?.source_id ?? ''}:${it?.id ?? ''}`;
}

const KIND_GLYPH = {
  album: 'stack',
  video: 'film',
  photo: 'frame',
  document: 'page',
  audio: 'wave',
  text: 'text',
};

export function kindGlyph(kind) {
  return KIND_GLYPH[String(kind || '').toLowerCase()] || 'text';
}

export function timeLabel(iso) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '--:--';
  return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false });
}
