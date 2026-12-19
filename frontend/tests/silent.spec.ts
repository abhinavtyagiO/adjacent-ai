import { test, expect } from '@playwright/test';
import { fixturePassphrase } from '../playwright.config';

test('assemble a private reaction and a customer recording', async ({ page }) => {
  test.skip(!process.env.UGC_BROWSER, 'Use an empty UGC browser database');
  test.setTimeout(155000);
  const capture = async (name: string) => {
    if (process.env.UGC_SHOTS)
      await page.screenshot({ path: process.env.UGC_SHOTS + '/' + name + '.png', fullPage: true });
  };
  await page.goto('/sign-in');
  await page.getByLabel('Workspace passphrase').fill(fixturePassphrase);
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
  await page.getByLabel('Switch brand').waitFor();
  const id = await page.locator('option').filter({ hasText: 'Opal' }).first().getAttribute('value');
  await page.goto('/workspace/' + id + '/recommendations');
  const use = page.getByRole('button', { name: 'Use Silent UGC' });
  await expect(use).toBeEnabled();
  const previews = page.locator('.ugc-formats video');
  await expect(previews).toHaveCount(4);
  await expect
    .poll(() => previews.evaluateAll((els) => els.every((el) => (el as HTMLVideoElement).readyState >= 2)))
    .toBe(true);
  expect(
    await previews.evaluateAll((els) => new Set(els.map((el) => el.getBoundingClientRect().left)).size),
  ).toBeGreaterThan(1);
  await capture('gallery');
  await use.click();
  const search = page.getByRole('searchbox', { name: /Find a creator/ });
  await search.fill('Kai SURPRISED desk');
  await expect(page.getByLabel(/Activity · Expression/)).toContainText('surprised');
  await search.fill('nobody');
  await expect(page.getByText(/No matching approved/)).toBeVisible();
  await search.fill('');
  if (!process.env.UGC_BROWSER_AI) await expect(page.getByText('Request AI suggestions')).toHaveCount(0);
  await page.getByRole('button', { name: /Kai/ }).click();
  await page.getByText('Add an application recording').click();
  await page.locator('input[type=file]').setInputFiles('public/formats/demo.mp4');
  for (const [key, value] of Object.entries({
    feature: 'app blocking',
    activity: 'Start phone app blocking',
    problem: 'endless scrolling',
    benefit: 'Focus',
  }))
    await page.locator('input[name=' + key + ']').fill(value);
  await page.getByLabel(/I own this recording/).check();
  await page.getByRole('button', { name: 'Save recording' }).click();
  await page.getByRole('button', {name: /Demo ·/}).click();
  await expect(page.getByLabel('Recording preview')).toBeVisible();
  await page.getByText('Add an application recording').click();
  await page.getByRole('button', { name: /Kai/ }).click();
  await page.getByLabel('Opening hook').fill('POV: The reading gets hard. Your thumb opens Instagram.');
  await page.getByLabel('Total video duration (s)').fill('6');
  if (process.env.UGC_BROWSER_AI) {
    await expect(page.getByText(/may incur charges/)).toBeVisible();
    await page.getByRole('button', { name: 'Request AI suggestions' }).click();
    const suggestion = page.getByText('POV: Your thumb opens Instagram before the textbook.', {
      exact: true,
    });
    await expect(suggestion).toBeVisible({ timeout: 15000 });
    await expect(page.getByLabel('Opening hook')).toHaveValue(
      'POV: The reading gets hard. Your thumb opens Instagram.',
    );
    await suggestion.click();
    await expect(page.getByLabel('Opening hook')).toHaveValue(
      'POV: Your thumb opens Instagram before the textbook.',
    );
    await page.getByLabel('Opening hook').fill('POV: The reading gets hard. Your thumb opens Instagram.');
  }
  for (const label of ['Activity preview', 'Recording preview']) {
    const scene = page.getByLabel(label);
    await expect.poll(() => scene.evaluate((el: HTMLVideoElement) => el.readyState)).toBeGreaterThan(1);
    await scene.evaluate((el: HTMLVideoElement) => {
      el.currentTime = 1.2;
    });
    await expect.poll(() => scene.evaluate((el: HTMLVideoElement) => el.seeking)).toBe(false);
  }
  await capture('editor');
  await page.getByRole('button', { name: 'Create private draft' }).click();
  const video = page.getByLabel('Rendered video').first();
  await expect(video).toBeVisible({ timeout: 95000 });
  await expect.poll(() => video.evaluate((el: HTMLVideoElement) => el.readyState)).toBeGreaterThan(0);
  const download = page.waitForEvent('download');
  await page.getByRole('link', { name: 'Download MP4' }).first().click();
  expect(await (await download).failure()).toBeNull();
  await capture('draft');
  await page
    .getByRole('button', { name: /Edit scenes/ })
    .first()
    .click();
  await expect(page.getByLabel('Opening hook')).toHaveValue(
    'POV: The reading gets hard. Your thumb opens Instagram.',
  );
  await page.getByRole('button', {name: /Demo ·/}).click();
  await expect(page.getByLabel('Recording preview')).toBeVisible();
});

test('a creator without generated footage can request a quote without purchasing', async ({ page }) => {
  test.skip(!process.env.UGC_BROWSER, 'Uses offline fixtures');
  await page.goto('/sign-in');
  await page.getByLabel('Workspace passphrase').fill(fixturePassphrase);
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
  await page.getByLabel('Switch brand').waitFor();
  const id = await page.locator('option').filter({ hasText: 'Opal' }).first().getAttribute('value');
  await page.route('**/ugc?*', (route) => route.fulfill({ json: [] }));
  await page.route('**/ugc/openings', (route) =>
    route.fulfill({
      json:
        route.request().method() === 'GET'
          ? {
              seconds: 3,
              people: [{ id: 'Kai', name: 'Kai', portrait: 'portrait' }],
              references: [{ id: 'ref', activity: 'Checking a phone', expression: 'surprised' }],
              history: [],
            }
          : { quote: 'fixture', cents: 18, seconds: 6 },
    }),
  );
  await page.goto('/workspace/' + id + '/recommendations');
  await page.getByText('Use Silent UGC').click();
  await page.getByText('Checking a phone').click();
  await page.getByText('Check reuse and cost').click();
  await expect(page.getByRole('button', { name: /Confirm \$0.18/ })).toBeVisible();
});
