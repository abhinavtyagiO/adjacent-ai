import {expect, test} from '@playwright/test';
import {fixturePassphrase} from '../playwright.config';

test('link Instagram without a Page, reload, reconnect and locally disconnect', async ({page}) => {
  // Intercept the dialog before it leaves the browser. Only our offline backend handles the code.
  await page.route('https://www.facebook.com/dialog/oauth**', async route => {
    const query = new URL(route.request().url()).searchParams;
    expect(query.get('config_id')).toBe('456');
    expect(query.get('redirect_uri')).toBe('https://fixture.example/v1/integrations/meta/oauth/callback');
    const url = new URL('http://127.0.0.1:8016/v1/integrations/meta/oauth/callback');
    url.searchParams.set('state', query.get('state')!);
    url.searchParams.set('code', 'fixture-code');
    await route.fulfill({status: 302, headers: {location: url.toString()}});
  });
  await page.goto('/sign-in');
  await page.getByLabel('Workspace passphrase').fill(fixturePassphrase);
  await page.getByRole('button', {name: 'Sign in', exact: true}).click();
  await expect(page.getByText('Awareness · Desk planners')).toBeVisible();
  await page.getByRole('link', {name: 'Settings', exact: true}).click();
  const button = (name: string) => page.getByRole('button', {name, exact: true});
  await button('Connect Instagram').click();
  await button('Use @orbit_demo').click();
  await expect(page.getByText('New weekly planner')).toBeVisible();
  await expect(page.getByText(/Ad access not granted/)).toBeVisible();
  await page.reload();
  await expect(page.getByText('@orbit_demo', {exact: true})).toBeVisible();
  await button('Refresh').click();
  await expect(button('Reconnect')).toBeEnabled();
  await button('Reconnect').click();
  await expect(button('Use @orbit_demo')).toBeVisible();
  await expect(button('Use @another')).toHaveCount(0);
  await button('Use @orbit_demo').click();
  await expect(button('Use @orbit_demo')).toHaveCount(0);
  await expect(page.getByRole('link', {name: 'View on Instagram'})).toHaveAttribute('href', 'https://www.instagram.com/reel/abc/');
  expect(await page.content()).not.toContain('offline-meta-credential-only');
  await page.setViewportSize({width: 390, height: 844});
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
  await button('Disconnect').click();
  await button('Confirm disconnect').click();
  await expect(button('Connect Instagram')).toBeVisible();
  await expect(page.getByText('New weekly planner')).toHaveCount(0);
});

