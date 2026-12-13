import {QueryClient, QueryClientProvider} from '@tanstack/react-query';
import {fireEvent, render, screen, waitFor, within} from '@testing-library/react';
import {afterEach, expect, it, vi} from 'vitest';
import {AdvertisementHistory, LaunchAd} from '@/features/social/ads';

afterEach(() => vi.unstubAllGlobals());

function mount(node: React.ReactNode) {
  return render(<QueryClientProvider client={new QueryClient()}>
    {node}
  </QueryClientProvider>);
}

it('reviews the exact render and requires fresh authorization after editing the paused setup', async () => {
  const writes: Record<string, unknown>[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (url.includes('/eligibility/')) return Response.json({ready: true, objectives: ['AWARENESS']});
    if (url.endsWith('/connections')) return Response.json({connections: [
      {id: 'organic', username: 'testbrand', status: 'CONNECTED'},
    ]});
    if (url.includes('/assets?')) return Response.json({
      can_manage: true, accounts: [{id: 'act_2', name: 'Test Ads', currency: 'USD', status: 1, timezone: 'UTC'}],
      pages: [{id: '3', name: 'Test Page', can_advertise: true, instagram_id: '4', instagram_username: 'testbrand'}],
    });
    writes.push(JSON.parse(String(init?.body)));
    return Response.json({id: 'prepared'});
  }));
  mount(<LaunchAd brandId="brand" renderId="render" playUrl="/v1/renders/render/video" />);
  fireEvent.click(await screen.findByRole('button', {name: 'Launch ad'}));
  const select = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), {target: {value}});
  const next = () => fireEvent.click(screen.getByRole('button', {name: 'Continue'}));
  await screen.findByRole('option', {name: '@testbrand'});
  select('Meta connection', 'organic');
  await screen.findByRole('option', {name: 'Test Page · @testbrand'});
  select('Advertising account', 'act_2');
  select('Facebook Page', '3');
  next();
  select('Campaign objective', 'AWARENESS');
  next();
  select('Countries (two-letter codes)', 'US');
  next();
  select('Lifetime budget (USD)', '50.12');
  select('Start time', '2099-04-17T15:00');
  select('End time', '2099-04-19T15:00');
  next();
  expect(screen.getByLabelText('Exact advertisement video')).toHaveAttribute('src', '/api/backend/v1/renders/render/video');
  select('Primary text', 'Draft text');
  next();
  fireEvent.click(screen.getByLabelText(/This ad is outside/));
  fireEvent.click(screen.getByLabelText(/I authorize creating/));
  fireEvent.click(screen.getByRole('button', {name: 'Back'}));
  select('Primary text', 'Final text');
  next();
  expect(screen.getByRole('button', {name: 'Prepare paused ad'})).toBeDisabled();
  expect(writes).toHaveLength(0);
  fireEvent.click(screen.getByLabelText(/This ad is outside/));
  fireEvent.click(screen.getByLabelText(/I authorize creating/));
  fireEvent.click(screen.getByRole('button', {name: 'Prepare paused ad'}));
  await waitFor(() => expect(writes).toHaveLength(1));
  expect(writes[0]).toMatchObject({approved: true, render_id: 'render', budget_minor: 5012,
    ad_account_id: 'act_2', page_id: '3', primary_text: 'Final text'});
});

it('requires a separate approval for activation', async () => {
  const writes: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') {
      writes.push(url);
      return Response.json({status: 'ACTIVATION_QUEUED'});
    }
    if (url.endsWith('/delivery-access')) return Response.json({enabled: true});
    return Response.json([{id: 'ad', status: 'PAUSED', error_code: null, remote: {},
      configuration_hash: 'a'.repeat(64), configuration: {
        primary_text: 'Final text', ad_account_id: 'act_2', page_id: '3', currency: 'USD',
        budget_minor: 5012, objective: 'AWARENESS', render_id: 'render',
        countries: ['US'], age_min: 18, age_max: 65, placements: ['FACEBOOK_REELS'],
        start_at: '2099-04-17T10:00:00Z', end_at: '2099-04-19T10:00:00Z',
      }}]);
  }));
  mount(<AdvertisementHistory brandId="brand" />);
  fireEvent.click(await screen.findByRole('button', {name: 'Review activation'}));
  const review = screen.getByRole('region', {name: 'Authorize ad delivery'});
  expect(within(review).getByRole('button', {name: 'Authorize activation'})).toBeDisabled();
  expect(writes).toHaveLength(0);
  fireEvent.click(within(review).getByLabelText(/I authorize Meta/));
  fireEvent.click(within(review).getByRole('button', {name: 'Authorize activation'}));
  await waitFor(() => expect(writes).toEqual(['/api/backend/v1/brands/brand/social/ads/ad/activate']));
});
