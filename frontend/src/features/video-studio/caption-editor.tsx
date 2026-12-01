'use client';

import type {PlayerRef} from '@remotion/player';
import {useMutation, useQueryClient} from '@tanstack/react-query';
import Link from 'next/link';
import {useRouter} from 'next/navigation';
import {useEffect, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent} from 'react';
import type {WorkspaceApiError} from '@/api/client';
import {
  getGetJobQueryKey, getGetSpecQueryKey, renderCaptions, useGetConcept, useGetSpec,
  type BrandRecord, type CaptionRenderRequest, type VideoSpecRecord,
} from '@/api/generated/workspace';
import {EmptyState, LoadingCards} from '@/components/shared/feedback';
import {PageHead} from '@/components/shared/page-head';
import {Field, Panel, Problem} from '@/components/shared/workflow';
import {Button} from '@/components/ui/button';
import {workspaceHref} from '@/features/brands/labels';
import {captionCollisions, placeCaption} from '../../../../video-renderer/src/caption-layout';
import type {CaptionLayer, CaptionPosition, RenderProps} from '../../../../video-renderer/src/types';
import {captionDraft, changedTiming, dragPosition, movedLayer, timingProblem} from './caption-draft';
import {CaptionInspector} from './caption-inspector';
import {CompositionPreview, useCaptionFonts} from './preview';
import {initialStyle} from './store';

export function CaptionEditor({brand, specId}: {brand: BrandRecord; specId: string}) {
  const query = useGetSpec<VideoSpecRecord, WorkspaceApiError>(specId);
  const spec = query.data?.payload.brand_id === brand.id ? query.data : undefined;
  const idea = useGetConcept(spec?.concept_id ?? '', {query: {enabled: !!spec}});
  const approved = idea.data?.revision === spec?.payload.concept_revision && idea.data?.state === 'APPROVED';
  return <>
    <PageHead section="Videos" title="Edit captions" subtitle={idea.data?.content.title}
      action={<Button variant="outline" asChild><Link href={workspaceHref(brand.id, 'videos')}>All videos</Link></Button>} />
    <div className="page-content workflow-stack">
      {query.isPending && <LoadingCards label="Loading caption layout" />}
      <Problem error={query.error ?? idea.error} reload={() => {
        void query.refetch();
        if (spec) void idea.refetch();
      }} />
      {query.data && !spec && <EmptyState title="This video belongs to a different brand" />}
      {spec && <>
        {idea.data && !approved && <Problem error="Approve the current idea and generate a new video before making edits." />}
        <CaptionWorkspace key={spec.revision} spec={spec} approved={approved}
          reload={() => void query.refetch()} />
      </>}
    </div>
  </>;
}

type Drag = {index: number; pointer: number; x: number; y: number; origin: CaptionPosition};
const arrowOffsets: Record<string, [number, number]> = {
  ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1],
};

