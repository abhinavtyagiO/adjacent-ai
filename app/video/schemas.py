"""Input and immutable VideoSpec contracts shared by the API and render worker."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StrictBool, model_validator

from app.creative.schemas import MIN_VIDEO_SECONDS, SequentialCaptions, SingleCaption
from app.schemas import Schema
from app.video.captions import minimum_frames

TEMPLATE_VERSION = 1
SPEC_VERSION = 1
RENDERER_VERSION = "1.1.0"
Color = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]
ShortText = Annotated[str, Field(min_length=1, max_length=180)]
CaptionCopy = SingleCaption | SequentialCaptions


class CaptionStyle(Schema):
    position: Literal["TOP", "CENTER", "BOTTOM"] = "BOTTOM"
    font_size: int = Field(66, ge=44, le=76)
    color: Color = "#FFFFFF"
    backdrop: Color = "#101010"
    safe_margin: int = Field(96, ge=72, le=140)


class CaptionPosition(Schema):
    x: float = Field(ge=0, le=1, allow_inf_nan=False)
    y: float = Field(ge=0, le=1, allow_inf_nan=False)


class CaptionLayerStyle(Schema):
    preset: Literal["SOCIAL_WHITE", "SOCIAL_OUTLINE", "SOCIAL_DARK", "LEGACY"] = "SOCIAL_WHITE"
    font_family: Literal["TIKTOK_SANS", "PUBLIC_SANS", "ARIAL"] = "TIKTOK_SANS"
    font_weight: Literal[400, 600, 700, 800] = 700
    font_size: int = Field(64, ge=32, le=96)
    color: Color = "#111111"
    background: Color = "#FFFFFF"
    background_enabled: StrictBool = True
    border_radius: int = Field(20, ge=0, le=64)
    alignment: Literal["LEFT", "CENTER", "RIGHT"] = "CENTER"
    max_width: float = Field(0.85, ge=0.4, le=0.94)
    line_height: float = Field(1.2, ge=1.05, le=1.5)
    stroke_color: Color = "#101010"
    stroke_width: int = Field(0, ge=0, le=8)

    @model_validator(mode="before")
    @classmethod
    def preset_defaults(cls, style):
        """Expand a preset while preserving explicit style overrides in API requests."""
        if not isinstance(style, dict):
            return style
        if style.get("preset") == "SOCIAL_OUTLINE":
            return {"color": "#FFFFFF", "background_enabled": False, "stroke_width": 6, **style}
        if style.get("preset") == "SOCIAL_DARK":
            return {"color": "#FFFFFF", "background": "#101010", **style}
        if style.get("preset") == "LEGACY":
            return {"color": "#FFFFFF", "background": "#101010", "font_family": "ARIAL", **style}
        return style

    @model_validator(mode="after")
    def supported_weight(self):
        if self.font_family == "ARIAL" and self.font_weight not in (400, 700):
            raise ValueError("The compatible Arial face supports regular and bold")
        return self


class CaptionLayer(Schema):
    """A stable reference to one caption in the frozen approved track."""

    id: Annotated[str, Field(pattern=r"^caption-00[1-4]$")]
    type: Literal["TEXT"] = "TEXT"
    start_frame: int = Field(ge=0, le=1799)
    end_frame: int = Field(ge=1, le=1800)
    position: CaptionPosition
    anchor: Literal["CENTER"] = "CENTER"
    style: CaptionLayerStyle = Field(default_factory=CaptionLayerStyle)


class CaptionLayout(Schema):
    version: Literal[1] = 1
    timing: Literal["APPROVED", "CUSTOM"] = "APPROVED"
    layers: list[CaptionLayer] = Field(min_length=1, max_length=4)


class CaptionRenderRequest(Schema):
    expected_revision: int = Field(ge=1)
    layout: CaptionLayout
    confirm_timing_changes: StrictBool = False
    fit: Literal["cover", "contain"] | None = None


class DisplayOptions(Schema):
    style: CaptionStyle = Field(default_factory=CaptionStyle)
    fit: Literal["cover", "contain"] = "cover"
    brand_label: ShortText | None = None
    cta_overlay: ShortText | None = None
    audio: Literal["SILENT", "BACKGROUND"] = "SILENT"


class CreateVideoSpec(DisplayOptions):
    expected_concept_revision: int = Field(ge=1)
    template: Literal["TEXT_OVER_BROLL", "PRODUCT_REVEAL"] = "TEXT_OVER_BROLL"
    background_asset_id: UUID | None = None
    product_asset_ids: list[UUID] = Field(default_factory=list, max_length=5)
    final_captions: CaptionCopy | None = None
    confirm_legacy_captions: StrictBool = False
    confirm_media_use: StrictBool

    @model_validator(mode="after")
    def template_assets(self):
        if self.template == "TEXT_OVER_BROLL" and (
            self.background_asset_id is None or self.product_asset_ids
        ):
            raise ValueError("Text over B-roll requires one video and no product images")
        if self.template == "PRODUCT_REVEAL" and (
            self.background_asset_id is not None
            or not self.product_asset_ids
            or len(set(self.product_asset_ids)) != len(self.product_asset_ids)
            or self.audio != "SILENT"
        ):
            raise ValueError("Product reveal requires distinct authorized images and silent audio")
        return self


class OptionChanges(Schema):
    style: CaptionStyle | None = None
    fit: Literal["cover", "contain"] | None = None
    brand_label: ShortText | None = None
    cta_overlay: ShortText | None = None
    audio: Literal["SILENT", "BACKGROUND"] | None = None


class VideoSpecPatch(Schema):
    expected_revision: int = Field(ge=1)
    changes: OptionChanges
    confirm_media_use: StrictBool = False


class ImportStock(Schema):
    search_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    provider_asset_id: str = Field(pattern=r"^[1-9][0-9]{0,18}$")
    media_type: Literal["IMAGE", "VIDEO"]
    confirm_rights: StrictBool


class RenderRequest(Schema):
    expected_revision: int = Field(ge=1)


class FrameText(Schema):
    text: ShortText
    start_frame: int = Field(ge=0)
    end_frame: int = Field(gt=0)


class AssetRef(Schema):
    asset_id: UUID
    content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    render_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    object_key: str
    extension: Literal["mp4", "webm", "jpg", "png", "webp"]


class ProductScene(Schema):
    asset: AssetRef
    start_frame: int = Field(ge=0)
    end_frame: int = Field(gt=0)


class VideoPlan(DisplayOptions):
    schema_version: Literal[1] = SPEC_VERSION
    template_version: Literal[1] = TEMPLATE_VERSION
    renderer_version: Literal["1.0.0", "1.1.0"] = "1.0.0"
    template: Literal["TEXT_OVER_BROLL", "PRODUCT_REVEAL"]
    brand_id: UUID
    campaign_id: UUID
    campaign_revision: int = Field(ge=1)
    concept_id: UUID
    concept_revision: int = Field(ge=1)
    background: AssetRef | None = None
    products: list[ProductScene] = Field(default_factory=list, max_length=5)
    width: Literal[1080] = 1080
    height: Literal[1920] = 1920
    fps: Literal[30] = 30
    duration_frames: int = Field(ge=30 * MIN_VIDEO_SECONDS, le=1800, multiple_of=30)
    format: Literal["MP4"] = "MP4"
    codec: Literal["H264"] = "H264"
    pixel_format: Literal["yuv420p"] = "yuv420p"
    caption_treatment: Literal["SINGLE_CAPTION", "SEQUENTIAL_CAPTIONS"]
    captions: list[FrameText] = Field(min_length=1, max_length=4)
    caption_layout: CaptionLayout | None = None

    @model_validator(mode="after")
    def check_timeline(self):
        if self.template == "TEXT_OVER_BROLL" and (not self.background or self.products):
            raise ValueError("Text over B-roll requires one background")
        if self.template == "PRODUCT_REVEAL":
            if self.background or not self.products or self.audio != "SILENT":
                raise ValueError("Product reveal requires silent product images")
            cursor = 0
            for scene in self.products:
                if scene.start_frame != cursor or scene.end_frame - cursor < 40:
                    raise ValueError("Product scenes need ordered ranges of at least 40 frames")
                cursor = scene.end_frame
            if cursor != self.duration_frames:
                raise ValueError("Product scenes must cover the video")
        expected = {1, 2} if self.caption_treatment == "SINGLE_CAPTION" else {4}
        if len(self.captions) not in expected:
            raise ValueError("Caption count does not match the treatment")
        cursor = 0
        for caption in self.captions:
            if caption.start_frame != cursor or caption.end_frame <= cursor:
                raise ValueError("Caption frames must be continuous and ordered")
            cursor = caption.end_frame
        if cursor != self.duration_frames:
            raise ValueError("Caption timeline must cover the requested duration")
        if self.caption_layout:
            self.check_caption_layout(self.caption_layout)
        return self

    def check_caption_layout(self, layout: CaptionLayout):
        """Validate references and timing separately from the frozen copy."""
        expected_ids = [f"caption-{index:03d}" for index in range(1, len(self.captions) + 1)]
        if [layer.id for layer in layout.layers] != expected_ids:
            raise ValueError("The layout must reference every approved caption once, in order")
        for layer, caption in zip(layout.layers, self.captions, strict=True):
            if layer.end_frame > self.duration_frames or layer.end_frame <= layer.start_frame:
                raise ValueError("Caption layers must fit within the video")
            if layout.timing == "APPROVED" and (
                layer.start_frame != caption.start_frame or layer.end_frame != caption.end_frame
            ):
                raise ValueError("Mark timing as custom before changing an approved caption range")
            if layer.end_frame - layer.start_frame < minimum_frames(caption.text):
                raise ValueError("Each caption layer needs enough reading time")
        for index, layer in enumerate(layout.layers):
            for earlier in layout.layers[:index]:
                if layer.start_frame < earlier.start_frame:
                    raise ValueError("Caption layers must enter in the approved narrative order")
                if layer.start_frame < earlier.end_frame and layer.position == earlier.position:
                    raise ValueError("Simultaneous captions must have different positions")
