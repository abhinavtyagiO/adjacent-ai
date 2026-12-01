import {useCurrentFrame} from "remotion";
import {captionFamilies} from "../caption-fonts";
import {placeCaption} from "../caption-layout";
import type {RenderProps} from "../types";
import {Caption} from "./Caption";

/** Render the immutable approved words with either legacy or editable layer placement. */
export function CaptionTrack({video}: {video: RenderProps}) {
  const frame = useCurrentFrame();
  if (!video.caption_layout) {
    return <>{video.captions.map(caption =>
      <Caption key={caption.start_frame} caption={caption} style={video.style}/>
    )}</>;
  }

  return <>{video.caption_layout.layers.map((layer, index) => {
    if (frame < layer.start_frame || frame >= layer.end_frame) return null;
    const {style} = layer;
    const box = placeCaption(video.captions[index].text, layer, video);
    return <div key={layer.id} data-caption-layer={layer.id} style={{
      position: "absolute", boxSizing: "border-box", left: box.left, top: box.top,
      width: box.width, height: box.height, padding: `${box.paddingY}px ${box.paddingX}px`,
      borderRadius: style.border_radius, color: style.color,
      background: style.background_enabled ? style.background : "transparent",
      fontFamily: `"${captionFamilies[style.font_family]}", sans-serif`,
      fontWeight: style.font_weight, fontSize: box.size, lineHeight: `${box.lineHeight}px`,
      textAlign: style.alignment === "LEFT" ? "left" : style.alignment === "RIGHT" ? "right" : "center",
      whiteSpace: "pre", userSelect: "none", touchAction: "none",
      WebkitTextStroke: `${style.stroke_width}px ${style.stroke_color}`, paintOrder: "stroke fill",
    }}>{box.lines.map((line, i) => <div key={i} style={{height: box.lineHeight}}>{line}</div>)}</div>;
  })}</>;
}
