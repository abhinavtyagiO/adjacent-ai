'use client';

import {OptionalDemos} from '../creatives/silent';
import {useMutation, useQueryClient} from '@tanstack/react-query';
import Link from 'next/link';
import {useState} from 'react';
import {WorkspaceApiError} from '@/api/client';
import {
  confirmProfile, getGetBrandQueryKey, getGetProfileQueryKey, getRecommendationsQueryKey,
  useGetCatalog, useGetProfile, useListSources,
  type BrandRecord, type OfferingData, type Pricing, type ProfileResponse,
} from '@/api/generated/workspace';
import {LoadingCards, LoadError} from '@/components/shared/feedback';
import {PageHead} from '@/components/shared/page-head';
import {Dialog, JobBadge, ListValues, Pages, Panel, Problem, SourceLink} from '@/components/shared/workflow';
import {Badge} from '@/components/ui/badge';
import {Button} from '@/components/ui/button';
import {byPointer, dateLabel, isActive, prettyStatus} from '@/lib/workflow';
import {brandName, workspaceHref} from './labels';
import {ResearchActions} from './onboarding';
import {ProfileEditor, type EditPanel} from './profile-editor';
import {RecommendationLink} from '@/features/creatives/engine';

type ProfilePanel = EditPanel | 'catalog' | 'claims' | 'sources';

export function BrandProfile({brand}: {brand: BrandRecord}) {
  const query = useGetProfile<ProfileResponse, WorkspaceApiError>(brand.id, {
    query: {refetchInterval: result => {
      const record = result.state.data;
      const status = record?.marketing_enrichment?.status;
      return record?.stages?.marketing === 'RUNNING' || (typeof status === 'string' && isActive(status)) ? 3000 : false;
    }},
  });
  const profile = query.data;
  return <>
    <PageHead title={profile?.profile.brand_identity.name || brandName(brand)} section="Brand"
      subtitle="Review the information Adjacent discovered. Extracted claims remain provisional."
      action={profile && <Button asChild><Link href={workspaceHref(brand.id, 'campaigns/new')}>Create campaign</Link></Button>} />
    <div className="page-content workflow-stack">
      {query.isPending && <LoadingCards label="Loading brand profile" />}
      {query.error?.code === 'PROFILE_NOT_FOUND'
        ? <Panel title="Your brand profile is waiting for research"><ResearchActions brand={brand} /></Panel>
        : query.error && <LoadError error={query.error} retry={() => void query.refetch()} />}
      {profile?.status === 'CONFIRMED' && <RecommendationLink brandId={brand.id} />}
      {profile && <ProfileBody brand={brand} profile={profile} reload={() => void query.refetch()} />}
    </div>
  </>;
}

