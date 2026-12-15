'use client';

import {useEffect, useState} from 'react';
import {Button} from '@/components/ui/button';
import {Card, CardContent, CardHeader, CardTitle} from '@/components/ui/card';
import {WorkspaceApiError} from '@/api/client';
import {useAdAccess} from './ads';
import {
  disconnectSocialAccount, refreshSocialAccount, selectSocialAccount,
  socialAccounts, startSocialLogin, type AccountView, type SocialState,
} from '@/api/generated/workspace';

const adLabels = {
  NOT_GRANTED: 'Ad access not granted',
  NOT_SHARED: 'No ad account shared',
  DISCOVERED: 'Shared ad accounts',
  UNAVAILABLE: 'Ad accounts unavailable',
};

function date(value: string) {
  const parsed = new Date(value);
  return Number.isFinite(parsed.getTime()) ? parsed.toLocaleString(undefined,
    {dateStyle: 'medium', timeStyle: 'short'}) : '';
}

function Profile({account, adsEnabled}: {account: AccountView; adsEnabled: boolean}) {
  const connected = account.status === 'CONNECTED';
  return <>
    <div className="flex flex-wrap items-center gap-3">
      <h3 className="break-all font-semibold">@{account.username}</h3>
      <span className="rounded-md bg-accent px-2 py-1 text-xs font-medium">
        {connected ? 'Connected' : 'Reconnect required'}
      </span>
    </div>
    <p className="text-sm text-muted-foreground">{account.name} · Last synced {date(account.synced_at)}</p>
    {!connected && <p role="status">Instagram access ended. Reconnect to refresh this saved profile.</p>}
    {connected && <>
      {adsEnabled && <p className="text-sm">Meta Ads (optional) · {adLabels[account.ad_status]}</p>}
      {adsEnabled && account.ad_accounts.map(ad => <p key={ad.id} className="text-sm">
        {ad.name || ad.id} · {ad.currency} · {ad.active ? 'Active account' : 'Unavailable'}
      </p>)}
      <details className="text-sm text-muted-foreground">
        <summary className="cursor-pointer">Account access</summary>
        <p className="mt-2 break-words">{account.scopes?.join(', ') || 'Permission details unavailable'}</p>
        {account.expires_at && <p>Access expires {date(account.expires_at)}</p>}
        <p>Adjacent can read this profile.</p>
      </details>
    </>}
  </>;
}

function Posts({posts}: {posts: AccountView['posts']}) {
  return <div className="grid gap-2">
    <h4 className="font-medium">Recent Instagram posts</h4>
    {!posts ? <p className="text-sm">Posts unavailable. Refresh or check Instagram access.</p>
      : !posts.length ? <p className="text-sm text-muted-foreground">No recent posts yet.</p>
      : <ul className="divide-y">{posts.map(post => <li key={post.id}
        className="flex flex-wrap items-baseline justify-between gap-2 py-3 text-sm">
        <div className="min-w-0 flex-1 basis-56">
          <p className="text-xs text-muted-foreground">{post.kind === 'REELS' ? 'Reel' : 'Post'} · {date(post.timestamp)}</p>
          <p className="mt-1 line-clamp-2 break-words">{post.caption || 'No caption'}</p>
        </div>
        {post.permalink && <a href={post.permalink} className="text-link" target="_blank"
          rel="noopener noreferrer">View on Instagram</a>}
      </li>)}</ul>}
  </div>;
}

