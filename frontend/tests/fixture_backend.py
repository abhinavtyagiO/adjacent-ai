"""Run the real API, PostgreSQL and render worker with offline inference and sources."""

import asyncio
import os
import shutil
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urljoin
from uuid import uuid4

import uvicorn
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.engine import make_url

from alembic import command
from app.config import get_settings
from app.creative.engine.schemas import EvaluationResult, HookBatch
from app.creative.engine.service import queue_on_confirmation
from app.creative.engine.worker import RunWorker
from app.creative.models import Campaign, CreativeConcept, CreativeJob, ResearchSnapshot
from app.creative.schemas import CampaignBrief
from app.creative.worker import CreativeWorker
from app.db import session_factory
from app.enrichment import Document, SourceBundle
from app.media_library.intake import Intake, library_for
from app.media_library.schemas import Permissions
from app.models import Brand, ExtractionJob, Profile, now
from app.schemas import BIP, DraftFactualResult, DraftMarketingResult
from app.social.meta import provider as social_provider
from app.video.models import RenderJob, VideoArtifact, VideoSpec
from app.video.pixabay import PixabayMediaProvider, parse_candidates
from app.video.production import ProductionWorker
from app.video.worker import RenderWorker
from app.worker import ExtractionWorker
from tests.creative_helpers import MockCreativeTransport
from tests.social_fixture import GATEWAY_KEY, GraphFixture

FIXTURE_BRAND = "https://orbit-stationery.example/"
SECOND_BRAND = "https://green-trail.example/"


def seed(database: str, media: Path):
    """Insert a saved workspace for dashboard and navigation tests."""
    preview = media / "fixture-preview.jpg"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=0x6251b9:s=180x320",
            "-frames:v",
            "1",
            "-threads",
            "1",
            "-update",
            "1",
            str(preview),
        ],
        check=True,
        timeout=15,
    )
    with session_factory(database).begin() as session:
        if session.scalar(select(Brand.id).where(Brand.website_url == FIXTURE_BRAND)):
            return
        brand = Brand(name="Orbit Stationery", website_url=FIXTURE_BRAND, revision=1)
        session.add(brand)
        session.flush()
        second = Brand(name="Green Trail", website_url=SECOND_BRAND, revision=0)
        source = ExtractionJob(brand_id=brand.id, base_revision=0, status="SUCCEEDED")
        brief = CampaignBrief(
            objective="Awareness", audience="Desk planners", target_platform="Instagram Reels"
        )
        campaign = Campaign(brand_id=brand.id, brief=brief.model_dump(mode="json"), revision=1)
        session.add_all([second, source, campaign])
        session.flush()
        profile = BIP.model_validate(
            {"brand_identity": {"name": brand.name, "website_url": FIXTURE_BRAND}}
        )
        session.add(
            Profile(
                brand_id=brand.id,
                status="DRAFT",
                source_job_id=source.id,
                sections=profile.model_dump(mode="json"),
            )
        )
        research = ResearchSnapshot(
            campaign_id=campaign.id,
            brand_revision=1,
            campaign_revision=1,
            source_job_id=source.id,
            payload={"brief": brief.model_dump(mode="json")},
        )
        session.add(research)
        session.flush()
        generation = CreativeJob(
            campaign_id=campaign.id,
            research_id=research.id,
            status="SUCCEEDED",
            model="fixture",
        )
        session.add(generation)
        session.flush()
        content = {"title": "Make space for a fresh page"}
        concept = CreativeConcept(
            campaign_id=campaign.id,
            job_id=generation.id,
            candidate_key="fresh-page",
            content=content,
            original_content=content,
            validation={"eligible": True},
        )
        session.add(concept)
        session.flush()
        spec = VideoSpec(campaign_id=campaign.id, concept_id=concept.id, payload={})
        session.add(spec)
        session.flush()
        render = RenderJob(
            spec_id=spec.id,
            spec_revision=1,
            status="SUCCEEDED",
            inputs={"duration_frames": 450, "fps": 30},
        )
        session.add(render)
        session.flush()
        session.add(
            VideoArtifact(
                id=render.id,
                output_key="fixture-only.mp4",
                thumbnail_key=preview.name,
                metadata_json={},
            )
        )


