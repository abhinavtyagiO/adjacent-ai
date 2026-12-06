'use client';

import {useMutation, useQueryClient} from '@tanstack/react-query';
import {Sparkles} from 'lucide-react';
import Link from 'next/link';
import {useSearchParams} from 'next/navigation';
import {useRef, useState} from 'react';
import {
  getCampaignRunsQueryKey, getGetCampaignQueryKey, getRecommendationsQueryKey,
  runCampaign, runRecommendations, useCampaignRuns, useGetCampaign, useRecommendations,
  type BrandRecord, type CampaignRecord, type RunSummary,
} from '@/api/generated/workspace';
import {WorkspaceApiError} from '@/api/client';
import {EmptyState, LoadingCards} from '@/components/shared/feedback';
import {PageHead} from '@/components/shared/page-head';
import {Pages, Panel, Problem} from '@/components/shared/workflow';
import {Button} from '@/components/ui/button';
import {brandName, briefName, workspaceHref} from '@/features/brands/labels';
import {dateLabel, isActive, isUuid} from '@/lib/workflow';
import {RunContent} from './engine-review';
import {runMessage} from './engine-state';

const pageSize = 12;
const pollRuns = (data?: {items: RunSummary[]}) => data?.items.some(run => isActive(run.status)) ? 2000 : false;

export function RecommendationLink({brandId}: {brandId: string}) {
  const runs = useRecommendations(brandId, {limit: 1}, {
    query: {refetchInterval: result => pollRuns(result.state.data)},
  });
  const latest = runs.data?.items[0];
  return <Panel title="Video recommendations">
    <p className="text-muted-foreground">{latest ? runMessage(latest).title
      : 'Use your confirmed brand profile to find relevant video ideas.'}</p>
    <Button asChild><Link href={workspaceHref(brandId, 'recommendations')}>View recommendations</Link></Button>
  </Panel>;
}

export function Recommendations({brand}: {brand: BrandRecord}) {
  return <GenerationPage brand={brand} />;
}

export function EngineCampaign({brand, campaignId}: {brand: BrandRecord; campaignId: string}) {
  const campaign = useGetCampaign(campaignId);
  if (campaign.isPending) return <div className="page-content"><LoadingCards label="Loading campaign" /></div>;
  if (campaign.error) return <div className="page-content"><Problem error={campaign.error} /></div>;
  if (campaign.data.brand_id !== brand.id) return <div className="page-content">
    <EmptyState title="This campaign is unavailable for this brand" />
  </div>;
  return <GenerationPage brand={brand} campaign={campaign.data} />;
}

