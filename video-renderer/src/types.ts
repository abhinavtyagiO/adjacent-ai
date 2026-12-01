/** The worker validates these fields with VideoPlan before passing them to Remotion. */
export type FrameText = {text: string; start_frame: number; end_frame: number};
export type CaptionPosition = {x: number; y: number};
export type CaptionLayerStyle = {
  preset: "SOCIAL_WHITE" | "SOCIAL_OUTLINE" | "SOCIAL_DARK" | "LEGACY";
  font_family: "TIKTOK_SANS" | "PUBLIC_SANS" | "ARIAL";
  font_weight: 400 | 600 | 700 | 800;
  font_size: number;
  color: string;
  background: string;
  background_enabled: boolean;
  border_radius: number;
  alignment: "LEFT" | "CENTER" | "RIGHT";
  max_width: number;
  line_height: number;
  stroke_color: string;
  stroke_width: number;
};
export type CaptionLayer = {
  id: string;
  type: "TEXT";
  anchor: "CENTER";
  start_frame: number;
  end_frame: number;
  position: CaptionPosition;
  style: CaptionLayerStyle;
};
export type CaptionLayout = {
  version: 1;
  timing: "APPROVED" | "CUSTOM";
  layers: CaptionLayer[];
};

export type RenderProps = {
  schema_version: 1;
  template_version: 1;
  template: "TEXT_OVER_BROLL" | "PRODUCT_REVEAL";
  width: 1080;
  height: 1920;
  fps: 30;
  duration_frames: number;
  fit: "cover" | "contain";
  audio: "SILENT" | "BACKGROUND";
  style: {
    position: "TOP" | "CENTER" | "BOTTOM";
    font_size: number;
    color: string;
    backdrop: string;
    safe_margin: number;
  };
  captions: FrameText[];
  caption_layout?: CaptionLayout | null;
  brand_label: string | null;
  cta_overlay: string | null;
  background_file: string | null;
  product_files: {file: string; start_frame: number; end_frame: number}[];
};