export function ConnectedAccounts({brandId, name}: {brandId: string; name: string}) {
  const adsEnabled = useAdAccess(brandId).data?.preparation_enabled === true;
  const [data, setData] = useState<SocialState>();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState('');
  const [reload, setReload] = useState(0);
  const [setup, setSetup] = useState(false);
  useEffect(() => {
    const abort = new AbortController();
    socialAccounts(brandId, {signal: abort.signal}).then(result => {
      if (!abort.signal.aborted) { setData(result); setSetup(false); }
    }).catch(e => {
      if (abort.signal.aborted) return;
      if (e instanceof WorkspaceApiError && ['SOCIAL_SETUP_REQUIRED', 'BRAND_UNAVAILABLE'].includes(e.code ?? '')) {
        setData(undefined);
        setSetup(true);
      } else setError(e.message);
    });
    return () => abort.abort();
  }, [brandId, reload]);

  async function run(action: () => Promise<SocialState | void>) {
    setBusy(true);
    setError('');
    try {
      const next = await action();
      if (next) setData(next);
      setConfirm('');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Unable to update this account.');
      setReload(n => n + 1);
    } finally { setBusy(false); }
  }

  function connect(id?: string) {
    void run(async () => {
      const {url} = await startSocialLogin(brandId, {reconnect_id: id});
      const destination = new URL(url);
      if (destination.origin !== 'https://www.facebook.com' || destination.pathname !== '/dialog/oauth') {
        throw new Error('Unexpected login destination.');
      }
      window.location.assign(url);
    });
  }

  function choose(choice: string | null) {
    const attempt_id = data?.attempt_id;
    if (attempt_id) void run(() => selectSocialAccount(brandId, {attempt_id, choice}));
  }

  return <Card className="workspace-card min-w-0 md:col-span-2">
    <CardHeader><CardTitle><h2>Connected accounts</h2></CardTitle>
      <p className="break-words text-sm text-muted-foreground">{name} · Instagram is optional. You can create videos without connecting an account.</p>
    </CardHeader>
    <CardContent className="grid min-w-0 gap-5" aria-busy={busy}>
      {error && <div role="alert">{error} <button className="text-link" onClick={() => {
        setError(''); setReload(n => n + 1);
      }}>Reload accounts</button></div>}
      {busy && <p role="status">Updating Instagram access…</p>}
      {setup || data?.ready === false ? <p>Instagram setup is incomplete for this brand. Check the workspace configuration.</p>
        : !data && !error && <p role="status">Checking connected accounts…</p>}
      {data?.ready && (data.attempt_id ? <div className="grid gap-3">
        <h3 className="font-medium">Choose an Instagram account for {name}</h3>
        <p className="text-sm text-muted-foreground">Only the account you select will be linked to this brand.</p>
        <div className="workflow-actions">
          {data.choices.map(item => <Button key={item.key} disabled={busy}
            onClick={() => choose(item.key)}>Use @{item.username}</Button>)}
          <Button variant="outline" disabled={busy} onClick={() => choose(null)}>Cancel</Button>
        </div>
      </div> : !data.connections.length && <div className="grid justify-items-start gap-3">
        <h3 className="font-medium">Instagram</h3>
        <p className="text-sm text-muted-foreground">Connect a Business or Creator account to see recent posts. No Facebook Page or ad account required.</p>
        <Button disabled={busy} onClick={() => connect()}>Connect Instagram</Button>
      </div>)}
      {data?.connections.map(account => <section key={account.id} className="grid min-w-0 gap-3 border-t pt-4">
        <Profile account={account} adsEnabled={adsEnabled} />
        {confirm === account.id ? <>
          <p>Disconnect @{account.username} from {name}? This removes its saved access and posts here. Your Instagram posts stay online. Manage the broader grant in Meta settings.</p>
          <div className="workflow-actions">
            <Button variant="destructive" disabled={busy} onClick={() => void run(() =>
              disconnectSocialAccount(brandId, account.id, {body: '{}', headers: {'Content-Type':'application/json'}}))}>Confirm disconnect</Button>
            <Button variant="outline" disabled={busy} onClick={() => setConfirm('')}>Cancel</Button>
          </div>
        </> : <div className="workflow-actions">
          {account.status === 'CONNECTED' && <Button disabled={busy || !data.ready}
            onClick={() => void run(() => refreshSocialAccount(brandId, account.id,
              {body: '{}', headers: {'Content-Type':'application/json'}}))}>Refresh</Button>}
          <Button variant="outline" disabled={busy || !data.ready || !!data.attempt_id} onClick={() => connect(account.id)}>Reconnect</Button>
          <Button variant="outline" disabled={busy} onClick={() => setConfirm(account.id)}>Disconnect</Button>
        </div>}
        {account.status === 'CONNECTED' && <Posts posts={account.posts} />}
      </section>)}
      {data?.ready && !!data.connections.length && !data.attempt_id &&
        <div><Button variant="outline" disabled={busy} onClick={() => connect()}>Connect another account</Button></div>}
    </CardContent>
  </Card>;
}
