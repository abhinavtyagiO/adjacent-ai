'use client';

import Link from 'next/link';
import {Dialog} from 'radix-ui';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {useEffect, useRef, useState} from 'react';
import {
  cancel, eligibility, enqueueReel, listReels, reschedule, socialAccounts, type ReelView,
} from '@/api/generated/workspace';
import {privateMediaUrl} from '@/api/client';
import {Panel, Problem} from '@/components/shared/workflow';
import {Button} from '@/components/ui/button';
import {workspaceHref} from '@/features/brands/labels';
import {scheduledInstant, tomorrowAt} from './reel-time';

const labels: Record<string, string> = {
  QUEUED: 'Scheduled', PROCESSING: 'Processing video', DISPATCHING: 'Publishing',
  VERIFYING: 'Checking Instagram', PUBLISHED: 'Published', MISSED: 'Reschedule required',
  FAILED: 'Publication failed', CANCELLED: 'Cancelled', REVIEW_REQUIRED: 'Check Instagram before retrying',
};
const reasons: Record<string, string> = {
  REEL_SCOPE_REQUIRED: 'Reconnect Instagram with content publishing access before rescheduling.',
  RECONNECT_REQUIRED: 'Reconnect your Instagram account in Settings.',
  REEL_WINDOW_EXPIRED: 'The 15-minute publication window passed. Choose a new time.',
  REEL_TIMESTAMP_UNAVAILABLE: 'Instagram confirmed publication. Its publication timestamp is unavailable.',
  REEL_PERMALINK_UNAVAILABLE: 'Instagram confirmed publication. The link is unavailable.',
  REEL_MEDIA_ID_UNAVAILABLE: 'Instagram confirmed publication. Open your account to see the Reel.',
  REEL_PUBLISH_UNCERTAIN: 'Instagram did not confirm the result. Check the destination account for this Reel.',
  REEL_CONTAINER_ERROR: 'Instagram could not process the file.',
  REEL_CONTAINER_EXPIRED: 'The Instagram upload expired. Choose a new time.',
  REEL_QUOTA_EXHAUSTED: 'This account reached its Instagram publishing limit.',
  REEL_PROCESSING_TIMEOUT: 'Instagram did not finish processing the upload.',
};

function useReels(brand: string, render?: string) {
  return useQuery({
    queryKey: ['reel-publications', brand, render],
    queryFn: () => listReels(brand, render ? {render_id: render} : undefined),
    refetchInterval: query => query.state.data?.some(row =>
      ['QUEUED', 'PROCESSING', 'DISPATCHING', 'VERIFYING'].includes(row.status)
      || (row.status === 'PUBLISHED' && !!row.media_id && !row.permalink && !row.error_code)) ? 5000 : false,
  });
}

const browserZone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';

function ScheduleFields({when, setWhen, zone, setZone, occurrence, setOccurrence}: {
  when: string; setWhen: (s: string) => void; zone: string; setZone: (s: string) => void;
  occurrence: 'first' | 'second'; setOccurrence: (s: 'first' | 'second') => void;
}) {
  const zones = [...new Set([browserZone(), 'UTC', 'Asia/Kolkata', ...Intl.supportedValuesOf('timeZone')])].sort();
  return <div className="grid gap-3">
    <label className="grid gap-1 text-sm">Timezone
      <select className="rounded-md border bg-background p-2" value={zone} onChange={event => setZone(event.target.value)}>
        {zones.map(item => <option key={item}>{item}</option>)}
      </select>
    </label>
    <div className="flex flex-wrap gap-2">
      {[9, 18].map(hour => <Button key={hour} size="sm" variant="outline" type="button"
        onClick={() => setWhen(tomorrowAt(hour, zone))}>{hour === 9 ? 'Tomorrow at 9 AM' : 'Tomorrow at 6 PM'}</Button>)}
    </div>
    <label className="grid gap-1 text-sm">Custom date and time
      <input type="datetime-local" required className="rounded-md border bg-background p-2" value={when}
        onChange={event => setWhen(event.target.value)} />
    </label>
    {when && (() => {
      try {
        if (scheduledInstant(when, zone, 'first') === scheduledInstant(when, zone, 'second')) return null;
        return <label className="grid gap-1 text-sm">Repeated local time
          <select className="rounded-md border bg-background p-2" value={occurrence}
            onChange={event => setOccurrence(event.target.value as 'first' | 'second')}>
            <option value="first">Earlier occurrence</option><option value="second">Later occurrence</option>
          </select>
        </label>;
      } catch { return null; }
    })()}
  </div>;
}

function useSchedule() {
  const [when, setWhen] = useState('');
  const [zone, setZone] = useState(browserZone);
  const [occurrence, setOccurrence] = useState<'first' | 'second'>('first');
  return {when, setWhen, zone, setZone, occurrence, setOccurrence};
}

