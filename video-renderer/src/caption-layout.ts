import {captionFamilies} from "./caption-fonts";
import type {CaptionLayer, CaptionLayerStyle, CaptionPosition, RenderProps} from "./types";

export const socialWhite: CaptionLayerStyle = {
  preset: "SOCIAL_WHITE", font_family: "TIKTOK_SANS", font_weight: 700, font_size: 64,
  color: "#111111", background: "#FFFFFF", background_enabled: true, border_radius: 20,
  alignment: "CENTER", max_width: 0.85, line_height: 1.2, stroke_color: "#101010", stroke_width: 0,
};

export const captionPresets = {
  SOCIAL_WHITE: socialWhite,
  SOCIAL_OUTLINE: {
    ...socialWhite, preset: "SOCIAL_OUTLINE", color: "#FFFFFF", background_enabled: false,
    stroke_width: 6,
  },
  SOCIAL_DARK: {
    ...socialWhite, preset: "SOCIAL_DARK", color: "#FFFFFF", background: "#101010",
  },
} satisfies Record<Exclude<CaptionLayerStyle["preset"], "LEGACY">, CaptionLayerStyle>;

export type CaptionCanvas = Pick<RenderProps, "width" | "height" | "brand_label" | "cta_overlay">;
export type CaptionBox = {
  left: number; top: number; width: number; height: number; center: CaptionPosition;
  size: number; lineHeight: number; lines: string[]; paddingX: number; paddingY: number;
};
type TextMeasure = (text: string, style: CaptionLayerStyle, size: number) => number;

let context: CanvasRenderingContext2D | null | undefined;
function measureText(text: string, style: CaptionLayerStyle, size: number) {
  context ??= document.createElement("canvas").getContext("2d");
  if (!context) throw new Error("Caption measurement is unavailable");
  context.font = `${style.font_weight} ${size}px "${captionFamilies[style.font_family]}", sans-serif`;
  const metrics = context.measureText(text);
  return Math.max(metrics.width, metrics.actualBoundingBoxLeft + metrics.actualBoundingBoxRight);
}

/** Wrap each paragraph at word boundaries, splitting long words at grapheme boundaries. */
export function wrapCaption(text: string, width: number, measure: (line: string) => number) {
  return text.split(/\r?\n/u).flatMap(paragraph => {
    const lines: string[] = [];
    let line = "";
    const words = paragraph.trim().split(/\s+/u);
    for (const word of words) {
      const joined = line ? `${line} ${word}` : word;
      if (measure(joined) <= width) {
        line = joined;
        continue;
      }
      if (line) lines.push(line);
      line = "";
      if (measure(word) <= width) {
        line = word;
        continue;
      }
      for (const {segment} of new Intl.Segmenter().segment(word)) {
        if (line && measure(line + segment) > width) {
          lines.push(line);
          line = "";
        }
        line += segment;
      }
    }
    return [...lines, line];
  });
}

const clamp = (value: number, lower: number, upper: number) => Math.max(lower, Math.min(upper, value));

/** Lay out in export pixels, then clamp the label's entire box within the usable canvas. */
export function placeCaption(
  text: string, layer: CaptionLayer, video: CaptionCanvas, measure: TextMeasure = measureText,
): CaptionBox {
  const {style, position} = layer;
  const edge = 24;
  const topEdge = video.brand_label ? 194 : edge;
  const bottomEdge = video.height - (video.cta_overlay ? 224 : edge);
  const maxWidth = Math.min(video.width * style.max_width, video.width - 2 * edge);
  const maxHeight = bottomEdge - topEdge;
  let size = style.font_size;
  let box: Pick<CaptionBox, "width" | "height" | "lines" | "paddingX" | "paddingY" | "lineHeight">;
  do {
    const ink = style.stroke_width + 4;
    const paddingX = Math.ceil((style.background_enabled ? size * 0.29 : 0) + ink);
    const paddingY = Math.ceil((style.background_enabled ? size * 0.15 : 0) + ink);
    const contentWidth = maxWidth - 2 * paddingX;
    const measureLine = (line: string) => measure(line, style, size);
    const lines = wrapCaption(text, contentWidth, measureLine);
    const lineHeight = Math.ceil(size * style.line_height);
    box = {
      lines, lineHeight, paddingX, paddingY,
      width: Math.ceil(Math.max(...lines.map(measureLine))) + 2 * paddingX,
      height: lines.length * lineHeight + 2 * paddingY,
    };
    if (box.height <= maxHeight && box.width <= maxWidth) break;
    size -= 1;
  } while (size > 0);
  if (size === 0) throw new Error("Caption does not fit the canvas");
  const x = clamp(position.x * video.width, edge + box.width / 2, video.width - edge - box.width / 2);
  const y = clamp(position.y * video.height, topEdge + box.height / 2, bottomEdge - box.height / 2);
  return {
    ...box, size, center: {x: x / video.width, y: y / video.height},
    left: x - box.width / 2, top: y - box.height / 2,
  };
}

/** Report collisions only during frames where both approved layers are visible. */
export function captionCollisions(
  video: CaptionCanvas & Pick<RenderProps, "caption_layout" | "captions">,
  measure?: TextMeasure,
): [string, string][] {
  const layers = video.caption_layout?.layers ?? [];
  const boxes = layers.map((layer, index) => placeCaption(video.captions[index].text, layer, video, measure));
  return layers.flatMap((layer, index) => {
    const box = boxes[index];
    return layers.slice(0, index).flatMap((earlier, earlierIndex): [string, string][] => {
      const other = boxes[earlierIndex];
      const timeOverlap = layer.start_frame < earlier.end_frame && earlier.start_frame < layer.end_frame;
      const spatialOverlap = box.left < other.left + other.width && other.left < box.left + box.width
        && box.top < other.top + other.height && other.top < box.top + box.height;
      return timeOverlap && spatialOverlap ? [[earlier.id, layer.id]] : [];
    });
  });
}
