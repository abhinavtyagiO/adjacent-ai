'use client';

import {zodResolver} from '@hookform/resolvers/zod';
import {useMutation, useQueryClient} from '@tanstack/react-query';
import {Check, Circle, Film} from 'lucide-react';
import Link from 'next/link';
import {useRef, useState} from 'react';
import {useForm, useWatch} from 'react-hook-form';
import {z} from 'zod';
import {
  approvePlan, getWorkspaceRunQueryKey, renderPlan, revisePlan, saveRecommendationFeedback, useWorkspaceRun,
  type BrandRecord, type MediaChoice, type PlanMedia, type Regenerate,
  type WorkspacePlan, type WorkspaceRender, type WorkspaceRun,
} from '@/api/generated/workspace';
import {privateMediaUrl} from '@/api/client';
import {EmptyState, LoadError, LoadingCards} from '@/components/shared/feedback';
import {PageHead} from '@/components/shared/page-head';
import {Field, Panel, Problem} from '@/components/shared/workflow';
import {Button} from '@/components/ui/button';
import {renderStatus, workspaceHref} from '@/features/brands/labels';
import {CreateAd} from '@/features/social/ads';
import {ReelActions} from '@/features/social/reels';
import {dateLabel, isActive} from '@/lib/workflow';
import {canTryAnotherDirection, initialPlan, planChanges, planKey, runMessage, runPoll} from './engine-state';

const layerLabel: Record<PlanMedia['role'], string> = {
  PICTURE: 'Main footage', FOREGROUND: 'Reaction footage', BACKGROUND: 'Background', MUSIC: 'Music',
};

export function EngineVideo({brand, runId, renderId}: {brand: BrandRecord; runId: string; renderId: string}) {
  return <>
    <PageHead title="Creative review" section="Videos" subtitle="Play the video, review its purpose or make another version."
      action={<Button asChild variant="outline"><Link href={workspaceHref(brand.id, 'videos')}>My videos</Link></Button>} />
    <div className="page-content workflow-stack"><RunContent brand={brand} runId={runId} renderId={renderId} /></div>
  </>;
}

export function RunContent({brand, runId, campaignId, renderId, retry}: {
  brand: BrandRecord; runId: string; campaignId?: string | null; renderId?: string;
  retry?: {action: () => void; disabled: boolean};
}) {
  const query = useWorkspaceRun<WorkspaceRun, Error>(runId, {query: {
    refetchInterval: result => runPoll(result.state.data),
  }});
  if (query.isPending) return <LoadingCards label="Loading creative run" />;
  if (query.error) return <LoadError error={query.error} retry={() => void query.refetch()} />;
  const run = query.data;
  if (run.brand_id !== brand.id || (campaignId !== undefined && run.campaign_id !== campaignId)) {
    return <EmptyState title="This creative run is unavailable for this brand" />;
  }
  const message = run.renders.some(render => render.playback)
    ? {title: 'Your videos are ready', detail: 'Play a video, save it for later, or generate another.'}
    : run.renders.some(render => isActive(render.status))
      ? {title: 'Preparing your videos', detail: 'Your videos will appear when rendering finishes.'}
      : runMessage(run);
  const active = isActive(run.status);
  const steps = ['Find a story and footage', 'Review creative options', 'Prepare playable videos'];
  const stepIndex = run.stage === 'EVALUATOR' ? 1 : 0;

  return <>
    {(active || !renderId) && <Panel title={message.title}>
      <p role="status" className="text-muted-foreground">{message.detail}</p>
      {active && <ol className="engine-progress">
        {steps.map((step, index) => <li key={step} aria-current={index === stepIndex ? 'step' : undefined}>
          {index < stepIndex ? <Check size={16} aria-hidden="true" /> : <Circle size={16} aria-hidden="true" />}
          {step}
        </li>)}
      </ol>}
      {['NO_ELIGIBLE_MEDIA', 'BACKGROUND_REQUIRED', 'MEDIA_UNAVAILABLE'].includes(run.outcome ?? '') &&
        <Link className="text-link" href={workspaceHref(brand.id, 'media')}>Open media library</Link>}
      {run.outcome === 'INSUFFICIENT_EVIDENCE' && <Link className="text-link" href={workspaceHref(brand.id, 'brand')}>Review brand profile</Link>}
      {!active && run.current && retry && canTryAnotherDirection(run.outcome) &&
        <Button type="button" variant="outline" disabled={retry.disabled} onClick={retry.action}>Try another direction</Button>}
    </Panel>}
    {!!run.plans.length && <RunPlans key={run.id} brand={brand} run={run} initialRender={renderId}
      reload={() => void query.refetch()} retry={retry} />}
  </>;
}