export function ReelActions({brandId, renderId, playUrl}: {brandId: string; renderId: string; playUrl: string}) {
  const eligible = useQuery({queryKey: ['reel-eligibility', brandId, renderId], queryFn: () => eligibility(brandId, renderId), retry: false});
  const history = useReels(brandId, renderId);
  if (!eligible.data?.ready && !history.data?.length) {
    if (eligible.data?.reason && !eligible.data.reason.includes('disabled in this workspace')) {
      return <p className="text-sm text-muted-foreground">{eligible.data.reason}</p>;
    }
    return null;
  }
  return <Panel title="Instagram Reels">
    {eligible.data?.ready && <ReelComposer brandId={brandId} renderId={renderId} playUrl={playUrl} suggestion={eligible.data.caption ?? ""} />}
    {history.data?.map(row => <ReelRecord key={row.id} brandId={brandId} row={row} />)}
  </Panel>;
}

function ReelComposer({brandId, renderId, playUrl, suggestion}: {
  brandId: string; renderId: string; playUrl: string; suggestion: string;
}) {
  const [open, setOpen] = useState(false);
  const [caption, setCaption] = useState(suggestion);
  const [destination, setDestination] = useState('');
  const [scheduled, setScheduled] = useState(false);
  const [confirmation, setConfirmation] = useState<string | null>(null);
  const [ai, setAi] = useState(false);
  const timing = useSchedule();
  const key = useRef<{payload: string; id: string} | null>(null);
  const cache = useQueryClient();
  const accounts = useQuery({
    queryKey: ['reel-accounts', brandId],
    queryFn: () => socialAccounts(brandId),
    enabled: open,
    refetchInterval: open ? 5000 : false,
  });
  const connections = accounts.data?.connections ?? [];
  const account = connections.find(item => item.id === destination);
  const permitted = account?.status === 'CONNECTED' && account.scopes?.includes('instagram_content_publish');
  const material = JSON.stringify([brandId, renderId, playUrl, destination, account?.username,
    !!permitted, caption, scheduled, timing.when, timing.zone, timing.occurrence, ai]);
  const approved = confirmation === material && !!permitted;
  const resetConfirmation = () => setConfirmation(null);
  // Account refresh can invalidate a confirmation even without input from the operator.
  useEffect(() => {
    setConfirmation(current => current === material ? current : null);
  }, [material]);
  const scheduleFields = {
    ...timing,
    setWhen: (value: string) => {resetConfirmation(); timing.setWhen(value);},
    setZone: (value: string) => {resetConfirmation(); timing.setZone(value);},
    setOccurrence: (value: 'first' | 'second') => {resetConfirmation(); timing.setOccurrence(value);},
  };
  const submit = useMutation({
    mutationFn: () => {
      if (!approved || !account) throw new Error("Review the exact publication again.");
      const input = {
        render_id: renderId, connection_id: account.id, caption,
        approved: true as const, ai_generated: ai, timezone: timing.zone,
        scheduled_at: scheduled ? scheduledInstant(timing.when, timing.zone, timing.occurrence) : null,
      };
      const payload = JSON.stringify(input);
      if (key.current?.payload !== payload) key.current = {payload, id: crypto.randomUUID()};
      return enqueueReel(brandId, {...input, request_id: key.current.id});
    },
    onSuccess: () => {
      setOpen(false);
      resetConfirmation();
      key.current = null;
      void cache.invalidateQueries({queryKey: ['reel-publications', brandId]});
    },
  });
  return <Dialog.Root open={open} onOpenChange={value => {resetConfirmation(); setOpen(value);}}>
    <Dialog.Trigger asChild><Button type="button">Post Reel</Button></Dialog.Trigger>
    <Dialog.Portal>
      <Dialog.Overlay className="fixed inset-0 z-40 bg-black/55" />
      <Dialog.Content className="fixed top-1/2 left-1/2 z-50 max-h-[92dvh] w-[min(95vw,52rem)] -translate-x-1/2 -translate-y-1/2 overflow-auto rounded-xl border bg-background p-5 shadow-xl md:p-7">
        <Dialog.Title className="text-2xl font-semibold">Post Reel</Dialog.Title>
        <Dialog.Description className="mt-1 text-sm text-muted-foreground">Review the exact video and Instagram destination.</Dialog.Description>
        <div className="mt-5 grid gap-6 md:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
          <video className="mx-auto aspect-[9/16] max-h-[65vh] w-full rounded-lg bg-black" controls playsInline
            preload="metadata" src={privateMediaUrl(playUrl)} aria-label="Exact Reel preview" />
          <form className="grid gap-4" onSubmit={event => {event.preventDefault(); if (approved && permitted) submit.mutate();}}>
            {connections.length > 0 && <label className="grid gap-1 text-sm">Instagram account
              <select value={destination} className="rounded-md border bg-background p-2" onChange={event => {resetConfirmation(); setDestination(event.target.value);}}>
                <option value="" disabled>Choose an Instagram account</option>
                {!!destination && !account && <option value={destination} disabled>Selected account unavailable</option>}
                {connections.map(item => <option key={item.id} value={item.id}>@{item.username}</option>)}
              </select>
            </label>}
            {!permitted && !accounts.isPending && (!!destination || !connections.length) && <Button asChild variant="outline"><Link href={workspaceHref(brandId, 'settings')}>
              {destination ? 'Review Instagram connection' : 'Connect Instagram'}
            </Link></Button>}
            <Problem error={accounts.error} />
            <label className="grid gap-1 text-sm">Caption and hashtags
              <textarea rows={4} maxLength={2200} value={caption} className="rounded-md border bg-background p-2"
                onChange={event => {resetConfirmation(); setCaption(event.target.value);}} />
            </label>
            <fieldset className="flex gap-4 text-sm">
              <legend className="mb-2 font-medium">When to publish</legend>
              <label><input type="radio" name="reel-when" checked={!scheduled} onChange={() => {resetConfirmation(); setScheduled(false);}} /> Post now</label>
              <label><input type="radio" name="reel-when" checked={scheduled} onChange={() => {resetConfirmation(); setScheduled(true);}} /> Schedule</label>
            </fieldset>
            {scheduled && <ScheduleFields {...scheduleFields} />}
            <label className="text-sm"><input type="checkbox" checked={ai} onChange={event => {resetConfirmation(); setAi(event.target.checked);}} /> This Reel needs the AI-generated content label</label>
            <label className="text-sm"><input type="checkbox" required disabled={!permitted} checked={approved} onChange={event => setConfirmation(event.target.checked ? material : null)} /> I approve this video, caption and destination for public posting. I’ve reviewed the claims and disclosures, and no paid partnership label is required.</label>
            <Problem error={submit.error} />
            <div className="flex justify-end gap-2">
              <Dialog.Close asChild><Button type="button" variant="outline">Cancel</Button></Dialog.Close>
              <Button type="submit" disabled={!permitted || !approved || submit.isPending}>
                {submit.isPending ? 'Saving…' : scheduled ? 'Confirm schedule' : 'Confirm post now'}
              </Button>
            </div>
          </form>
        </div>
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>;
}

