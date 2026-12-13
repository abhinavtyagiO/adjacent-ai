import {QueryClient, QueryClientProvider} from '@tanstack/react-query';
import {fireEvent, render, screen, waitFor} from '@testing-library/react';
import {afterEach, expect, it, vi} from 'vitest';
import {ReelActions, ScheduledReels} from '@/features/social/reels';
import {scheduledInstant} from '@/features/social/reel-time';

afterEach(() => vi.unstubAllGlobals());
const approvedAccount = {id: 'account', username: 'orbit_demo', status: 'CONNECTED', scopes: ['instagram_content_publish']};
const queued = {
  id: 'publication', render_id: 'render', username: 'orbit_demo', caption: 'Reel caption',
  schedule_at: '2099-04-17T15:00:00Z', timezone: 'UTC', status: 'QUEUED',
};
function setup(node: React.ReactNode) {
  return render(<QueryClientProvider client={new QueryClient({defaultOptions: {queries: {retry: false}}})}>
    {node}
  </QueryClientProvider>);
}

it('shows the exact preview and submits an explicit timezone-aware schedule', async () => {
  vi.stubGlobal('crypto', {randomUUID: () => 'request-id'});
  const fetcher = vi.fn(async (url: string, options?: RequestInit) => {
    if (url.includes('/eligibility/')) return Response.json({ready: true, caption: 'Suggested caption'});
    if (url.endsWith('/connections')) return Response.json({connections: [approvedAccount]});
    if (options?.method === 'POST') return Response.json(queued);
    return Response.json([]);
  });
  vi.stubGlobal('fetch', fetcher);
  setup(<ReelActions brandId="brand" renderId="render" playUrl="/v1/renders/render/video" />);
  fireEvent.click(await screen.findByRole('button', {name: 'Post Reel'}));
  expect(await screen.findByLabelText('Exact Reel preview')).toHaveAttribute('src', '/api/backend/v1/renders/render/video');
  fireEvent.change(await screen.findByLabelText('Instagram account'), {target: {value: 'account'}});
  fireEvent.change(screen.getByLabelText('Caption and hashtags'), {target: {value: 'Reel caption #planning'}});
  fireEvent.click(screen.getByLabelText('Schedule'));
  fireEvent.change(screen.getByLabelText('Timezone'), {target: {value: 'Asia/Kolkata'}});
  fireEvent.change(screen.getByLabelText('Custom date and time'), {target: {value: '2099-04-17T20:30'}});
  const submit = screen.getByRole('button', {name: 'Confirm schedule'});
  expect(submit).toBeDisabled();
  fireEvent.click(screen.getByLabelText(/I approve this video/));
  fireEvent.click(submit);
  await waitFor(() => expect(fetcher.mock.calls.some(([, options]) => options?.method === 'POST')).toBe(true));
  const options = fetcher.mock.calls.find(([, item]) => item?.method === 'POST')?.[1];
  expect(JSON.parse(String(options?.body))).toMatchObject({
    request_id: 'request-id', render_id: 'render', connection_id: 'account', caption: 'Reel caption #planning',
    scheduled_at: '2099-04-17T20:30:00+05:30', timezone: 'Asia/Kolkata', approved: true,
  });
});

it('shows the saved agenda and cancels a queued item', async () => {
  let items = [queued];
  const fetcher = vi.fn(async (url: string, options?: RequestInit) => {
    if (url.endsWith('/publication/cancel') && options?.method === 'POST') {
      items = [];
      return Response.json({...queued, status: 'CANCELLED'});
    }
    return Response.json(items);
  });
  vi.stubGlobal('fetch', fetcher);
  setup(<ScheduledReels brandId="brand" />);
  expect(await screen.findByText('Scheduled · @orbit_demo')).toBeVisible();
  fireEvent.click(screen.getByRole('button', {name: 'Cancel publication'}));
  expect(await screen.findByText('No scheduled Reels.')).toBeVisible();
});

