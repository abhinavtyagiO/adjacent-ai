'use client';

import {useEffect, useState, type FormEvent} from 'react';
import {useQuery, useQueryClient} from '@tanstack/react-query';
import {Dialog} from 'radix-ui';
import {Film} from 'lucide-react';
import {gatewayFetch, privateMediaUrl, WorkspaceApiError} from '@/api/client';
import {socialAccounts} from '@/api/generated/workspace';
import {Button} from '@/components/ui/button';
import {BudgetSummary, ReelsPreview, ReviewDetails, currencyDigits, formatMoney} from '@/features/social/ad-preview';
import {scheduledInstant} from '@/features/social/reel-time';

type Objective = 'AWARENESS' | 'ENGAGEMENT' | 'WEBSITE_TRAFFIC';
type Eligibility = {ready: boolean; objectives: Objective[]};
type Assets = {
  can_manage: boolean;
  accounts: {id: string; name: string; currency: string; timezone: string; status: number}[];
  pages: {id: string; name: string; can_advertise: boolean; instagram_id: string | null; instagram_username: string}[];
};
type Ad = {
  id: string; status: string; error_code: string | null; remote: Record<string, string>;
  activation_hash: string;
  configuration: {
    connection_id: string; ad_account_id: string; primary_text: string; currency: string; budget_minor: number; objective: Objective;
    render_id: string; page_id: string; instagram_id: string | null; countries: string[]; age_min: number;
    age_max: number; placements: string[]; start_at: string; end_at: string; headline: string; cta: string | null;
    destination: string | null;
  };
};
type Delivery = {
  configured_status: string; effective_status: string; spend: string | null; currency: string | null;
  levels: Record<'campaign' | 'adset' | 'ad', {configured_status: string; effective_status: string}>;
};

const objectives: Record<Objective, string> = {
  AWARENESS: 'Awareness · reach',
  ENGAGEMENT: 'Engagement · video views',
  WEBSITE_TRAFFIC: 'Website traffic · link clicks',
};
const steps = ['Account and identity', 'Campaign objective', 'Audience and placements',
  'Budget and duration', 'Copy and preview', 'Review paused ad'];
const emptyDraft = {
  connection: '', account: '', page: '', objective: '',
  countries: '', min: '18', max: '65', facebook: true, instagram: false,
  budget: '', starts: '', ends: '', text: '', headline: '', cta: 'LEARN_MORE', url: '',
};

function loadDraft(key: string) {
  try {
    const saved = JSON.parse(sessionStorage.getItem(key) || '{}') as Partial<typeof emptyDraft>;
    return {...emptyDraft, ...saved};
  } catch {
    return emptyDraft;
  }
}

const prefix = (brand: string) => `/v1/brands/${brand}/social/ads`;
const inputClass = 'w-full rounded-md border bg-background p-2';
const ctaLabels: Record<string, string> = {LEARN_MORE: 'Learn more', SHOP_NOW: 'Shop now', SIGN_UP: 'Sign up'};
const placementLabel = (placement: string) => placement === 'FACEBOOK_REELS' ? 'Facebook Reels' : 'Instagram Reels';
const statusLabel = (status: string) => status.toLowerCase().replaceAll('_', ' ');
const selection = 'flex items-start gap-3 rounded-lg border p-3 has-[:checked]:border-primary has-[:checked]:bg-accent has-[:focus-visible]:ring-2 has-[:disabled]:opacity-60';

function selectedDate(value: string, zone: string) {
  try { return scheduledInstant(value, zone); }
  catch { return undefined; }
}

function displayDate(value: string, timeZone: string) {
  return new Intl.DateTimeFormat(undefined, {dateStyle: 'medium', timeStyle: 'short', timeZone}).format(new Date(value));
}

export function useAdAccess(brandId: string, enabled = true) {
  return useQuery({
    queryKey: ['adDeliveryAccess', brandId], enabled, retry: false,
    queryFn: ({signal}) => gatewayFetch<{enabled: boolean; preparation_enabled: boolean}>(`${prefix(brandId)}/delivery-access`, {signal}),
  });
}

