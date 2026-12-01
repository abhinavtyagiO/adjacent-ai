import type {CaptionLayerStyle} from "./types";

export const captionFamilies: Record<CaptionLayerStyle["font_family"], string> = {
  TIKTOK_SANS: "Adjacent TikTok Sans",
  PUBLIC_SANS: "Adjacent Public Sans",
  ARIAL: "Adjacent Arial Compatible",
};

let loaded: Promise<void> | undefined;

/** Load the exact same bundled faces in the browser player and offline render. */
export function loadCaptionFonts(): Promise<void> {
  loaded ??= Promise.all([
    add("TIKTOK_SANS", 400, new URL("./fonts/tiktok-sans-regular.woff2", import.meta.url)),
    add("TIKTOK_SANS", 600, new URL("./fonts/tiktok-sans-semibold.woff2", import.meta.url)),
    add("TIKTOK_SANS", 700, new URL("./fonts/tiktok-sans-bold.woff2", import.meta.url)),
    add("TIKTOK_SANS", 800, new URL("./fonts/tiktok-sans-extrabold.woff2", import.meta.url)),
    add("PUBLIC_SANS", 400, new URL("./fonts/public-sans-regular.woff2", import.meta.url)),
    add("PUBLIC_SANS", 600, new URL("./fonts/public-sans-semibold.woff2", import.meta.url)),
    add("PUBLIC_SANS", 700, new URL("./fonts/public-sans-bold.woff2", import.meta.url)),
    add("PUBLIC_SANS", 800, new URL("./fonts/public-sans-extrabold.woff2", import.meta.url)),
    add("ARIAL", 400, new URL("./fonts/liberation-sans-regular.ttf", import.meta.url)),
    add("ARIAL", 700, new URL("./fonts/liberation-sans-bold.ttf", import.meta.url)),
  ]).then(() => undefined);
  return loaded;
}

async function add(family: CaptionLayerStyle["font_family"], weight: number, url: URL) {
  const face = new FontFace(captionFamilies[family], `url("${url}")`, {weight: String(weight)});
  document.fonts.add(await face.load());
}
