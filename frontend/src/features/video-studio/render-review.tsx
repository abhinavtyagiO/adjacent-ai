'use client';

import Link from 'next/link';
import {useRouter} from 'next/navigation';
import {useMutation, useQueryClient} from '@tanstack/react-query';
import type {ReactNode} from 'react';
import {privateMediaUrl, type WorkspaceApiError} from '@/api/client';
import {
  getGetProductionQueryKey, regenerateProduction, useGetConcept, useGetJob, useListRendersV1BrandsBrandIdRendersGet,
  type BrandRecord, type RenderJobRecord, type RenderOutput,
} from '@/api/generated/workspace';
import {EmptyState, LoadingCards} from '@/components/shared/feedback';
import {PageHead} from '@/components/shared/page-head';
import {JobBadge, Panel, Problem} from '@/components/shared/workflow';
import {Button} from '@/components/ui/button';
import {renderStatus, workspaceHref} from '@/features/brands/labels';
import {CreateAd} from '@/features/social/ads';
import {ReelActions} from '@/features/social/reels';
import {dateLabel, isActive, pollJob, prettyStatus} from '@/lib/workflow';

export function RenderPlayback({output, children}: {output?: RenderOutput | null; children?: ReactNode}) {
  return <section className="studio-canvas render-review-canvas" aria-label="Render playback">
    {output ? <video controls playsInline preload="metadata" src={privateMediaUrl(output.play_url)}
      poster={privateMediaUrl(output.preview_url)} aria-label="Rendered video" />
      : <div className="studio-preview-empty">{children}</div>}
  </section>;
}

/** Show the immutable exports for a single saved video setup. */
export function RenderHistory({brandId, job}: {brandId: string; job: RenderJobRecord}) {
  const history = useListRendersV1BrandsBrandIdRendersGet(brandId, {spec_id: job.spec_id, limit: 12}, {
    query: {refetchInterval: isActive(job.status) ? 3000 : false},
  });
  return <Panel title="Render history">
    <Problem error={history.error} />
    <ul className="review-list" aria-label="Saved render versions">
      {history.data?.items.map(row => <li key={row.id}>
        {row.id === job.id
          ? <strong>Version {row.spec_revision} · {renderStatus[row.status]} · This video</strong>
          : <Link className="text-link" href={workspaceHref(brandId, `videos/${row.id}`)}>
              Version {row.spec_revision} · {renderStatus[row.status]}
            </Link>}
        <small>{dateLabel(row.created_at)}</small>
      </li>)}
    </ul>
  </Panel>;
}

export function RenderReview({brand, jobId}: {brand: BrandRecord; jobId: string}) {
  const query = useGetJob<RenderJobRecord, WorkspaceApiError>(jobId, {
    query: {refetchInterval: result => pollJob(result.state.data?.status)},
  });
  const job = query.data?.inputs.brand_id === brand.id ? query.data : undefined;
  const conceptId = job?.inputs.concept_id ?? '';
  const concept = useGetConcept(conceptId, {query: {enabled: !!conceptId}});
  const output = job?.status === 'SUCCEEDED' ? job.artifact : undefined;
  const media = output?.metadata.media;
  const duration = job ? job.inputs.duration_frames / (job.inputs.fps ?? 30) : undefined;
  const approved = concept.data?.state === 'APPROVED' && concept.data.revision === job?.inputs.concept_revision;
  const router = useRouter();
  const cache = useQueryClient();
  const alternative = useMutation({
    mutationFn: (productionId: string) => regenerateProduction(productionId, {mode: 'ALTERNATIVE', source_render_id: jobId}),
    onSuccess: next => {
      cache.setQueryData(getGetProductionQueryKey(next.id), next);
      router.push(workspaceHref(brand.id, `productions/${next.id}`));
    },
  });
  const title = output ? 'Your video is ready' : job?.status === 'FAILED' ? 'Render needs attention' : 'Video render';

  return <>
    <PageHead title={title} section="Videos"
      subtitle={[concept.data?.content.title, duration && `${duration} seconds`, job && '1080 × 1920'].filter(Boolean).join(' · ')}
      action={<Button asChild variant="outline"><Link href={workspaceHref(brand.id, 'videos')}>All videos</Link></Button>} />
    <div className="page-content workflow-stack">
      {query.isPending && <LoadingCards label="Loading render job" />}
      <Problem error={query.error} reload={() => void query.refetch()} />
      {query.data && !job && <EmptyState title="This render belongs to a different brand" />}
      {job && <>
        <div className="workflow-columns render-review-columns">
          <RenderPlayback output={output}>
            <JobBadge status={job.status} />
            <p>{isActive(job.status) ? 'The finished video will appear here.' : 'No completed video is available for this job.'}</p>
          </RenderPlayback>
          <div className="workflow-stack">
            {output && <div className="workflow-actions">
              <ReelActions brandId={brand.id} renderId={jobId} playUrl={output.play_url} />
              <CreateAd brandId={brand.id} renderId={jobId} playUrl={output.play_url} posterUrl={output.preview_url} />
            </div>}
            <Panel>
              <JobBadge status={job.status} />
              <h3>{media && output?.metadata.validated ? 'Technical validation passed'
                : isActive(job.status) ? 'Preparing your video' : prettyStatus(job.status)}</h3>
              {media && <p className="text-muted-foreground">{media.codec.toUpperCase()} · {media.frame_rate} FPS · {media.duration_seconds}s · {media.audio_streams ? 'Source audio' : 'Silent'}</p>}
              {isActive(job.status) && <>
                <p className="text-muted-foreground">{typeof job.diagnostics.stage === 'string' ? prettyStatus(job.diagnostics.stage) : 'Queued'}</p>
                <p className="text-sm text-muted-foreground">You can leave this page and return to the saved job.</p>
              </>}
              <Problem error={job.error?.message} />
              <div className="workflow-actions">
                {output && <Button asChild><a href={privateMediaUrl(output.download_url)}>Download MP4</a></Button>}
                {!isActive(job.status) && approved && <Button variant="outline" asChild>
                  <Link href={workspaceHref(brand.id, `captions/${job.spec_id}`)}>Edit captions</Link>
                </Button>}
                {output && approved && job.production_id && job.inputs.template === 'TEXT_OVER_BROLL' &&
                  <Button variant="outline" disabled={alternative.isPending} onClick={() => {
                    if (job.production_id) alternative.mutate(job.production_id);
                  }}>Find another background</Button>}
                <Button variant="outline" asChild><Link href={workspaceHref(brand.id, job.production_id
                  ? `productions/${job.production_id}` : `studio/${job.inputs.concept_id}?spec=${job.spec_id}`)}>
                  {job.production_id ? 'View video generation' : 'Open video setup'}
                </Link></Button>
              </div>
              <Problem error={alternative.error} />
            </Panel>
            <Panel title="Check the finished advertisement">
              <p className="text-muted-foreground">Review framing, caption readability, factual claims and media rights before publishing.</p>
            </Panel>
          </div>
        </div>
        <RenderHistory brandId={brand.id} job={job} />
      </>}
    </div>
  </>;
}