function RunPlans({brand, run, initialRender, reload, retry}: {
  brand: BrandRecord; run: WorkspaceRun; initialRender?: string; reload: () => void;
  retry?: {action: () => void; disabled: boolean};
}) {
  const [selected, setSelected] = useState('');
  const [renderSelection, setRenderSelection] = useState(initialRender);
  const plan = run.plans.find(item => planKey(item) === selected) ?? initialPlan(run, initialRender);
  if (!plan) return null;
  const renders = run.renders.filter(item => item.plan_id === plan.plan_id && item.plan_revision === plan.revision);
  const render = renders.find(item => item.id === renderSelection) ?? renders[0];
  const olderVersions = run.renders.filter(item => item.plan_id === plan.plan_id);
  const changeSelection = (key: string, video?: string) => {
    setSelected(key);
    setRenderSelection(video);
  };

  return <>
    {run.plans.length > 1 && <label className="workflow-control">Creative option
      <select value={planKey(plan)} onChange={event => changeSelection(event.target.value)}>
        {run.plans.map(item => <option key={planKey(item)} value={planKey(item)}>
          {item.hook} · Version {item.revision}
        </option>)}
      </select>
    </label>}
    <PlanReview key={planKey(plan)} brand={brand} run={run} plan={plan} render={render}
      renderActive={renders.some(item => isActive(item.status))} reload={reload} select={changeSelection} retry={retry} />
    {!!olderVersions.length && <Panel title="Video versions">
      <ul className="engine-history">{olderVersions.map(item => <li key={item.id}>
        <button type="button" className="text-link" aria-pressed={item.id === render?.id}
          onClick={() => changeSelection(`${item.plan_id}/${item.plan_revision}`, item.id)}>
          Version {item.plan_revision} · {renderStatus[item.status]} · {dateLabel(item.created_at)}
        </button>
      </li>)}</ul>
    </Panel>}
  </>;
}

function PlaybackPanel({render}: {render?: WorkspaceRender}) {
  const [error, setError] = useState(false);
  const output = render?.playback;
  const description = isActive(render?.status) ? 'Preparing your video'
    : render?.status === 'FAILED' ? 'Video preparation failed'
    : render?.status === 'SUCCEEDED' ? 'Playback is unavailable for this video.'
    : 'The video will appear here after rendering.';
  return <section className="studio-canvas render-review-canvas" aria-label="Video preview">
    {output && !error
      ? <video controls playsInline preload="metadata" src={privateMediaUrl(output.play_url)}
          poster={privateMediaUrl(output.preview_url)} aria-label="Rendered video" onError={() => setError(true)} />
      : <div className="studio-preview-empty text-center">
          <Film aria-hidden="true" />
          <p role="status">{error ? 'This video could not play. Check access and try again.' : description}</p>
          {error && <Button variant="outline" onClick={() => setError(false)}>Try playback again</Button>}
        </div>}
  </section>;
}