/** Keep the pointer, timing and appearance draft local until the user applies it. */
function CaptionWorkspace({spec, approved, reload}: {spec: VideoSpecRecord; approved: boolean; reload: () => void}) {
  const plan = spec.payload;
  const original = useMemo(() => captionDraft(plan), [plan]);
  const [layout, setLayout] = useState(original);
  const [fit, setFit] = useState(plan.fit ?? 'cover');
  const [selected, setSelected] = useState(0);
  const [frame, setFrame] = useState(0);
  const [showGuides, setShowGuides] = useState(true);
  const [confirmTiming, setConfirmTiming] = useState(false);
  const [player, setPlayer] = useState<PlayerRef | null>(null);
  const stage = useRef<HTMLDivElement>(null);
  const drag = useRef<Drag | null>(null);
  const fonts = useCaptionFonts(true);
  const cache = useQueryClient();
  const router = useRouter();

  const save = useMutation({
    mutationFn: (request: CaptionRenderRequest) => renderCaptions(spec.id, request),
    onSuccess: job => {
      cache.setQueryData(getGetJobQueryKey(job.id), job);
      void cache.invalidateQueries({queryKey: getGetSpecQueryKey(spec.id)});
      void cache.invalidateQueries({queryKey: [`/v1/brands/${plan.brand_id}/renders`]});
      router.push(workspaceHref(plan.brand_id, `videos/${job.id}`));
    },
  });
  const pending = save.isPending;
  useEffect(() => {
    if (!player) return;
    const sync = () => setFrame(player.getCurrentFrame());
    player.addEventListener('frameupdate', sync);
    return () => player.removeEventListener('frameupdate', sync);
  }, [player]);

  const options = useMemo<Pick<RenderProps, 'style' | 'fit' | 'audio' | 'brand_label' | 'cta_overlay'>>(() => ({
    style: {...initialStyle, ...plan.style}, fit, audio: plan.audio ?? 'SILENT',
    brand_label: plan.brand_label ?? null, cta_overlay: plan.cta_overlay ?? null,
  }), [plan, fit]);
  const canvas = {width: 1080, height: 1920, brand_label: options.brand_label, cta_overlay: options.cta_overlay} as const;
  const layer = layout.layers[selected];
  const active = layer.start_frame <= frame && frame < layer.end_frame;
  const box = fonts === 'ready' ? placeCaption(plan.captions[selected].text, layer, canvas) : null;
  const timingChanged = changedTiming(original, layout);
  const changed = fit !== (plan.fit ?? 'cover') || JSON.stringify(layout) !== JSON.stringify(original);
  const collisions = fonts === 'ready' ? captionCollisions({...canvas, captions: plan.captions, caption_layout: layout}) : [];
  const validation = timingProblem(plan, layout) ||
    (collisions.length ? 'Move captions apart wherever they appear at the same time.' : null);

  function update(index: number, edit: (current: CaptionLayer) => CaptionLayer) {
    setLayout(old => ({...old, layers: old.layers.map((entry, i) => i === index ? edit(entry) : entry)}));
  }

  function select(index: number) {
    setSelected(index);
    const target = layout.layers[index];
    if (player && (frame < target.start_frame || frame >= target.end_frame)) {
      player.pause();
      player.seekTo(Math.min(plan.duration_frames - 1, target.start_frame));
    }
    stage.current?.focus({preventScroll: true});
  }

  function move(index: number, position: CaptionPosition) {
    update(index, current => movedLayer(plan.captions[index].text, current, position, canvas));
  }

  function pointerDown(event: PointerEvent<HTMLDivElement>) {
    if (pending || event.button !== 0 || !(event.target instanceof Element)) return;
    const hit = event.target.closest('[data-caption-layer]');
    const index = layout.layers.findIndex(item => item.id === hit?.getAttribute('data-caption-layer'));
    if (index === -1) return;
    const origin = placeCaption(plan.captions[index].text, layout.layers[index], canvas).center;
    drag.current = {index, pointer: event.pointerId, x: event.clientX, y: event.clientY, origin};
    event.preventDefault();
    event.stopPropagation();
    player?.pause();
    event.currentTarget.focus({preventScroll: true});
    event.currentTarget.setPointerCapture(event.pointerId);
    setSelected(index);
  }

  function pointerMove(event: PointerEvent<HTMLDivElement>) {
    const moving = drag.current;
    if (!moving || moving.pointer !== event.pointerId) return;
    move(moving.index, dragPosition(moving.origin, event.clientX - moving.x, event.clientY - moving.y,
      event.currentTarget.getBoundingClientRect()));
  }

  function endDrag(event: PointerEvent<HTMLDivElement>) {
    if (drag.current?.pointer === event.pointerId) drag.current = null;
  }

  function nudge(event: KeyboardEvent<HTMLDivElement>) {
    const offset = arrowOffsets[event.key];
    if (!offset || pending || !box || !active || event.target !== event.currentTarget) return;
    event.preventDefault();
    player?.pause();
    const step = event.shiftKey ? 0.035 : 0.0075;
    move(selected, {x: box.center.x + offset[0] * step, y: box.center.y + offset[1] * step});
  }

  function setTiming(field: 'start_frame' | 'end_frame', value: number) {
    setConfirmTiming(false);
    setLayout(old => ({
      ...old, timing: 'CUSTOM',
      layers: old.layers.map((entry, i) => i === selected ? {...entry, [field]: value} : entry),
    }));
  }

  return <div className="workflow-columns caption-editor-grid">
    <section className="studio-canvas caption-editor-canvas" aria-label="Caption preview">
      <div className="caption-canvas-head">
        <strong>Live preview</strong>
        <label><input type="checkbox" checked={showGuides} onChange={event => setShowGuides(event.target.checked)} /> Safe-area guides</label>
      </div>
      <div className="caption-stage" ref={stage} tabIndex={0} role="group"
        aria-label="Video canvas. Use arrow keys to move the selected caption."
        onPointerDownCapture={pointerDown} onPointerMove={pointerMove} onPointerUp={endDrag}
        onPointerCancel={endDrag} onLostPointerCapture={endDrag} onKeyDown={nudge}>
        <CompositionPreview spec={spec} options={options} layout={layout} playerRef={setPlayer} editing />
        {showGuides && fonts === 'ready' && <div className="caption-guides" aria-hidden="true">
          <div className="caption-safe-area" /><div className="caption-center-guide" />
        </div>}
        {box && active && <div className="caption-selection" aria-hidden="true" style={{
          left: `${box.left / canvas.width * 100}%`, top: `${box.top / canvas.height * 100}%`,
          width: `${box.width / canvas.width * 100}%`, height: `${box.height / canvas.height * 100}%`,
        }} />}
      </div>
      <p className="caption-editor-tip">Drag a caption or nudge it with the arrow keys. Hold Shift to move it farther.</p>
    </section>
    <div className="workflow-stack">
      <Panel title="Approved captions">
        <div className="caption-layer-list" aria-label="Caption layers">
          {layout.layers.map((entry, index) => <button className="caption-layer-choice" key={entry.id}
            type="button" aria-pressed={index === selected} onClick={() => select(index)} disabled={pending}>
            <span>{plan.captions[index].text}</span>
            <small>{(entry.start_frame / 30).toFixed(1)}–{(entry.end_frame / 30).toFixed(1)}s</small>
          </button>)}
        </div>
        <Link className="text-link" href={workspaceHref(plan.brand_id, `campaigns/${plan.campaign_id}/ideas/${plan.concept_id}`)}>
          Edit and reapprove wording
        </Link>
      </Panel>
      <CaptionInspector style={layer.style} update={style => update(selected, current => ({...current, style}))} disabled={pending} />
      <Panel title="Timing and framing">
        <details className="caption-timing">
          <summary>Custom caption timing</summary>
          <p className="text-sm text-muted-foreground">Use 30 frames per second. Captions can overlap when their text boxes are apart.</p>
          <div className="caption-style-fields">
            <Field label="Start frame"><input type="number" min={0} max={plan.duration_frames - 1}
              disabled={pending} value={layer.start_frame} onChange={event => setTiming('start_frame', Number(event.target.value))} /></Field>
            <Field label="End frame"><input type="number" min={1} max={plan.duration_frames}
              disabled={pending} value={layer.end_frame} onChange={event => setTiming('end_frame', Number(event.target.value))} /></Field>
          </div>
          {layout.timing === 'CUSTOM' && <Button type="button" variant="outline" disabled={pending} onClick={() => {
            setConfirmTiming(false);
            setLayout(old => ({...old, timing: 'APPROVED', layers: old.layers.map((entry, index) => ({
              ...entry, start_frame: plan.captions[index].start_frame, end_frame: plan.captions[index].end_frame,
            }))}));
          }}>Restore approved timing</Button>}
        </details>
        <Field label="Background fit">
          <select value={fit} disabled={pending} onChange={event => setFit(event.target.value as 'cover' | 'contain')}>
            <option value="cover">Fill frame</option><option value="contain">Show whole media</option>
          </select>
        </Field>
        {timingChanged && <label className="workflow-check">
          <input type="checkbox" checked={confirmTiming} disabled={pending}
            onChange={event => setConfirmTiming(event.target.checked)} /> Confirm the new caption timing
        </label>}
        <Problem error={validation || save.error} />
        {save.error && (save.error as WorkspaceApiError).code === 'REVISION_CONFLICT' &&
          <Button variant="outline" onClick={reload}>Load the current revision</Button>}
        <Button disabled={!approved || !changed || pending || fonts !== 'ready' || !!validation || (timingChanged && !confirmTiming)}
          onClick={() => save.mutate({expected_revision: spec.revision, layout, confirm_timing_changes: confirmTiming, fit})}>
          {pending ? 'Saving and queuing…' : 'Apply changes and render'}
        </Button>
      </Panel>
    </div>
  </div>;
}
