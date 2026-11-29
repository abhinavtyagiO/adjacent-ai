'use client';

import {useMutation, useQueryClient} from '@tanstack/react-query';
import {Film, LoaderCircle} from 'lucide-react';
import Link from 'next/link';
import {useRouter} from 'next/navigation';
import {useState} from 'react';
import {privateMediaUrl, type WorkspaceApiError} from '@/api/client';
import {
  getGetProductionQueryKey, getListProductionsQueryKey, regenerateProduction,
  useGetConcept, useGetJob, useGetProduction,
  type BrandRecord, type CaptionStyle, type ProductionRecord, type ProductionRegenerate,
  type RenderJobRecord, type VideoPlan,
} from '@/api/generated/workspace';
import {EmptyState, LoadingCards, LoadError} from '@/components/shared/feedback';
import {PageHead} from '@/components/shared/page-head';
import {Field, JobBadge, Panel, Problem} from '@/components/shared/workflow';
import {Button} from '@/components/ui/button';
import {workspaceHref} from '@/features/brands/labels';
import {isActive, pollJob, prettyStatus} from '@/lib/workflow';
import {RenderPlayback} from './render-review';
import {initialStyle} from './store';

const stageLabels: Record<string, string> = {
  QUEUED: 'Waiting to start',
  MEDIA_PLANNING: 'Planning the visuals',
  MEDIA_DISCOVERY: 'Looking for suitable media',
  MEDIA_ACQUISITION: 'Preparing the selected media',
  COMPILING: 'Building the video',
  RENDER_QUEUED: 'Waiting for the renderer',
  RENDERING: 'Rendering your video',
  VALIDATING: 'Checking the video file',
};

const approvalErrors = new Set([
  'REVISION_CONFLICT', 'RESEARCH_STALE', 'PRODUCTION_REVIEW_REQUIRED', 'PRODUCTION_INPUTS_STALE',
]);

export function ProductionReview({brand, productionId}: {brand: BrandRecord; productionId: string}) {
  const query = useGetProduction<ProductionRecord, WorkspaceApiError>(productionId, {
    query: {refetchInterval: result => pollJob(result.state.data?.status)},
  });
  const job = query.data?.brand_id === brand.id ? query.data : undefined;
  const idea = useGetConcept(job?.concept_id ?? '', {query: {enabled: !!job}});
  const renderId = job?.status === 'SUCCEEDED' ? job.render_job_id : undefined;
  const rendering = useGetJob<RenderJobRecord, WorkspaceApiError>(renderId ?? '', {
    query: {enabled: !!renderId},
  });
  const render = rendering.data?.inputs.brand_id === brand.id &&
    rendering.data.inputs.concept_id === job?.concept_id &&
    rendering.data.inputs.concept_revision === job?.concept_revision ? rendering.data : undefined;
  const output = render?.status === 'SUCCEEDED' ? render.artifact : undefined;
  const active = isActive(job?.status);
  const failed = job?.status === 'FAILED';
  const isCurrent = idea.data?.state === 'APPROVED' && idea.data.revision === job?.concept_revision;
  const ideaUrl = job && workspaceHref(brand.id, `campaigns/${job.campaign_id}/ideas/${job.concept_id}`);
  const router = useRouter();
  const cache = useQueryClient();

  const regenerate = useMutation({
    mutationFn: (request: ProductionRegenerate) => regenerateProduction(productionId, request),
    onSuccess: next => {
      cache.setQueryData(getGetProductionQueryKey(next.id), next);
      void cache.invalidateQueries({queryKey: getListProductionsQueryKey(next.concept_id)});
      void cache.invalidateQueries({queryKey: [`/v1/brands/${brand.id}/renders`]});
      router.push(workspaceHref(brand.id, `productions/${next.id}`));
    },
  });
  const media = output?.metadata.media;
  const title = output ? 'Your video is ready' : failed ? 'Video generation needs attention'
    : active ? 'Generating your video' : 'Video generation';
  const approvalNeeded = (idea.data && !isCurrent) || approvalErrors.has(job?.error?.code ?? '');
  const jobError = failed ? (job.error?.message || 'Could not finish this video.') : undefined;
  const requiredAsset = job?.error?.details?.required_asset;

  return <>
    <PageHead section="Videos" title={title}
      subtitle={[idea.data?.content.title, media && `${media.duration_seconds} seconds · 9:16`].filter(Boolean).join(' · ')}
      action={<Button asChild variant="outline"><Link href={ideaUrl ?? workspaceHref(brand.id, 'videos')}>
        {ideaUrl ? 'Back to idea' : 'My videos'}
      </Link></Button>} />
    <div className="page-content workflow-stack">
      {query.isPending && <LoadingCards label="Loading video job" />}
      {query.error && <LoadError error={query.error} retry={() => void query.refetch()} />}
      {query.data && !job && <EmptyState title="This video belongs to a different brand" />}
      {job && <>
        <div className="workflow-columns render-review-columns">
          <RenderPlayback output={output}>
            {active ? <LoaderCircle className="size-6 motion-safe:animate-spin" aria-hidden="true" />
              : <Film className="size-6" aria-hidden="true" />}
            <p>{active ? 'Your video will appear here.' : failed ? 'This attempt did not create a video.'
              : 'Loading the rendered video…'}</p>
          </RenderPlayback>
          <div className="workflow-stack">
            {active && <Panel>
              <div className="workflow-stack" role="status">
                <JobBadge status={job.status} />
                <h2>{stageLabels[job.stage] ?? prettyStatus(job.stage)}</h2>
              </div>
              <p className="text-muted-foreground">You can leave this page and come back to the same job.</p>
            </Panel>}
            {failed && <Panel title="What happened">
              <Problem error={jobError} />
              {typeof requiredAsset === 'string' && <p>{requiredAsset}</p>}
              {approvalNeeded && <p>Review and approve the latest version of the idea before generating another video.</p>}
              <div className="workflow-actions">
                {job.error?.code === 'PRODUCT_MEDIA_REQUIRED' && <Button asChild variant="outline">
                  <Link href={workspaceHref(brand.id, 'media')}>Open media library</Link>
                </Button>}
                {!approvalNeeded && <Button disabled={regenerate.isPending}
                  onClick={() => regenerate.mutate({mode: 'RETRY'})}>Try again</Button>}
              </div>
              <Problem error={regenerate.error} />
            </Panel>}
            {renderId && rendering.error && <LoadError error={rendering.error} retry={() => void rendering.refetch()} />}
            {renderId && rendering.data && !output && <Problem error="This video could not be loaded." />}
            {output && render && <Panel title="Finished video">
              <p className="text-muted-foreground">
                {media?.codec.toUpperCase()} · {media?.frame_rate} FPS · MP4 · {media?.audio_streams ? 'Source audio' : 'Silent'}
              </p>
              <div className="workflow-actions">
                <Button asChild><a href={privateMediaUrl(output.download_url)}>Download MP4</a></Button>
                {isCurrent && render.inputs.template === 'TEXT_OVER_BROLL' && <Button variant="outline"
                  disabled={regenerate.isPending} onClick={() => regenerate.mutate({mode: 'ALTERNATIVE'})}>
                    Find another background
                  </Button>}
              </div>
              {regenerate.isPending && regenerate.variables?.mode === 'ALTERNATIVE' &&
                <p className="text-muted-foreground" role="status">Requesting a new background…</p>}
              <Problem error={regenerate.error} />
            </Panel>}
            {output && render && isCurrent && <Appearance key={render.id} video={render.inputs}
              pending={regenerate.isPending} apply={request => regenerate.mutate(request)} />}
            {output && ideaUrl && <Link className="text-link" href={ideaUrl}>Edit and reapprove captions</Link>}
            {job.parent_id && <Link className="text-link" href={workspaceHref(brand.id, `productions/${job.parent_id}`)}>
              Previous video attempt
            </Link>}
          </div>
        </div>
      </>}
    </div>
  </>;
}

