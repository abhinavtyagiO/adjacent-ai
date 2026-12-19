import {randomUUID} from 'node:crypto';
import {expect, test, type Page} from '@playwright/test';
import {fixturePassphrase} from '../playwright.config';

async function onboard(page: Page, auto: boolean) {
  await page.goto('/sign-in');
  await page.getByLabel('Workspace passphrase').fill(fixturePassphrase);
  await page.getByRole('button', {name: 'Sign in', exact: true}).click();
  await page.getByLabel('Switch brand').selectOption('new');
  const prefix = auto ? 'engine-auto' : 'engine-manual';
  await page.getByLabel('Brand website').fill(`https://${prefix}-${randomUUID()}.example/`);
  await page.getByRole('button', {name: 'Analyze my brand'}).click();
  await page.getByRole('link', {name: 'Review profile'}).click({timeout: 30_000});
  if (auto) {
    await page.getByRole('button', {name: /Products and catalog/}).click();
    const catalog = page.getByRole('dialog', {name: 'Products and catalog'});
    await expect(catalog.getByText('Focus Pro', {exact: true})).toBeVisible();
    await expect(catalog.getByText('Teams', {exact: true})).toBeVisible();
    await expect(catalog.getByText('12 USD per month', {exact: true})).toBeVisible();
    await catalog.getByRole('button', {name: 'Close dialog'}).click();
    await page.getByRole('button', {name: 'Review claims'}).click();
    const claims = page.getByRole('dialog', {name: 'Review claims'});
    await claims.getByText('Pricing to verify before advertising').click();
    await expect(claims.getByText('Free forever', {exact: true})).toBeVisible();
    await expect(claims.getByText('USD', {exact: true})).toHaveCount(0);
    await claims.getByRole('button', {name: 'Close dialog'}).click();
    await expect(page.getByRole('button', {name: 'Generate audience insights'})).toHaveCount(0);
    await page.getByRole('button', {name: 'Edit marketing defaults'}).click();
    await page.getByLabel('Video length in seconds').fill('6');
    await page.getByRole('button', {name: 'Save changes'}).click();
    await expect(page.getByText('Portrait (9:16) · 6 seconds')).toBeVisible();
  }
  await page.getByRole('button', {name: 'Confirm profile'}).click();
  await expect(page.getByText('Confirmed profile', {exact: true})).toBeVisible();
}

async function revealPreviousRun(page: Page) {
  await expect(page.getByLabel('Rendered video')).toBeAttached({timeout: 60_000});
  const summary = page.getByText('Previous runs and generation options', {exact: true});
  if (!(await summary.locator('..').evaluate(el => el.hasAttribute('open')))) await summary.click();
}

async function checkPlayback(page: Page) {
  const video = page.getByLabel('Rendered video');
  await expect(video).toBeVisible({timeout: 60_000});
  await expect.poll(() => video.evaluate((element: HTMLVideoElement) => element.readyState)).toBeGreaterThan(0);
  const source = await video.getAttribute('src');
  expect(source).toMatch(/\/api\/backend\/v1\/renders\/.+\/video$/);
  const range = await page.request.get(source!, {headers: {Range: 'bytes=0-31'}});
  expect(range.status()).toBe(206);
  expect((await range.body()).length).toBe(32);
  return source;
}