function GenerationPage({brand, campaign}: {brand: BrandRecord; campaign?: CampaignRecord}) {
  const cache = useQueryClient();
  const [offset, setOffset] = useState(0);
  const requestedRun = useSearchParams().get('run');
  const pendingKey = useRef<{attempt: string; key: string}>(null);
  const scope = campaign?.id ?? brand.id;
  const params = {limit: pageSize, offset};
  const recommendations = useRecommendations(brand.id, params, {
    query: {enabled: !campaign, refetchInterval: result => pollRuns(result.state.data)},
  });
  const campaigns = useCampaignRuns(campaign?.id ?? '', params, {
    query: {enabled: !!campaign, refetchInterval: result => pollRuns(result.state.data)},
  });
  const query = campaign ? campaigns : recommendations;
  const rows = query.data?.items ?? [];
  const selected = isUuid(requestedRun ?? undefined) ? requestedRun! : rows[0]?.id;
  const revision = campaign?.revision ?? brand.revision;
  const runsKey = campaign ? getCampaignRunsQueryKey(scope) : getRecommendationsQueryKey(scope);
  const allowed = campaign ? !!brand.profile_status : brand.profile_status === 'CONFIRMED';
  const base = campaign ? `campaigns/${campaign.id}` : 'recommendations';
  function pick(runId?: string) {
    const url = new URL(window.location.href);
    if (runId) url.searchParams.set('run', runId);
    else url.searchParams.delete('run');
    window.history.replaceState(null, '', url);
  }

  const start = useMutation({
    mutationFn: () => {
      const attempt = `${scope}/${revision}/${selected ?? 'first'}`;
      if (pendingKey.current?.attempt !== attempt) pendingKey.current = {attempt, key: crypto.randomUUID()};
      const request = {expected_revision: revision, request_key: pendingKey.current.key,
        parent_run_id: selected ?? null, auto_render: true};
      return campaign ? runCampaign(scope, request) : runRecommendations(scope, request);
    },
    onSuccess: run => {
      pendingKey.current = null;
      setOffset(0);
      pick(run.id);
      void cache.invalidateQueries({queryKey: runsKey});
    },
    onError: error => {
      if (error instanceof WorkspaceApiError && error.status === 409) void cache.invalidateQueries({queryKey: runsKey});
    },
  });

  function reload() {
    void query.refetch();
    void cache.invalidateQueries({queryKey: campaign ? getGetCampaignQueryKey(scope) : ['workspace', 'brands']});
  }

  const brief = campaign?.brief;
  const active = start.isPending || rows.some(run => isActive(run.status));
  const generateLabel = campaign ? (rows.length ? 'Generate new videos' : 'Generate videos')
    : rows.length ? 'Generate fresh recommendations' : 'Generate recommendations';

  return <>
    <PageHead section={campaign ? 'Campaigns' : 'Videos'} title={campaign ? briefName(campaign) : 'Video recommendations'}
      subtitle={campaign ? 'Turn your saved brief into videos.' : `Find video ideas based on ${brandName(brand)}’s confirmed profile.`}
      action={<Button asChild variant="outline"><Link href={workspaceHref(brand.id, campaign ? 'campaigns' : 'videos')}>
        {campaign ? 'All campaigns' : 'My videos'}
      </Link></Button>} />
    <div className="page-content workflow-stack">
      <Panel title={campaign ? 'Campaign brief' : 'Generate recommendations'}>
        {brief && <dl className="engine-brief">
          <div><dt>Objective</dt><dd>{brief.objective}</dd></div>
          {brief.audience && <div><dt>Audience</dt><dd>{brief.audience}</dd></div>}
          <div><dt>Video</dt><dd>{[brief.target_platform, brief.aspect_ratio, brief.duration_seconds && `${brief.duration_seconds}s`].filter(Boolean).join(' · ')}</dd></div>
          {brief.region && <div><dt>Region</dt><dd>{brief.region}</dd></div>}
          {brief.concern && <div><dt>Customer concern</dt><dd>{brief.concern}</dd></div>}
        </dl>}
        {!campaign && <p className="text-muted-foreground">Use your saved brand research to find another marketing angle and suitable footage.</p>}
        {!allowed && <p><Link className="text-link" href={workspaceHref(brand.id, 'brand')}>
          {campaign ? 'Set up your brand profile' : 'Confirm your brand profile'}
        </Link> to get started.</p>}
        <div className="workflow-actions">
          <Button type="button" disabled={!allowed || active || query.isPending || !!query.error} onClick={() => start.mutate()}>
            <Sparkles aria-hidden="true" />{start.isPending ? 'Starting…' : generateLabel}
          </Button>
          {campaign && <>
            <Button variant="outline" asChild><Link href={workspaceHref(brand.id, base + '/edit')}>Edit brief</Link></Button>
            <Button variant="ghost" asChild><Link href={workspaceHref(brand.id, base + '/ideas')}>Past ideas</Link></Button>
          </>}
        </div>
        <Problem error={start.error instanceof WorkspaceApiError
          && ['CHATGPT_SIGN_IN_REQUIRED', 'CHATGPT_MODEL_REQUIRED'].includes(start.error.code ?? '')
          ? 'Connect the workspace’s AI account before starting generation.' : start.error} reload={reload} />
      </Panel>
      {query.isPending && <LoadingCards label="Finding saved creative runs" />}
      <Problem error={query.error} reload={reload} />
      {!selected && query.isSuccess && <EmptyState title="No videos generated yet">
        {allowed ? 'Start a run when you’re ready.' : 'Complete the brand profile to start.'}
      </EmptyState>}
      {selected && <RunContent key={selected} brand={brand} runId={selected} campaignId={campaign?.id ?? null} />}
      {rows.length > 0 && <Panel title="Previous runs">
        <ul className="engine-history">
          {rows.map(row => <li key={row.id}><button type="button" className="text-link"
            aria-pressed={row.id === selected} onClick={() => pick(row.id)}>
            {dateLabel(row.created_at)} · {runMessage(row).title}
          </button></li>)}
        </ul>
        <Pages limit={pageSize} offset={offset} more={rows.length === pageSize}
          change={value => {pick(); setOffset(value);}} />
      </Panel>}
    </div>
  </>;
}
