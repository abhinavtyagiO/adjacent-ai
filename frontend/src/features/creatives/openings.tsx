'use client';
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { gatewayFetch } from '@/api/client';
import { Button } from '@/components/ui/button';

type Job = { key: string; status: string; asset?: string; creator: string; reference: string; cost: number };
type Library = {
  seconds: number;
  people: { id: string; name: string; portrait: string }[];
  references: { id: string; activity: string; expression: string; hooks?: string[] }[];
  history: Job[];
};
const labels: Record<string, string> = {
  RESERVED: 'Budget reserved',
  SUBMITTING: 'Sending request',
  IN_QUEUE: 'Waiting in queue',
  IN_PROGRESS: 'Generating',
  DOWNLOADING: 'Saving video',
  AWAITING_IMPORT: 'Checking video',
  CANCELLING: 'Cancellation requested',
  REVIEW: 'Ready for review',
  ACCEPTED: 'Saved privately',
  REJECTED: 'Rejected',
  CANCELLED: 'Cancelled',
  RELEASED: 'Not billed. Check permissions and try again.',
};
const active = [
  'RESERVED',
  'SUBMITTING',
  'IN_QUEUE',
  'IN_PROGRESS',
  'DOWNLOADING',
  'AWAITING_IMPORT',
  'CANCELLING',
];
export function useOpenings(base: string) {
  return useQuery({
    queryKey: ['openings', base],
    queryFn: () => gatewayFetch<Library>(base + '/openings'),
    retry: false,
    refetchInterval: (q) => (q.state.data?.history.some((j) => active.includes(j.status)) ? 4500 : false),
  });
}
export const money = (n: number) => '$' + (n / 100).toFixed(2);
export function Openings({
  base,
  library,
  seconds,
  setSeconds,
  useClip,
  edit,
  hook,
  demos,
  demo,
  setDemo,
}: {
  base: string;
  library: ReturnType<typeof useOpenings>;
  seconds: number;
  setSeconds: (s: number) => void;
  useClip: (id: string) => Promise<void>;
  edit: (s: string) => void;
  hook?: string;
  demos: { asset_id: string; moment: { feature: string; activity: string } }[];
  demo: string;
  setDemo: (v: string) => void;
}) {
  const [person, pick] = useState(''),
    [reference, select] = useState('');
  const [busy, setBusy] = useState(false),
    [error, setError] = useState('');
  const [quote, save] = useState<{
    id: string;
    quote: string;
    seconds: number;
    cents: number;
    input_cents?: number;
    existing?: string;
  }>();
  const data = library.data;
  if (!data) return null;
  const creator = data.people.find((p) => p.id === person) ?? data.people[0];
  const ref = data.references.find((r) => r.id === reference) ?? data.references[0];
  const media = (id: string) => '/api/backend' + base + '/media/' + id;
  const input = { creator: creator?.id, reference: ref?.id, seconds };
  const id = JSON.stringify([base, input]);
  const estimate = quote?.id === id ? quote : undefined;
  const planned = hook ?? ref?.hooks?.[0] ?? '';
  const tooLong = planned.length > seconds * 21 || planned.trim().split(/\s+/).length > seconds * 3.2;
  const recording = demos.find((d) => d.asset_id === demo);
  async function send(action: string, job?: Job) {
    setBusy(true);
    setError('');
    try {
      const result = await gatewayFetch<{
        quote: string;
        seconds: number;
        cents: number;
        input_cents?: number;
        existing?: string;
      }>(base + (job ? '/decision' : '/openings'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(
          job
            ? { action, key: job.key }
            : { ...input, confirm: action === 'generate' ? estimate?.quote : undefined },
        ),
      });
      save(result.quote ? { ...result, id } : undefined);
      await library.refetch();
      if (action === 'accept' && job?.asset) await useClip(job.asset);
    } catch {
      setError('Check the latest progress, available budget and selection before trying again.');
      void library.refetch();
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      {creator && ref && (
        <details open={!data.history.length} className="ugc-search">
          <summary>Choose a new opening · estimate before spending</summary>
          <div className="ugc-fields">
            <div className="ugc-people">
              {data.people.map((p) => (
                <button key={p.id} aria-pressed={creator.id === p.id} onClick={() => pick(p.id)}>
                  <img alt="" src={media(p.portrait)} />
                  {p.name}
                </button>
              ))}
            </div>
            <label>
              Reference performance
              <select value={ref.id} onChange={(e) => select(e.target.value)}>
                {data.references.map((r, i) => (
                  <option key={r.id} value={r.id}>
                    {r.activity} · {r.expression}
                    {i === 0 && r.hooks?.length ? ' · Suggested' : ''}
                  </option>
                ))}
              </select>
            </label>
            <video className="ugc-demo" controls muted playsInline src={media(ref.id)} />
            <label>
              Requested opening (seconds)
              <input
                type="number"
                min={2}
                max={45}
                value={seconds}
                onChange={(e) => setSeconds(Number(e.target.value))}
              />
            </label>
            <label>
              Plan your hook
              <textarea
                maxLength={95}
                value={hook ?? ref.hooks?.[0] ?? ''}
                onChange={(e) => edit(e.target.value)}
              />
            </label>
            {tooLong && <p role="alert">Shorten the hook or extend the opening before generating.</p>}
            {demos.length > 0 && (
              <label>
                Optional recording
                <select value={demo} onChange={(e) => setDemo(e.target.value)}>
                  <option value="">Choose later</option>
                  {demos.map((d) => (
                    <option key={d.asset_id} value={d.asset_id}>
                      {d.moment.feature} · {d.moment.activity}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {recording && <video className="ugc-demo" controls muted src={media(recording.asset_id)} />}
            <Button disabled={busy || seconds < 2 || seconds > 45} onClick={() => void send('estimate')}>
              Check reuse and cost
            </Button>
            {estimate &&
              (estimate.existing ? (
                <Button disabled={busy} onClick={() => void useClip(estimate.existing!)}>
                  Reuse matching footage · $0
                </Button>
              ) : (
                <>
                  <p>
                    {estimate.seconds}s of footage for a {seconds}s opening. Estimated {money(estimate.cents)}{' '}
                    including {estimate.input_cents ? money(estimate.input_cents) : 'the fee'} for the
                    reference. Only the portrait and performance are shared.
                  </p>
                  <Button
                    disabled={busy || tooLong}
                    onClick={() => {
                      if (hook === undefined && ref.hooks?.[0]) edit(ref.hooks[0]);
                      void send('generate');
                    }}
                  >
                    Confirm {money(estimate.cents)} and generate opening
                  </Button>
                </>
              ))}
          </div>
        </details>
      )}
      {data.history.map((job) => (
        <div key={job.key} className="ugc-fields ugc-search">
          <strong>
            {data.people.find((p) => p.id === job.creator)?.name ?? 'Private opening'} ·{' '}
            {data.references.find((r) => r.id === job.reference)?.activity}
          </strong>
          <span role="status">
            {labels[job.status] ?? 'Needs operator review. Check billing before retrying.'} · Estimated{' '}
            {money(job.cost)}
          </span>
          {['IN_QUEUE', 'IN_PROGRESS'].includes(job.status) && (
            <Button variant="outline" disabled={busy} onClick={() => void send('cancel', job)}>
              Request cancellation
            </Button>
          )}
          {job.status === 'REVIEW' && job.asset && (
            <>
              <video className="ugc-demo" src={media(job.asset)} controls muted />
              <p>Check identity, motion and expression. Activity labels come from the reference.</p>
              <Button disabled={busy} onClick={() => void send('accept', job)}>
                Approve for private drafts
              </Button>
              <Button variant="outline" disabled={busy} onClick={() => void send('reject', job)}>
                Reject opening
              </Button>
            </>
          )}
          {job.status === 'ACCEPTED' && job.asset && (
            <Button variant="outline" onClick={() => void useClip(job.asset!)}>
              Use saved opening · $0
            </Button>
          )}
        </div>
      ))}
      {error && <p role="alert">{error}</p>}
    </>
  );
}
