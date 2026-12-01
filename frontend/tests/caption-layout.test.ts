import {expect, test} from 'vitest';
import {captionCollisions, captionPresets, placeCaption, wrapCaption} from '../../video-renderer/src/caption-layout';
import type {CaptionLayer} from '../../video-renderer/src/types';
import {dragPosition} from '@/features/video-studio/caption-draft';

const canvas = {width: 1080, height: 1920, brand_label: 'Aspen', cta_overlay: 'Learn more'} as const;
const base: CaptionLayer = {
  id: 'caption-001', type: 'TEXT', anchor: 'CENTER', start_frame: 0, end_frame: 90,
  position: {x: 0.5, y: 0.27}, style: captionPresets.SOCIAL_WHITE,
};
const measure = (text: string) => Array.from(text).length * 26;

test('Social White has a fitted background and the outline and dark presets stay distinct', () => {
  expect(base.style).toMatchObject({font_family: 'TIKTOK_SANS', color: '#111111', background: '#FFFFFF', font_weight: 700});
  expect(captionPresets.SOCIAL_OUTLINE).toMatchObject({background_enabled: false, color: '#FFFFFF', stroke_width: 6});
  expect(captionPresets.SOCIAL_DARK).toMatchObject({background_enabled: true, background: '#101010'});
  expect(placeCaption('Short caption', base, canvas, measure).width).toBeLessThan(canvas.width / 2);
});

test('position changes are the same at different preview sizes and clamp the whole label', () => {
  expect(dragPosition(base.position, 54, 96, {width: 270, height: 480}))
    .toEqual(dragPosition(base.position, 108, 192, {width: 540, height: 960}));
  const corner = placeCaption('At the far edges', {...base, position: {x: 2, y: 2}}, canvas, measure);
  expect(corner.left + corner.width).toBe(1056);
  expect(corner.top + corner.height).toBe(1696);
  expect(placeCaption('At the top', {...base, position: {x: 0, y: 0}}, canvas, measure).top).toBe(194);
});

test('wrap at words, preserve multiline copy and avoid splitting accented graphemes', () => {
  expect(wrapCaption('One more day\nWith better focus', 10, line => line.length))
    .toEqual(['One more', 'day', 'With', 'better', 'focus']);
  expect(wrapCaption('e\u0301e\u0301e\u0301', 2, line => line.length)).toEqual(['e\u0301', 'e\u0301', 'e\u0301']);
  const long = placeCaption('New line\n' + 'unbroken'.repeat(20), base, canvas, measure);
  expect(long.lines[0]).toBe('New line');
  expect(long.width).toBeLessThanOrEqual(canvas.width * base.style.max_width);
});

test('only simultaneously visible boxes can collide', () => {
  const second = {...base, id: 'caption-002', start_frame: 75, end_frame: 165};
  const captions = [
    {text: 'First approved line', start_frame: 0, end_frame: 80},
    {text: 'Second approved line', start_frame: 80, end_frame: 165},
  ];
  const collisions = (layer: CaptionLayer) => captionCollisions({
    ...canvas, captions, caption_layout: {version: 1, timing: 'CUSTOM', layers: [base, layer]},
  }, measure);
  expect(collisions(second)).toEqual([['caption-001', 'caption-002']]);
  expect(collisions({...second, start_frame: 90})).toEqual([]);
  expect(collisions({...second, position: {x: 0.5, y: 0.57}})).toEqual([]);
});