export function CreateAd({brandId, renderId, playUrl, posterUrl}: {brandId: string; renderId: string; playUrl: string; posterUrl?: string}) {
  const preparationEnabled = useAdAccess(brandId).data?.preparation_enabled === true;
  const eligibility = useQuery({
    queryKey: ['adEligibility', brandId, renderId], enabled: preparationEnabled, retry: false,
    queryFn: ({signal}) => gatewayFetch<Eligibility>(`${prefix(brandId)}/eligibility/${renderId}`, {signal}),
  });
  const [open, setOpen] = useState(false);
  if (!preparationEnabled) return null;
  if (!eligibility.data?.ready) {
    const error = eligibility.error;
    const code = error instanceof WorkspaceApiError ? error.code : undefined;
    if (code === 'ADS_DISABLED') return null;
    const guidance: Record<string, string> = {
      REEL_INELIGIBLE: `${error?.message ?? ''} Choose an approved render with paid Meta advertising rights for every source.`,
      ENGINE_APPROVAL_REQUIRED: 'Approve this exact creative revision for commercial use, then check eligibility again.',
      ENGINE_MEDIA_CHANGED: 'A media source or its rights changed. Review the current sources and render a new approved version.',
    };
    const reason = (code && guidance[code]) || error?.message || 'Checking whether this video can be used in ads…';
    return <div className="grid gap-2">
      <Button type="button" variant="outline" disabled>Create ad</Button>
      <p className="text-sm text-muted-foreground" role="status">{reason}</p>
      {error && code !== 'REEL_INELIGIBLE' &&
        <Button type="button" variant="ghost" onClick={() => void eligibility.refetch()}>Retry eligibility check</Button>}
    </div>;
  }
  return <Dialog.Root open={open} onOpenChange={setOpen}>
    <Dialog.Trigger asChild><Button type="button" variant="outline">Create ad</Button></Dialog.Trigger>
    {open && <AdWizard brandId={brandId} renderId={renderId} playUrl={playUrl} posterUrl={posterUrl} objectivesEnabled={eligibility.data.objectives}
      onClose={() => setOpen(false)} />}
  </Dialog.Root>;
}