it('handles nonexistent and repeated local times explicitly', () => {
  expect(() => scheduledInstant('2026-03-08T02:30', 'America/New_York')).toThrow('does not exist');
  expect(scheduledInstant('2026-11-01T01:30', 'America/New_York', 'first')).toBe('2026-11-01T01:30:00-04:00');
  expect(scheduledInstant('2026-11-01T01:30', 'America/New_York', 'second')).toBe('2026-11-01T01:30:00-05:00');
});

it('keeps the caption and request key when an immediate publish submission needs a retry', async () => {
  vi.stubGlobal('crypto', {randomUUID: vi.fn(() => 'stable-request')});
  const bodies: Record<string, unknown>[] = [];
  const fetcher = vi.fn(async (url: string, options?: RequestInit) => {
    if (url.includes('/eligibility/')) return Response.json({ready: true, caption: ''});
    if (url.endsWith('/connections')) return Response.json({connections: [approvedAccount]});
    if (options?.method === 'POST') {
      bodies.push(JSON.parse(String(options.body)));
      if (bodies.length === 1) return Response.json({error: {message: 'Temporary connection error'}}, {status: 503});
      return Response.json(queued);
    }
    return Response.json([]);
  });
  vi.stubGlobal('fetch', fetcher);
  setup(<ReelActions brandId="brand" renderId="render" playUrl="/v1/renders/render/video" />);
  fireEvent.click(await screen.findByRole('button', {name: 'Post Reel'}));
  fireEvent.change(await screen.findByLabelText('Instagram account'), {target: {value: 'account'}});
  fireEvent.change(screen.getByLabelText('Caption and hashtags'), {target: {value: 'Keep my caption'}});
  fireEvent.click(screen.getByLabelText(/I approve this video/));
  fireEvent.click(screen.getByRole('button', {name: 'Confirm post now'}));
  expect(await screen.findByText('Temporary connection error')).toBeVisible();
  expect(screen.getByLabelText('Caption and hashtags')).toHaveValue('Keep my caption');
  fireEvent.click(screen.getByRole('button', {name: 'Confirm post now'}));
  await waitFor(() => expect(bodies).toHaveLength(2));
  expect(bodies[1]).toEqual(bodies[0]);
  expect(bodies[0]).toMatchObject({scheduled_at: null, caption: 'Keep my caption'});
});

it('requires fresh confirmation after edits and never substitutes a missing destination', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.includes('/eligibility/')) return Response.json({ready: true, caption: 'Review this'});
    if (url.endsWith('/connections')) return Response.json({connections: [approvedAccount]});
    return Response.json([]);
  }));
  const client = new QueryClient({defaultOptions: {queries: {retry: false}}});
  render(<QueryClientProvider client={client}>
    <ReelActions brandId="brand" renderId="render" playUrl="/v1/renders/render/video" />
  </QueryClientProvider>);
  fireEvent.click(await screen.findByRole('button', {name: 'Post Reel'}));
  const select = await screen.findByLabelText('Instagram account');
  fireEvent.change(select, {target: {value: 'account'}});
  const confirmation = screen.getByLabelText(/I approve this video/);
  const confirm = () => fireEvent.click(confirmation);
  confirm();
  fireEvent.change(screen.getByLabelText('Caption and hashtags'), {target: {value: 'Edited'}});
  expect(confirmation).not.toBeChecked();
  confirm();
  fireEvent.click(screen.getByLabelText('Schedule'));
  expect(confirmation).not.toBeChecked();
  confirm();
  fireEvent.change(screen.getByLabelText('Timezone'), {target: {value: 'Asia/Kolkata'}});
  expect(confirmation).not.toBeChecked();
  confirm();
  fireEvent.change(screen.getByLabelText('Custom date and time'), {target: {value: '2099-04-17T20:30'}});
  expect(confirmation).not.toBeChecked();
  confirm();
  fireEvent.click(screen.getByLabelText(/AI-generated content label/));
  expect(confirmation).not.toBeChecked();
  confirm();
  client.setQueryData(['reel-accounts', 'brand'], {connections: [
    {...approvedAccount, id: 'different', username: 'other_handle'},
  ]});
  await screen.findByText('Selected account unavailable');
  expect(select).toHaveValue('account');
  expect(confirmation).not.toBeChecked();
  expect(screen.getByRole('button', {name: 'Confirm schedule'})).toBeDisabled();
});
