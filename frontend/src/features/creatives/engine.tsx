'use client';

import {useMutation, useQueryClient} from '@tanstack/react-query';
import {Sparkles} from 'lucide-react';
import Link from 'next/link';
import {useSearchParams} from 'next/navigation';
import {useRef, useState} from 'react';
import {
  getCampaignRunsQueryKey, getGetCampaignQueryKey, getRecommendationsQueryKey,
  runCampaign, runRecommendations, useCampaignRuns, useGetCampaign, useRecommendations,
  type RunRequestPreferredFormat, type BrandRecord, type CampaignRecord, type RunSummary,
} from '@/api/generated/workspace';
import {WorkspaceApiError} from '@/api/client';
import {EmptyState, LoadingCards} from '@/components/shared/feedback';
import {PageHead} from '@/components/shared/page-head';
import {Pages, Panel, Problem} from '@/components/shared/workflow';
import {Button} from '@/components/ui/button';
import {brandName, briefName, workspaceHref} from '@/features/brands/labels';
import {dateLabel, isActive, isUuid} from '@/lib/workflow';
import {SilentStudio} from './silent';
import {RunContent} from './engine-review';
import {canTryAnotherDirection, runMessage} from './engine-state';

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
  const recommendationError = recommendations.data?.items.find(run => run.id === selected)?.error?.code;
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
    mutationFn: (choice: boolean | NonNullable<RunRequestPreferredFormat>) => {
      const commercial = choice === true;
      const preferred_format = typeof choice === 'string' ? choice : undefined;
      const attempt = `${scope}/${revision}/${selected ?? 'first'}/${choice}`;
      if (pendingKey.current?.attempt !== attempt) pendingKey.current = {attempt, key: crypto.randomUUID()};
      const request = {preferred_format, expected_revision: revision, request_key: pendingKey.current.key,
        parent_run_id: commercial ? null : selected ?? null, auto_render: !commercial,
        ...(commercial ? {intended_use: 'COMMERCIAL' as const, ...(campaign ? {} : {channel: 'Instagram'})} : {})};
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
  const needsFootage = ['NO_ELIGIBLE_MEDIA', 'BACKGROUND_REQUIRED', 'MEDIA_UNAVAILABLE'].includes(rows[0]?.outcome ?? '');
  const firstRunMissing = query.isSuccess && !selected && offset === 0;
  const generateLabel = campaign ? (rows.length ? 'Generate new videos' : 'Generate videos')
    : needsFootage ? 'Retry after adding footage'
      : firstRunMissing ? 'Start recommendations' : 'Generate fresh recommendations';

  return <>
    <PageHead section={campaign ? 'Campaigns' : 'Videos'} title={campaign ? briefName(campaign) : 'Create'}
      subtitle={campaign ? 'Turn your saved brief into videos.' : 'Choose a format for ' + brandName(brand) + '.'}
      action={campaign && <Button asChild variant="outline"><Link href={workspaceHref(brand.id, 'campaigns')}>All campaigns</Link></Button>} />
    <div className="page-content workflow-stack">
      {!campaign && <div className="workflow-actions" aria-label="Video workspace views">
        <Button aria-pressed={true} asChild><Link href={workspaceHref(brand.id, 'recommendations')}>Create</Link></Button>
        <Button variant="outline" asChild><Link href={workspaceHref(brand.id, 'videos')}>My videos</Link></Button>
        <Button variant="outline" asChild><Link href={workspaceHref(brand.id, 'videos') + '?view=scheduled'}>Scheduled</Link></Button>
      </div>}
      {allowed && <SilentStudio run={selected} key={scope} brand={brand.id} revision={revision} campaign={campaign?.id}
        fixed={brief?.duration_seconds} busy={active} existing={format=>start.mutate(format)}
        done={id=>{setOffset(0);pick(id);void cache.invalidateQueries({queryKey:runsKey});}} />}
      {(campaign || !allowed) && <Panel title={campaign ? 'Campaign brief' : 'Confirm your brand profile'}>
        {brief && <dl className="engine-brief">
          <div><dt>Objective</dt><dd>{brief.objective}</dd></div>
          {brief.audience && <div><dt>Audience</dt><dd>{brief.audience}</dd></div>}
          <div><dt>Video</dt><dd>{[brief.target_platform, brief.aspect_ratio, brief.duration_seconds && `${brief.duration_seconds}s`].filter(Boolean).join(' · ')}</dd></div>
          {brief.region && <div><dt>Region</dt><dd>{brief.region}</dd></div>}
          {brief.concern && <div><dt>Customer concern</dt><dd>{brief.concern}</dd></div>}
        </dl>}
        {!allowed && <p><Link className="text-link" href={workspaceHref(brand.id, 'brand')}>
          {campaign ? 'Set up your brand profile' : 'Confirm your brand profile'}
        </Link> to get started.</p>}
        <div className="workflow-actions">
          {campaign && <Button type="button" disabled={!allowed || active || query.isPending || !!query.error} onClick={() => start.mutate(false)}>
            <Sparkles aria-hidden="true" />{start.isPending ? 'Starting…' : generateLabel}
          </Button>}
          {campaign && <>
            <Button variant="outline" asChild><Link href={workspaceHref(brand.id, base + '/edit')}>Edit brief</Link></Button>
            <Button variant="ghost" asChild><Link href={workspaceHref(brand.id, base + '/ideas')}>Past ideas</Link></Button>
          </>}
        </div>
      </Panel>}
      <details open={!!campaign || !!requestedRun || active || !!start.error || !!query.error || !rows.length}>
        <summary hidden={!!campaign}>Previous runs and generation options</summary>
        <div className="workflow-stack">
      {allowed && <div className="workflow-actions">
        <Button variant="outline" disabled={active || query.isPending || !!query.error}
          onClick={() => start.mutate(true)}>Generate for commercial use</Button>
      </div>}
      <Problem error={start.error instanceof WorkspaceApiError
        && ['CHATGPT_SIGN_IN_REQUIRED', 'CHATGPT_MODEL_REQUIRED'].includes(start.error.code ?? '')
        ? 'Connect the workspace’s AI account before starting generation.' : start.error} reload={reload} />
      {query.isPending && <LoadingCards label="Finding saved creative runs" />}
      <Problem error={query.error} reload={reload} />
      {!selected && query.isSuccess && <EmptyState title="No videos generated yet">
        {campaign ? 'Start a run when you’re ready.' : 'Newly confirmed profiles start recommendations automatically.'}
      </EmptyState>}
      {selected && <RunContent key={selected} brand={brand} runId={selected} campaignId={campaign?.id ?? null}
        retry={{action: () => start.mutate(false), disabled: !allowed || active || !!query.error}} />}
      {!campaign && ['ENGINE_ACCOUNT_REQUIRED', 'CHATGPT_ACCOUNT_REQUIRED', 'CHATGPT_MODEL_REQUIRED']
        .some(code => code === recommendationError) &&
        <Problem error="Connect the workspace’s ChatGPT account and select a model before retrying." />}
      {!campaign && allowed && (rows[0]?.status === 'FINISHED' || firstRunMissing)
        && !canTryAnotherDirection(rows[0]?.outcome ?? null) && <details className="workspace-card workflow-details">
        <summary>{needsFootage ? 'Retry options' : 'More recommendation options'}</summary>
        <div className="workflow-stack">
          <Button type="button" variant="outline" disabled={active || !!query.error} onClick={() => start.mutate(false)}>
            {start.isPending ? 'Starting…' : generateLabel}
          </Button>
        </div>
      </details>}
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
      </details>
    </div>
  </>;
}
