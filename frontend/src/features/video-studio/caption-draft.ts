import type {VideoPlan} from '@/api/generated/workspace';
import {
  captionPresets, placeCaption, socialWhite, type CaptionCanvas,
} from '../../../../video-renderer/src/caption-layout';
import type {CaptionLayer, CaptionLayout, CaptionPosition} from '../../../../video-renderer/src/types';

/** Read either a saved layout or a starting layout based on the old caption appearance. */
export function captionDraft(plan: VideoPlan): CaptionLayout {
  if (plan.caption_layout) return {
    version: 1,
    timing: plan.caption_layout.timing ?? 'APPROVED',
    layers: plan.caption_layout.layers.map(layer => ({
      ...layer, type: 'TEXT', anchor: 'CENTER',
      style: {...captionPresets[layer.style?.preset === 'SOCIAL_OUTLINE' ? 'SOCIAL_OUTLINE'
        : layer.style?.preset === 'SOCIAL_DARK' ? 'SOCIAL_DARK' : 'SOCIAL_WHITE'], ...layer.style},
    })),
  };
  const style = plan.style;
  const y = {TOP: 0.15, CENTER: 0.5, BOTTOM: 0.85}[style?.position ?? 'BOTTOM'];
  return {
    version: 1, timing: 'APPROVED',
    layers: plan.captions.map((caption, index) => ({
      id: `caption-${String(index + 1).padStart(3, '0')}`,
      type: 'TEXT', anchor: 'CENTER', position: {x: 0.5, y},
      start_frame: caption.start_frame, end_frame: caption.end_frame,
      style: {
        ...socialWhite, preset: 'LEGACY', font_family: 'ARIAL', font_size: style?.font_size ?? 66,
        color: style?.color ?? '#FFFFFF', background: style?.backdrop ?? '#101010', border_radius: 24,
      },
    })),
  };
}

/** Convert pointer movement from the actual Player size into the stored position. */
export function dragPosition(
  origin: CaptionPosition, dx: number, dy: number, viewport: {width: number; height: number},
): CaptionPosition {
  return {x: origin.x + dx / viewport.width, y: origin.y + dy / viewport.height};
}

export function movedLayer(text: string, layer: CaptionLayer, position: CaptionPosition, canvas: CaptionCanvas) {
  const {center} = placeCaption(text, {...layer, position}, canvas);
  return {...layer, position: {x: +center.x.toFixed(6), y: +center.y.toFixed(6)}};
}

export function changedTiming(original: CaptionLayout, draft: CaptionLayout) {
  return draft.layers.some((layer, index) =>
    layer.start_frame !== original.layers[index].start_frame ||
    layer.end_frame !== original.layers[index].end_frame);
}

export function timingProblem(plan: VideoPlan, draft: CaptionLayout) {
  for (const [index, layer] of draft.layers.entries()) {
    if (!Number.isInteger(layer.start_frame) || !Number.isInteger(layer.end_frame) ||
        layer.start_frame < 0 || layer.end_frame > plan.duration_frames || layer.end_frame <= layer.start_frame) {
      return 'Keep every caption within the video and give it an end after its start.';
    }
    if (index > 0 && layer.start_frame < draft.layers[index - 1].start_frame) {
      return 'Keep captions in their approved opening order.';
    }
    const text = plan.captions[index].text;
    const minimum = Math.ceil(30 * Math.max(1.4, Array.from(text).length / 21, text.trim().split(/\s+/u).length / 3.2));
    if (layer.end_frame - layer.start_frame < minimum) return 'Allow more time to read the caption.';
  }
  return null;
}
