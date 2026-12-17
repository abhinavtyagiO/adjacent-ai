'use client';

import { useState, useRef, type FormEvent } from 'react';
import { useQuery } from '@tanstack/react-query';
import { gatewayFetch } from '@/api/client';
import { searchActivities } from './activity-search';
import { Panel } from '@/components/shared/workflow';
import { Button } from '@/components/ui/button';

type Moment = {
  activity: string;
  expression: string;
  environment: string;
  feature: string;
  caption_y: number;
};
type Item = {
  asset_id: string;
  kind: string;
  available: number;
  moment: Moment;
  name: string;
  creator: string;
  recommended?: boolean;
  preview: boolean;
  portrait?: string;
  adapt_enabled: boolean;
  hooks: Record<string, Record<string, { pattern: string; category: string; method: string }>>;
};
const formats = [
  [
    'silent',
    'Silent UGC',
    'A reaction with an optional product walkthrough.',
    'Awareness · 5–12s',
    'SILENT_UGC',
  ],
  [
    'reaction',
    'Reaction',
    'Pair a visible reaction with a relatable setup.',
    'Engagement · 5–15s',
    'FULL_FRAME_REACTION',
  ],
  [
    'keyed',
    'Cutout reaction',
    'Layer a keyed creator over a second clip.',
    'Engagement · 5–15s',
    'KEYED_REACTION',
  ],
  [
    'text',
    'Text over video',
    'Open with a short line over moving footage.',
    'Awareness · 4–12s',
    'TEXT_OVER_BACKGROUND',
  ],
] as const;
type Recipe = {
  hook: string;
  seconds: number;
  footage: string;
  demo?: string;
  music?: string;
  commercial: boolean;
  revision: number;
};
type Props = {
  run?: string;
  brand: string;
  revision: number;
  campaign?: string;
  fixed?: number;
  busy: boolean;
  existing: (format: Exclude<(typeof formats)[number][4], 'SILENT_UGC'>) => void;
  done: (id: string) => void;
};

