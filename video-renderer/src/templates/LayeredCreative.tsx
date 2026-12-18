import {useEffect, useState} from "react";
import {AbsoluteFill, Audio, OffthreadVideo, useCurrentFrame, useDelayRender} from "remotion";
import {captionFamilies, loadCaptionFonts} from "../caption-fonts";
import {compositionMedia} from "../media-url";

type Cue = {style?: {x?:number;scale?:number;theme: string; size: number; align: "center"|"left"|"right"} | null; text: string; start_frame: number; end_frame: number; y: number};

function bounds(center: number, extent: number, scale: number) {
  return 'clamp(calc(' + scale * 50 + '% - ' + center * extent + 'px), 0px, calc(' + (1 - center) * extent + 'px - ' + scale * 50 + '%))';
}

export type LayeredProps = {
  schema_version: 2;
  template_version: 1;
  duration_frames: number;
  picture_file: string;
  sound_file: string | null;
  captions: Cue[];
  subtitles: Cue[];
};

/** Use the prepared picture and audio with the compiler's exact caption intervals. */
export function LayeredCreative(props: LayeredProps) {
  const frame = useCurrentFrame();
  const {delayRender, continueRender, cancelRender} = useDelayRender();
  const [handle] = useState(() => delayRender("Loading caption fonts"));
  useEffect(() => {
    void loadCaptionFonts()
      .then(() => continueRender(handle))
      .catch(() => cancelRender(new Error("Unable to load caption fonts")));
  }, [handle, continueRender, cancelRender]);

  const active = [...props.captions.map(cue => ({cue, dialogue: false})),
    ...props.subtitles.map(cue => ({cue, dialogue: true}))]
    .filter(({cue}) => cue.start_frame <= frame && frame < cue.end_frame);
  return <AbsoluteFill style={{backgroundColor: "#101010"}}>
    <OffthreadVideo
      src={compositionMedia(props.picture_file)} muted
      style={{width: "100%", height: "100%", objectFit: "cover"}}
    />
    {props.sound_file && <Audio src={compositionMedia(props.sound_file)}/>}
    {active.map(({cue, dialogue}) => <div key={`${dialogue}-${cue.start_frame}`} style={{
      position: "absolute", top: `${cue.y * 100}%`, left: `${(cue.style?.x ?? 0.5)*100}%`,
      transform: `translate(-50%, -50%) scale(${cue.style?.scale ?? 1})`, boxSizing: cue.style ? "border-box" : undefined, width: "max-content", maxWidth: Math.min(860, 1080 / (cue.style?.scale ?? 1)),
      translate: cue.style?.scale ? bounds(cue.style.x ?? 0.5, 1080, cue.style.scale) + ' ' + bounds(cue.y, 1920, cue.style.scale) : undefined,
      fontFamily: `"${captionFamilies.TIKTOK_SANS}", Arial, sans-serif`, fontWeight: 700,
      textAlign: cue.style?.align ?? "center", lineHeight: 1.16, whiteSpace: "pre-wrap", overflowWrap: "anywhere",
      fontSize: dialogue ? 44 : cue.style?.size ?? 61, color: dialogue || cue.style?.theme === "black" ? "#FFFFFF" : "#101010",
      backgroundColor: dialogue || cue.style?.theme === "black" ? "#131318" : cue.style?.theme === "yellow" ? "#FFE66B" : "#FFFFFF", borderRadius: 22, padding: "12px 22px",
    }}>{cue.text}</div>)}
  </AbsoluteFill>;
}
