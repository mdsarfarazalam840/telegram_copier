import test from 'node:test';
import assert from 'node:assert/strict';
import {
  normalizeSettings,
  feedUrl,
  runsUrl,
  formatNumber,
  relativeTime,
  humanDuration,
  normalizeRun,
  splitRuns,
  deskState,
  itemsFromFeed,
  filterItems,
  sourceTally,
  newItemKeys,
  itemKey,
  kindGlyph,
  timeLabel,
} from '../lib.js';

test('settings: defaults, trimmed repo and clamped interval', () => {
  assert.equal(normalizeSettings(null).repo, 'mdsarfarazalam840/telegram_copier');
  assert.equal(normalizeSettings({ repo: ' /a/b/ ' }).repo, 'a/b');
  assert.equal(normalizeSettings({ intervalMs: 10 }).intervalMs, 5000);
  assert.equal(normalizeSettings({ intervalMs: 999999 }).intervalMs, 120000);
  assert.equal(normalizeSettings({}).token, '');
});

test('urls point at the feed branch and the public runs API', () => {
  assert.equal(feedUrl('a/b'), 'https://raw.githubusercontent.com/a/b/copier-feed/feed.json');
  assert.equal(runsUrl('a/b', 5), 'https://api.github.com/repos/a/b/actions/runs?per_page=5');
});

test('numbers and times format for humans', () => {
  assert.equal(formatNumber(31925), '31,925');
  assert.equal(formatNumber(null), '—');
  assert.equal(relativeTime(new Date(Date.now() - 30000).toISOString()), '30s ago');
  assert.equal(relativeTime('not a date'), '—');
  assert.equal(humanDuration(2 * 3600000 + 14 * 60000), '2h 14m');
  assert.equal(humanDuration(45000), '45s');
});

test('runs are normalised and split by workflow', () => {
  const payload = {
    workflow_runs: [
      { id: 1, name: 'Copier loop', path: '.github/workflows/copier-loop.yml', status: 'in_progress', conclusion: null, created_at: '2027-01-02T10:00:00Z', updated_at: '2027-01-02T10:05:00Z', html_url: 'https://x/1' },
      { id: 2, name: 'Copier loop', path: '.github/workflows/copier-loop.yml', status: 'completed', conclusion: 'success', created_at: '2027-01-01T10:00:00Z', updated_at: '2027-01-01T15:00:00Z' },
      { id: 3, name: 'Copier watchdog', path: '.github/workflows/copier-watchdog.yml', status: 'completed', conclusion: 'failure', created_at: '2027-01-01T08:00:00Z', updated_at: '2027-01-01T08:01:00Z' },
    ],
  };
  const split = splitRuns(payload);
  assert.equal(split.copier.length, 2);
  assert.equal(split.copier[0].state, 'running');
  assert.equal(split.copier[1].state, 'ok');
  assert.equal(split.watchdog.length, 1);
  assert.equal(split.watchdog[0].state, 'failed');
  assert.equal(normalizeRun({ status: 'pending' }).state, 'queued');
});

test('desk state picks the headline', () => {
  const running = [{ state: 'running', createdAt: new Date().toISOString() }];
  assert.equal(deskState({ copierRuns: running }).word, 'Copying');
  assert.equal(deskState({ copierRuns: [{ state: 'failed' }] }).word, 'Halted');
  assert.equal(
    deskState({ copierRuns: [], feed: { updated_at: new Date().toISOString(), items: [] } }).word,
    'Sleeping',
  );
  assert.equal(deskState({ feed: null, copierRuns: [], error: '' }).word, 'Waiting');
  const flooded = deskState({ copierRuns: [], feed: { updated_at: new Date().toISOString(), stats: { halted: 1, flood_wait_seconds: 174 } } });
  assert.equal(flooded.word, 'Flood wait');
});

test('feed items: read, filter, tally, diff', () => {
  const feed = { items: [
    { at: '2027-01-02T10:00:00Z', source: 'Alpha', source_id: '-1', id: 10, kind: 'video', preview: 'First film' },
    { at: '2027-01-02T10:00:01Z', source: 'Beta', source_id: '-2', id: 20, kind: 'album', preview: 'Series pack' },
    { at: '2027-01-02T10:00:02Z', source: 'Alpha', source_id: '-1', id: 11, kind: 'text', preview: 'hello' },
    null,
  ] };
  const items = itemsFromFeed(feed);
  assert.equal(items.length, 3);
  assert.equal(filterItems(items, { query: 'film' }).length, 1);
  assert.equal(filterItems(items, { source: 'Alpha' }).length, 2);
  assert.deepEqual(sourceTally(items), [['Alpha', 2], ['Beta', 1]]);

  const before = items.slice(0, 2);
  const fresh = newItemKeys(before, items);
  assert.equal(fresh.size, 1);
  assert.ok(fresh.has(itemKey(items[2])));
  assert.equal(kindGlyph('album'), 'stack');
  assert.equal(kindGlyph('weird'), 'text');
  assert.match(timeLabel('2027-01-02T10:00:00Z'), /\d{2}:\d{2}/);
});