test('confirmation leads to an automatic recommendation and the saved brand can request a fresh one', async ({page}) => {
  test.setTimeout(150_000);
  let recommendationRequests = 0;
  let extractionRequests = 0;
  page.on('request', request => {
    if (request.method() !== 'POST') return;
    if (request.url().endsWith('/recommendation-runs')) recommendationRequests++;
    if (request.url().endsWith('/extractions')) extractionRequests++;
  });
  await onboard(page, true);
  await page.getByRole('link', {name: 'View recommendations'}).click();
  await expect(page).toHaveURL(/\/recommendations$/);
  await expect(page.getByRole('heading', {name: 'Create', exact: true, level: 1})).toBeVisible();
  await page.setViewportSize({width: 390, height: 844});
  await page.reload();
  await revealPreviousRun(page);
  const first = await checkPlayback(page);
  await expect.poll(() => page.getByLabel('Rendered video').evaluate(
    (video: HTMLVideoElement) => video.duration,
  )).toBeCloseTo(3.6, 1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
  await expect(page.getByText('Help students plan a study interval.')).toBeVisible();
  await page.setViewportSize({width: 1440, height: 900});
  expect(recommendationRequests).toBe(0);
  await page.getByRole('link', {name: 'My videos', exact: true}).last().click();
  await page.getByRole('link', {name: /Make room for a study session/}).click();
  expect(await checkPlayback(page)).toBe(first);
  await page.getByRole('button', {name: 'Save recommendation', exact: true}).click();
  await expect(page.getByText('Recommendation saved.')).toBeVisible();
  await page.getByText('Discard options', {exact: true}).click();
  await page.getByLabel('Reason (optional)').fill('Try a different joke');
  await page.getByRole('button', {name: 'Discard recommendation', exact: true}).click();
  await expect(page.getByText('Recommendation discarded.')).toBeVisible();
  await page.getByRole('link', {name: 'My videos', exact: true}).last().click();
  await expect(page.getByRole('link', {name: /Make room for a study session/})).toHaveCount(0);
  await page.getByRole('link', {name: 'Create'}).click();
  await revealPreviousRun(page);
  await page.getByRole('button', {name: 'Generate another video', exact: true}).click();
  await expect.poll(async () => {
    const video = page.getByLabel('Rendered video');
    return await video.count() ? await video.getAttribute('src') : first;
  }, {timeout: 60_000}).not.toBe(first);
  await checkPlayback(page);
  expect(recommendationRequests).toBe(1);
  expect(extractionRequests).toBe(1);
});

test('campaign videos use the new engine, support reviewed edits and retain previous renders', async ({page}) => {
  test.setTimeout(180_000);
  let engineRequests = 0;
  let legacyRequests = 0;
  page.on('request', request => {
    if (request.method() !== 'POST') return;
    if (request.url().endsWith('/creative-runs')) engineRequests++;
    if (request.url().endsWith('/generations')) legacyRequests++;
  });
  await onboard(page, false);
  await page.getByRole('link', {name: 'Create campaign'}).click();
  await page.getByLabel('Objective').fill('Awareness');
  await page.getByLabel('Audience', {exact: true}).fill('Students');
  await page.getByLabel('Duration (seconds)').fill('4');
  await page.getByRole('button', {name: 'Save campaign'}).click();
  await expect(page.getByRole('heading', {name: 'Campaign brief'})).toBeVisible();
  expect(engineRequests).toBe(0);
  await page.getByRole('button', {name: 'Generate videos', exact: true}).click();
  await expect(page.getByRole('heading', {name: 'Previous runs'})).toBeVisible();
  await page.reload();
  const original = await checkPlayback(page);
  await expect.poll(() => page.getByLabel('Rendered video').evaluate(
    (video: HTMLVideoElement) => video.duration,
  )).toBeCloseTo(4, 1);
  await page.getByRole('button', {name: 'Edit captions or media'}).click();
  await page.getByLabel('Caption 1', {exact: true}).fill('Save a little study time');
  await page.getByLabel('Background', {exact: true}).selectOption({label: 'Alternative 1'});
  const receiptEvent = page.waitForResponse(response => response.url().endsWith('/revisions')
    && response.request().method() === 'POST');
  await page.getByRole('button', {name: 'Save new version'}).click();
  const receipt = await (await receiptEvent).json();
  expect(Object.keys(receipt).sort()).toEqual(['plan_id', 'revision']);
  await expect(page.getByRole('heading', {name: 'Save a little study time'})).toBeVisible();
  await expect(page.getByRole('button', {name: 'Approve plan'})).toBeDisabled();
  await page.getByRole('checkbox', {name: /I reviewed the captions/}).check();
  await page.getByRole('button', {name: 'Approve plan'}).click();
  await page.getByRole('button', {name: 'Render video', exact: true}).click();
  await expect(page.getByRole('status').filter({hasText: 'Preparing your video'})).toBeVisible();
  const revised = await checkPlayback(page);
  expect(revised).not.toBe(original);
  const downloadEvent = page.waitForEvent('download');
  await page.getByRole('link', {name: 'Download MP4'}).click();
  expect((await downloadEvent).suggestedFilename()).toMatch(/\.mp4$/);
  await page.getByRole('button', {name: /Version 1 · Ready/}).click();
  expect(await checkPlayback(page)).toBe(original);
  expect(engineRequests).toBe(1);
  expect(legacyRequests).toBe(0);
  await page.getByRole('link', {name: 'Change creative direction'}).click();
  await page.getByLabel('Objective').fill('Fixture no fit');
  await page.getByRole('button', {name: 'Save campaign'}).click();
  await page.getByRole('button', {name: 'Generate new videos'}).click();
  await expect(page.getByRole('heading', {name: 'No strong match this time'})).toBeVisible();
  expect(engineRequests).toBe(2);
});
