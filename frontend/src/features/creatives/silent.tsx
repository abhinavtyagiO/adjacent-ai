'use client';

import { SilentPreview, standard, readSeconds, type HookStyle } from './silent-preview';
import { Openings, useOpenings } from './openings';
import { useEffect, useState, useRef, type FormEvent } from 'react';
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
  start?: number;
  cta?: string;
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
  caption_y?: number;
  style?: HookStyle;
  supporting?: string;
  opening?: number;
  clip_offset: number;
  demo_offset: number;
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

const pageSize = 8;

// Ingestion trims the preview to the annotated interval. Its first frame is the
// performance start even when the original recording has a long lead-in.
function ReferenceVideo({ src }: { src: string }) {
  const video = useRef<HTMLVideoElement>(null);
  useEffect(() => {
    const node = video.current;
    if (!node) return;
    if (typeof IntersectionObserver === 'undefined') {
      node.src = src;
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          if (!node.hasAttribute('src')) node.src = src;
          observer.disconnect();
        }
      },
      { rootMargin: '120px' },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [src]);
  return <video ref={video} muted playsInline loop preload="metadata" data-src={src} />;
}

export function SilentStudio(props: Props) {
  const base = '/v1/brands/' + props.brand + '/ugc';
  const openings = useOpenings(base, props.campaign);
  const live = !!(openings.data?.people.length && openings.data.references.length);
  const [supporting, setSupporting] = useState('');
  const [length, setLength] = useState<number>();
  const [requestLength, request] = useState<number>();
  const requested = requestLength ?? openings.data?.seconds ?? 3;
  const [reference, setReference] = useState('');
  const [y, move] = useState<number>();
  const [style, formatHook] = useState<HookStyle>(standard);
  const [start, trim] = useState(0),
    [offset, seek] = useState(0);
  const [open, setOpen] = useState(false);

  const [editing, setEditing] = useState(false);
  const [person, setPerson] = useState('');
  const refs = openings.data?.references;
  const [page, setPage] = useState(0);
  const pages = Math.ceil((refs?.length ?? 0) / pageSize);
  const currentPage = Math.min(page, Math.max(0, pages - 1));
  const performance = refs?.find((r) => r.id === reference);
  function closeEditor() {
    setEditing(false);
    setError('');
    if (!live || parent) setOpen(false);
  }
  function switchCreator(id: string) {
    setPerson(id);
    select('');
    setDuration(0);
    trim(0);
    seek(0);
    setLength(undefined);
    vary(1);
    setError('');
  }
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
  const cacheKey = base + '/' + (props.campaign ?? 'private') + '/hook';
  const [hook, setHook] = useState<string>();
  const [picked, setPicked] = useState<string>();
  const [edited, setEdited] = useState(false);
  function pickHook(line: string) {
    setPicked(line);
    setEdited(false);
    edit(line);
  }
  function edit(value?: string) {
    setHook(value);
    try {
      if (value === undefined) sessionStorage.removeItem(cacheKey);
      else sessionStorage.setItem(cacheKey, value);
    } catch {}
  }
  const [duration, setDuration] = useState(0);
  const [count, vary] = useState(1);
  const [rotate, setRotate] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const receipt = useRef({ body: '', key: '' });
  const { activities, creators } = searchActivities(
    performance && !commercial
      ? clips.filter((c) =>
          openings.data?.history.some(
            (j) =>
              j.status === 'ACCEPTED' &&
              j.asset === c.asset_id &&
              j.reference === reference &&
              j.creator === person,
          ),
        )
      : clips,
    filter,
  );
  const clip = activities.find((x) => x.asset_id === selected) ?? activities[0];
  const demos = rows.filter(
    (x) => x.kind === 'demo' && (!commercial || clip?.hooks[x.asset_id]) && x.preview,
  );
  const second =
    demos.find((x) => x.asset_id === demo) ??
    (!clip?.hooks[''] ? demos.find((d) => clip?.hooks[d.asset_id]) : undefined);
  const manual = !!second && !clip?.hooks[second.asset_id];
  const available = Math.floor((clip?.available ?? 0) / 1000 - start);
  const demoTime = Math.floor((second?.available ?? 0) / 1000 - offset);
  const opening = length ?? Math.min(available, 3, props.fixed ? props.fixed - 1 : 60);
  const maximum = Math.min(60, second ? opening + demoTime : available);
  const changed = !!parent && (clip?.asset_id !== selected || (second?.asset_id || '') !== demo);
  const seconds = props.fixed || duration || maximum;
  const timingError =
    !!clip &&
    (start < 0 ||
      offset < 0 ||
      !Number.isInteger(seconds) ||
      seconds < 3 ||
      !Number.isInteger(opening) ||
      opening < 2 ||
      (start + (second ? opening : seconds)) * 1000 > clip.available + 0.1 ||
      (!!second && (seconds <= opening || (offset + seconds - opening) * 1000 > second.available + 0.1)));
  async function useClip(id: string) {
    const update = await library.refetch();
    const row = update.data?.find((x) => x.asset_id === id && x.preview && Object.keys(x.hooks).length);
    if (!row) {
      setError('This opening needs compatible footage or a different campaign duration.');
      return;
    }
    setFilter('');
    choose(row);
    setLength(Math.min(requested, Math.floor(row.available / 1000), props.fixed ? props.fixed - 1 : 60));
  }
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
  const adapted = !manual && current?.status === 'ready' ? (current.hooks ?? []) : [];
  const cta = clip?.cta || (second ? supporting.trim() : '');
  const windowSeconds = clip ? (second ? opening : seconds - (cta ? readSeconds(cta) : 0)) : requested;
  const fits = (line: string) => readSeconds(line) <= windowSeconds;
  const choices = clip?.hooks[manual ? '' : (second?.asset_id ?? '')] ?? {};
  const hooks = Object.keys(choices).filter(fits);
  const ideas = hooks.length ? hooks : (performance?.hooks ?? []).filter(fits);
  const [rotation, rotateIdeas] = useState({ scope: '', offset: 0 });
  const group = JSON.stringify([scope, reference, windowSeconds, ideas]);
  const offsetIndex = group === rotation.scope ? rotation.offset : 0;
  const visible = [...ideas.slice(offsetIndex), ...ideas.slice(0, offsetIndex)].slice(0, 5);
  const copy = hook ?? ideas[0] ?? '';
  const labels: Record<string, string> = {
    relatability: 'Relatable',
    problem: 'Problem-focused',
    frustration: 'Frustration',
    curiosity: 'Curiosity',
    identity: 'Audience',
    discovery: 'Discovery',
    humor: 'Humor',
    surprise: 'Surprise',
    regret: 'Regret',
    aspiration: 'Aspiration',
  };
  const variations = Array.from(new Set([copy, ...adapted.filter(fits), ...hooks])).filter(Boolean);
  const captionY = y ?? clip?.moment.caption_y ?? 0.22;
  const shortDemo = second && cta && readSeconds(cta) > seconds - opening;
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
      if (result.status === 'fallback') attempt.current.delete(scope);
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
    trim(0);
    seek(0);
    select(row.asset_id);
    vary(1);
    setDuration(0);
    setError('');
    setLength(undefined);
    if (commercial && !row.hooks[demo]) setDemo('');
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
    const form = event.currentTarget;
    const data = new FormData(form);
    void action(async () => {
      const result = await saveRecording(base, data, commercial);
      form.reset();
      const updated = await library.refetch();
      const matches = searchActivities(
        (updated.data ?? []).filter((row) => row.preview && row.hooks?.[result.id]),
        filter,
      ).activities;
      const match = matches.find((x) => x.asset_id === clip?.asset_id) ?? matches[0];
      if (match) {
        choose(match);
        setDemo(result.id);
      } else if (!commercial && clip) {
        choose(clip);
        setDemo(result.id);
      } else setError('Recording saved. Choose an eligible reaction to pair it with.');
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
        supporting: second && supporting.trim() ? supporting : undefined,
        hook: copy.trim(),
        choice: {
          presented: [...new Set([...visible, ...adapted, ...(picked ? [picked] : [])])].slice(0, 12),
          selected: picked,
          edited,
        },
        caption_y: captionY,
        style,
        manual_demo: manual,
        opening: second ? opening : undefined,
        clip_offset: Math.round(start * 1000),
        demo_offset: second ? Math.round(offset * 1000) : 0,
        hook_run: !manual && adapted.length ? current?.id : undefined,
        seconds,
        music: music || null,
        variations: manual ? 1 : Math.min(count, variations.length),
        rotate: !manual && rotate,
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
      {!open && !!previous.data?.length && (
        <details>
          <summary>Edit previous draft</summary>
          {previous.data?.map((recipe, i) => (
            <Button
              key={i}
              variant="outline"
              onClick={() => {
                setParent(props.run);
                setFilter('');
                setOpen(true);
                setReference('');
                switchCreator('');
                setFilter('');
                setCommercial(false);
                setDemo('');
                setMusic('');
                setEditing(true);
                setCommercial(recipe.commercial);
                select(recipe.footage);
                setPicked(undefined);
                setEdited(false);
                edit(recipe.hook);
                move(recipe.caption_y);
                formatHook(recipe.style ?? standard);
                setDemo(recipe.demo || '');
                setSupporting(recipe.supporting ?? '');
                setLength(recipe.opening);
                trim(recipe.clip_offset / 1000);
                seek(recipe.demo_offset / 1000);
                setDuration(recipe.seconds);
                setMusic(recipe.music || '');
                vary(1);
                setError('');
              }}
            >
              Edit scenes · v{recipe.revision} · {recipe.hook.slice(0, 34)}
            </Button>
          ))}
        </details>
      )}
      {!open && !clips.length && !live && library.isSuccess && (
        <button
          className="text-link"
          onClick={() => {
            setOpen(true);
            setEditing(true);
            setReference('');
          }}
        >
          Add a product recording
        </button>
      )}
      {!open ? (
        <div className="ugc-formats">
          {formats.map(([id, title, detail, use, format]) => (
            <article
              key={id}
              className={id === 'silent' ? 'ugc-silent' : undefined}
              onMouseEnter={(e) =>
                void e.currentTarget
                  .querySelector('video')
                  ?.play()
                  ?.catch(() => {})
              }
              onMouseLeave={(e) => e.currentTarget.querySelector('video')?.pause()}
            >
              <video aria-label={title + ' example'} src={'/formats/' + id + '.mp4'} muted loop playsInline />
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
                      : live
                        ? 'Generate an opening · price before confirmation'
                        : 'Requires approved footage'
                    : 'Uses existing inference budget'}
                </small>
                <Button
                  variant={id === 'silent' ? 'default' : 'outline'}
                  disabled={
                    props.busy ||
                    (id === 'silent' && !clips.length && !live && !openings.data?.history.length)
                  }
                  onClick={() => {
                    if (format === 'SILENT_UGC') {
                      setFilter('');
                      setOpen(true);
                      setEditing(!live);
                      setReference('');
                      setCommercial(false);
                      setSupporting('');
                      trim(0);
                      seek(0);
                      setLength(undefined);
                      setParent(undefined);
                      move(undefined);
                      formatHook(standard);
                      try {
                        setPicked(undefined);
                        setEdited(false);
                        setHook(sessionStorage.getItem(cacheKey) ?? undefined);
                      } catch {
                        setHook(undefined);
                      }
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
            <button className="text-link" onClick={() => setOpen(false)}>
              ← Formats
            </button>
            {live && <h3>Choose a reaction</h3>}
          </div>
          <div className="ugc-formats">
            {live &&
              refs?.slice(currentPage * pageSize, (currentPage + 1) * pageSize).map((r) => (
                <button
                  className="ugc-reference"
                  key={r.id}
                  onMouseEnter={(e) => {
                    const video = e.currentTarget.querySelector('video');
                    if (!video) return;
                    if (!video.hasAttribute('src')) video.src = video.dataset.src!;
                    void video.play()?.catch(() => {});
                  }}
                  onMouseLeave={(e) => {
                    const v = e.currentTarget.querySelector('video');
                    if (v) {
                      v.pause();
                      v.currentTime = 0;
                    }
                  }}
                  onClick={(e) => {
                    const v = e.currentTarget.querySelector('video');
                    if (v?.readyState) v.pause();
                    const saved = openings.data?.history.find(
                      (j) => j.reference === r.id && j.status === 'ACCEPTED',
                    );
                    setReference(r.id);
                    switchCreator(saved?.creator ?? openings.data?.people[0]?.id ?? '');
                    setCommercial(false);
                    setDemo('');
                    setMusic('');
                    setFilter('');
                    setEditing(true);
                  }}
                >
                  <ReferenceVideo src={'/api/backend' + base + '/media/' + r.id} />
                  <strong>{r.activity}</strong>
                  <small>{r.expression}</small>
                </button>
              ))}
          </div>
          {live && pages > 1 && (
            <nav className="workflow-actions" aria-label="Reaction pages">
              <Button variant="outline" disabled={!currentPage} onClick={() => setPage(currentPage - 1)}>
                Previous
              </Button>
              <span aria-live="polite">
                Page {currentPage + 1} of {pages}
              </span>
              <Button
                variant="outline"
                disabled={currentPage + 1 >= pages}
                onClick={() => setPage(currentPage + 1)}
              >
                Next
              </Button>
            </nav>
          )}
          {live && clips.length > 0 && (
            <button
              className="text-link"
              onClick={() => {
                setReference('');
                switchCreator('');
                setFilter('');
                setCommercial(false);
                setDemo('');
                setMusic('');
                setEditing(true);
              }}
            >
              Browse saved footage
            </button>
          )}
          {editing && (
            <dialog
              className="ugc-dialog"
              aria-label="Create Silent UGC"
              ref={(node) => {
                if (node && !node.open) {
                  if (node.showModal) node.showModal();
                  else node.open = true;
                }
              }}
              onCancel={(e) => {
                e.preventDefault();
                if (!pending) closeEditor();
              }}
            >
              <header>
                <strong>Silent UGC · {performance?.activity ?? 'Saved footage'}</strong>
                <button disabled={pending} onClick={closeEditor} aria-label="Close editor">
                  ×
                </button>
              </header>
              <div className="ugc-layout">
                <div className="ugc-fields ugc-steps">
                  <div className="workflow-actions">
                    <label>
                      <input
                        type="checkbox"
                        checked={commercial}
                        onChange={(e) => {
                          setCommercial(e.target.checked);
                          vary(1);
                          setMusic('');
                          setLength(undefined);
                          setDuration(0);
                          trim(0);
                          seek(0);
                          select('');
                          setDemo('');
                        }}
                      />{' '}
                      Commercial assets only
                    </label>
                  </div>
                  <section className="ugc-fields">
                    <h3>1 · Choose your hook</h3>
                    <small>
                      Ideas from your brand profile · Select one or write your own. Local edits are free.
                    </small>
                    <div className="ugc-ideas">
                      {visible.map((line) => (
                        <button
                          key={line}
                          aria-label={line}
                          aria-pressed={line === copy}
                          onClick={() => pickHook(line)}
                        >
                          <small className="block mb-1 font-semibold">
                            {line === ideas[0] ? 'Recommended · ' : ''}
                            {labels[choices[line]?.category ?? performance?.angles?.[line] ?? ''] ?? 'Idea'}
                          </small>
                          {line}
                        </button>
                      ))}
                    </div>
                    {ideas.length > 5 && (
                      <button
                        className="text-link"
                        onClick={() =>
                          rotateIdeas({ scope: group, offset: (offsetIndex + 5) % ideas.length })
                        }
                      >
                        Show other angles
                      </button>
                    )}
                    <label>
                      Opening hook
                      <textarea
                        maxLength={95}
                        value={copy}
                        onChange={(e) => {
                          if (!edited && !picked && ideas.includes(copy)) setPicked(copy);
                          setEdited(true);
                          edit(e.target.value);
                        }}
                      />
                    </label>
                    {copy && (
                      <small role={fits(copy) ? undefined : 'alert'}>
                        {fits(copy) ? 'Fits' : 'Shorten this hook'} · needs {readSeconds(copy)}s ·{' '}
                        {windowSeconds}s available
                      </small>
                    )}
                  </section>
                  <h3>{performance && !commercial ? '2 · Choose a creator' : '2 · Choose a reaction'}</h3>
                  {performance && !commercial && (
                    <Openings
                      base={base}
                      library={openings}
                      seconds={requested}
                      setSeconds={request}
                      useClip={useClip}
                      edit={edit}
                      hook={copy}
                      reference={reference}
                      person={person}
                      pick={switchCreator}
                    />
                  )}
                  {(!performance || commercial) && (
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
                  )}{' '}
                  {clip ? (
                    <>
                      <h3>3 · Edit video</h3>{' '}
                      <div className="ugc-choices">
                        <label>
                          Text size
                          <select
                            value={style.size}
                            onChange={(e) => formatHook({ ...style, size: +e.target.value })}
                          >
                            {[48, 54, 61].map((n) => (
                              <option key={n}>{n}</option>
                            ))}
                          </select>
                        </label>
                        <label>
                          Background
                          <select
                            value={style.theme}
                            onChange={(e) => formatHook({ ...style, theme: e.target.value })}
                          >
                            {['white', 'black', 'yellow'].map((t) => (
                              <option key={t}>{t}</option>
                            ))}
                          </select>
                        </label>
                        <label>
                          Align
                          <select
                            value={style.align}
                            onChange={(e) =>
                              formatHook({ ...style, align: e.target.value as HookStyle['align'] })
                            }
                          >
                            {['left', 'center', 'right'].map((t) => (
                              <option key={t}>{t}</option>
                            ))}
                          </select>
                        </label>
                      </div>
                      <div className="ugc-fields">
                        {(!performance || commercial) && (
                          <>
                            {' '}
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
                                onChange={(e) =>
                                  choose(activities.find((x) => x.asset_id === e.target.value)!)
                                }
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
                          </>
                        )}{' '}
                        <label>
                          Product demonstration
                          <select
                            value={second?.asset_id ?? ''}
                            onChange={(e) => {
                              seek(0);
                              setDemo(e.target.value);
                              vary(1);
                              setDuration(0);
                            }}
                          >
                            {clip.hooks[''] && <option value="">Standalone reaction</option>}
                            {demos.map((d, index) => (
                              <option key={d.asset_id} value={d.asset_id}>
                                {d.moment.feature} · {d.moment.activity}
                                {!clip.hooks[d.asset_id] ? ' · Manual' : index === 0 ? ' · Suggested' : ''}
                              </option>
                            ))}
                          </select>
                        </label>
                        {manual && (
                          <p role="status">
                            Manual pairing · Check that the recording answers your hook. One private version
                            only.
                          </p>
                        )}
                        {second && (
                          <small>
                            Recording attached · {second.moment.activity} · {seconds - opening}s. Choose
                            Standalone reaction to remove it.
                          </small>
                        )}
                        <RecordingForm upload={upload} pending={pending} commercial={commercial} />
                        {!manual && clip.adapt_enabled && (
                          <>
                            <small>
                              Optional AI suggestions send brand and scene details as text. One model request
                              may incur charges.
                            </small>
                            <Button
                              variant="outline"
                              disabled={
                                batch?.result.status === 'pending' || seconds > maximum || seconds < 3
                              }
                              onClick={() => void adapt()}
                            >
                              {current?.status === 'pending' ? 'Writing hooks…' : 'Request AI suggestions'}
                            </Button>
                            {current?.status === 'fallback' && (
                              <p role="status">
                                AI suggestions unavailable ({current.reason}). Keep using local hooks or edit
                                your own.
                              </p>
                            )}
                            {adapted.map((line) => (
                              <button className="text-link" key={line} onClick={() => pickHook(line)}>
                                {line}
                              </button>
                            ))}
                          </>
                        )}
                        <details>
                          <summary>Trim scenes · {seconds}s total</summary>
                          {clip.available >= 4000 && (
                            <label>
                              Skip start of reaction · {start}s
                              <input
                                type="range"
                                min="0"
                                step=".1"
                                max={Math.max(0, clip.available / 1000 - (second ? 2 : 3))}
                                value={start}
                                onChange={(e) => {
                                  trim(+e.target.value);
                                  setLength(undefined);
                                  setDuration(0);
                                }}
                              />
                            </label>
                          )}
                          {second && (
                            <>
                              <label>
                                Reaction duration · {opening}s
                                <input
                                  type="range"
                                  min={2}
                                  max={Math.min(available, props.fixed ? props.fixed - 1 : 59)}
                                  value={opening}
                                  onChange={(e) => {
                                    setLength(+e.target.value);
                                    setDuration(0);
                                  }}
                                />
                              </label>
                              <label>
                                Skip start of recording · {offset}s
                                <input
                                  type="range"
                                  step=".1"
                                  min={0}
                                  max={Math.max(0, second.available / 1000 - 1)}
                                  value={offset}
                                  onChange={(e) => {
                                    seek(+e.target.value);
                                    setDuration(0);
                                  }}
                                />
                              </label>
                            </>
                          )}
                        </details>
                        {clip.cta && <p>Saved CTA · {clip.cta}</p>}
                        {shortDemo && <p role="alert">Allow {readSeconds(cta)}s for the demo caption.</p>}
                        {!clip.cta && second && (
                          <label>
                            Optional payoff caption or CTA
                            <input
                              maxLength={95}
                              value={supporting}
                              onChange={(e) => setSupporting(e.target.value)}
                            />
                          </label>
                        )}
                        {timingError ? (
                          <p role="alert">
                            Choose a total duration between {second ? opening + 1 : 3}s and {maximum}s or
                            adjust the scene trims.
                          </p>
                        ) : (
                          second && (
                            <small>
                              0–{opening}s reaction · {opening}–{seconds}s {second.moment.feature} (source{' '}
                              {offset}–{(offset + seconds - opening).toFixed(1)}s)
                            </small>
                          )
                        )}
                        <div className="ugc-choices">
                          <label>
                            Total video duration (s)
                            <input
                              type="number"
                              min={second ? opening + 1 : 3}
                              max={maximum}
                              value={seconds}
                              disabled={!!props.fixed}
                              onChange={(e) => setDuration(Number(e.target.value))}
                            />
                          </label>
                          <label>
                            Background audio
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
                            Versions
                            <select
                              disabled={manual}
                              value={manual ? 1 : Math.min(count, variations.length)}
                              onChange={(e) => vary(Number(e.target.value))}
                            >
                              {variations.slice(0, commercial ? 1 : 5).map((h, i) => (
                                <option key={h}>{i + 1}</option>
                              ))}
                            </select>
                          </label>
                        </div>
                        <small>Each version uses a different hook. Saved footage costs $0 to reuse.</small>
                        {!manual && count > 1 && (
                          <label>
                            <input
                              type="checkbox"
                              checked={rotate}
                              onChange={(e) => setRotate(e.target.checked)}
                            />{' '}
                            Rotate matching creators
                          </label>
                        )}
                        {changed && (
                          <p role="alert">
                            A saved scene is unavailable. Select a replacement or start a new draft.
                          </p>
                        )}
                        {seconds > maximum && <p>Choose longer footage for this duration.</p>}
                        <h3>4 · Export</h3>
                        <p>
                          {clip.name} · {second ? opening : seconds}s reaction{' '}
                          {second ? ' + ' + (seconds - opening) + 's demo' : ''} · {seconds}s total
                        </p>
                        <small>Render privately, then use Download MP4 on the finished draft.</small>
                        <Button
                          disabled={
                            !!shortDemo ||
                            timingError ||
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
                          {pending
                            ? 'Saving…'
                            : commercial
                              ? 'Approve commercial render'
                              : 'Create private draft'}
                        </Button>
                      </div>
                    </>
                  ) : performance && !commercial ? (
                    <p>Choose a creator and check the cost to make this reaction.</p>
                  ) : (
                    <p>No matching approved clips for this use.</p>
                  )}
                  {!clip && <RecordingForm upload={upload} pending={pending} commercial={commercial} />}
                  {error && <p role="alert">{error}</p>}
                </div>
                <aside className="ugc-screen">
                  {clip ? (
                    <>
                      <strong>Preview · {clip.name}</strong>{' '}
                      {!timingError && (
                        <SilentPreview
                          key={JSON.stringify([
                            clip.asset_id,
                            second?.asset_id,
                            start,
                            offset,
                            seconds,
                            opening,
                            music,
                          ])}
                          scenes={[
                            {
                              url: media(clip.asset_id),
                              start: (clip.start ?? 0) / 1000 + start,
                              length: second ? opening : seconds,
                              text: copy,
                              y: captionY,
                            },
                            ...(second
                              ? [
                                  {
                                    url: media(second.asset_id),
                                    start: (second.start ?? 0) / 1000 + offset,
                                    length: seconds - opening,
                                    text: cta,
                                    y: second.moment.caption_y,
                                  },
                                ]
                              : []),
                          ]}
                          track={music ? media(music) : undefined}
                          style={style}
                          move={(x, y, scale) => {
                            move(y);
                            formatHook({ ...style, x, scale });
                          }}
                        />
                      )}
                      {timingError && <p>Adjust scene timing to preview.</p>}
                    </>
                  ) : (
                    performance && (
                      <>
                        <strong>Reference performance</strong>
                        <video
                          controls
                          playsInline
                          muted
                          src={'/api/backend' + base + '/media/' + reference}
                        />
                      </>
                    )
                  )}
                </aside>
              </div>
            </dialog>
          )}
        </>
      )}
      {library.isError && <p>Creator previews unavailable. Other formats remain available.</p>}
    </Panel>
  );
}

function RecordingForm({
  upload,
  pending,
  commercial,
}: {
  upload: (e: FormEvent<HTMLFormElement>) => void;
  pending: boolean;
  commercial: boolean;
}) {
  return (
    <details>
      <summary>Add an application recording</summary>
      <form className="ugc-fields" onSubmit={upload}>
        <p>
          Confirm the feature and describe the visible action. Remove private information before uploading.
          Recordings stay in your brand library.
        </p>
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
  );
}
export function OptionalDemos({ brand }: { brand: string }) {
  const base = '/v1/brands/' + brand + '/ugc';
  const [pending, setPending] = useState(false),
    [error, setError] = useState('');
  const [show, toggle] = useState(false);
  const list = useQuery({
    queryKey: ['silent', base, '?commercial=false'],
    queryFn: () => gatewayFetch<Item[]>(base + '?commercial=false'),
    enabled: show,
  });
  async function upload(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = e.currentTarget;
    setPending(true);
    setError('');
    try {
      await saveRecording(base, new FormData(form), false);
      form.reset();
      await list.refetch();
    } catch {
      setError('Check the recording format and feature details.');
    } finally {
      setPending(false);
    }
  }
  return (
    <details onToggle={(e) => toggle(e.currentTarget.open)}>
      <summary>Optional · Show how your product works</summary>
      <p>Add recordings now or later. Describe what is visible and remove personal information first.</p>
      <RecordingForm upload={upload} pending={pending} commercial={false} />
      {error && <p role="alert">{error}</p>}
      {list.data
        ?.filter((x) => x.kind === 'demo' && x.preview)
        .map((x) => (
          <div key={x.asset_id}>
            <strong>
              {x.moment.feature} · {x.moment.activity}
            </strong>
            <video className="ugc-demo" controls muted src={'/api/backend' + base + '/media/' + x.asset_id} />
          </div>
        ))}
    </details>
  );
}
async function saveRecording(base: string, data: FormData, commercial: boolean) {
  const params = new URLSearchParams({ owned: 'true', commercial: String(commercial) });
  for (const key of ['feature', 'activity', 'problem', 'benefit']) params.set(key, String(data.get(key)));

  return await gatewayFetch<{ id: string }>(base + '/demo?' + params, {
    method: 'POST',
    headers: { 'Content-Type': 'application/octet-stream' },
    body: data.get('file') as File,
  });
}