export function SilentStudio(props: Props) {
  const base = '/v1/brands/' + props.brand + '/ugc';
  const [open, setOpen] = useState(false);
  const [commercial, setCommercial] = useState(false);
  const query = '?commercial=' + commercial + (props.campaign ? '&campaign=' + props.campaign : '');
  const library = useQuery({
    queryKey: ['silent', base, query],
    queryFn: () => gatewayFetch<Item[]>(base + query),
    retry: false,
  });
  const previous = useQuery({
    queryKey: ['silent-drafts', base, props.run],
    queryFn: () => gatewayFetch<Recipe[]>(base + '/drafts/' + props.run),
    enabled: !!props.run,
    retry: false,
  });
  const rows = library.data ?? [];
  const clips = rows.filter((x) => x.kind === 'footage' && Object.keys(x.hooks).length && x.preview);
  const [parent, setParent] = useState<string>();
  const [selected, select] = useState('');
  const [filter, setFilter] = useState('');
  const [demo, setDemo] = useState('');
  const [music, setMusic] = useState('');
  const [hook, edit] = useState<string>();
  const [duration, setDuration] = useState(0);
  const [count, vary] = useState(1);
  const [rotate, setRotate] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const receipt = useRef({ body: '', key: '' });
  const { activities, creators } = searchActivities(clips, filter);
  const clip = activities.find((x) => x.asset_id === selected) ?? activities[0];
  const demos = rows.filter((x) => x.kind === 'demo' && clip?.hooks[x.asset_id] && x.preview);
  const second = demos.find((x) => x.asset_id === demo) ?? (!clip?.hooks[''] ? demos[0] : undefined);
  const maximum = Math.min(60, Math.floor(((clip?.available ?? 0) + (second?.available ?? 0)) / 1000));
  const changed = !!parent && (clip?.asset_id !== selected || (second?.asset_id || '') !== demo);
  const seconds = props.fixed || duration || Math.min(second ? 8 : 6, maximum);
  const selection = {
    revision: props.revision,
    campaign: props.campaign,
    footage: clip?.asset_id,
    demo: second?.asset_id,
    seconds,
    commercial,
  };
  const scope = JSON.stringify([base, selection]);
  type Batch = { status: 'pending' | 'ready' | 'fallback'; id?: string; hooks?: string[]; reason?: string };
  const [batch, setBatch] = useState<{ scope: string; result: Batch }>();
  const current = batch?.scope === scope ? batch.result : undefined;
  const adapted = current?.status === 'ready' ? (current.hooks ?? []) : [];
  const windowSeconds = Math.min(Math.floor((clip?.available ?? 0) / 1000), seconds - 1);
  const fits = (line: string) =>
    Math.max(1.4, Array.from(line).length / 21, line.trim().split(/\s+/).length / 3.2) <= windowSeconds;
  const hooks = Object.keys(clip?.hooks[second?.asset_id ?? ''] ?? {}).filter(fits);
  const copy = hook ?? hooks[0] ?? '';
  const variations = Array.from(new Set([copy, ...adapted, ...hooks])).filter(Boolean);
  // Preserve the key if the network loses the response after a billable dispatch.
  const attempt = useRef(new Map<string, string>());
  async function adapt() {
    const key = attempt.current.get(scope) ?? crypto.randomUUID();
    attempt.current.set(scope, key);
    setBatch({ scope, result: { status: 'pending' } });
    try {
      let result = await gatewayFetch<Batch>(base + '/hooks', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...selection, key, allow_inference: true }),
      });
      for (let i = 0; result.status === 'pending' && i < 150; i++) {
        await new Promise((resolve) => setTimeout(resolve, 1000));
        result = await gatewayFetch<Batch>(base + '/hooks/' + result.id);
      }
      if (result.status !== 'pending') attempt.current.delete(scope);
      setBatch({
        scope,
        result: result.status === 'pending' ? { status: 'fallback', reason: 'Still processing' } : result,
      });
    } catch {
      setBatch({ scope, result: { status: 'fallback', reason: 'Request unavailable' } });
    }
  }
  const media = (id: string) => '/api/backend' + base + '/media/' + id + query;
  function choose(row: Item) {
    select(row.asset_id);
    vary(1);
    setDuration(0);
    setError('');
    if (!row.hooks[demo]) setDemo('');
  }
  async function action(fn: () => Promise<void>) {
    setPending(true);
    setError('');
    try {
      await fn();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setPending(false);
    }
  }
  function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const params = new URLSearchParams({ owned: 'true', commercial: String(commercial) });
    for (const key of ['feature', 'activity', 'problem', 'benefit']) params.set(key, String(data.get(key)));
    void action(async () => {
      const result = await gatewayFetch<{ id: string }>(base + '/demo?' + params, {
        method: 'POST',
        headers: { 'Content-Type': 'application/octet-stream' },
        body: data.get('file') as File,
      });
      const updated = await library.refetch();
      const matches = searchActivities(
        (updated.data ?? []).filter((row) => row.preview && row.hooks?.[result.id]),
        filter,
      ).activities;
      const match = matches.find((x) => x.asset_id === clip?.asset_id) ?? matches[0];
      if (match) {
        choose(match);
        setDemo(result.id);
      } else setError('Recording saved. No approved activity matches its feature yet.');
    });
  }
  function render() {
    void action(async () => {
      const draft = {
        parent,
        revision: props.revision,
        campaign: props.campaign,
        footage: clip.asset_id,
        demo: second?.asset_id,
        hook: copy,
        hook_run: adapted.length ? current?.id : undefined,
        seconds,
        music: music || null,
        variations: Math.min(count, variations.length),
        rotate,
        approved: true,
        commercial,
      };
      const body = JSON.stringify(draft);
      if (receipt.current.body !== body) receipt.current = { body, key: crypto.randomUUID() };
      const result = await gatewayFetch<{ id: string }>(base, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...draft, key: receipt.current.key }),
      });
      setOpen(false);
      props.done(result.id);
    });
  }
  return (
    <Panel title={open ? 'Silent UGC' : 'Choose a video format'}>
      {!open &&
        previous.data?.map((recipe, i) => (
          <Button
            key={i}
            variant="outline"
            onClick={() => {
              setParent(props.run);
              setFilter('');
              setOpen(true);
              setCommercial(recipe.commercial);
              select(recipe.footage);
              edit(recipe.hook);
              setDemo(recipe.demo || '');
              setDuration(recipe.seconds);
              setMusic(recipe.music || '');
              vary(1);
              setError('');
            }}
          >
            Edit scenes · v{recipe.revision} · {recipe.hook.slice(0, 34)}
          </Button>
        ))}
      {!open && !clips.length && library.isSuccess && (
        <button className="text-link" onClick={() => setOpen(true)}>
          Add a product recording
        </button>
      )}
      {!open ? (
        <div className="ugc-formats">
          {formats.map(([id, title, detail, use, format]) => (
            <article key={id}>
              <video
                aria-label={title + ' example'}
                src={'/formats/' + id + '.mp4'}
                muted
                loop
                controls
                playsInline
                onMouseEnter={(e) => void e.currentTarget.play().catch(() => {})}
                onMouseLeave={(e) => e.currentTarget.pause()}
              />
              <div>
                <strong>{title}</strong>
                <p>{detail}</p>
                <small>{use}</small>
                <small>
                  {id === 'silent'
                    ? clips.length
                      ? clips[0].recommended
                        ? 'Recommended · No model cost'
                        : 'No model cost'
                      : 'Requires approved footage'
                    : 'Uses existing inference budget'}
                </small>
                <Button
                  variant={id === 'silent' ? 'default' : 'outline'}
                  disabled={props.busy || (id === 'silent' && !clips.length)}
                  onClick={() => {
                    if (format === 'SILENT_UGC') {
                      setFilter('');
                      setOpen(true);
                      setParent(undefined);
                      edit(undefined);
                      setDemo('');
                      setMusic('');
                      select('');
                      setDuration(0);
                      vary(1);
                    } else props.existing(format);
                  }}
                >
                  {id === 'silent' ? 'Use Silent UGC' : 'Use ' + title}
                </Button>
              </div>
            </article>
          ))}
        </div>
      ) : (
        <>
          <div className="workflow-actions">
            <Button variant="outline" onClick={() => setOpen(false)}>
              Change format
            </Button>
            <label>
              <input
                type="checkbox"
                checked={commercial}
                onChange={(e) => {
                  setCommercial(e.target.checked);
                  vary(1);
                  setMusic('');
                  edit(undefined);
                  select('');
                  setDemo('');
                }}
              />{' '}
              Commercial assets only
            </label>
          </div>
          <div className="ugc-fields ugc-search">
            <label>
              Find a creator or expression
              <input
                type="search"
                value={filter}
                placeholder="Name, expression or setting"
                onChange={(e) => {
                  const value = e.target.value;
                  setFilter(value);
                  const matches = searchActivities(clips, value).activities;
                  if (matches.length && !matches.includes(clip))
                    choose(matches.find((x) => x.asset_id === selected) ?? matches[0]);
                }}
              />
            </label>
          </div>
          {clip ? (
            <div className="ugc-edit">
              <div>
                <div className="ugc-preview">
                  <video
                    controls
                    muted
                    playsInline
                    loop
                    key={clip.asset_id}
                    aria-label="Activity preview"
                    src={media(clip.asset_id)}
                  />
                  <strong style={{ top: clip.moment.caption_y * 100 + '%' }}>{copy}</strong>
                </div>
                <small>Opening preview · 9:16 · Muted</small>
              </div>
              <div className="ugc-fields">
                <div className="ugc-people">
                  {creators.map((row) => (
                    <button
                      key={row.creator}
                      aria-pressed={clip.creator === row.creator}
                      onClick={() => choose(row.creator === clip.creator ? clip : row)}
                    >
                      {row.portrait && <img src={media(row.portrait)} alt="" />}
                      {row.name}
                      {row === clips[0] && <small>Recommended</small>}
                    </button>
                  ))}
                </div>
                <label>
                  Activity · Expression · Environment
                  <select
                    value={clip.asset_id}
                    onChange={(e) => choose(activities.find((x) => x.asset_id === e.target.value)!)}
                  >
                    {activities
                      .filter((x) => x.creator === clip.creator)
                      .map((x) => (
                        <option key={x.asset_id} value={x.asset_id}>
                          {[x.moment.activity, x.moment.expression, x.moment.environment]
                            .filter(Boolean)
                            .join(' · ')}
                        </option>
                      ))}
                  </select>
                </label>
                <label>
                  Product demonstration
                  <select
                    value={second?.asset_id ?? ''}
                    onChange={(e) => {
                      setDemo(e.target.value);
                      vary(1);
                      setDuration(0);
                    }}
                  >
                    {clip.hooks[''] && <option value="">Standalone reaction</option>}
                    {demos.map((d) => (
                      <option key={d.asset_id} value={d.asset_id}>
                        {d.moment.feature} · {d.moment.activity}
                      </option>
                    ))}
                  </select>
                </label>
                {second && (
                  <video
                    className="ugc-demo"
                    src={media(second.asset_id)}
                    controls
                    muted
                    aria-label="Recording preview"
                  />
                )}
                <label>
                  Opening hook
                  <textarea maxLength={95} value={copy} onChange={(e) => edit(e.target.value)} />
                </label>
                <div className="workflow-actions">
                  <button
                    className="text-link"
                    disabled={!hooks.length}
                    onClick={() => edit(hooks[(hooks.indexOf(copy) + 1) % hooks.length])}
                  >
                    Try another hook
                  </button>
                </div>
                <small>Local suggestions and edits use no model credits.</small>
                {clip.adapt_enabled && (
                  <>
                    <small>
                      Optional AI suggestions send brand and scene details as text. One model request may
                      incur charges.
                    </small>
                    <Button
                      variant="outline"
                      disabled={batch?.result.status === 'pending' || seconds > maximum || seconds < 3}
                      onClick={() => void adapt()}
                    >
                      {current?.status === 'pending' ? 'Writing hooks…' : 'Request AI suggestions'}
                    </Button>
                    {current?.status === 'fallback' && (
                      <p role="status">
                        AI suggestions unavailable ({current.reason}). Keep using local hooks or edit your
                        own.
                      </p>
                    )}
                    {adapted.map((line) => (
                      <button className="text-link" key={line} onClick={() => edit(line)}>
                        {line}
                      </button>
                    ))}
                  </>
                )}
                {copy && !fits(copy) && <p role="alert">Shorten the hook or give the opening more time.</p>}
                <div className="ugc-choices">
                  <label>
                    Seconds
                    <input
                      type="number"
                      min={3}
                      max={maximum}
                      value={seconds}
                      disabled={!!props.fixed}
                      onChange={(e) => setDuration(Number(e.target.value))}
                    />
                  </label>
                  <label>
                    Audio
                    <select value={music} onChange={(e) => setMusic(e.target.value)}>
                      <option value="">Silent</option>
                      {rows
                        .filter((x) => x.kind === 'music' && x.available >= seconds * 1000)
                        .map((x) => (
                          <option value={x.asset_id} key={x.asset_id}>
                            {x.moment?.activity || 'Licensed music'}
                          </option>
                        ))}
                    </select>
                  </label>
                  <label>
                    Variations
                    <select
                      value={Math.min(count, variations.length)}
                      onChange={(e) => vary(Number(e.target.value))}
                    >
                      {variations.slice(0, commercial ? 1 : 5).map((h, i) => (
                        <option key={h}>{i + 1}</option>
                      ))}
                    </select>
                  </label>
                </div>
                {count > 1 && (
                  <label>
                    <input type="checkbox" checked={rotate} onChange={(e) => setRotate(e.target.checked)} />{' '}
                    Rotate matching creators
                  </label>
                )}
                {changed && (
                  <p role="alert">A saved scene is unavailable. Select a replacement or start a new draft.</p>
                )}
                {seconds > maximum && <p>Choose longer footage for this duration.</p>}
                <Button
                  disabled={
                    changed ||
                    pending ||
                    props.busy ||
                    seconds > maximum ||
                    seconds < 3 ||
                    !copy.trim() ||
                    !fits(copy)
                  }
                  onClick={render}
                >
                  {pending ? 'Saving…' : commercial ? 'Approve commercial render' : 'Create private draft'}
                </Button>
              </div>
            </div>
          ) : (
            <p>No matching approved clips for this use.</p>
          )}
          <details>
            <summary>Add an application recording</summary>
            <form className="ugc-fields" onSubmit={upload}>
              <label>
                Recording
                <input required type="file" accept="video/mp4,video/webm" name="file" />
              </label>
              {['Feature', 'Activity', 'Problem', 'Benefit'].map((name) => (
                <label key={name}>
                  {name}
                  <input name={name.toLowerCase()} required minLength={2} maxLength={70} />
                </label>
              ))}
              <label>
                <input type="checkbox" required /> I own this recording and authorize{' '}
                {commercial ? 'commercial' : 'private draft'} use.
              </label>
              <Button disabled={pending}>Save recording</Button>
            </form>
          </details>
          {error && <p role="alert">{error}</p>}
        </>
      )}
      {library.isError && <p>Creator previews unavailable. Other formats remain available.</p>}
    </Panel>
  );
}
