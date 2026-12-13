'use client';

import {useEffect, useState, type FormEvent} from 'react';
import {useQuery, useQueryClient} from '@tanstack/react-query';
import {Dialog} from 'radix-ui';
import {gatewayFetch, privateMediaUrl} from '@/api/client';
import {socialAccounts} from '@/api/generated/workspace';
import {Button} from '@/components/ui/button';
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
    ad_account_id: string; primary_text: string; currency: string; budget_minor: number; objective: Objective;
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
  'Budget and duration', 'Copy and preview', 'Review and authorization'];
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
const cents = (currency: string) => new Intl.NumberFormat('en', {style: 'currency', currency})
  .resolvedOptions().maximumFractionDigits ?? 2;
const money = (amount: number, currency: string) => new Intl.NumberFormat(undefined, {
  style: 'currency', currency,
}).format(amount / 10 ** cents(currency));

export function LaunchAd({brandId, renderId, playUrl}: {brandId: string; renderId: string; playUrl: string}) {
  const eligibility = useQuery({
    queryKey: ['adEligibility', brandId, renderId], retry: false,
    queryFn: ({signal}) => gatewayFetch<Eligibility>(`${prefix(brandId)}/eligibility/${renderId}`, {signal}),
  });
  const [open, setOpen] = useState(false);
  if (!eligibility.data?.ready) return null;
  return <Dialog.Root open={open} onOpenChange={setOpen}>
    <Dialog.Trigger asChild><Button type="button" variant="outline">Launch ad</Button></Dialog.Trigger>
    {open && <AdWizard brandId={brandId} renderId={renderId} playUrl={playUrl} objectivesEnabled={eligibility.data.objectives}
      onClose={() => setOpen(false)} />}
  </Dialog.Root>;
}

