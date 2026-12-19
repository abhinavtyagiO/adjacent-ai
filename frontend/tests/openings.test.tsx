import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { SilentStudio, OptionalDemos } from '@/features/creatives/silent';

afterEach(() => vi.unstubAllGlobals());
function setup(node: React.ReactNode) {
  render(<QueryClientProvider client={new QueryClient()}>{node}</QueryClientProvider>);
}
it('offers a creator without footage and only confirms after an estimate', async () => {
  const requests: Record<string, unknown>[] = [];
  vi.stubGlobal('fetch', async (url: string, options: RequestInit) => {
    if (!url.endsWith('/openings')) return Response.json([]);
    if (options.method === 'POST') {
      requests.push(JSON.parse(String(options.body)));
      return Response.json({ quote: 'review', cents: 18, seconds: 6 });
    }
    return Response.json({
      people: [{ id: 'Kai', name: 'Kai', portrait: 'portrait' }],
      references: [
        { id: 'other', activity: 'Double take', expression: 'excited' },
        {
          id: 'ref',
          activity: 'Checking a phone',
          expression: 'surprised',
          hooks: ['Why scroll during study time?'],
        },
      ],
      history: [],
      seconds: 3,
    });
  });
  setup(<SilentStudio brand="opal" revision={5} busy={false} existing={vi.fn()} done={vi.fn()} />);
  await waitFor(() => expect(screen.getByText('Use Silent UGC')).toBeEnabled());
  fireEvent.click(screen.getByText('Use Silent UGC'));
  expect(screen.queryByRole('dialog')).toBeNull();
  fireEvent.click(screen.getByText('Double take'));
  expect(screen.getByRole('dialog')).toBeVisible();
  fireEvent.click(screen.getByLabelText('Close editor'));
  expect(requests).toEqual([]);
  fireEvent.click(screen.getByText('Checking a phone'));
  expect(screen.getByLabelText('Opening hook')).toHaveValue('Why scroll during study time?');
  expect(screen.getByText('Kai')).toBeVisible();
  fireEvent.click(screen.getByText('Check reuse and cost'));
  const button = await screen.findByText(/Confirm \$0.18/);
  expect(requests).toEqual([{ creator: 'Kai', reference: 'ref', seconds: 3 }]);
  fireEvent.click(button);
  await waitFor(() => expect(requests[1]).toEqual({ ...requests[0], confirm: 'review' }));
});
it('keeps product recording intake optional until expanded', () => {
  const fetcher = vi.fn();
  vi.stubGlobal('fetch', fetcher);
  setup(<OptionalDemos brand="opal" />);
  expect(screen.getByText('Save recording')).not.toBeVisible();
  expect(fetcher).not.toHaveBeenCalled();
});

it('preserves the selected hook across a manual demo and exports the edited timeline without generation', async () => {
  const submit = vi.fn();
  const moment = { activity: 'Laptop reaction', caption_y: 0.22, feature: 'demo' };
  const line = 'Why does homework suddenly make every notification interesting?';
  vi.stubGlobal('fetch', async (url: string, opts: RequestInit) => {
    if (opts.method === 'POST') {
      submit(url, JSON.parse(String(opts.body)));
      return Response.json({ id: 'private' });
    }
    if (url.endsWith('/openings'))
      return Response.json({ seconds: 3, people: [], references: [], history: [] });
    return Response.json([
      {
        asset_id: 'iris',
        kind: 'footage',
        preview: true,
        available: 3041,
        creator: 'iris',
        name: 'Iris',
        moment,
        hooks: { '': { 'Another tab. Same unfinished essay.': {}, [line]: {} } },
      },
      { asset_id: 'demo', kind: 'demo', preview: true, available: 6400, moment },
    ]);
  });
  setup(<SilentStudio brand="opal" revision={5} busy={false} existing={vi.fn()} done={vi.fn()} />);
  await waitFor(() => expect(screen.getByText('Use Silent UGC')).toBeEnabled());
  fireEvent.click(screen.getByText('Use Silent UGC'));
  fireEvent.click(await screen.findByRole('button', { name: line }));
  expect(screen.getByText(/Fits · needs 3s/)).toBeVisible();
  fireEvent.change(screen.getByLabelText('Product demonstration'), { target: { value: 'demo' } });
  expect(screen.queryByText('Hook position')).toBeNull();
  const overlay = screen.getByLabelText(/Opening text/);
  const rect = (left: number, top: number, width: number, height: number) =>
    ({ left, top, width, height }) as DOMRect;
  overlay.parentElement!.getBoundingClientRect = () => rect(0, 0, 300, 540);
  overlay.getBoundingClientRect = () => rect(60, 54, 180, 54);
  vi.stubGlobal('PointerEvent', MouseEvent);
  overlay.setPointerCapture = vi.fn();
  fireEvent.pointerDown(overlay, { pointerId: 1, clientX: 140, clientY: 70, button: 0 });
  fireEvent.pointerMove(overlay, { pointerId: 1, clientX: 110, clientY: 340 });
  expect(overlay.style.left).toBe('40%');
  expect(overlay.style.top).toBe('65%');
  fireEvent.lostPointerCapture(overlay);
  overlay.getBoundingClientRect = () => rect(30, 324, 180, 54);
  fireEvent.pointerDown(overlay.querySelector('[data-edge=e]')!, {
    pointerId: 2,
    clientX: 210,
    clientY: 351,
    button: 0,
  });
  fireEvent.pointerMove(overlay, { pointerId: 2, clientX: 255, clientY: 351 });
  expect(overlay.style.transform).toContain('scale(1.25)');
  expect(screen.getByLabelText('Opening hook')).toHaveValue(line);
  expect(screen.getByLabelText('Total video duration (s)')).toHaveValue(9);
  fireEvent.change(screen.getByLabelText('Opening hook'), { target: { value: 'Another study break?' } });
  fireEvent.click(screen.getByText('Create private draft'));
  await waitFor(() =>
    expect(submit).toHaveBeenCalledWith(
      '/api/backend/v1/brands/opal/ugc',
      expect.objectContaining({
        manual_demo: true,
        seconds: 9,
        opening: 3,
        caption_y: 0.65,
        style: expect.objectContaining({ scale: 1.25, x: expect.closeTo(0.475) }),
        hook: 'Another study break?',
        choice: expect.objectContaining({ selected: line, edited: true }),
      }),
    ),
  );
  expect(submit).toHaveBeenCalledTimes(1);
});

