import { test, expect } from '@playwright/test';

const feed = {
  updated_at: new Date().toISOString(),
  stats: {
    copied: 60,
    fetched: 200,
    pending_estimate: 31925,
    live_front_copied: 21,
    sources_unchanged: 5,
    partial: 1,
  },
  items: [
    { at: new Date().toISOString(), source: 'Nobita Movies', source_id: '-1001', id: 3120, kind: 'video', preview: 'Pluto 2026 1080p WEB-DL' },
    { at: new Date().toISOString(), source: 'BoB Movies', source_id: '-1002', id: 3121, kind: 'album', preview: '' },
    { at: new Date(Date.now() - 3600000).toISOString(), source: 'Nobita Movies', source_id: '-1001', id: 3119, kind: 'text', preview: 'Series pack' },
  ],
};

const runs = {
  workflow_runs: [
    { id: 9001, name: 'Copier loop', path: '.github/workflows/copier-loop.yml', status: 'in_progress', conclusion: null, created_at: new Date().toISOString(), updated_at: new Date().toISOString(), run_started_at: new Date().toISOString(), html_url: 'https://github.com/x/y/actions/runs/9001' },
    { id: 9000, name: 'Copier loop', path: '.github/workflows/copier-loop.yml', status: 'completed', conclusion: 'success', created_at: new Date(Date.now() - 7200000).toISOString(), updated_at: new Date(Date.now() - 3600000).toISOString() },
    { id: 8999, name: 'Copier watchdog', path: '.github/workflows/copier-watchdog.yml', status: 'completed', conclusion: 'success', created_at: new Date(Date.now() - 9000000).toISOString(), updated_at: new Date(Date.now() - 8800000).toISOString() },
  ],
};

test.beforeEach(async ({ page }) => {
  await page.route('https://fonts.googleapis.com/**', (route) => route.fulfill({ contentType: 'text/css', body: '' }));
  await page.route('https://fonts.gstatic.com/**', (route) => route.fulfill({ status: 204, body: '' }));
  await page.route('https://raw.githubusercontent.com/**', (route) => route.fulfill({ contentType: 'application/json', body: JSON.stringify(feed) }));
  await page.route('https://api.github.com/**', (route) => route.fulfill({ contentType: 'application/json', body: JSON.stringify(runs) }));
  await page.addInitScript(() => localStorage.clear());
});

test('desk shows live state, stats, runs and the ledger', async ({ page }) => {
  await page.goto('/');
  await expect(page.locator('#state-word')).toHaveText('Copying');
  await expect(page.locator('#stat-copied')).toHaveText('60');
  await expect(page.locator('#stat-pending')).toHaveText('31,925');
  await expect(page.locator('#stat-front')).toHaveText('21');

  // run strip: one block per copier run (watchdog excluded)
  await expect(page.locator('#run-strip .run-block')).toHaveCount(2);
  await expect(page.locator('#run-strip .run-block').first()).toHaveAttribute('data-state', 'running');

  // ledger rows
  await expect(page.locator('#ledger-list .ledger-row')).toHaveCount(3);
  await expect(page.locator('#ledger-list .ledger-row').first()).toContainText('Nobita Movies');
  await expect(page.locator('#ledger-list .ledger-row').nth(1)).toContainText('album post');

  // source chip filter
  await page.locator('.chip', { hasText: 'BoB Movies' }).click();
  await expect(page.locator('#ledger-list .ledger-row')).toHaveCount(1);
  await page.locator('.chip', { hasText: 'All' }).click();
  await expect(page.locator('#ledger-list .ledger-row')).toHaveCount(3);

  // search
  await page.fill('#ledger-search', 'pluto');
  await expect(page.locator('#ledger-list .ledger-row')).toHaveCount(1);
  await page.fill('#ledger-search', '');
  await expect(page.locator('#ledger-list .ledger-row')).toHaveCount(3);
});

test('settings dialog saves a new repository and refetches', async ({ page }) => {
  await page.goto('/');
  await expect(page.locator('#state-word')).toHaveText('Copying');
  await page.click('#settings-open');
  await expect(page.locator('#settings')).toBeVisible();
  await page.fill('#settings input[name="repo"]', 'other/repo');
  await page.locator('#settings .solid-btn').click();
  await expect(page.locator('#repo-link')).toHaveAttribute('href', 'https://github.com/other/repo');
  await expect(page.locator('#feed-stamp')).toContainText('other/repo');
});

test('missing feed degrades to an explanatory empty state', async ({ page }) => {
  await page.route('https://raw.githubusercontent.com/**', (route) => route.fulfill({ status: 404, body: 'no' }));
  await page.goto('/');
  await expect(page.locator('#ledger-empty')).toBeVisible();
  // the headline still says something understandable
  await expect(page.locator('#state-word')).not.toHaveText('…');
});
