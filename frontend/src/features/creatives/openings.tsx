'use client';
import { readSeconds } from './silent-preview';
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { gatewayFetch } from '@/api/client';
import { Button } from '@/components/ui/button';

type Job = { key: string; status: string; asset?: string; creator: string; reference: string; cost: number };
type Library = {
  seconds: number;
  people: { id: string; name: string; portrait: string }[];
  references: {
    id: string;
    activity: string;
    expression: string;
    hooks?: string[];
    angles?: Record<string, string>;
  }[];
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
export function useOpenings(base: string, campaign?: string) {
  return useQuery({
    queryKey: ['openings', base, campaign],
    queryFn: () =>
      gatewayFetch<Library>(
        base + '/openings' + (campaign ? '?campaign=' + encodeURIComponent(campaign) : ''),
      ),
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
  reference,
  person,
  pick,
}: {
  base: string;
  library: ReturnType<typeof useOpenings>;
  seconds: number;
  setSeconds: (s: number) => void;
  useClip: (id: string) => Promise<void>;
  edit: (s: string) => void;
  hook?: string;
  reference: string;
  person: string;
  pick: (value: string) => void;
}) {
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
  const planned = hook ?? '';
  const tooLong = !!planned.trim() && readSeconds(planned) > seconds;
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
        <div className="ugc-fields">
          <div className="ugc-people">
            {data.people.map((p) => (
              <button key={p.id} aria-pressed={creator.id === p.id} onClick={() => pick(p.id)}>
                <img alt="" src={media(p.portrait)} />
                {p.name}
              </button>
            ))}
          </div>
          <details
            open={
              !data.history.some(
                (j) => j.creator === creator.id && j.reference === ref.id && j.status === 'ACCEPTED',
              )
            }
          >
            <summary>Generate new footage</summary>
            <div className="ugc-fields">
              <label>
                New reaction duration (seconds)
                <input
                  type="number"
                  min={2}
                  max={45}
                  value={seconds}
                  onChange={(e) => setSeconds(Number(e.target.value))}
                />
              </label>
              <small>
                Standalone exports need at least 3 seconds. A 2-second reaction needs a product demo to reach
                3 seconds.
              </small>
              {tooLong && <p role="alert">Shorten the hook above before generating this reaction.</p>}
              <small>Generation creates reusable footage. Text and demo edits are free.</small>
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
                      {estimate.seconds}s of footage for a {seconds}s opening. Estimated{' '}
                      {money(estimate.cents)} including{' '}
                      {estimate.input_cents ? money(estimate.input_cents) : 'the fee'} for the reference. Only
                      the portrait and performance are shared.
                    </p>
                    {seconds === 2 && (
                      <p role="alert">
                        To export this 2-second opening, add at least 1 second of demo footage or choose a
                        longer reaction before purchasing.
                      </p>
                    )}
                    <Button
                      disabled={busy || tooLong}
                      onClick={() => {
                        if (planned.trim()) edit(planned);
                        void send('generate');
                      }}
                    >
                      Confirm {money(estimate.cents)} and generate opening
                    </Button>
                  </>
                ))}
            </div>
          </details>
        </div>
      )}
      {data.history
        .filter((j) => j.reference === ref?.id && j.creator === creator?.id)
        .map((job) => (
          <div key={job.key} className="ugc-fields ugc-search">
            <strong>
              {data.people.find((p) => p.id === job.creator)?.name ?? 'Private opening'} ·{' '}
              {data.references.find((r) => r.id === job.reference)?.activity}
            </strong>
            <span role="status">
              {labels[job.status] ?? 'Needs operator review. Check billing before retrying.'} ·{' '}
              {job.status === 'ACCEPTED' ? 'Original estimate' : 'Estimated'} {money(job.cost)}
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
