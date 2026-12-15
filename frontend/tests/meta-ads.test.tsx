import {QueryClient, QueryClientProvider} from '@tanstack/react-query';
import {fireEvent, render, screen, waitFor, within} from '@testing-library/react';
import {afterEach, expect, it, vi} from 'vitest';
import {AdvertisementHistory, CreateAd} from '@/features/social/ads';

afterEach(() => vi.unstubAllGlobals());

function mount(node: React.ReactNode) {
  return render(<QueryClientProvider client={new QueryClient()}>
    {node}
  </QueryClientProvider>);
}

it('reviews the exact render and requires fresh authorization after editing the paused setup', async () => {
  const writes: Record<string, unknown>[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith('/delivery-access')) return Response.json({enabled: false, preparation_enabled: true});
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
  mount(<CreateAd brandId="brand" renderId="render" playUrl="/v1/renders/render/video" />);
  await waitFor(() => expect(screen.getByRole('button', {name: 'Create ad'})).toBeEnabled());
  fireEvent.click(screen.getByRole('button', {name: 'Create ad'}));
  const select = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), {target: {value}});
  const next = () => fireEvent.click(screen.getByRole('button', {name: 'Continue'}));
  await screen.findByRole('option', {name: '@testbrand'});
  select('Meta connection', 'organic');
  await screen.findByRole('option', {name: 'Test Page · @testbrand'});
  select('Advertising account', 'act_2');
  select('Facebook Page', '3');
  next();
  expect(screen.getByRole('list', {name: 'Create ad progress'}).querySelector('[aria-current="step"]')).toHaveTextContent('Campaign objective');
  fireEvent.click(screen.getByRole('radio', {name: 'Awareness · reach'}));
  expect(screen.getByRole('radio', {name: 'Awareness · reach'})).toBeChecked();
  next();
  select('Countries (two-letter codes)', 'US');
  expect(screen.getByText('Selected audience · US · Ages 18–65')).toBeVisible();
  next();
  select('Lifetime budget (USD)', '50.12');
  select('Start time', '2099-04-17T15:00');
  select('End time', '2099-04-19T15:00');
  expect(screen.getByText('2 days')).toBeVisible();
  expect(screen.getByText('$25.06')).toBeVisible();
  next();
  expect(screen.getByLabelText('Exact advertisement video')).toHaveAttribute('src', '/api/backend/v1/renders/render/video');
  select('Primary text', 'Draft text');
  expect(within(screen.getByRole('figure')).getByText('Draft text')).toBeVisible();
  expect(within(screen.getByRole('figure')).getByText('Test Page')).toBeVisible();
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
      activation_hash: 'a'.repeat(64), configuration: {
        primary_text: 'Final text', ad_account_id: 'act_2', page_id: '3', currency: 'USD',
        budget_minor: 5012, objective: 'WEBSITE_TRAFFIC', render_id: 'render',
        headline: 'Explore the offer', cta: 'LEARN_MORE', destination: 'https://example.com/offer',
        countries: ['US'], age_min: 18, age_max: 65, placements: ['FACEBOOK_REELS'],
        start_at: '2099-04-17T10:00:00Z', end_at: '2099-04-19T10:00:00Z',
      }}]);
  }));
  mount(<AdvertisementHistory brandId="brand" />);
  fireEvent.click(await screen.findByRole('button', {name: 'Review activation'}));
  const review = screen.getByRole('region', {name: 'Authorize ad delivery'});
  expect(within(review).getByLabelText('Exact advertisement video')).toHaveAttribute('src', '/api/backend/v1/renders/render/video');
  expect(within(review).getByText('Est. average daily budget')).toBeVisible();
  expect(within(within(review).getByRole('figure')).getByText('Learn more')).toBeVisible();
  expect(within(review).getByText('https://example.com/offer')).toBeVisible();
  expect(within(review).getByRole('button', {name: 'Authorize activation'})).toBeDisabled();
  expect(writes).toHaveLength(0);
  fireEvent.click(within(review).getByLabelText(/I authorize Meta/));
  fireEvent.click(within(review).getByRole('button', {name: 'Authorize activation'}));
  await waitFor(() => expect(writes).toEqual(['/api/backend/v1/brands/brand/social/ads/ad/activate']));
});

it('shows the render thumbnail, delivery state, and reported spend against budget and can pause', async () => {
  const writes: string[] = [];
  let paused = false;
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith('/pause') && init?.method === 'POST') {
      writes.push(url);
      paused = true;
      return Response.json({status: 'PAUSED'});
    }
    if (url.endsWith('/delivery-access')) return Response.json({enabled: false});
    if (url.endsWith('/delivery')) {
      const status = paused ? 'PAUSED' : 'ACTIVE';
      const level = {effective_status: status, configured_status: status};
      return Response.json({...level, spend: '12.50', currency: 'USD',
        levels: {campaign: level, adset: level, ad: level}});
    }
    return Response.json([{id: 'ad', status: paused ? 'PAUSED' : 'ACTIVE', remote: {ad: '123'},
      configuration: {render_id: 'render', objective: 'WEBSITE_TRAFFIC', primary_text: 'Our latest ad',
        currency: 'USD', budget_minor: 5000, ad_account_id: 'act_2'}}]);
  }));
  const {container} = mount(<AdvertisementHistory brandId="brand" />);
  expect(await screen.findByText('Website traffic · link clicks')).toBeVisible();
  expect(container.querySelector('img')).toHaveAttribute('src', '/api/backend/v1/renders/render/preview');
  expect(screen.getByText(/Spend unavailable/)).toBeVisible();
  fireEvent.click(screen.getByRole('button', {name: 'Refresh delivery and spend'}));
  expect(await screen.findByText('$12.50 / $50.00 USD')).toBeVisible();
  expect(screen.getByRole('progressbar', {name: 'Lifetime budget used'})).toHaveAttribute('value', '12.5');
  fireEvent.click(screen.getByRole('button', {name: 'Pause ad'}));
  expect(await screen.findByText('paused', {exact: true})).toBeVisible();
  expect(writes).toEqual(['/api/backend/v1/brands/brand/social/ads/ad/pause']);
});


it.each([
  ['REEL_INELIGIBLE', /paid Meta advertising rights/],
  ['ENGINE_APPROVAL_REQUIRED', /Approve this exact creative revision/],
  ['ENGINE_MEDIA_CHANGED', /render a new approved version/],
])('explains ad eligibility for %s', async (code, guidance) => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => url.endsWith('/delivery-access')
    ? Response.json({enabled: false, preparation_enabled: true}) : Response.json({
    error: {code, message: 'The exact render is ineligible.'},
  }, {status: 422})));
  mount(<CreateAd brandId="brand" renderId="render" playUrl="/v1/renders/render/video" />);
  expect(await screen.findByText(guidance)).toBeVisible();
  expect(screen.getByRole('button', {name: 'Create ad'})).toBeDisabled();
});

it('keeps ad creation hidden and skips eligibility when preparation is disabled', async () => {
  const fetcher = vi.fn(async () => Response.json({enabled: false, preparation_enabled: false}));
  vi.stubGlobal('fetch', fetcher);
  mount(<CreateAd brandId="brand" renderId="render" playUrl="/v1/renders/render/video" />);
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1));
  expect(fetcher.mock.calls[0]).toEqual(expect.arrayContaining([expect.stringContaining('/delivery-access')]));
  expect(screen.queryByRole('button', {name: 'Create ad'})).toBeNull();
});