/** Apply review to the exact saved revision and keep previous videos playable. */
function PlanReview({brand, run, plan, render, renderActive, reload, select, retry}: {
  brand: BrandRecord; run: WorkspaceRun; plan: WorkspacePlan; render?: WorkspaceRender; renderActive: boolean;
  reload: () => void; select: (key: string, video?: string) => void;
  retry?: {action: () => void; disabled: boolean};
}) {
  const [reviewed, setReviewed] = useState(false);
  const [editing, setEditing] = useState(false);
  const [discardReason, setDiscardReason] = useState('');
  const requiresReview = !plan.approved && !plan.can_render_without_review;
  const renderKey = useRef<{after?: string; key: string}>(null);
  const cache = useQueryClient();
  async function refresh() {
    await cache.invalidateQueries({queryKey: getWorkspaceRunQueryKey(run.id)});
    await cache.invalidateQueries({queryKey: [`/v1/brands/${brand.id}/renders`]});
  }
  const approval = useMutation({
    mutationFn: () => approvePlan(plan.plan_id, plan.revision, {acknowledge_claim_review: true}),
    onSuccess: refresh,
  });
  const feedback = useMutation({
    mutationFn: (status: 'SAVED' | 'DISCARDED') => saveRecommendationFeedback(
      plan.plan_id, plan.revision, {status, reason: status === 'DISCARDED' ? discardReason : null},
    ),
    onSuccess: refresh,
  });
  const revision = useMutation({
    mutationFn: (changes: Regenerate) => revisePlan(plan.plan_id, changes),
    onSuccess: async saved => {
      await refresh();
      select(planKey(saved));
    },
  });
  const makeVideo = useMutation({
    mutationFn: () => {
      const after = render?.id;
      if (!renderKey.current || renderKey.current.after !== after) renderKey.current = {after, key: crypto.randomUUID()};
      return renderPlan(plan.plan_id, plan.revision, {request_key: renderKey.current.key});
    },
    onSuccess: async job => {
      await refresh();
      select(planKey(plan), job.id);
    },
  });
  const busy = approval.isPending || feedback.isPending || makeVideo.isPending || revision.isPending;
  const direction = workspaceHref(brand.id, run.campaign_id ? `campaigns/${run.campaign_id}/edit` : 'recommendations');

  return <div className="workflow-columns render-review-columns">
    <PlaybackPanel key={render?.id ?? 'no-render'} render={render} />
    <div className="workflow-stack">
      <Panel title={editing ? 'Edit and regenerate' : 'Marketing purpose'}>
        {!editing && <>
          <h3>{plan.hook}</h3>
          <p>{plan.purpose}</p>
          <dl className="engine-brief">
            <div><dt>Audience</dt><dd>{plan.audience}</dd></div>
            <div><dt>Duration</dt><dd>{plan.duration_seconds} seconds</dd></div>
            <div><dt>What viewers take away</dt><dd>{plan.payoff}</dd></div>
          </dl>
          <div><h3>On-screen captions</h3><ol className="workflow-list list-decimal pl-5">
            {plan.captions.map(caption => <li key={caption.beat_index}>{caption.text}</li>)}
          </ol></div>
          {!render?.playback && plan.media.some(media => media.selected.thumbnail_url) && <div>
            <h3>Selected footage</h3>
            <ul className="workflow-actions" aria-label="Selected footage">
              {plan.media.filter(media => media.selected.thumbnail_url).map(media => <li key={media.role}>
                <Thumbnail option={media.selected} />
                <small>{layerLabel[media.role]}</small>
              </li>)}
            </ul>
          </div>}
          <p className="text-sm text-muted-foreground">{run.intended_use === 'PRIVATE_DRAFT'
            ? 'Private draft for this workspace.'
            : 'Commercial use requires approval for the saved copy and footage.'}</p>
          {!run.current && <p className="text-muted-foreground">The brand profile or brief has changed. Start a new run to use the current version.</p>}
          {run.current && !plan.can_edit && <p className="text-muted-foreground">This saved version is read-only. Choose the latest reviewed option to edit.</p>}
          {plan.can_edit && requiresReview && <label className="workflow-check">
            <input type="checkbox" checked={reviewed} onChange={event => setReviewed(event.target.checked)} />
            I reviewed the captions, claims and footage{plan.needs_claim_review ? ' and accept this version for its stated use.' : '.'}
          </label>}
          <div className="workflow-actions">
            {render?.playback && <Button asChild><a href={privateMediaUrl(render.playback.download_url)}>Download MP4</a></Button>}
            {plan.can_edit && requiresReview && <Button disabled={!reviewed || busy}
              onClick={() => approval.mutate()}>Approve plan</Button>}
            {plan.can_edit && !requiresReview && !renderActive && (!render || render.status === 'FAILED') &&
              <Button disabled={busy} onClick={() => makeVideo.mutate()}>{render ? 'Retry render' : 'Render video'}</Button>}
            {plan.can_edit && <Button variant="outline" disabled={busy}
              onClick={() => setEditing(true)}>Edit captions or media</Button>}
            <Link className="text-link" href={direction}>Change creative direction</Link>
            {plan.recommendation_status && retry && <Button variant="outline"
              disabled={retry.disabled || busy} onClick={retry.action}>Generate another video</Button>}
          </div>
          {render?.playback && <div className="workflow-actions" key={render.id}>
            <ReelActions brandId={brand.id} renderId={render.id} playUrl={render.playback.play_url} />
            <CreateAd brandId={brand.id} renderId={render.id} playUrl={render.playback.play_url} posterUrl={render.playback.preview_url} />
          </div>}
          {render?.playback && plan.recommendation_status && <div className="workflow-stack">
            {plan.recommendation_status === 'DISCARDED' && <p role="status">Recommendation discarded.</p>}
            {plan.recommendation_status === 'SAVED' && <p role="status">Recommendation saved.</p>}
            {plan.recommendation_status !== 'SAVED' && <Button variant="outline" disabled={busy}
              onClick={() => feedback.mutate('SAVED')}>Save recommendation</Button>}
            {plan.recommendation_status !== 'DISCARDED' && <details className="workflow-details">
              <summary>Discard options</summary>
              <label className="workflow-control">Reason (optional)
                <input value={discardReason} maxLength={400} onChange={event => setDiscardReason(event.target.value)} />
              </label>
              <Button variant="outline" disabled={busy}
                onClick={() => feedback.mutate('DISCARDED')}>Discard recommendation</Button>
            </details>}
          </div>}
        </>}
        {editing && <PlanEdit plan={plan} busy={busy} cancel={() => {revision.reset(); setEditing(false);}}
          save={changes => revision.mutate(changes)} />}
        <Problem error={approval.error || revision.error || makeVideo.error || feedback.error} reload={reload} />
      </Panel>
    </div>
  </div>;
}