class FixtureWebsite:
    async def collect(self, website_url):
        product_url = urljoin(website_url, "products/focus-timer")
        return SourceBundle(
            [
                Document(
                    product_url,
                    "Focus Map offers Focus Timer for planning study sessions. "
                    "Focus Timer lets students set a study interval and temporarily block apps.",
                    now(),
                    "Focus Timer",
                    metadata={"products": [{"name": "Focus Timer", "url": product_url}]},
                )
            ],
            coverage={"requested_pages": 1, "saved_pages": 1},
        )


class FixtureOnboarding:
    name = "mock"
    model = "fixture-only"

    async def extract_facts(self, website_url, sources):
        return DraftFactualResult(
            profile={
                "brand_identity": {
                    "name": "Focus Map",
                    "website_url": website_url,
                    "description": "Planning tools for study sessions.",
                },
                "offerings": [
                    {
                        "name": "Focus Timer",
                        "kind": "PRODUCT",
                        "url": sources.documents[0].url,
                        "description": "A timer for planning study sessions",
                        "features": ["Set a study interval", "Temporarily block apps"],
                        "benefits": ["Set aside time to study"],
                        "pricing_tiers": [
                            {
                                "name": "Focus Free",
                                "pricing": {
                                    "model": "Free",
                                    "amount": "0",
                                    "currency": "USD",
                                    "billing_period": "month",
                                    "details": "Free forever",
                                    "pricing_url": sources.documents[0].url,
                                },
                            },
                            {
                                "name": "Focus Pro",
                                "pricing": {
                                    "amount": "12",
                                    "currency": "USD",
                                    "billing_period": "month",
                                },
                                "features": ["Advanced blocks"],
                            },
                            {
                                "name": "Teams",
                                "pricing": {"model": "Contact for pricing"},
                                "features": ["Shared focus settings"],
                            },
                        ],
                    }
                ],
            },
        )

    async def infer_marketing(self, profile, sources, selected_offering_key=None):
        return DraftMarketingResult(
            customer_personas_and_audience_segments={
                "segments": [{"name": "Students", "description": "People planning study time"}],
            },
            customer_psychology={
                "motivations": ["Protect a planned reading session"],
                "objections": ["Need access to essential apps"],
            },
            creative_context={
                "creative_angles": ["Show a study interval with fewer interruptions"]
            },
        )


def fixture_stock(provider, _query, media_type):
    """Use a normalized Pixabay-shaped result without making outbound requests."""
    return parse_candidates(
        {
            "hits": [
                {
                    "id": 190326,
                    "pageURL": "https://pixabay.com/videos/study-desk-190326/",
                    "user": "Fixture contributor",
                    "tags": "study desk, desk, studying, study, book, notebook, phone, education",
                    "duration": 12,
                    "videos": {
                        "medium": {
                            "url": "https://cdn.pixabay.com/video/fixture.mp4",
                            "size": 100000,
                            "width": 720,
                            "height": 1280,
                        },
                    },
                },
            ],
        },
        media_type,
        provider.max_bytes,
    ), None


def prepare_stock(clip, color="0x334454"):
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color={color}:s=720x1280:r=30:d=12",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-threads",
            "2",
            "-metadata",
            f"comment={clip.parent.name}",
            str(clip),
        ],
        check=True,
        timeout=15,
    )


async def drain(process_once, stop):
    while not stop.is_set():
        await process_once()
        await asyncio.sleep(0.15)


def specify_visual_direction(result):
    result.candidates[0].b_roll = [
        "Close-up of a study desk with an open book, notebook and phone."
    ]


