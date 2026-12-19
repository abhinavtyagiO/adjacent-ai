from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import AnyHttpUrl, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

from app.crawling.policy import DEFAULT_LIMITS
from app.transcription.schemas import MODEL_REVISION


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env", ".env.local"), extra="ignore")

    pixabay_api_key: SecretStr | None = None
    media_storage_path: Path = Path(".local/media")
    media_storage_backend: Literal["local", "s3"] = "local"
    media_s3_bucket: str = ""
    media_s3_region: str = ""
    media_s3_bucket_owner: str = Field("", pattern=r"^([0-9]{12})?$")
    media_max_bytes: int = Field(64 * 1024 * 1024, ge=1024, le=256 * 1024 * 1024)
    media_process_timeout_seconds: int = Field(45, ge=5, le=180)
    render_timeout_seconds: int = Field(360, ge=15, le=900)
    render_package_path: Path = Path("video-renderer")
    render_browser_executable: Path | None = None
    render_concurrency: int = Field(2, ge=1, le=4)
    production_lease_seconds: int = Field(420, ge=60, le=1800)

    transcription_model_dir: Path = Path(".local/models/faster-whisper-small")
    transcription_model_name: str = Field("small", min_length=1, max_length=100)
    transcription_model_revision: str = Field(MODEL_REVISION, min_length=1, max_length=100)
    transcription_device: Literal["cpu", "cuda"] = "cpu"
    transcription_compute_type: Literal["int8", "float32", "float16", "int8_float16"] = "int8"
    transcription_cpu_threads: int = Field(2, ge=1, le=16)
    transcription_beam_size: int = Field(5, ge=1, le=10)
    transcription_word_timestamps: bool = True
    transcription_vad_filter: bool = True
    transcription_timeout_seconds: int = Field(180, ge=5, le=900)

    media_understanding_enabled: bool = False
    media_understanding_model: str = Field("gpt-6.1-terra", min_length=1, max_length=100)
    media_understanding_timeout_seconds: int = Field(90, ge=10, le=180)

    database_url: str = "postgresql+psycopg://brand:brand@localhost:5432/brand_intelligence"
    extraction_mode: Literal["draft_first", "strict"] = "draft_first"
    app_build_revision: str = ""
    creative_context_max_chars: int = Field(30000, ge=4000, le=60000)
    creative_max_input_tokens: int = Field(20000, ge=4000, le=50000)
    creative_generator_max_output_tokens: int = Field(8000, ge=1024, le=16000)
    creative_evaluator_max_output_tokens: int = Field(4000, ge=1024, le=8000)
    creative_generator_timeout_seconds: float = Field(120, gt=0)
    creative_evaluator_timeout_seconds: float = Field(60, gt=0)
    # Shared creative engine. Confirmation queues recommendations unless disabled.
    creative_workspace_id: UUID | None = None
    ugc_hook_inference_enabled: bool = False
    ugc_mock_enabled: bool = False
    fal_key: SecretStr | None = None
    ugc_live_generation_enabled: bool = False
    ugc_video_provider: Literal["fal", "manual", "mock"] = "fal"
    ugc_video_model: str = "alibaba/happy-wan/prime/reference-to-video"
    ugc_hook_duration_seconds: int = Field(3, ge=2, le=45)
    ugc_generation_seconds: int = Field(3, ge=2, le=45)
    ugc_video_resolution: Literal["480p", "720p", "1080p", "4k"] = "720p"
    ugc_video_aspect_ratio: Literal["9:16", "16:9", "1:1", "3:4", "4:3", "21:9"] = "9:16"
    ugc_video_audio_enabled: bool = False
    ugc_generation_timeout_seconds: int = Field(600, ge=30, le=7200)
    ugc_generation_poll_interval_seconds: int = Field(5, ge=2, le=300)
    ugc_generation_max_attempts: int = Field(1, ge=1, le=10)
    ugc_generation_max_concurrency: int = Field(2, ge=1, le=16)
    ugc_workspace_max_cents: int = Field(0, ge=0)
    ugc_output_cents_per_second: int = Field(0, ge=0)
    ugc_input_cents_per_second: int = Field(0, ge=0)
    ugc_prompt_version: Literal["v1", "v2"] = "v2"
    ugc_max_cents: int = Field(0, ge=0)
    social_workspace_id: UUID | None = None
    social_brand_ids: list[UUID] = Field(default_factory=list)
    social_gateway_secret: SecretStr = SecretStr("")
    social_encryption_key: SecretStr = SecretStr("")
    social_workspace_origin: str = "http://127.0.0.1:3000"
    instagram_publishing_enabled: bool = False
    meta_ads_enabled: bool = False
    meta_ads_delivery_enabled: bool = False
    meta_ads_objectives: list[Literal["AWARENESS", "ENGAGEMENT", "WEBSITE_TRAFFIC"]] = Field(
        default_factory=lambda: ["WEBSITE_TRAFFIC"]
    )
    meta_app_id: str = ""
    meta_login_config_id: str = ""
    meta_app_secret: SecretStr = SecretStr("")
    meta_redirect_uri: str = ""
    meta_graph_version: str = Field("v27.0", pattern=r"^v[0-9]{1,3}\.[0-9]+$")
    creative_recommendations_enabled: bool = True
    creative_recommendations_auto_render: bool = True
    creative_recommendations_account_id: UUID | None = None
    creative_recommendations_model: str | None = None
    creative_recommendations_policy_version: str = Field("1", pattern=r"^[a-zA-Z0-9.-]{1,32}$")
    creative_recommendations_region: str | None = None
    creative_recommendations_channel: str | None = None
    creative_recommendations_duration_seconds: int = Field(15, ge=3, le=60)
    creative_engine_max_duration_seconds: int = Field(60, ge=3, le=60)
    creative_engine_max_moments: int = Field(24, ge=1, le=64)
    creative_engine_relevant_moments: int = Field(16, ge=0, le=64)
    creative_engine_diverse_moments: int = Field(8, ge=0, le=64)
    creative_engine_moments_per_clip: int = Field(2, ge=1, le=8)
    creative_engine_max_backgrounds: int = Field(8, ge=1, le=24)
    creative_engine_max_plans: int = Field(3, ge=1, le=8)
    creative_engine_catalogue_chars: int = Field(12000, ge=1000, le=32000)
    creative_engine_research_chars: int = Field(9000, ge=4000, le=24000)
    creative_engine_planner_input_tokens: int = Field(12000, ge=3000, le=50000)
    creative_engine_evaluator_input_tokens: int = Field(10000, ge=3000, le=50000)
    creative_engine_planner_output_tokens: int = Field(3000, ge=512, le=16000)
    creative_engine_evaluator_output_tokens: int = Field(2000, ge=512, le=8000)
    creative_engine_total_tokens: int = Field(27000, ge=2000, le=100000)
    creative_engine_planner_timeout_seconds: float = Field(120, gt=0, le=300)
    creative_engine_evaluator_timeout_seconds: float = Field(90, gt=0, le=300)
    creative_engine_inference_requests: int = Field(2, ge=0, le=3)
    creative_engine_require_reaction_audio: bool = True
    creative_engine_auto_render_limit: int = Field(1, ge=0, le=8)
    creative_engine_max_staged_bytes: int = Field(192 * 1024 * 1024, ge=1024, le=1024**3)
    creative_engine_original_cache_path: Path | None = None
    llm_provider: str = "openai_chatgpt"
    deepseek_api_key: SecretStr | None = None
    deepseek_model: str = "deepseek-flash"
    deepseek_base_url: AnyHttpUrl = AnyHttpUrl("https://api.deepseek.com")
    openai_api_key: SecretStr | None = None
    openai_model: str = "gpt-4.1-mini"
    openai_api_key_billing_enabled: bool = False
    chatgpt_deployment_mode: Literal["local", "self_hosted", "hosted"] = "local"
    chatgpt_auth_dir: Path = Path(".local/chatgpt")
    chatgpt_redirect_uri: str = "http://127.0.0.1:8000/v1/chatgpt/callback"
    chatgpt_app_name: str = "Adjacent AI"
    chatgpt_http_timeout_seconds: float = Field(20, gt=0, le=60)
    factual_model: str | None = None
    marketing_model: str | None = None
    factual_reasoning_effort: str | None = None
    marketing_reasoning_effort: str | None = None
    factual_max_output_tokens: int = Field(24000, ge=1024, le=32000)
    marketing_max_output_tokens: int = Field(12000, ge=1024, le=32000)
    llm_max_input_tokens: int = Field(50000, ge=1000)
    llm_max_total_tokens: int = Field(160000, ge=1000)
    llm_input_usd_per_million: float | None = Field(None, ge=0)
    llm_output_usd_per_million: float | None = Field(None, ge=0)
    llm_cached_input_usd_per_million: float | None = Field(None, ge=0)
    llm_timeout_seconds: float = Field(90, gt=0)
    factual_timeout_seconds: float | None = Field(None, gt=0)
    marketing_timeout_seconds: float | None = Field(None, gt=0)
    factual_context_max_chars: int = Field(60000, ge=1000, le=140000)
    marketing_context_max_chars: int = Field(18000, ge=1000, le=60000)
    llm_max_attempts: int = Field(1, ge=1, le=5)
    catalog_max_pages: int = Field(3, ge=0, le=10)
    catalog_max_products: int = Field(1000, ge=1, le=5000)
    crawl_category_limits: dict[str, int] = Field(default_factory=lambda: dict(DEFAULT_LIMITS))
    crawl_skip_alternate_locales: bool = True
    crawl_max_stylesheets: int = Field(2, ge=0, le=4)
    crawl_brand_asset_hosts: dict[str, list[str]] = Field(default_factory=dict)
    crawl_max_pages: int = Field(20, ge=1, le=60)
    crawl_max_requests: int = Field(40, ge=1, le=120)
    crawl_max_total_chars: int = Field(140000, ge=1000, le=500000)
    crawl_max_sitemaps: int = Field(4, ge=0, le=10)
    crawl_max_elapsed_seconds: float = Field(90, gt=0)
    crawl_max_links: int = Field(2000, ge=1, le=10000)
    crawl_timeout_seconds: float = Field(15, gt=0)
    crawl_max_bytes: int = Field(2_000_000, ge=1000)
    crawl_max_text_chars: int = Field(12_000, ge=1000, le=30_000)
    job_timeout_seconds: float = Field(420, gt=0)
    job_lease_seconds: int = Field(480, ge=10)
    job_max_attempts: int = Field(1, ge=1, le=5)
    worker_poll_seconds: float = Field(2, gt=0)
    log_level: str = "INFO"
    api_access_token: SecretStr | None = None

    @model_validator(mode="after")
    def s3_location(self):
        if self.media_storage_backend == "s3" and not (
            self.media_s3_bucket and self.media_s3_region and self.media_s3_bucket_owner
        ):
            raise ValueError("Set MEDIA_S3_BUCKET, MEDIA_S3_REGION and MEDIA_S3_BUCKET_OWNER")
        return self

    @field_validator("crawl_category_limits")
    @classmethod
    def category_limits(cls, value):
        if set(value) - set(DEFAULT_LIMITS) or any(not 0 <= v <= 60 for v in value.values()):
            raise ValueError("Unknown crawl category or invalid limit")
        return {**DEFAULT_LIMITS, **value}

    @field_validator("crawl_brand_asset_hosts")
    @classmethod
    def asset_hosts(cls, value):
        from app.crawling.urls import normalize_url

        result = {}
        for company, hosts in value.items():
            normalized = []
            for host in (company, *hosts):
                if any(c in host for c in ("/", ":", "*", "@", "?", "#")):
                    raise ValueError("Brand asset allowlist requires exact public hostnames")
                normalized.append(urlsplit(normalize_url("https://" + host)).hostname)
            result[normalized[0].removeprefix("www.")] = normalized[1:]
        return result

    def stage_timeout(self, stage: str) -> float:
        """Stage overrides retain LLM_TIMEOUT_SECONDS as the backwards-compatible default."""
        return (
            getattr(self, f"{stage if stage != 'facts' else 'factual'}_timeout_seconds", None)
            or self.llm_timeout_seconds
        )

    @field_validator(
        "factual_model",
        "marketing_model",
        "factual_reasoning_effort",
        "marketing_reasoning_effort",
        mode="before",
    )
    @classmethod
    def empty_stage_override(cls, value):
        return None if value == "" else value

    @field_validator("database_url")
    @classmethod
    def postgres_only(cls, value: str) -> str:
        if make_url(value).drivername != "postgresql+psycopg":
            raise ValueError("DATABASE_URL must use postgresql+psycopg; SQLite is unsupported")
        return value

    @field_validator("chatgpt_redirect_uri")
    @classmethod
    def loopback_callback(cls, value):
        parsed = urlsplit(value)
        if parsed.port is not None and not 1 <= parsed.port <= 65535:
            raise ValueError("Invalid ChatGPT callback port")
        if (
            parsed.scheme != "http"
            or parsed.hostname != "127.0.0.1"
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or parsed.path != "/v1/chatgpt/callback"
        ):
            raise ValueError("ChatGPT callbacks must use http://127.0.0.1:PORT/v1/chatgpt/callback")
        return value

    @model_validator(mode="after")
    def lease_exceeds_timeout(self):
        if self.job_lease_seconds <= self.job_timeout_seconds + 10:
            raise ValueError("JOB_LEASE_SECONDS must exceed JOB_TIMEOUT_SECONDS by >10 seconds")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