function AdWizard({brandId, renderId, playUrl, posterUrl, objectivesEnabled, onClose}: {
  brandId: string; renderId: string; playUrl: string; posterUrl?: string; objectivesEnabled: Objective[]; onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const [step, setStep] = useState(0);
  const draftKey = `adjacent:meta-ad-draft:${brandId}:${renderId}`;
  const [form, setForm] = useState(() => loadDraft(draftKey));
  const [approved, setApproved] = useState(false);
  const [standardCategory, setStandardCategory] = useState(false);
  const [requestId, setRequestId] = useState(() => crypto.randomUUID());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<Ad>();
  const connections = useQuery({
    queryKey: ['adConnections', brandId], queryFn: ({signal}) => socialAccounts(brandId, {signal}),
  });
  const assets = useQuery({
    queryKey: ['adAssets', brandId, form.connection], enabled: !!form.connection, retry: false,
    queryFn: ({signal}) => gatewayFetch<Assets>(`${prefix(brandId)}/assets?connection_id=${form.connection}`, {signal}),
  });
  const account = assets.data?.accounts.find(item => item.id === form.account && item.status === 1);
  const page = assets.data?.pages.find(item => item.id === form.page && item.can_advertise);
  const isTraffic = form.objective === 'WEBSITE_TRAFFIC';
  const browserZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const countryCodes = form.countries.trim().toUpperCase().split(/[\s,]+/).filter(Boolean);
  const placements = [
    ...(form.facebook ? ['FACEBOOK_REELS'] : []),
    ...(form.instagram ? ['INSTAGRAM_REELS'] : []),
  ];
  const start = selectedDate(form.starts, browserZone);
  const end = selectedDate(form.ends, browserZone);
  const identity = form.instagram && page?.instagram_username ? `@${page.instagram_username}` : page?.name ?? 'Ad identity';
  const settingsLink = `/workspace/${brandId}/settings`;

  useEffect(() => {
    setApproved(false);
    setStandardCategory(false);
  }, [account?.currency, page?.instagram_id]);

  function change<K extends keyof typeof form>(key: K, value: typeof form[K]) {
    setForm(prev => ({
      ...prev, [key]: value,
      ...(key === 'connection' ? {account: '', page: '', instagram: false} : {}),
      ...(key === 'page' ? {instagram: false} : {}),
    }));
    setApproved(false);
    setStandardCategory(false);
    setRequestId(crypto.randomUUID());
    setError('');
  }

  function saveDraft() {
    try {
      sessionStorage.setItem(draftKey, JSON.stringify(form));
      onClose();
    } catch {
      setError('This browser could not save the draft.');
    }
  }

  async function advance(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError('');
    if (step === 0 && (!assets.data?.can_manage || !account || !page)) {
      setError('Select an active advertising account and an authorized Facebook Page.');
      return;
    }
    if (step === 1 && !objectivesEnabled.includes(form.objective as Objective)) {
      setError('Choose a campaign objective.');
      return;
    }
    if (step === 2 && (!placements.length || (form.instagram && !page?.instagram_id)
      || !countryCodes.length || !countryCodes.every(code => /^[A-Z]{2}$/.test(code))
      || Number(form.min) > Number(form.max))) {
      setError('Enter valid country codes and an age range, and choose at least one available placement.');
      return;
    }
    if (step === 3 && (!start || !end || Date.parse(end) <= Date.parse(start))) {
      setError('Choose a valid start time and a later end time.');
      return;
    }
    if (step < steps.length - 1) {
      setStep(step + 1);
      return;
    }
    if (!approved || !standardCategory || !account || !page || !assets.data?.can_manage
        || !start || !end || !placements.length || !objectivesEnabled.includes(form.objective as Objective)
        || (form.instagram && !page.instagram_id)) return;
    const multiplier = 10 ** currencyDigits(account.currency);
    const fraction = form.budget.split('.')[1] ?? '';
    const budget = Math.round(Number(form.budget) * multiplier);
    if (!Number.isSafeInteger(budget) || budget < 1 || fraction.length > currencyDigits(account.currency)) {
      setError('Enter the lifetime budget in the account currency and its supported precision.');
      return;
    }
    setBusy(true);
    try {
      const saved = await gatewayFetch<Ad>(prefix(brandId), {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          render_id: renderId, connection_id: form.connection, ad_account_id: account.id, page_id: page.id,
          instagram_id: form.instagram ? page.instagram_id : null, objective: form.objective,
          countries: countryCodes, age_min: Number(form.min),
          age_max: Number(form.max), placements, budget_minor: budget, currency: account.currency,
          start_at: start, end_at: end,
          primary_text: form.text, headline: isTraffic ? form.headline : '', cta: isTraffic ? form.cta : null,
          destination: isTraffic ? form.url : null, request_id: requestId, approved, standard_category_confirmed: standardCategory,
        }),
      });
      setResult(saved);
      try { sessionStorage.removeItem(draftKey); } catch { /* The server already saved the request. */ }
      void queryClient.invalidateQueries({queryKey: ['metaAds', brandId]});
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Could not prepare the paused ad.');
    } finally {
      setBusy(false);
    }
  }

  return <Dialog.Portal>
    <Dialog.Overlay className="fixed inset-0 z-40 bg-black/50" />
    <Dialog.Content className="fixed left-1/2 top-1/2 z-50 grid max-h-[90dvh] w-[min(94vw,720px)] -translate-x-1/2 -translate-y-1/2 gap-4 overflow-auto rounded-xl bg-background p-6 shadow-lg">
      <Dialog.Title className="text-2xl font-semibold">{result ? 'Paused preparation requested' : 'Create ad'}</Dialog.Title>
      <Dialog.Description>{result ? 'See progress in Videos → Advertisements.' : 'Prepare a paused ad. Paid delivery requires separate approval.'}</Dialog.Description>
      {!result && <div>
        <ol className="mb-2 grid grid-cols-6 gap-1" aria-label="Create ad progress">
          {steps.map((name, index) => <li key={name} aria-current={index === step ? 'step' : undefined}
            className={`h-1.5 rounded-full ${index <= step ? 'bg-primary' : 'bg-muted'}`}>
            <span className="sr-only">{name}{index < step ? ' (complete)' : ''}</span>
          </li>)}
        </ol>
        <p className="text-sm font-semibold" aria-live="polite">Step {step + 1} of {steps.length} · {steps[step]}</p>
      </div>}
      {result ? <Button onClick={onClose}>Done</Button> : <form className={`grid gap-4 ${step === 4 ? 'sm:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)]' : ''}`} onSubmit={event => void advance(event)}>
        {step === 0 && <>
          <label>Meta connection
            <select className={inputClass} required value={form.connection} onChange={event => change('connection', event.target.value)}>
              <option value="">Select a connection</option>
              {connections.data?.connections.filter(x => x.status === 'CONNECTED').map(x =>
                <option key={x.id} value={x.id}>@{x.username}</option>)}
            </select>
          </label>
          {connections.error && <p role="alert">{connections.error.message}</p>}
          {assets.error && <p role="alert">{assets.error.message}</p>}
          {(!connections.data?.connections.length || (assets.data && !assets.data.can_manage)) &&
            <a className="text-link" href={settingsLink}>Connect or refresh Meta access in Settings</a>}
          <label>Advertising account
            <select className={inputClass} required value={form.account} onChange={event => change('account', event.target.value)}>
              <option value="">Select an account</option>
              {assets.data?.accounts.filter(x => x.status === 1).map(x =>
                <option key={x.id} value={x.id}>{x.name} · {x.currency} · {x.timezone}</option>)}
            </select>
          </label>
          <label>Facebook Page
            <select className={inputClass} required value={form.page} onChange={event => change('page', event.target.value)}>
              <option value="">Select a Page</option>
              {assets.data?.pages.filter(x => x.can_advertise).map(x => <option key={x.id} value={x.id}>
                {x.name}{x.instagram_username ? ` · @${x.instagram_username}` : ''}
              </option>)}
            </select>
          </label>
        </>}
        {step === 1 && <fieldset className="grid gap-2">
          <legend className="mb-2 font-semibold">Campaign objective</legend>
          {objectivesEnabled.map(item => <label className={selection} key={item}>
            <input className="mt-1 accent-primary" type="radio" name="objective" checked={form.objective === item}
              onChange={() => change('objective', item)} />
            <span>{objectives[item]}</span>
          </label>)}
        </fieldset>}
        {step === 2 && <>
          <fieldset className="grid gap-3 rounded-lg border p-3">
            <legend className="px-1 font-semibold">Audience</legend>
            <label>Countries (two-letter codes)<input className={inputClass} required placeholder="US, CA" value={form.countries} onChange={event => change('countries', event.target.value)} /></label>
            <div className="grid grid-cols-2 gap-4">{(['min', 'max'] as const).map(key =>
              <label key={key}>{key === 'min' ? 'Minimum age' : 'Maximum age'}<input className={inputClass} type="number" min="18" max="65" required
                value={form[key]} onChange={event => change(key, event.target.value)} /></label>)}</div>
            <p className="rounded-md bg-accent p-2 text-sm">Selected audience · {countryCodes.join(', ') || 'Choose countries'} · Ages {form.min}–{form.max}</p>
          </fieldset>
          <fieldset className="grid gap-2"><legend className="mb-2 font-semibold">Placements</legend>
            <label className={selection}><input className="mt-1 accent-primary" type="checkbox" checked={form.facebook} onChange={event => change('facebook', event.target.checked)} /> <span>Facebook Reels</span></label>
            <label className={selection}><input className="mt-1 accent-primary" type="checkbox" disabled={!page?.instagram_id} checked={form.instagram} onChange={event => change('instagram', event.target.checked)} />
              <span>Instagram Reels {page?.instagram_username ? `(@${page.instagram_username})` : '(requires a linked Instagram account)'}</span></label>
          </fieldset>
        </>}
        {step === 3 && <>
          <label>Lifetime budget ({account?.currency})<input className={inputClass} required inputMode="decimal" pattern="[0-9]+(\.[0-9]+)?"
            value={form.budget} onChange={event => change('budget', event.target.value)} /></label>
          <p className="text-sm text-muted-foreground">Times shown in {browserZone}. Ad account timezone {account?.timezone}.</p>
          <label>Start time<input className={inputClass} required type="datetime-local" value={form.starts} onChange={event => change('starts', event.target.value)} /></label>
          <label>End time<input className={inputClass} required type="datetime-local" value={form.ends} onChange={event => change('ends', event.target.value)} /></label>
        </>}
        {step >= 3 && step !== 4 && account && <BudgetSummary amount={Number(form.budget)} currency={account.currency} start={start} end={end} />}
        {step >= 4 && <ReelsPreview playUrl={playUrl} posterUrl={posterUrl} identity={identity}
          primaryText={form.text} headline={isTraffic ? form.headline : undefined} cta={isTraffic ? ctaLabels[form.cta] : undefined} />}
        {step === 4 && <div className="grid content-start gap-3">
          <label>Primary text<textarea className={inputClass} required maxLength={500} value={form.text} onChange={event => change('text', event.target.value)} /></label>
          {isTraffic && <>
            <label>Headline<input className={inputClass} maxLength={100} value={form.headline} onChange={event => change('headline', event.target.value)} /></label>
            <label>Call to action<select className={inputClass} value={form.cta} onChange={event => change('cta', event.target.value)}>
              <option value="LEARN_MORE">Learn more</option><option value="SHOP_NOW">Shop now</option><option value="SIGN_UP">Sign up</option>
            </select></label>
            <label>Website URL<input className={inputClass} required type="url" value={form.url} onChange={event => change('url', event.target.value)} /></label>
          </>}
        </div>}
        {step === 5 && <>
          <ReviewDetails items={[
            ['Advertising account', account ? `${account.name} (${account.id})` : 'Unavailable'],
            ['Facebook Page', page ? `${page.name} (${page.id})` : 'Unavailable'],
            ['Instagram identity', form.instagram ? `${identity} (${page?.instagram_id ?? 'unavailable'})` : '—'],
            ['Objective', objectives[form.objective as Objective]],
            ['Audience', `${countryCodes.join(', ')} · Ages ${form.min}–${form.max}`],
            ['Placements', placements.map(placementLabel).join(', ')],
            ['Schedule', start && end ? `${displayDate(start, browserZone)} to ${displayDate(end, browserZone)} (${browserZone})` : '—'],
            ['Primary text', form.text],
            ...(isTraffic ? [['Headline', form.headline], ['CTA', ctaLabels[form.cta]], ['Website URL', form.url]] as [string, string][] : []),
          ]} />
          <label><input type="checkbox" checked={standardCategory} onChange={event => setStandardCategory(event.target.checked)} /> This ad is outside Meta’s Special Ad Categories.</label>
          <label><input type="checkbox" checked={approved} onChange={event => setApproved(event.target.checked)} /> I authorize creating this exact configuration in Meta as a paused ad.</label>
        </>}
        {error && <p role="alert" className="col-span-full text-destructive">{error}</p>}
        <div className="workflow-actions col-span-full">
          {step > 0 && <Button type="button" variant="outline" disabled={busy} onClick={() => {setApproved(false); setStep(step - 1);}}>Back</Button>}
          <Dialog.Close asChild><Button type="button" variant="outline" disabled={busy}>Cancel</Button></Dialog.Close>
          <Button type="button" variant="outline" disabled={busy} onClick={saveDraft}>Save draft</Button>
          <Button type="submit" disabled={busy || (step === 5 && (!approved || !standardCategory || !account || !page))}>
            {step === 5 ? 'Prepare paused ad' : 'Continue'}
          </Button>
        </div>
      </form>}
    </Dialog.Content>
  </Dialog.Portal>;
}