function ProfileBody({brand, profile, reload}: {brand: BrandRecord; profile: ProfileResponse; reload: () => void}) {
  const query = useQueryClient();
  const [panel, setPanel] = useState<ProfilePanel>();
  const data = profile.profile;
  const title = data.brand_identity.name || brandName(brand);
  const audience = data.customer_personas_and_audience_segments;
  const segments = (audience?.segments?.length ?? 0) + (audience?.personas?.length ?? 0);
  const colors = data.visual_identity?.colors?.filter(color => /^#(?:[0-9a-f]{6}|[0-9a-f]{3})$/i.test(color.hex ?? '')) ?? [];

  function update(saved: ProfileResponse) {
    query.setQueryData(getGetProfileQueryKey(brand.id), saved);
    void query.invalidateQueries({queryKey: ['workspace', 'brands']});
    void query.invalidateQueries({queryKey: getGetBrandQueryKey(brand.id)});
    setPanel(undefined);
  }
  const confirm = useMutation({
    mutationFn: () => confirmProfile(brand.id, {expected_revision: profile.revision}),
    onSuccess: saved => {
      update(saved);
      void query.invalidateQueries({queryKey: getRecommendationsQueryKey(brand.id)});
    },
  });
  const editing = panel === 'summary' || panel === 'positioning' || panel === 'voice'
    || panel === 'psychology' || panel === 'audience' || panel === 'defaults' ? panel : undefined;
  const defaults = data.marketing_defaults;

  return <>
    <div className="workflow-columns">
      <Panel>
        <Badge variant="secondary">{profile.status === 'CONFIRMED' ? 'Confirmed profile' : 'Draft profile'}</Badge>
        <h2>{data.brand_identity.tagline || data.business_positioning?.positioning_statement || title}</h2>
        <p className="text-muted-foreground">{data.brand_identity.description || 'Add a description for this brand.'}</p>
        <Button variant="outline" onClick={() => setPanel('summary')}>Edit brand summary</Button>
      </Panel>
      <Panel title="What makes you different">
        <ListValues items={data.business_positioning?.differentiators ?? []} empty="No differentiators saved yet." />
        <Button variant="outline" onClick={() => setPanel('positioning')}>Edit differentiators</Button>
      </Panel>
    </div>
    <div className="record-grid">
      <ProfileTile title="Products and catalog"
        description={`${data.offerings?.length ?? 0} offerings · ${data.offerings?.reduce((count, row) => count + (row.pricing_tiers?.length ?? 0), 0) ?? 0} pricing plans`}
        open={() => setPanel('catalog')} />
      <ProfileTile title="Audience" description={`${segments} saved audience entries`} open={() => setPanel('audience')} />
      <ProfileTile title="Brand voice" description={data.brand_voice?.tone?.join(', ') || 'No voice guidance saved'} open={() => setPanel('voice')} />
    </div>
    <OptionalDemos brand={brand.id}/>
    <Panel title="Review before advertising">
      <p className="text-muted-foreground">Review product claims, source material, and usage permissions before using them in an ad.</p>
      {profile.status !== 'CONFIRMED' && <p className="text-muted-foreground">Confirm the profile to start video recommendations.</p>}
      <div className="workflow-actions">
        <Button variant="outline" onClick={() => setPanel('claims')}>Review claims</Button>
        <Button variant="outline" onClick={() => setPanel('sources')}>View sources</Button>
        {profile.status !== 'CONFIRMED' && <Button disabled={confirm.isPending || !data.brand_identity.name || profile.stages?.marketing === 'RUNNING'}
          onClick={() => confirm.mutate()}>Confirm profile</Button>}
      </div>
      {!data.brand_identity.name && <small className="text-muted-foreground">Add a brand name before confirming.</small>}
      <Problem error={confirm.error} reload={reload} />
    </Panel>
    <Panel title="Marketing defaults">
      <dl className="profile-fields">
        <div><dt>Objective</dt><dd>{defaults?.objectives?.[0] || 'Selected for each recommendation'}</dd></div>
        <div><dt>Channel, region and language</dt><dd>{[
          defaults?.target_channels?.[0], defaults?.target_regions?.[0], defaults?.content_language,
        ].filter(Boolean).join(' · ') || 'No preference saved'}</dd></div>
        <div><dt>Video format</dt><dd>Portrait (9:16) · {defaults?.video_duration_seconds
          ? `${defaults.video_duration_seconds} seconds preferred` : 'Length chosen for the idea'}</dd></div>
        {defaults?.preferred_cta && <div><dt>Call to action</dt><dd>{defaults.preferred_cta}</dd></div>}
      </dl>
      <Button variant="outline" onClick={() => setPanel('defaults')}>Edit marketing defaults</Button>
    </Panel>
    <div className="workflow-columns">
      <Panel title="Customer psychology">
        <ListValues items={[
          ...(data.customer_psychology?.pain_points ?? []),
          ...(data.customer_psychology?.motivations ?? []),
          ...(data.customer_psychology?.objections ?? []),
        ]} empty="No motivations or concerns saved yet." />
        {!!profile.customer_concerns?.length && <details>
          <summary>Customer concerns from saved sources</summary>
          <ListValues items={profile.customer_concerns.map(item => String(item.concern || item.label || item.theme || '') || null)} />
        </details>}
        <Button variant="outline" onClick={() => setPanel('psychology')}>Edit customer psychology</Button>
      </Panel>
      <Panel title="Research status">
        <div className="workflow-actions">
          {Object.entries(profile.stages ?? {}).map(([stage, status]) =>
            <span className="workflow-actions" key={stage}>{prettyStatus(stage)} <JobBadge status={String(status)} /></span>)}
        </div>
        <ResearchActions brand={brand} hasProfile />
        <MarketingStatus profile={profile} openAudience={() => setPanel('audience')} />
      </Panel>
    </div>
    <details className="workspace-card workflow-details">
      <summary>Other profile details</summary>
      <div className="workflow-stack">
        {colors.length > 0 && <div className="workflow-actions" aria-label="Saved brand colors">
          {colors.map((color, index) => <span className="color-value" key={index}>
            <i style={{backgroundColor: color.hex ?? undefined}} aria-hidden="true" />
            {color.name || color.hex}
          </span>)}
        </div>}
        {Object.entries(data).map(([key, value]) => <details key={key}>
          <summary>{prettyStatus(key)}</summary>
          <ProfileDetail value={value} />
        </details>)}
        <ListValues items={profile.warnings} />
      </div>
    </details>
    {editing && <ProfileEditor key={editing} panel={editing} profile={profile} close={() => setPanel(undefined)}
      saved={update} reload={() => {setPanel(undefined); reload();}} />}
    {panel === 'catalog' && <Catalog profile={profile} close={() => setPanel(undefined)} />}
    {panel === 'claims' && <Claims profile={profile} close={() => setPanel(undefined)} />}
    {panel === 'sources' && <Sources brandId={brand.id} close={() => setPanel(undefined)} />}
  </>;
}

function ProfileTile({title, description, open}: {title: string; description: string; open: () => void}) {
  return <button type="button" className="record-card profile-tile" onClick={open}>
    <strong>{title}</strong><small>{description}</small>
  </button>;
}

function ProfileDetail({value}: {value: unknown}): React.ReactNode {
  if (value === null || value === undefined || value === '') return <span className="text-muted-foreground">Unknown</span>;
  if (Array.isArray(value)) {
    return value.length ? <ul className="workflow-list">{value.map((entry, index) => <li key={index}><ProfileDetail value={entry} /></li>)}</ul>
      : <span className="text-muted-foreground">No entries</span>;
  }
  if (typeof value === 'object') return <dl className="profile-fields">
    {Object.entries(value).map(([name, entry]) => <div key={name}><dt>{prettyStatus(name)}</dt><dd><ProfileDetail value={entry} /></dd></div>)}
  </dl>;
  return <span>{String(value)}</span>;
}

function MarketingStatus({profile, openAudience}: {profile: ProfileResponse; openAudience: () => void}) {
  const update = profile.marketing_enrichment;
  if (!update?.status) return null;
  const details = update.diagnostics as {merged_fields?: number} | undefined;
  return <>
    <div className="workflow-actions">
      <span>Latest audience update</span><JobBadge status={String(update.status)} />
      {update.status === 'SUCCEEDED' && <Button variant="outline" onClick={openAudience}>View audience</Button>}
    </div>
    {update.status === 'SUCCEEDED' && typeof details?.merged_fields === 'number' &&
      <p className="text-muted-foreground">{details.merged_fields} marketing fields saved across the profile.</p>}
    {update.status === 'INSUFFICIENT_DATA' &&
      <p className="text-muted-foreground">The update found no usable changes.</p>}
    {update.status === 'FAILED' && <Problem error={(update.error as {message?: string})?.message} />}
  </>;
}

function pricingSummary(pricing?: Pricing) {
  if (!pricing) return null;
  if (pricing.model?.trim().toLowerCase() === 'free' && (pricing.amount == null || pricing.amount === '0')) {
    return pricing.details || 'Free';
  }
  const amount = pricing.amount && [pricing.amount, pricing.currency, pricing.billing_period && `per ${pricing.billing_period}`]
    .filter(Boolean).join(' ');
  return [amount || pricing.model, pricing.details].filter(Boolean).join(' · ');
}

function OfferingPricing({offering, showFeatures = true}: {offering: OfferingData; showFeatures?: boolean}) {
  const tiers = offering.pricing_tiers ?? [];
  if (!tiers.length) {
    const summary = pricingSummary(offering.pricing);
    return summary ? <div>
      <p>{summary}</p>
      {offering.pricing?.pricing_url && <SourceLink url={offering.pricing.pricing_url}>Pricing source</SourceLink>}
    </div> : null;
  }
  const sources = [...new Set([offering.pricing, ...tiers.map(tier => tier.pricing)]
    .flatMap(pricing => pricing?.pricing_url ? [pricing.pricing_url] : []))];
  const planWideDetails = offering.pricing?.details;
  return <>
    <ul className="review-list" aria-label={`${offering.name} pricing plans`}>
      {tiers.map(tier => <li key={tier.name}>
        <strong>{tier.name}</strong>
        <p>{pricingSummary(tier.pricing) || 'Pricing details unavailable'}</p>
        {showFeatures && <ListValues items={tier.features ?? []} />}
      </li>)}
    </ul>
    {planWideDetails && !tiers.some(tier => tier.pricing?.details === planWideDetails) && <p>{planWideDetails}</p>}
    {sources.map(url => <SourceLink key={url} url={url}>Pricing source</SourceLink>)}
  </>;
}

function Catalog({profile, close}: {profile: ProfileResponse; close: () => void}) {
  const [offset, setOffset] = useState(0);
  const [category, setCategory] = useState('');
  const limit = 12;
  const query = useGetCatalog(profile.brand_id, {limit, offset, category: category || undefined});
  return <Dialog title="Products and catalog" close={close} wide>
    <div className="workflow-stack">
      {!!profile.profile.offerings?.length && <section className="workflow-stack" aria-label="Profile offerings">
        {profile.profile.offerings.map(row => <Panel title={row.name} key={row.key ?? row.name}>
          {row.description && <p>{row.description}</p>}
          <OfferingPricing offering={row} />
        </Panel>)}
      </section>}
      {!!query.data?.available_categories?.length && <label className="workflow-control">Category
        <select value={category} onChange={event => {setCategory(event.target.value); setOffset(0);}}>
          <option value="">All categories</option>
          {query.data.available_categories.map(value => <option value={value} key={value}>{value}</option>)}
        </select>
      </label>}
      {query.isPending && <LoadingCards label="Loading catalog products" />}
      <Problem error={query.error} />
      {query.data?.items.length === 0 && <p className="text-muted-foreground">
        {profile.profile.offerings?.length
          ? 'The website crawl found no separate product listings. The profile offerings and pricing plans are shown above.'
          : 'No offerings or product listings were found.'}
      </p>}
      <ul className="review-list">{query.data?.items.map(row => <li key={row.id}>
        <SourceLink url={row.url}>{row.name}</SourceLink>
        <small>{[row.categories?.join(' · '), row.price ? [row.price, row.currency].filter(Boolean).join(' ') : ''].filter(Boolean).join(' · ')}</small>
      </li>)}</ul>
      <Pages offset={offset} limit={limit} more={offset + limit < (query.data?.total ?? 0)} change={setOffset} />
    </div>
  </Dialog>;
}
function Claims({profile, close}: {profile: ProfileResponse; close: () => void}) {
  const pricing = profile.profile.offerings?.filter(row => row.pricing_tiers?.length || pricingSummary(row.pricing)) ?? [];
  const seen = new Set<string>();
  const claims = (profile.claim_review ?? []).flatMap(claim => {
    const path = String(claim.path ?? '');
    if (/\/(?:pricing|pricing_tiers)\//.test(path)) return [];
    const value = byPointer(profile.profile, path);
    if (typeof value !== 'string' || !value.trim()) return [];
    const scope = /^\/offerings\/(\d+)\//.exec(path);
    const subject = scope ? profile.profile.offerings?.[Number(scope[1])]?.name : undefined;
    const key = JSON.stringify([subject, value.toLowerCase().replace(/\s+/g, ' ').trim()]);
    if (seen.has(key)) return [];
    seen.add(key);
    return [{path, value, subject, claim}];
  });
  return <Dialog title="Review claims" close={close} wide>
    <div className="workflow-stack">
      <p className="text-muted-foreground">Check the source and confirm each statement is suitable before including it in an ad.</p>
      {pricing.length > 0 && <details>
        <summary>Pricing to verify before advertising</summary>
        {pricing.map(row => <Panel key={row.key ?? row.name} title={row.name}>
          <OfferingPricing offering={row} showFeatures={false} />
        </Panel>)}
      </details>}
      {!claims.length && !pricing.length && <p className="text-muted-foreground">No claims were flagged in this profile.</p>}
      <ul className="review-list">{claims.map(({path, value, subject, claim}) => {
        const citations = profile.provenance.find(entry => entry.path === path)?.citations ?? [];
        return <li key={path}>
          <strong>{value}</strong>
          <small>{[subject, 'Needs advertising approval', ...(Array.isArray(claim.reasons) ? claim.reasons.map(reason => prettyStatus(String(reason))) : [])].filter(Boolean).join(' · ')}</small>
          {citations.map((source, index) => <SourceLink key={index} url={source.source_url}>{source.quote}</SourceLink>)}
        </li>;
      })}</ul>
    </div>
  </Dialog>;
}

function Sources({brandId, close}: {brandId: string; close: () => void}) {
  const sources = useListSources(brandId);
  return <Dialog title="Saved website sources" close={close} wide>
    {sources.isPending && <LoadingCards label="Loading saved sources" />}
    <Problem error={sources.error} />
    {sources.data?.items.length === 0 && <p className="text-muted-foreground">No website sources available.</p>}
    <ul className="review-list">{sources.data?.items.map(row => <li key={row.id}>
      <SourceLink url={row.url}>{row.title || row.url}</SourceLink>
      <small>{dateLabel(row.fetched_at)}</small>
    </li>)}</ul>
  </Dialog>;
}
