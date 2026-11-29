import {QueryClient, QueryClientProvider} from '@tanstack/react-query';
import {render, screen, waitFor, within} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {afterEach, expect, it, vi} from 'vitest';
import {GenerateVideoAction} from '@/features/video-studio/production-action';

const {push} = vi.hoisted(() => ({push: vi.fn()}));
vi.mock('next/navigation', () => ({useRouter: () => ({push})}));

vi.mock('@/components/shared/workflow', async importOriginal => {
  const actual = await importOriginal<typeof import('@/components/shared/workflow')>();
  return {
    ...actual,
    Dialog: ({title, children}: Parameters<typeof actual.Dialog>[0]) =>
      <div role="dialog" aria-label={title}>{children}</div>,
  };
});

const idea = {id: 'idea', revision: 3};
const production = {id: 'video-job', brand_id: 'brand', concept_id: idea.id, concept_revision: idea.revision, status: 'PENDING'};

function showAction(items: Array<typeof production> = []) {
  const fetch = vi.fn((_url: string, options?: RequestInit) => Promise.resolve(
    Response.json(options?.method === 'POST' ? production : {items, limit: 20, offset: 0}),
  ));
  vi.stubGlobal('fetch', fetch);
  const queryClient = new QueryClient({defaultOptions: {queries: {retry: false}}});
  render(<QueryClientProvider client={queryClient}>
    <GenerateVideoAction brandId="brand" idea={idea} reload={vi.fn()} />
  </QueryClientProvider>);
  const starts = () => fetch.mock.calls.filter(([, options]) => options?.method === 'POST');
  return {starts};
}

afterEach(() => {
  vi.unstubAllGlobals();
  push.mockClear();
});

it('starts a video only after an explicit media authorization and submit', async () => {
  const {starts} = showAction();
  const generate = screen.getByRole('button', {name: 'Generate video'});
  await waitFor(() => expect(generate).toBeEnabled());
  expect(starts()).toHaveLength(0);
  await userEvent.click(generate);
  const dialog = within(screen.getByRole('dialog', {name: 'Generate video'}));
  const submit = dialog.getByRole('button', {name: 'Generate video'});
  expect(submit).toBeDisabled();
  await userEvent.click(dialog.getByRole('checkbox', {name: 'I authorize Adjacent AI to use eligible media for this video.'}));
  expect(starts()).toHaveLength(0);
  await userEvent.click(submit);
  await waitFor(() => expect(push).toHaveBeenCalledWith('/workspace/brand/productions/video-job'));
  expect(starts()).toHaveLength(1);
  expect(JSON.parse(String(starts()[0][1]?.body))).toEqual({expected_concept_revision: 3, confirm_media_use: true});
});

it('offers a link to resume the saved job without starting another video', async () => {
  const {starts} = showAction([production]);
  expect(await screen.findByRole('link', {name: 'View video progress'}))
    .toHaveAttribute('href', '/workspace/brand/productions/video-job');
  expect(starts()).toHaveLength(0);
});