export function AdvertisementHistory({brandId}: {brandId: string}) {
  const ads = useQuery({
    queryKey: ['metaAds', brandId], retry: false,
    queryFn: ({signal}) => gatewayFetch<Ad[]>(prefix(brandId), {signal}),
    refetchInterval: query => query.state.data?.some(x => ['QUEUED', 'PREPARING', 'ACTIVATION_QUEUED', 'ACTIVATING'].includes(x.status)) ? 5000 : false,
  });
  if (ads.isPending) return <p>Loading advertisements…</p>;
  if (ads.error) return <p role="status">{ads.error.message}</p>;
  if (!ads.data.length) return <p>No advertisements prepared.</p>;
  return <ul className="grid gap-4">{ads.data.map(ad => <AdRecord key={ad.id} ad={ad} brandId={brandId} />)}</ul>;
}

function AdRecord({ad, brandId}: {ad: Ad; brandId: string}) {
  const query = useQueryClient();
  const enable = useAdAccess(brandId);
  const configuration = ad.configuration;
  const [delivery, setDelivery] = useState<Delivery>();
  const [reviewedHash, setReviewedHash] = useState<string>();
  const review = reviewedHash === ad.activation_hash && ad.status === 'PAUSED' && enable.data?.enabled;
  const [approved, setApproved] = useState(false);
  const [activationId, setActivationId] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const path = `${prefix(brandId)}/${ad.id}`;
  const id = configuration.ad_account_id.replace(/^act_/, '');
  const mediaBase = `/v1/renders/${configuration.render_id}`;
  const budget = configuration.budget_minor / 10 ** currencyDigits(configuration.currency);
  const rawSpend = delivery?.spend;
  const spend = rawSpend?.trim() && delivery?.currency === configuration.currency ? Number(rawSpend) : NaN;
  const knownSpend = Number.isFinite(spend) && spend >= 0;
  const canPause = ad.remote.ad && (delivery?.configured_status === 'ACTIVE'
    || ['ACTIVE', 'ACTIVATION_QUEUED', 'ACTIVATING', 'DELIVERY_REVIEW_REQUIRED'].includes(ad.status));
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const assets = useQuery({
    queryKey: ['adAssets', brandId, configuration.connection_id],
    enabled: !!review && !!configuration.connection_id, retry: false,
    queryFn: ({signal}) => gatewayFetch<Assets>(`${prefix(brandId)}/assets?connection_id=${configuration.connection_id}`, {signal}),
  });
  const account = assets.data?.accounts.find(item => item.id === configuration.ad_account_id);
  const page = assets.data?.pages.find(item => item.id === configuration.page_id);
  const instagram = configuration.instagram_id && page?.instagram_id === configuration.instagram_id && page.instagram_username
    ? `@${page.instagram_username}` : configuration.instagram_id;
  const identity = instagram ?? page?.name ?? `Facebook Page ${configuration.page_id}`;

  async function check(pause = false) {
    setBusy(true);
    setError('');
    try {
      if (pause) await gatewayFetch(`${path}/pause`, {method: 'POST'});
      setDelivery(await gatewayFetch<Delivery>(`${path}/delivery`));
    } catch (failure) {
      setDelivery(undefined);
      setError(failure instanceof Error ? failure.message : 'Meta delivery state is unavailable.');
    } finally {
      if (pause) void query.invalidateQueries({queryKey: ['metaAds', brandId]});
      setBusy(false);
    }
  }
  async function activate() {
    if (!review || !approved || busy) return;
    setBusy(true);
    setError('');
    try {
      await gatewayFetch(`${path}/activate`, {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({request_id: activationId, activation_hash: reviewedHash, approved}),
      });
      setReviewedHash(undefined);
      setDelivery(undefined);
      void query.invalidateQueries({queryKey: ['metaAds', brandId]});
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Could not confirm the activation request.');
    } finally {
      setBusy(false);
    }
  }
  return <li className="grid gap-3 rounded-xl border bg-card p-5">
    <div className="flex items-start gap-4">
      <AdThumbnail key={mediaBase} path={`${mediaBase}/preview`} />
      <div className="min-w-0 flex-1">
        <h3 className="break-words font-semibold">{configuration.primary_text}</h3>
        <p className="mt-1 text-sm text-muted-foreground">{objectives[configuration.objective]}</p>
        <p className="mt-2 inline-block rounded-full bg-accent px-2.5 py-1 text-xs font-medium capitalize">
          {statusLabel(delivery?.effective_status || ad.status)}
        </p>
      </div>
    </div>
    <div className="rounded-lg border p-3 text-sm">
      <p className="font-medium">Spend against lifetime budget</p>
      <p>{knownSpend ? formatMoney(spend, configuration.currency) : 'Spend unavailable'} / {formatMoney(budget, configuration.currency)} {configuration.currency}</p>
      {knownSpend && budget > 0 && <progress className="mt-2 w-full accent-primary" aria-label="Lifetime budget used" value={Math.min(spend, budget)} max={budget} />}
    </div>
    {ad.status === 'DELIVERY_REVIEW_REQUIRED' && <p role="alert">{
      ad.error_code === 'AD_PAUSE_UNCONFIRMED'
        ? 'Meta did not confirm both pauses. Refresh delivery, retry Pause ad, or check both switches and spend in Meta Ads Manager.'
        : ad.error_code === 'AD_CAMPAIGN_NOT_ISOLATED'
          ? 'The ad is paused. Adjacent left the shared campaign unchanged. Check its delivery in Meta Ads Manager.'
          : 'Delivery requires review. Check both switches and spend in Meta Ads Manager. Pause the ad if needed.'
    }</p>}
    {ad.error_code && <p role="status">Check the saved setup and Meta Ads Manager ({ad.error_code}).</p>}
    {delivery && <p className="text-sm text-muted-foreground">
      Campaign {delivery.levels.campaign.configured_status || 'unknown'} · Ad set {delivery.levels.adset.configured_status || 'unknown'}
    </p>}
    {error && <p role="alert">{error}</p>}
    <div className="workflow-actions">
      {ad.remote.ad && <Button variant="outline" type="button" disabled={busy} onClick={() => void check()}>Refresh delivery and spend</Button>}
      {enable.data?.enabled && ad.status === 'PAUSED' && <Button type="button" variant="outline"
        disabled={busy} onClick={() => {setReviewedHash(ad.activation_hash); setApproved(false); setActivationId(crypto.randomUUID());}}>Review activation</Button>}
      {canPause && <Button variant="outline" type="button" disabled={busy} onClick={() => void check(true)}>Pause ad</Button>}
      {(ad.remote.campaign || ad.status === 'REVIEW_REQUIRED') && <a className="text-link" target="_blank" rel="noreferrer"
        href={`https://adsmanager.facebook.com/adsmanager/manage/campaigns?act=${encodeURIComponent(id)}`}>Open Meta Ads Manager</a>}
    </div>
    {review && <section className="grid gap-3 rounded-lg border p-4" aria-label="Authorize ad delivery">
      <h4 className="font-semibold">Authorize ad delivery</h4>
      <p className="text-sm text-muted-foreground">Meta can begin paid delivery after activation. Your lifetime budget is {formatMoney(budget, configuration.currency)} {configuration.currency}.</p>
      <ReelsPreview playUrl={`${mediaBase}/video`} posterUrl={`${mediaBase}/preview`} identity={identity}
        primaryText={configuration.primary_text} headline={configuration.headline}
        cta={configuration.cta ? ctaLabels[configuration.cta] : undefined} />
      <BudgetSummary amount={budget} currency={configuration.currency} start={configuration.start_at} end={configuration.end_at} />
      <ReviewDetails items={[
        ['Advertising account', account ? `${account.name} (${account.id})` : configuration.ad_account_id],
        ['Facebook Page', page ? `${page.name} (${page.id})` : configuration.page_id],
        ['Instagram identity', instagram ?? '—'],
        ['Ad account timezone', account?.timezone ?? 'Unavailable'],
        ['Objective', objectives[configuration.objective]],
        ['Audience', `${configuration.countries.join(', ')} · Ages ${configuration.age_min}–${configuration.age_max}`],
        ['Placements', configuration.placements.map(placementLabel).join(', ')],
        ['Schedule', `${displayDate(configuration.start_at, zone)} to ${displayDate(configuration.end_at, zone)} (${zone})`],
        ['Primary text', configuration.primary_text],
        ...(configuration.destination ? [['Headline', configuration.headline], ['CTA', ctaLabels[configuration.cta ?? '']], ['Website URL', configuration.destination]] as [string, string][] : []),
        ['Meta Special Ad Categories', 'None'],
      ]} />
      <label><input type="checkbox" checked={approved} onChange={event => setApproved(event.target.checked)} /> I authorize Meta to deliver this exact ad within the listed dates and the {formatMoney(budget, configuration.currency)} {configuration.currency} lifetime budget.</label>
      <div className="workflow-actions">
        <Button type="button" variant="outline" disabled={busy} onClick={() => setReviewedHash(undefined)}>Cancel</Button>
        <Button type="button" disabled={busy || !approved} onClick={() => void activate()}>Authorize activation</Button>
      </div>
    </section>}
  </li>;
}

function AdThumbnail({path}: {path: string}) {
  const [failed, setFailed] = useState(false);
  return <div className="flex aspect-[9/16] w-14 shrink-0 items-center justify-center overflow-hidden rounded-md bg-muted">
    {failed ? <Film className="size-5 text-muted-foreground" aria-hidden="true" /> :
      <img alt="" loading="lazy" className="size-full object-cover" src={privateMediaUrl(path)} onError={() => setFailed(true)} />}
  </div>;
}