function Appearance({video, pending, apply}: {
  video: VideoPlan; pending: boolean; apply: (request: ProductionRegenerate) => void;
}) {
  const [style, setStyle] = useState<Required<CaptionStyle>>({...initialStyle, ...video.style});
  const [fit, setFit] = useState<NonNullable<VideoPlan['fit']>>(video.fit ?? 'cover');
  const originalStyle = {...initialStyle, ...video.style};
  const changed = (Object.keys(originalStyle) as (keyof CaptionStyle)[]).some(key => originalStyle[key] !== style[key])
    || fit !== (video.fit ?? 'cover');

  return <Panel title="Appearance">
    <form className="workflow-form" onSubmit={event => {
      event.preventDefault();
      if (changed && !pending) apply({mode: 'APPEARANCE', changes: {style, fit}});
    }}>
      <Field label="Caption position">
        <select value={style.position} disabled={pending} onChange={event =>
          setStyle({...style, position: event.target.value as Required<CaptionStyle>['position']})}>
          <option value="TOP">Top</option><option value="CENTER">Center</option><option value="BOTTOM">Bottom</option>
        </select>
      </Field>
      <Field label="Font size">
        <input type="range" min={44} max={76} value={style.font_size} disabled={pending}
          onChange={event => setStyle({...style, font_size: Number(event.target.value)})} />
      </Field>
      <div className="workflow-actions">
        <Field label="Text color">
          <input type="color" value={style.color} disabled={pending}
            onChange={event => setStyle({...style, color: event.target.value})} />
        </Field>
        <Field label="Caption backdrop">
          <input type="color" value={style.backdrop} disabled={pending}
            onChange={event => setStyle({...style, backdrop: event.target.value})} />
        </Field>
      </div>
      <Field label="Background fit">
        <select value={fit} disabled={pending} onChange={event =>
          setFit(event.target.value as NonNullable<VideoPlan['fit']>)}>
          <option value="cover">Fill frame</option><option value="contain">Show whole media</option>
        </select>
      </Field>
      <Button type="submit" variant="outline" disabled={!changed || pending}>Apply changes and render again</Button>
    </form>
  </Panel>;
}
