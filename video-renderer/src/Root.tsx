import {useEffect, useState} from "react";
import {Composition, registerRoot, useDelayRender} from "remotion";
import {loadCaptionFonts} from "./caption-fonts";
import {captionCollisions} from "./caption-layout";
import {LayeredCreative, type LayeredProps} from "./templates/LayeredCreative";
import {ProductReveal} from "./templates/ProductReveal";
import {TextOverBroll} from "./templates/TextOverBroll";
import type {RenderProps} from "./types";

const defaults: RenderProps = {
  schema_version: 1, template_version: 1, template: "TEXT_OVER_BROLL",
  width: 1080, height: 1920, fps: 30, duration_frames: 450, fit: "cover",
  audio: "SILENT", style: {
    position: "BOTTOM", font_size: 66, color: "#FFFFFF",
    backdrop: "#101010", safe_margin: 96,
  },
  captions: [], brand_label: null, cta_overlay: null, background_file: "background.mp4",
  product_files: [],
};

/** Hold the render until local fonts are ready and simultaneous captions have been checked. */
function RenderComposition(props: RenderProps) {
  const {delayRender, continueRender, cancelRender} = useDelayRender();
  const [ready, setReady] = useState(!props.caption_layout);
  const [handle] = useState(() => props.caption_layout ? delayRender("Loading caption fonts") : null);
  useEffect(() => {
    if (handle === null) return;
    void loadCaptionFonts().then(() => {
      if (captionCollisions(props).length) throw new Error("Simultaneous caption boxes overlap");
      setReady(true);
    }).catch(() => cancelRender(new Error("Check caption fonts and simultaneous layer placement")));
  }, [handle, props, cancelRender]);
  useEffect(() => {
    if (ready && handle !== null) continueRender(handle);
  }, [ready, handle, continueRender]);

  if (!ready) return null;
  return props.template === "TEXT_OVER_BROLL" ? <TextOverBroll {...props}/> : <ProductReveal {...props}/>;
}

function Root() {
  const metadata = ({props}: {props: RenderProps}) => ({durationInFrames: props.duration_frames});
  const layered: LayeredProps = {
    schema_version: 2, template_version: 1, duration_frames: 450,
    picture_file: "picture.mp4", sound_file: null, captions: [], subtitles: [],
  };
  return <>
    <Composition id="LayeredCreative" component={LayeredCreative}
      width={1080} height={1920} fps={30} durationInFrames={450}
      defaultProps={layered} calculateMetadata={({props}) => ({durationInFrames: props.duration_frames})}/>
    <Composition id="TextOverBroll" component={RenderComposition}
      width={1080} height={1920} fps={30} durationInFrames={450}
      defaultProps={defaults} calculateMetadata={metadata}/>
    <Composition id="ProductReveal" component={RenderComposition}
      width={1080} height={1920} fps={30} durationInFrames={450}
      defaultProps={{...defaults, template: "PRODUCT_REVEAL", background_file: null}}
      calculateMetadata={metadata}/>
  </>;
}

registerRoot(Root);
