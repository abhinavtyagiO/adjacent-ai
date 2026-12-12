'use client';

import Link from 'next/link';
import {useEffect, useRef, useState} from 'react';
import {finishSocialLogin} from '@/api/generated/workspace';
import {workspaceHref} from '@/features/brands/labels';
import {isUuid} from '@/lib/workflow';

// The cross-site redirect cannot carry our Strict workspace cookie. Exchange the
// opaque fragment in a same-origin POST after the document has loaded.
export default function MetaReturn() {
  const started = useRef(false);
  const [message, setMessage] = useState('');
  const [back, setBack] = useState('/workspace');
  useEffect(() => {
    if (started.current) return;
    started.current = true;
    const [brand, ticket, ...extra] = window.location.hash.slice(1).split('/');
    window.history.replaceState(null, '', '/meta-return');
    if (!isUuid(brand) || !/^[a-zA-Z0-9_-]{43}$/.test(ticket ?? '') || extra.length) {
      setMessage('This Instagram login link is invalid or expired.');
      return;
    }
    const path = workspaceHref(brand, 'settings');
    setBack(path);
    finishSocialLogin(brand, {ticket}).then(() => window.location.replace(path))
      .catch(error => setMessage(error.message || 'Could not finish Instagram login.'));
  }, []);
  return <main className="mx-auto grid max-w-lg gap-5 px-6 py-24">
    <h1 className="text-2xl font-semibold">Connect Instagram</h1>
    {message ? <><p role="alert">{message}</p><Link className="text-link" href={back}>Return to workspace</Link></>
      : <p role="status">Checking the accounts you shared…</p>}
  </main>;
}

