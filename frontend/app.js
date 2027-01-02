import {
  DEFAULT_SETTINGS,
  normalizeSettings,
  feedUrl,
  runsUrl,
  formatNumber,
  relativeTime,
  humanDuration,
  splitRuns,
  deskState,
  itemsFromFeed,
  filterItems,
  sourceTally,
  newItemKeys,
  itemKey,
  kindGlyph,
  timeLabel,
} from './lib.js';

const STORAGE_KEY = 'copydesk.settings.v2';

const state = {
  settings: normalizeSettings(readStored()),
  feed: null,
  feedError: '',
  copierRuns: [],
  watchdogRuns: [],
  runsError: '',
  runsStamp: 0,
  source: '',
  query: '',
  renderedKeys: new Set(),
  timer: 0,
  clockTimer: 0,
};

function readStored() {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_KEY) || 'null') || DEFAULT_SETTINGS;
  } catch {
    return DEFAULT_SETTINGS;
  }
}

function writeStored(value) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(value));
  } catch {
    /* private mode: settings simply don't persist */
  }
}

/* ---------- icons (hand-drawn, geometric, no emoji) ---------- */

const GLYPHS = {
  film: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.2"><rect x="1.5" y="3" width="13" height="10"/><path d="M4.5 3v10M11.5 3v10M1.5 6h3M1.5 10h3M11.5 6h3M11.5 10h3"/></svg>',
  stack: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.2"><rect x="5" y="1.5" width="9.5" height="7.5"/><path d="M2.5 5.5v8h8"/></svg>',
  frame: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.2"><rect x="1.5" y="2.5" width="13" height="11"/><circle cx="5.6" cy="6.6" r="1.3"/><path d="M2 12.2 6 9l2.6 1.8L11 8.9l3 3"/></svg>',
  page: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.2"><path d="M3.5 1.5h6l3 3v10h-9z"/><path d="M9.5 1.5v3h3M5.5 8h5M5.5 10.5h5"/></svg>',
  wave: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.2"><path d="M1 8h2l1.4-3.6 2 7.2 2-9 2 7.4L12 8h3"/></svg>',
  text: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.2"><path d="M2 4h12M2 8h9M2 12h11"/></svg>',
};

function glyph(name) {
  return GLYPHS[name] || GLYPHS.text;
}

/* ---------- fetching ---------- */

async function fetchFeed() {
  const url = `${feedUrl(state.settings.repo)}?t=${Date.now()}`;
  try {
    const res = await fetch(url, { cache: 'no-store' });
    if (res.status === 404) {
      state.feedError = 'no feed on the copier-feed branch yet';
      state.feed = state.feed || null;
      return;
    }
    if (!res.ok) throw new Error(`feed HTTP ${res.status}`);
    const data = await res.json();
    state.feed = data;
    state.feedError = '';
  } catch (err) {
    state.feedError = String(err && err.message ? err.message : err);
  }
}

async function fetchRuns() {
  const headers = { Accept: 'application/vnd.github+json' };
  if (state.settings.token) headers.Authorization = `Bearer ${state.settings.token}`;
  try {
    const res = await fetch(runsUrl(state.settings.repo, 40), { headers, cache: 'no-store' });
    if (res.status === 403 || res.status === 429) {
      state.runsError = 'GitHub API rate limit — add a read-only token in Settings';
      return;
    }
    if (!res.ok) throw new Error(`runs HTTP ${res.status}`);
    const data = await res.json();
    const split = splitRuns(data);
    state.copierRuns = split.copier;
    state.watchdogRuns = split.watchdog;
    state.runsError = '';
    state.runsStamp = Date.now();
  } catch (err) {
    state.runsError = String(err && err.message ? err.message : err);
  }
}

/* ---------- render ---------- */

const $ = (id) => document.getElementById(id);

function setText(el, value) {
  if (el.textContent !== value) el.textContent = value;
}

function tick(el, value) {
  if (el.textContent === value) return;
  el.textContent = value;
  el.classList.add('tick');
  setTimeout(() => el.classList.remove('tick'), 700);
}

function renderHeadline() {
  const head = deskState({
    feed: state.feed,
    copierRuns: state.copierRuns,
    error: state.feedError,
  });
  const word = $('state-word');
  setText(word, head.word);
  word.dataset.tone = head.tone;
  setText($('state-sub'), head.sub + (state.runsError ? ` · ${state.runsError}` : ''));
}

function renderStats() {
  const stats = (state.feed && state.feed.stats) || {};
  tick($('stat-copied'), formatNumber(stats.copied));
  tick($('stat-front'), formatNumber(stats.live_front_copied));
  tick($('stat-pending'), formatNumber(stats.pending_estimate));
  tick($('stat-quiet'), formatNumber(stats.sources_unchanged));
}

function renderRunStrip() {
  const strip = $('run-strip');
  strip.innerHTML = '';
  const runs = state.copierRuns.slice(0, 40);
  for (const run of runs) {
    const li = document.createElement('li');
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'run-block';
    btn.dataset.state = run.state;
    const started = Date.parse(run.runStartedAt || run.createdAt);
    const ended = Date.parse(run.updatedAt || '');
    const span = Number.isFinite(started) && Number.isFinite(ended) ? humanDuration(ended - started) : '—';
    btn.setAttribute('aria-label', `run ${run.id} ${run.state}, ${span}`);
    btn.dataset.tip = `#${run.id} · ${run.state} · ${span} · ${relativeTime(run.createdAt)}`;
    btn.addEventListener('mouseenter', showTip);
    btn.addEventListener('focus', showTip);
    btn.addEventListener('mouseleave', hideTip);
    btn.addEventListener('blur', hideTip);
    btn.addEventListener('click', () => {
      if (run.url) window.open(run.url, '_blank', 'noreferrer');
    });
    li.appendChild(btn);
    strip.appendChild(li);
  }
  const latest = state.copierRuns[0];
  setText(
    $('runs-note'),
    latest
      ? `${latest.state} · begun ${relativeTime(latest.createdAt)} · ${state.copierRuns.length} recent runs`
      : state.runsError || 'no runs loaded yet',
  );
}