it('loads nearby previews by page and flags a demo-only opening before purchase', async () => {
  const observe = vi.fn();
  vi.stubGlobal('IntersectionObserver', class {
    observe = observe;
    disconnect = vi.fn();
  });
  const references = Array.from({length: 9}, (_, i) => ({
    id: String(i), activity: 'Reaction ' + i, expression: 'surprise',
  }));
  vi.stubGlobal('fetch', async (url: string, options: RequestInit) => {
    if (!url.endsWith('/openings')) return Response.json([]);
    if (options.method === 'POST') return Response.json({quote: 'review', cents: 18, seconds: 6});
    return Response.json({people: [{id: 'Kai', name: 'Kai', portrait: 'portrait'}], references, history: [], seconds: 3});
  });
  setup(<SilentStudio brand="opal" revision={5} busy={false} existing={vi.fn()} done={vi.fn()} />);
  await waitFor(() => expect(screen.getByText('Use Silent UGC')).toBeEnabled());
  fireEvent.click(screen.getByText('Use Silent UGC'));
  expect(observe).toHaveBeenCalledTimes(8);
  expect(observe.mock.calls[0][0]).not.toHaveAttribute('src');
  expect(screen.queryByText('Reaction 8')).toBeNull();
  fireEvent.click(screen.getByText('Next'));
  expect(screen.queryByText('Reaction 0')).toBeNull();
  fireEvent.click(screen.getByText('Reaction 8'));
  fireEvent.change(screen.getByLabelText('New reaction duration (seconds)'), {target: {value: '2'}});
  expect(screen.getByText(/Standalone exports need/)).toBeVisible();
  fireEvent.click(screen.getByText('Check reuse and cost'));
  expect(await screen.findByText(/To export this 2-second opening/)).toBeVisible();
  expect(screen.getByText(/Confirm \$0.18/)).toBeVisible();
});

it('keeps a saved scene intact when browsing different angles', async () => {
  const hook = 'My saved opening';
  const lines = ['First', 'Second', 'Third', 'Fourth', 'Fifth', 'Sixth'];
  const hooks = Object.fromEntries(lines.map((line) => [line, { category: 'humor' }]));
  vi.stubGlobal('fetch', async (url: string) => {
    if (url.endsWith('/drafts/old'))
      return Response.json([
        { hook, revision: 2, footage: 'iris', commercial: false, clip_offset: 0, demo_offset: 0, seconds: 3 },
      ]);
    if (url.endsWith('/openings'))
      return Response.json({ seconds: 3, people: [], references: [], history: [] });
    return Response.json([
      {
        asset_id: 'iris', kind: 'footage', preview: true, available: 3000, creator: 'iris',
        name: 'Iris', moment: { activity: 'Laptop reaction' }, hooks: { '': hooks },
      },
    ]);
  });
  setup(<SilentStudio run="old" brand="opal" revision={5} busy={false} existing={vi.fn()} done={vi.fn()} />);
  fireEvent.click(await screen.findByText('Edit previous draft'));
  fireEvent.click(screen.getByText(/Edit scenes/));
  fireEvent.click(await screen.findByText('Show other angles'));
  expect(screen.getByRole('button', { name: 'Sixth' })).toBeVisible();
  expect(screen.getByLabelText('Opening hook')).toHaveValue(hook);
});