const editSchema = z.object({
  captions: z.array(z.string().trim().min(1, 'Enter a caption.').max(110)),
  captionY: z.number().min(0.15).max(0.78),
  replacements: z.record(z.string(), z.string()),
  mute: z.boolean(),
});
type Edits = z.infer<typeof editSchema>;

function Thumbnail({option}: {option: MediaChoice}) {
  return option.thumbnail_url ? <img className="engine-thumbnail" src={privateMediaUrl(option.thumbnail_url)} alt="" />
    : <Film className="text-muted-foreground" aria-hidden="true" />;
}

function PlanEdit({plan, busy, cancel, save}: {
  plan: WorkspacePlan; busy: boolean; cancel: () => void; save: (data: Regenerate) => void;
}) {
  const [unchanged, setUnchanged] = useState(false);
  const {control, register, handleSubmit, formState: {errors}} = useForm<Edits>({
    resolver: zodResolver(editSchema),
    defaultValues: {captions: plan.captions.map(caption => caption.text), captionY: plan.caption_y, replacements: {}, mute: false},
  });
  const replacements = useWatch({control, name: 'replacements'});
  return <form className="workflow-form" onSubmit={handleSubmit(data => {
    const changes = planChanges(plan, data);
    setUnchanged(!changes);
    if (changes) save(changes);
  })}>
    <p className="text-muted-foreground">Changes create a new version. Review changed copy or media before rendering it.</p>
    {plan.captions.map((caption, index) => <Field label={`Caption ${index + 1}`} key={caption.beat_index}
      error={errors.captions?.[index]?.message}>
      <textarea rows={2} maxLength={110} required {...register(`captions.${index}`)} />
    </Field>)}
    <Field label="Caption position" hint="Move the text up or down in the video.">
      <input type="range" min={0.15} max={0.78} step={0.01} {...register('captionY', {valueAsNumber: true})} />
    </Field>
    {plan.media.filter(media => media.role !== 'MUSIC').map(media => {
      const option = media.alternatives.find(item => item.ref === replacements?.[media.role]) ?? media.selected;
      return <div className="engine-media-choice" key={media.role}>
        <Thumbnail option={option} />
        <Field label={layerLabel[media.role]} hint={media.alternatives.length ? undefined : 'No compatible replacement available for this version.'}>
          <select aria-label={layerLabel[media.role]} {...register(`replacements.${media.role}`)}
            disabled={!media.alternatives.length}>
            <option value="">Keep current footage</option>
            {media.alternatives.map((item, index) => <option key={item.ref} value={item.ref}>Alternative {index + 1}</option>)}
          </select>
        </Field>
      </div>;
    })}
    {plan.has_sound && <label className="workflow-check"><input type="checkbox" {...register('mute')} /> Mute audio</label>}
    {unchanged && <p role="status">Make a change before saving another version.</p>}
    <div className="workflow-actions">
      <Button type="submit" disabled={busy}>Save new version</Button>
      <Button type="button" variant="outline" disabled={busy} onClick={cancel}>Cancel</Button>
    </div>
  </form>;
}
