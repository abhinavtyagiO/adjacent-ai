'use client';

import {Player, type PlayerRef} from '@remotion/player';
import {useEffect, useMemo, useState, type Ref} from 'react';
import {loadCaptionFonts} from '../../../../video-renderer/src/caption-fonts';
import {ProductReveal} from '../../../../video-renderer/src/templates/ProductReveal';
import {TextOverBroll} from '../../../../video-renderer/src/templates/TextOverBroll';
import type {CaptionLayout, RenderProps} from '../../../../video-renderer/src/types';
import type {VideoSpecRecord} from '@/api/generated/workspace';
import {captionDraft} from './caption-draft';

/** Delay layout measurement until the browser has the same font files as the renderer. */
export function useCaptionFonts(enabled: boolean) {
  const [loaded, setLoaded] = useState<'loading' | 'ready' | 'failed'>('loading');
  useEffect(() => {
    if (!enabled) return;
    let mounted = true;
    void loadCaptionFonts().then(
      () => { if (mounted) setLoaded('ready'); },
      () => { if (mounted) setLoaded('failed'); },
    );
    return () => { mounted = false; };
  }, [enabled]);
  return enabled ? loaded : 'ready';
}

export function CompositionPreview({spec, options, layout, playerRef, editing = false}: {
  spec: VideoSpecRecord;
  options: Pick<RenderProps, 'style' | 'fit' | 'audio' | 'brand_label' | 'cta_overlay'>;
  layout?: CaptionLayout;
  playerRef?: Ref<PlayerRef>;
  editing?: boolean;
}) {
  const {id, payload: plan} = spec;
  const props = useMemo<RenderProps>(() => {
    const asset = (assetId: string) => `/api/backend/v1/video-specs/${id}/media/${assetId}`;
    return {
      schema_version: 1, template_version: 1, template: plan.template,
      width: 1080, height: 1920, fps: 30, duration_frames: plan.duration_frames,
      ...options, captions: plan.captions,
      caption_layout: layout ?? (plan.caption_layout ? captionDraft(plan) : null),
      background_file: plan.background ? asset(plan.background.asset_id) : null,
      product_files: (plan.products ?? []).map(row => ({
        file: asset(row.asset.asset_id), start_frame: row.start_frame, end_frame: row.end_frame,
      })),
    };
  }, [id, options, plan, layout]);
  const fonts = useCaptionFonts(!!props.caption_layout);

  if (fonts !== 'ready') return <div className="studio-preview-empty" role="status">
    {fonts === 'failed' ? 'Caption fonts could not load. Reload this page to try again.' : 'Loading caption fonts…'}
  </div>;

  return <Player
    ref={playerRef}
    component={plan.template === 'TEXT_OVER_BROLL' ? TextOverBroll : ProductReveal}
    inputProps={props} compositionWidth={props.width} compositionHeight={props.height}
    durationInFrames={props.duration_frames} fps={props.fps} controls clickToPlay={!editing}
    allowFullscreen={!editing}
    style={{width: '100%'}}
  />;
}
