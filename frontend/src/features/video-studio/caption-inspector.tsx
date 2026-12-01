import {Field, Panel} from '@/components/shared/workflow';
import {captionPresets} from '../../../../video-renderer/src/caption-layout';
import type {CaptionLayerStyle} from '../../../../video-renderer/src/types';

const presetLabels = {
  SOCIAL_WHITE: 'Social White', SOCIAL_OUTLINE: 'Social Outline', SOCIAL_DARK: 'Social Dark',
};
const fontLabels = {TIKTOK_SANS: 'TikTok Sans', PUBLIC_SANS: 'Public Sans', ARIAL: 'Arial compatible'};
const weights = {400: 'Regular', 600: 'Semibold', 700: 'Bold', 800: 'Extra bold'};

/** Secondary controls for the selected layer. The preview uses the draft on every change. */
export function CaptionInspector({style, update, disabled}: {
  style: CaptionLayerStyle;
  update: (style: CaptionLayerStyle) => void;
  disabled: boolean;
}) {
  const fontWeights = style.font_family === 'ARIAL' ? [400, 700] as const : [400, 600, 700, 800] as const;
  function set(changes: Partial<CaptionLayerStyle>) {
    update({...style, ...changes});
  }

  return <Panel title="Appearance">
    <fieldset className="caption-style-fields" disabled={disabled}>
      <Field label="Caption preset">
        <select value={style.preset} onChange={event => {
          const preset = event.target.value as keyof typeof captionPresets;
          update({...captionPresets[preset]});
        }}>
          {style.preset === 'LEGACY' && <option value="LEGACY" disabled>Original style</option>}
          {Object.entries(presetLabels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select>
      </Field>
      <Field label="Font family">
        <select value={style.font_family} onChange={event => {
          const font_family = event.target.value as CaptionLayerStyle['font_family'];
          const font_weight = font_family === 'ARIAL' && ![400, 700].includes(style.font_weight) ? 700 : style.font_weight;
          set({font_family, font_weight});
        }}>
          {Object.entries(fontLabels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select>
      </Field>
      <Field label="Font weight">
        <select value={style.font_weight} onChange={event =>
          set({font_weight: Number(event.target.value) as CaptionLayerStyle['font_weight']})}>
          {fontWeights.map(weight => <option key={weight} value={weight}>{weights[weight]}</option>)}
        </select>
      </Field>
      <Field label="Alignment">
        <select value={style.alignment} onChange={event =>
          set({alignment: event.target.value as CaptionLayerStyle['alignment']})}>
          <option value="LEFT">Left</option><option value="CENTER">Center</option><option value="RIGHT">Right</option>
        </select>
      </Field>
      <div className="caption-field-wide">
        <Field label="Font size">
          <input type="range" min={32} max={96} value={style.font_size} onChange={event =>
            set({font_size: Number(event.target.value)})} />
        </Field>
        <output className="text-sm text-muted-foreground">{style.font_size} px</output>
      </div>
      <Field label="Text color">
        <input type="color" value={style.color} onChange={event => set({color: event.target.value})} />
      </Field>
      <Field label="Background color">
        <input type="color" value={style.background} disabled={!style.background_enabled}
          onChange={event => set({background: event.target.value})} />
      </Field>
      <label className="workflow-check caption-field-wide">
        <input type="checkbox" checked={style.background_enabled}
          onChange={event => set({background_enabled: event.target.checked})} /> Show caption background
      </label>
    </fieldset>
  </Panel>;
}
