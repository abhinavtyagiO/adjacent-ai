import {QueryClient, QueryClientProvider} from '@tanstack/react-query';
import {fireEvent, render, screen, waitFor} from '@testing-library/react';
import {afterEach, expect, it, vi} from 'vitest';
import {ConnectedAccounts} from '@/features/social/connected-accounts';

afterEach(() => vi.unstubAllGlobals());
const empty = {ready: true, connections: [], choices: [], attempt_id: null};
const selected = {id: 'local', name: 'Orbit', username: 'orbit_demo', status: 'CONNECTED',
  synced_at: '2026-12-11T04:00:00Z', expires_at: null, scopes: ['instagram_basic'],
  posts: [], ad_status: 'NOT_SHARED', ad_accounts: []};

function mount(fetcher: (url: string, init?: RequestInit) => Promise<Response>) {
  vi.stubGlobal('fetch', (url: string, init?: RequestInit) => url.endsWith('/delivery-access')
    ? Promise.resolve(Response.json({enabled: false, preparation_enabled: false}))
    : fetcher(url, init));
  render(<QueryClientProvider client={new QueryClient()}>
    <ConnectedAccounts brandId="brand" name="Orbit" />
  </QueryClientProvider>);
}

it('keeps Instagram usable without ads and confirms disconnection', async () => {
  const fetcher = vi.fn()
    .mockResolvedValueOnce(Response.json({...empty, attempt_id: 'attempt', choices: [{key: 'choice', username: 'orbit_demo'}]}))
    .mockResolvedValueOnce(Response.json({...empty, connections: [selected]}))
    .mockResolvedValueOnce(Response.json(empty));
  mount(fetcher);
  fireEvent.click(await screen.findByRole('button', {name: 'Use @orbit_demo'}));
  expect(await screen.findByText('@orbit_demo')).toBeVisible();
  expect(screen.queryByText(/Meta Ads/)).toBeNull();
  expect(screen.getByText('No recent posts yet.')).toBeVisible();
  expect(fetcher.mock.calls[1][0]).toBe('/api/backend/v1/brands/brand/social/bindings');
  expect(JSON.parse(fetcher.mock.calls[1][1].body)).toEqual({attempt_id:'attempt',choice:'choice'});
  fireEvent.click(screen.getByText('Disconnect'));
  expect(fetcher).toHaveBeenCalledTimes(2);
  fireEvent.click(screen.getByText('Confirm disconnect'));
  expect(await screen.findByText('Connect Instagram')).toBeVisible();
  expect(fetcher.mock.calls[2][0]).toContain('/connections/local/disconnect');
});

it('shows recent posts, then requires reconnect if access is lost', async () => {
  const post = {id: 'post', kind: 'REELS', caption: 'Our new planner', timestamp: selected.synced_at,
    permalink: 'https://www.instagram.com/reel/demo/'};
  const fetcher = vi.fn()
    .mockResolvedValueOnce(Response.json({...empty, connections: [{...selected,posts:[post]}]}))
    .mockResolvedValueOnce(Response.json({...empty, connections: [{...selected,status:'RECONNECT_REQUIRED'}]}));
  mount(fetcher);
  expect(await screen.findByText('Our new planner')).toBeVisible();
  expect(screen.getByRole('link')).toHaveAttribute('href',post.permalink);
  fireEvent.click(screen.getByText('Refresh'));
  await waitFor(() => expect(screen.getByText('Reconnect required')).toBeVisible());
  expect(screen.queryByText('Our new planner')).toBeNull();
  expect(screen.getByText('Reconnect')).toBeEnabled();
});