class FixtureEngine:
    """Return a timed plan using the actual frozen profile and eligible example footage."""

    name = "openai_chatgpt"

    def __init__(self, settings):
        self.settings = settings

    async def request_structured(self, payload, schema, _prompt, _stage, _model, _effort, _tokens):
        if schema is HookBatch:
            return {
                "hooks": [
                    dict(
                        pattern_id="seed.discovery",
                        text="POV: Your thumb opens Instagram before the textbook.",
                    )
                ]
            }
        if schema is EvaluationResult:
            return {
                "assessments": [
                    {
                        "key": plan["key"],
                        "decision": "SELECT",
                        "purpose_fit": "SUPPORTED",
                        "copy_grounding": "SUPPORTED",
                        "media_fit": "SUPPORTED",
                        "background_fit": "SUPPORTED",
                        "timing": "SUPPORTED",
                        "opening_second": "SUPPORTED",
                        "hook_media_alignment": "SUPPORTED",
                        "pacing": "SUPPORTED",
                        "storytelling": "SUPPORTED",
                        "payoff_fit": "SUPPORTED",
                        "reason": "The captions connect planning time with the study setting.",
                        "counterevidence": None,
                    }
                    for plan in payload["plans"]
                ],
                "overlap_groups": [],
                "no_fit_reason": None,
            }
        brief = payload["research"]["brief"]
        if brief["objective"] == "Fixture no fit":
            return {"plans": [], "no_fit_reason": "No suitable treatment for this message"}
        proof = next(
            (
                item
                for item in payload["research"]["items"]
                if item["proof_scope"] == "BRAND" and item["capability"]
            ),
            None,
        ) or next(
            item for item in payload["research"]["items"] if item["proof_scope"] == "OFFERING"
        )
        duration_policy = payload["research"]["duration_policy"]
        duration = (
            3600 if duration_policy["mode"] == "FLEXIBLE" else duration_policy["preferred_ms"]
        )

        def times(start, end):
            return {"start_ms": start, "end_ms": end}

        hook = "Make room for a study session"
        return {
            "plans": [
                {
                    "key": "study-session",
                    "starting_point": "BRAND",
                    "purpose": "Help students plan a study interval.",
                    "objective": brief["objective"] or "Awareness",
                    "audience": brief["audience"] or "Students",
                    "audience_origin": "BRIEF" if brief["audience"] else "HYPOTHESIS",
                    "audience_response": "Think about their next study session.",
                    "offering_key": brief["offering_key"] or proof.get("offering_key"),
                    "evidence_ids": [proof["id"]],
                    "format": "TEXT_OVER_BACKGROUND",
                    "duration_ms": duration,
                    "mechanism": "Relatable use case",
                    "driver": "RELEVANCE",
                    "hook": hook,
                    "alternative_hooks": [],
                    "payoff": "Plan your next study interval.",
                    "cta": None,
                    "beats": [
                        {
                            "role": role,
                            "visual": "Study desk",
                            "output": times(start, end),
                            "caption": caption,
                            "caption_time": times(start, end),
                            "anchor_ref": None,
                            "anchor_frame_id": None,
                            "anchor_output_ms": None,
                        }
                        for role, start, end, caption in [
                            ("HOOK", 0, 2200, hook),
                            ("PAYOFF", 2200, duration, "Plan time to focus"),
                        ]
                    ],
                    "slots": [
                        {
                            "role": "BACKGROUND",
                            "ref": "b1",
                            "source": times(0, duration),
                            "output": times(0, duration),
                            "audio": "MUTE",
                            "segment_ids": [],
                        }
                    ],
                    "claims": [],
                    "fit_reason": "The caption ties the study setting to planning time.",
                }
            ],
            "no_fit_reason": None,
        }


def fixture_library(factory, settings, stock, alternative):
    """Store two reusable private backgrounds with test grants."""
    grants = Permissions(
        private_draft=True,
        private_authorization_ref="synthetic test footage",
        workspace_ids=[settings.creative_workspace_id],
    ).model_dump(mode="json")
    with factory() as session:
        library = library_for(session, None)
        for path in (stock, alternative):
            Intake(session, settings).ingest(
                library,
                path,
                "BACKGROUND",
                {"source_type": "UPLOAD", "source_identity": path.name},
                "Portrait study desk",
                [],
                grants,
                {"test_fixture": True},
            )