function AdWizard({brandId, renderId, playUrl, objectivesEnabled, onClose}: {
  brandId: string; renderId: string; playUrl: string; objectivesEnabled: Objective[]; onClose: () => void;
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
    if (step < steps.length - 1) {
      setStep(step + 1);
      return;
    }
    if (!approved || !standardCategory || !account || !page || !assets.data?.can_manage
        || (form.instagram && !page.instagram_id)) return;
    const multiplier = 10 ** cents(account.currency);
    const fraction = form.budget.split('.')[1] ?? '';
    const budget = Math.round(Number(form.budget) * multiplier);
    if (!Number.isSafeInteger(budget) || budget < 1 || fraction.length > cents(account.currency)) {
      setError('Enter the lifetime budget in the account currency and its supported precision.');
      return;
    }
    const placements = [
      ...(form.facebook ? ['FACEBOOK_REELS'] : []),
      ...(form.instagram ? ['INSTAGRAM_REELS'] : []),
    ];
    setBusy(true);
    try {
      const saved = await gatewayFetch<Ad>(prefix(brandId), {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          render_id: renderId, connection_id: form.connection, ad_account_id: account.id, page_id: page.id,
          instagram_id: form.instagram ? page.instagram_id : null, objective: form.objective,
          countries: form.countries.trim().toUpperCase().split(/[\s,]+/), age_min: Number(form.min),
          age_max: Number(form.max), placements, budget_minor: budget, currency: account.currency,
          start_at: scheduledInstant(form.starts, browserZone), end_at: scheduledInstant(form.ends, browserZone),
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
      <Dialog.Title className="text-2xl font-semibold">{result ? 'Paused preparation requested' : 'Launch ad'}</Dialog.Title>
      <Dialog.Description>{result ? 'See progress in Videos → Advertisements.' : `Step ${step + 1} of ${steps.length} · ${steps[step]}`}</Dialog.Description>
      {result ? <Button onClick={onClose}>Done</Button> : <form className="grid gap-4" onSubmit={event => void advance(event)}>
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
        {step === 1 && <label>Campaign objective
          <select className={inputClass} required value={form.objective} onChange={event => change('objective', event.target.value)}>
            <option value="">Select an objective</option>
            {objectivesEnabled.map(item => <option key={item} value={item}>{objectives[item]}</option>)}
          </select>
        </label>}
        {step === 2 && <>
          <label>Countries (two-letter codes)<input className={inputClass} required placeholder="US, CA" value={form.countries} onChange={event => change('countries', event.target.value)} /></label>
          <div className="grid grid-cols-2 gap-4">{(['min', 'max'] as const).map(key =>
            <label key={key}>{key === 'min' ? 'Minimum age' : 'Maximum age'}<input className={inputClass} type="number" min="18" max="65" required
              value={form[key]} onChange={event => change(key, event.target.value)} /></label>)}</div>
          <fieldset className="grid gap-2"><legend>Placements</legend>
            <label><input type="checkbox" checked={form.facebook} onChange={event => change('facebook', event.target.checked)} /> Facebook Reels</label>
            <label><input type="checkbox" disabled={!page?.instagram_id} checked={form.instagram} onChange={event => change('instagram', event.target.checked)} />
              {' '}Instagram Reels {page?.instagram_username ? `(@${page.instagram_username})` : '(requires Page-linked Instagram identity)'}</label>
          </fieldset>
        </>}
        {step === 3 && <>
          <label>Lifetime budget ({account?.currency})<input className={inputClass} required inputMode="decimal" pattern="[0-9]+(\.[0-9]+)?"
            value={form.budget} onChange={event => change('budget', event.target.value)} /></label>
          <p className="text-sm text-muted-foreground">Times shown in {browserZone}. Ad account timezone {account?.timezone}.</p>
          <label>Start time<input className={inputClass} required type="datetime-local" value={form.starts} onChange={event => change('starts', event.target.value)} /></label>
          <label>End time<input className={inputClass} required type="datetime-local" value={form.ends} onChange={event => change('ends', event.target.value)} /></label>
        </>}
        {step >= 4 && <video className="mx-auto max-h-52 rounded-lg bg-black" controls playsInline preload="metadata"
          src={privateMediaUrl(playUrl)} aria-label="Exact advertisement video" />}
        {step === 4 && <>
          <label>Primary text<textarea className={inputClass} required maxLength={500} value={form.text} onChange={event => change('text', event.target.value)} /></label>
          {isTraffic && <>
            <label>Headline<input className={inputClass} maxLength={100} value={form.headline} onChange={event => change('headline', event.target.value)} /></label>
            <label>Call to action<select className={inputClass} value={form.cta} onChange={event => change('cta', event.target.value)}>
              <option value="LEARN_MORE">Learn more</option><option value="SHOP_NOW">Shop now</option><option value="SIGN_UP">Sign up</option>
            </select></label>
            <label>Website URL<input className={inputClass} required type="url" value={form.url} onChange={event => change('url', event.target.value)} /></label>
          </>}
        </>}
        {step === 5 && <>
          <dl className="grid gap-2 rounded-lg border p-4 text-sm">
            <div><dt className="font-semibold">Account and identity</dt><dd>{account?.name} · {page?.name}{form.instagram ? ` · @${page?.instagram_username}` : ''}</dd></div>
            <div><dt className="font-semibold">Objective and audience</dt><dd>{objectives[form.objective as Objective]} · {form.countries} · ages {form.min}–{form.max}</dd></div>
            <div><dt className="font-semibold">Placements</dt><dd>{[form.facebook && 'Facebook Reels', form.instagram && 'Instagram Reels'].filter(Boolean).join(', ')}</dd></div>
            <div><dt className="font-semibold">Lifetime budget and duration</dt><dd>{form.budget} {account?.currency} · {form.starts.replace('T', ' ')} to {form.ends.replace('T', ' ')} ({browserZone})</dd></div>
            <div><dt className="font-semibold">Advertisement copy</dt><dd className="break-words">{form.text}{isTraffic && <><br />{form.headline} · {form.cta.replaceAll('_', ' ')} · {form.url}</>}</dd></div>
          </dl>
          <label><input type="checkbox" checked={standardCategory} onChange={event => setStandardCategory(event.target.checked)} /> This ad is outside Meta’s Special Ad Categories.</label>
          <label><input type="checkbox" checked={approved} onChange={event => setApproved(event.target.checked)} /> I authorize creating this exact configuration in Meta as a paused ad.</label>
        </>}
        {error && <p role="alert" className="text-destructive">{error}</p>}
        <div className="workflow-actions">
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
  const enable = useQuery({
    queryKey: ['adDeliveryAccess', brandId], retry: false,
    queryFn: ({signal}) => gatewayFetch<{enabled: boolean}>(`${prefix(brandId)}/delivery-access`, {signal}),
  });
  const [delivery, setDelivery] = useState<Delivery>();
  const [review, setReview] = useState(false);
  const [approved, setApproved] = useState(false);
  const [activationId, setActivationId] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const path = `${prefix(brandId)}/${ad.id}`;
  const id = ad.configuration.ad_account_id.replace(/^act_/, '');
  async function check(pause = false) {
    setBusy(true);
    setError('');
    try {
      if (pause) await gatewayFetch(`${path}/pause`, {method: 'POST'});
      setDelivery(await gatewayFetch<Delivery>(`${path}/delivery`));
      if (pause) void query.invalidateQueries({queryKey: ['metaAds', brandId]});
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Meta delivery state is unavailable.');
    } finally {
      setBusy(false);
    }
  }
  async function activate() {
    setBusy(true);
    setError('');
    try {
      await gatewayFetch(`${path}/activate`, {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({request_id: activationId, activation_hash: ad.activation_hash, approved}),
      });
      setReview(false);
      void query.invalidateQueries({queryKey: ['metaAds', brandId]});
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Could not confirm the activation request.');
    } finally {
      setBusy(false);
    }
  }
  const configuration = ad.configuration;
  return <li className="grid gap-3 rounded-xl border bg-card p-5">
    <h3 className="font-semibold">{ad.configuration.primary_text}</h3>
    <p>{ad.status.replaceAll('_', ' ')} · {money(ad.configuration.budget_minor, ad.configuration.currency)} lifetime</p>
    {ad.status === 'DELIVERY_REVIEW_REQUIRED' && <p role="alert">Activation is unconfirmed. Check Meta Ads Manager for delivery and spend. Pause the campaign if needed.</p>}
    {ad.error_code && <p role="status">Check the saved setup and Meta Ads Manager ({ad.error_code}).</p>}
    {delivery && <p>{delivery.effective_status.replaceAll('_', ' ')} · {delivery.spend !== null ? `${delivery.spend} ${delivery.currency} spent` : 'Spend unavailable'}</p>}
    {delivery && <p className="text-sm text-muted-foreground">
      Campaign {delivery.levels.campaign.configured_status || 'unknown'} · Ad set {delivery.levels.adset.configured_status || 'unknown'}
    </p>}
    {error && <p role="alert">{error}</p>}
    <div className="workflow-actions">
      {ad.remote.ad && <Button variant="outline" type="button" disabled={busy} onClick={() => void check()}>Check delivery</Button>}
      {enable.data?.enabled && ad.status === 'PAUSED' && <Button type="button" variant="outline"
        onClick={() => {setReview(true); setApproved(false); setActivationId(crypto.randomUUID());}}>Review activation</Button>}
      {ad.remote.ad && (delivery?.configured_status === 'ACTIVE' || ['ACTIVE', 'ACTIVATION_QUEUED', 'ACTIVATING', 'DELIVERY_REVIEW_REQUIRED'].includes(ad.status)) && <Button variant="outline" type="button" disabled={busy} onClick={() => void check(true)}>Pause ad</Button>}
      {(ad.remote.campaign || ad.status === 'REVIEW_REQUIRED') && <a className="text-link" target="_blank" rel="noreferrer"
        href={`https://adsmanager.facebook.com/adsmanager/manage/campaigns?act=${encodeURIComponent(id)}`}>Open Meta Ads Manager</a>}
    </div>
    {review && ad.status === 'PAUSED' && <section className="grid gap-2 rounded-lg border p-4" aria-label="Authorize ad delivery">
      <h4 className="font-semibold">Authorize ad delivery</h4>
      <a className="text-link" href={`/workspace/${brandId}/videos/${configuration.render_id}`}>Review exact video</a>
      <p>Account {configuration.ad_account_id} · Page {configuration.page_id}{configuration.instagram_id ? ` · Instagram ${configuration.instagram_id}` : ''}</p>
      <p>{objectives[configuration.objective]} · {configuration.countries.join(', ')} · ages {configuration.age_min}–{configuration.age_max}</p>
      <p>{configuration.placements.map(x => x === 'FACEBOOK_REELS' ? 'Facebook Reels' : 'Instagram Reels').join(', ')}</p>
      <p>{new Date(configuration.start_at).toLocaleString()} to {new Date(configuration.end_at).toLocaleString()} ({Intl.DateTimeFormat().resolvedOptions().timeZone})</p>
      {configuration.destination && <p className="break-all">{configuration.headline} · {configuration.cta?.replaceAll('_', ' ')} · {configuration.destination}</p>}
      <label><input type="checkbox" checked={approved} onChange={event => setApproved(event.target.checked)} /> I authorize Meta to deliver this exact ad within its listed lifetime budget and dates.</label>
      <div className="workflow-actions">
        <Button type="button" variant="outline" disabled={busy} onClick={() => setReview(false)}>Cancel</Button>
        <Button type="button" disabled={busy || !approved} onClick={() => void activate()}>Authorize activation</Button>
      </div>
    </section>}
  </li>;
}