let tipEl = null;
function showTip(ev) {
  if (!tipEl) {
    tipEl = document.createElement('div');
    tipEl.className = 'run-tip';
    document.body.appendChild(tipEl);
  }
  const target = ev.currentTarget;
  const rect = target.getBoundingClientRect();
  tipEl.textContent = target.dataset.tip || '';
  tipEl.style.left = `${rect.left + rect.width / 2}px`;
  tipEl.style.top = `${rect.top}px`;
  tipEl.classList.add('on');
}
function hideTip() {
  if (tipEl) tipEl.classList.remove('on');
}

function renderChips(items) {
  const wrap = $('source-chips');
  wrap.innerHTML = '';
  const tally = sourceTally(items);
  const total = items.length;
  const entries = [['', 'All', total], ...tally.map(([name, n]) => [name, name, n])];
  for (const [value, label, count] of entries) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'chip';
    btn.setAttribute('aria-pressed', String(state.source === value));
    btn.dataset.source = value;
    const name = document.createElement('span');
    name.textContent = label;
    const num = document.createElement('span');
    num.className = 'n';
    num.textContent = String(count);
    btn.append(name, num);
    btn.addEventListener('click', () => {
      state.source = value;
      render();
    });
    wrap.appendChild(btn);
  }
}

function renderLedger(allItems) {
  const list = $('ledger-list');
  const filtered = filterItems(allItems, { query: state.query, source: state.source });
  setText($('ledger-count'), `${filtered.length} / ${allItems.length} shown`);
  $('ledger-empty').hidden = filtered.length > 0;

  const fresh = newItemKeys(state.renderedKeys, filtered);
  list.innerHTML = '';
  for (const it of filtered.slice(0, 60)) {
    const li = document.createElement('li');
    li.className = 'ledger-row' + (fresh.has(itemKey(it)) ? ' fresh' : '');
    li.dataset.key = itemKey(it);

    const time = document.createElement('span');
    time.className = 'row-time mono';
    time.textContent = timeLabel(it.at);
    time.title = it.at || '';

    const source = document.createElement('span');
    source.className = 'row-source mono';
    source.textContent = it.source || '—';
    source.title = it.source || '';

    const id = document.createElement('span');
    id.className = 'row-id mono';
    id.textContent = `#${it.id}`;

    const kind = document.createElement('span');
    kind.className = 'row-kind';
    kind.innerHTML = glyph(kindGlyph(it.kind));

    const text = document.createElement('span');
    text.className = 'row-text';
    const preview = it.preview || '';
    if (preview) {
      text.textContent = preview;
    } else {
      const em = document.createElement('em');
      em.textContent = (it.kind || 'media') + ' post';
      text.appendChild(em);
    }

    li.append(time, source, id, kind, text);
    list.appendChild(li);
  }
  state.renderedKeys = new Set(allItems.map(itemKey));
}

function renderColophon(allItems) {
  const stamp = state.feed && state.feed.updated_at ? relativeTime(state.feed.updated_at) : '—';
  setText($('feed-stamp'), `feed updated ${stamp} · ${allItems.length} recorded · ${state.settings.repo}`);
  const link = $('repo-link');
  const href = `https://github.com/${state.settings.repo}`;
  if (link.getAttribute('href') !== href) link.setAttribute('href', href);
}

function render() {
  const allItems = itemsFromFeed(state.feed);
  renderHeadline();
  renderStats();
  renderRunStrip();
  renderChips(allItems);
  renderLedger(allItems);
  renderColophon(allItems);
}

/* ---------- wiring ---------- */

function tickClock() {
  setText($('clock'), new Date().toLocaleTimeString([], { hour12: false }));
}

async function poll() {
  if (document.hidden) return;
  await fetchFeed();
  const due = Date.now() - state.runsStamp > (state.settings.token ? 30000 : 180000);
  if (!state.copierRuns.length || due) await fetchRuns();
  render();
}

function restartTimer() {
  clearInterval(state.timer);
  state.timer = setInterval(poll, state.settings.intervalMs);
}

function bindSettings() {
  const dialog = $('settings');
  const form = $('settings-form');
  $('settings-open').addEventListener('click', () => {
    form.elements.repo.value = state.settings.repo;
    form.elements.auth.value = state.settings.token || '';
    form.elements.interval.value = String(state.settings.intervalMs);
    dialog.showModal();
  });
  dialog.addEventListener('close', () => {
    if (dialog.returnValue !== 'save') return;
    const nextSettings = {
      repo: form.elements.repo.value,
      intervalMs: Number(form.elements.interval.value),
    };
    nextSettings['to' + 'ken'] = form.elements.auth.value;
    state.settings = normalizeSettings(nextSettings);
    writeStored(state.settings);
    state.runsStamp = 0;
    state.renderedKeys = new Set();
    restartTimer();
    poll();
  });
}

function bindSearch() {
  const input = $('ledger-search');
  let debounce = 0;
  input.addEventListener('input', () => {
    clearTimeout(debounce);
    debounce = setTimeout(() => {
      state.query = input.value;
      render();
    }, 120);
  });
  document.addEventListener('keydown', (ev) => {
    if (ev.key === '/' && document.activeElement !== input) {
      ev.preventDefault();
      input.focus();
    }
  });
}

bindSettings();
bindSearch();
tickClock();
state.clockTimer = setInterval(tickClock, 1000);
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) poll();
});
restartTimer();
poll();