function ReelRecord({row, brandId}: {row: ReelView; brandId: string}) {
  const [editing, setEditing] = useState(false);
  const timing = useSchedule();
  const cache = useQueryClient();
  const change = useMutation({
    mutationFn: (action: 'cancel' | 'reschedule') => action === 'cancel'
      ? cancel(brandId, row.id)
      : reschedule(brandId, row.id, {timezone: timing.zone, scheduled_at: scheduledInstant(timing.when, timing.zone, timing.occurrence)}),
    onSuccess: () => {
      setEditing(false);
      void cache.invalidateQueries({queryKey: ['reel-publications', brandId]});
    },
  });
  return <article className="grid gap-2 border-t py-4">
    <p className="font-medium">{labels[row.status] ?? row.status} · @{row.username}</p>
    <time className="text-sm text-muted-foreground" dateTime={row.schedule_at}>
      {new Date(row.schedule_at).toLocaleString(undefined, {timeZone: row.timezone, dateStyle: 'medium', timeStyle: 'short'})} · {row.timezone}
    </time>
    {row.caption && <p className="whitespace-pre-wrap break-words text-sm">{row.caption}</p>}
    {row.error_code && <p className="text-sm text-muted-foreground">{reasons[row.error_code] ?? 'Review the video or account settings before retrying.'}</p>}
    <div className="flex flex-wrap gap-2">
      <Button variant="ghost" asChild><Link href={workspaceHref(brandId, `videos/${row.render_id}`)}>View video</Link></Button>
      {row.permalink && <Button variant="outline" asChild><a href={row.permalink} target="_blank" rel="noreferrer">View on Instagram</a></Button>}
      {!row.dispatched_at && ['QUEUED', 'PROCESSING', 'FAILED', 'MISSED'].includes(row.status) && <Button variant="outline" onClick={() => setEditing(!editing)}>Reschedule</Button>}
      {!row.dispatched_at && ['QUEUED', 'PROCESSING'].includes(row.status) && <Button disabled={change.isPending} variant="outline" onClick={() => change.mutate('cancel')}>Cancel publication</Button>}
    </div>
    {editing && <form className="grid max-w-sm gap-3" onSubmit={event => {event.preventDefault(); change.mutate('reschedule');}}>
      <ScheduleFields {...timing} />
      <Button disabled={change.isPending} type="submit">Confirm new time</Button>
    </form>}
    <Problem error={change.error} />
  </article>;
}

export function ScheduledReels({brandId}: {brandId: string}) {
  const query = useReels(brandId);
  return <Panel title="Scheduled Reels">
    <Problem error={query.error} />
    {query.isPending && <p>Loading publications…</p>}
    {query.data?.length === 0 && <p>No scheduled Reels.</p>}
    {query.data?.map(row => <ReelRecord key={row.id} brandId={brandId} row={row} />)}
  </Panel>;
}