def offline_app(database, stock):
    from app.main import create_app

    settings = get_settings()
    factory = session_factory(database)
    if os.getenv("UGC_BROWSER"):
        from tests.test_silent_ugc import setup_library

        setup_library(factory, settings, stock.parent)
    extraction = ExtractionWorker(factory, settings, FixtureWebsite(), FixtureOnboarding())
    creative = CreativeWorker(
        factory, settings, MockCreativeTransport(settings, on_generate=specify_visual_direction)
    )
    engine = RunWorker(factory, settings, FixtureEngine(settings))
    alternative = stock.with_name("second-background.mp4")
    prepare_stock(alternative, "0x80573e")
    fixture_library(factory, settings, stock, alternative)
    render = RenderWorker(factory, settings)
    production = ProductionWorker(factory, settings)

    async def render_once():
        await asyncio.to_thread(render.process_once)

    async def produce_once():
        await asyncio.to_thread(production.process_once)

    def download_stock(_provider, _candidate, destination):
        shutil.copyfile(stock, destination)

    def queue_selected_profile(session, brand):
        if brand.website_url.startswith("https://engine-auto-"):
            queue_on_confirmation(session, brand)

    @asynccontextmanager
    async def lifespan(_app):
        stop = asyncio.Event()
        with (
            patch("app.api.routes.extraction_binding", return_value={}),
            patch("app.ugc.adapt.extraction_binding", return_value={}),
            patch("app.creative.routes.extraction_binding", return_value={}),
            patch("app.creative.engine.routes.extraction_binding", return_value={}),
            patch("app.creative.engine.service.queue_on_confirmation", queue_selected_profile),
            patch.object(PixabayMediaProvider, "_request_search", fixture_stock),
            patch.object(PixabayMediaProvider, "download", download_stock),
        ):
            tasks = [
                asyncio.create_task(drain(run, stop))
                for run in (
                    extraction.process_once,
                    creative.process_once,
                    engine.process_once,
                    produce_once,
                    render_once,
                )
            ]
            try:
                yield
            finally:
                stop.set()
                await asyncio.gather(*tasks)

    app = create_app()
    app.dependency_overrides[social_provider] = GraphFixture().provider
    app.router.lifespan_context = lifespan
    return app


def main():
    database = os.environ.get("TEST_DATABASE_URL")
    if not database:
        raise SystemExit(
            "Set TEST_DATABASE_URL to the dedicated PostgreSQL _frontend_test database"
        )
    parsed = make_url(database)
    if parsed.drivername != "postgresql+psycopg" or not parsed.database.endswith("_frontend_test"):
        raise SystemExit(
            "Playwright requires a dedicated PostgreSQL database ending _frontend_test"
        )
    with TemporaryDirectory(prefix="adjacent-frontend-fixture-") as media:
        os.environ.update(
            {
                "DATABASE_URL": database,
                "MEDIA_STORAGE_PATH": media,
                "LLM_PROVIDER": "openai_chatgpt",
                "UGC_HOOK_INFERENCE_ENABLED": "true" if os.getenv("UGC_BROWSER_AI") else "false",
                "EXTRACTION_MODE": "draft_first",
                "LLM_MAX_ATTEMPTS": "1",
                "JOB_MAX_ATTEMPTS": "1",
                "PIXABAY_API_KEY": "browser-fixture-key",
                "MEDIA_STORAGE_BACKEND": "local",
                "CREATIVE_WORKSPACE_ID": str(uuid4()),
                "CREATIVE_RECOMMENDATIONS_ENABLED": "true",
                "CREATIVE_RECOMMENDATIONS_AUTO_RENDER": "true",
                "CREATIVE_RECOMMENDATIONS_DURATION_SECONDS": "6",
                "CREATIVE_ENGINE_AUTO_DRAFT_REVIEWABLE": "true",
            }
        )
        get_settings.cache_clear()
        command.upgrade(Config("alembic.ini"), "head")
        seed(database, Path(media))
        with session_factory(database)() as session:
            brand = session.scalar(select(Brand.id).where(Brand.website_url == FIXTURE_BRAND))
        os.environ.update(
            {
                "SOCIAL_WORKSPACE_ID": os.environ["CREATIVE_WORKSPACE_ID"],
                "SOCIAL_BRAND_IDS": f'["{brand}"]',
                "SOCIAL_GATEWAY_SECRET": GATEWAY_KEY,
                "SOCIAL_ENCRYPTION_KEY": "YWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWE=",
                "SOCIAL_WORKSPACE_ORIGIN": "http://127.0.0.1:3016",
                "META_APP_ID": "123",
                "META_LOGIN_CONFIG_ID": "456",
                "META_APP_SECRET": "offline-secret",
                "META_REDIRECT_URI": "https://fixture.example/v1/integrations/meta/oauth/callback",
            }
        )
        get_settings.cache_clear()
        stock = Path(media) / "fixture-stock.mp4"
        prepare_stock(stock)
        uvicorn.run(offline_app(database, stock), host="127.0.0.1", port=8016, access_log=False)


if __name__ == "__main__":
    main()
