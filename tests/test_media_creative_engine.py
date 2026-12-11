"""Exercise both real API entry points against saved BIP fixtures and PostgreSQL."""

import json
import os
import shutil
from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from app.config import Settings, get_settings
from app.creative.engine.inference import (
    EVALUATOR,
    planner_payload,
    prompt_media,
    recovery_payload,
    stage_catalogue,
)
from app.creative.engine.models import CreativeRun, CreativeRunCall
from app.creative.engine.retrieval import diverse_order, moment_choice, permitted_modes
from app.creative.engine.schemas import (
    EvaluationResult,
    Plan,
    PlannerResult,
    QualityAssessment,
    RefinementResult,
)
from app.creative.engine.validation import (
    caption_deficits,
    decide,
    default_foreground_audio,
    layer_format,
    proof_scope,
    validate_plan,
)
from app.creative.engine.worker import RunWorker
from app.errors import DomainError
from app.media_library.intake import Intake, library_for
from app.media_library.schemas import Permissions
from app.media_understanding.models import MomentVersion, UnderstandingJob, VisualEvidence
from app.models import ExtractionJob, Profile, now
from app.transcription.models import MachineTranscript, MediaAnalysis
from app.video import layered_render
from app.video.layered import VideoPlanV2
from app.video.models import MediaAsset, RenderJob
from app.video.pixabay import LICENSE, PixabayMediaProvider
from app.video.process import run_local
from app.video.storage import LocalStorage
from app.video.worker import RenderWorker
from evaluations.creative_engine import export
from tests.test_creative_workflow import campaign, seed
from tests.test_video import create_clip, rendered_rgb


def test_saved_opal_plan_corrects_format_but_still_rejects_scope_and_padding():
    path = Path(__file__).parent / "fixtures" / "opal_creative_rejection.json"
    fixture = json.loads(path.read_text())
    plan = Plan.model_validate(fixture["plan"])
    research, catalogue = fixture["research"], fixture["catalogue"]

    def blocks(candidate):
        return {
            f["code"]
            for f in validate_plan(candidate, research, catalogue)
            if f["severity"] == "BLOCK"
        }

    assert blocks(plan) == {
        "FORMAT_ROLES",
        "CLAIM_EVIDENCE_INVALID",
        "UNGROUNDED_PAYOFF",
        "STATIC_PADDING",
    }
    assert layer_format(plan) == "KEYED_REACTION"
    corrected = plan.model_copy(update={"format": layer_format(plan)})
    assert blocks(corrected) == {"CLAIM_EVIDENCE_INVALID", "UNGROUNDED_PAYOFF", "STATIC_PADDING"}
    brand_proof = next(item for item in research["items"] if proof_scope(item) == "BRAND")
    scoped_proof = next(item for item in research["items"] if proof_scope(item) == "OFFERING")
    assert brand_proof["id"] == plan.claims[0].evidence_ids[0]
    brand_treatment = corrected.model_copy(update={"offering_key": None})
    assert blocks(brand_treatment) == {"STATIC_PADDING"}
    wrong_direction = brand_treatment.model_copy(update={"evidence_ids": [scoped_proof["id"]]})
    assert "UNGROUNDED_PAYOFF" in blocks(wrong_direction)


def test_weak_first_second_requires_review_and_cannot_auto_select():
    assessment = QualityAssessment(
        key="short",
        decision="SELECT",
        purpose_fit="SUPPORTED",
        copy_grounding="SUPPORTED",
        media_fit="SUPPORTED",
        background_fit="NOT_APPLICABLE",
        timing="SUPPORTED",
        opening_second="WEAK",
        hook_media_alignment="SUPPORTED",
        pacing="SUPPORTED",
        storytelling="SUPPORTED",
        payoff_fit="SUPPORTED",
        reason="Starts on an inactive shot.",
        counterevidence=None,
    )
    assert decide(SimpleNamespace(slots=[]), assessment, []) == "NEEDS_REVIEW"


def test_stock_background_stays_within_brand_and_recorded_permissions():
    brand = uuid4()
    asset = SimpleNamespace(
        brand_id=brand,
        status="READY",
        source_type="PIXABAY",
        media_type="VIDEO",
        purpose="BACKGROUND",
        permissions={"commercial_picture": True},
        details={
            "usage_permission": "CAMPAIGN_RENDER",
            "license_url": LICENSE,
            "source_url": "https://pixabay.com/videos/desk-42/",
        },
    )
    assert permitted_modes(asset, brand, {"intended_use": "PRIVATE_DRAFT"}) == ["MUTE"]
    assert permitted_modes(asset, uuid4(), {"intended_use": "PRIVATE_DRAFT"}) == []
    assert permitted_modes(asset, brand, {"intended_use": "COMMERCIAL"}) == []
    asset.permissions["commercial_picture"] = False
    assert permitted_modes(asset, brand, {"intended_use": "PRIVATE_DRAFT"}) == []


def test_original_playback_grants_are_independent_of_transcript_storage():
    asset = SimpleNamespace(
        status="READY",
        brand_id=None,
        media_type="VIDEO",
        source_type="UPLOAD",
        details={"audio_streams": 1},
        permissions={
            "private_draft": True,
            "private_authorization_ref": "Private grant",
            "private_audio": True,
            "private_dialogue": True,
        },
    )
    use = {"intended_use": "PRIVATE_DRAFT"}
    modes = permitted_modes(asset, uuid4(), use)
    assert "ORIGINAL" in modes
    assert "DIALOGUE" not in modes and "SUBTITLES" not in modes
    asset.permissions["private_dialogue"] = False
    assert "ORIGINAL" not in permitted_modes(asset, uuid4(), use)
    assert permitted_modes(asset, uuid4(), {"intended_use": "COMMERCIAL"}) == []


def test_staged_original_is_verified_and_missing_copy_uses_storage(tmp_path, monkeypatch):
    original = b"foreground bytes"
    ref = SimpleNamespace(
        key="source/clip.mp4", sha256=sha256(original).hexdigest(), extension="mp4"
    )
    plan = SimpleNamespace(visual_layers=[SimpleNamespace(file=ref)], audio_layers=[])
    cache = tmp_path / "cache"
    cache.mkdir()
    stored_original = tmp_path / "stored.mp4"
    stored_original.write_bytes(original)
    settings = Settings(_env_file=None, creative_engine_original_cache_path=cache)
    calls = []

    def read(key):
        calls.append(key)
        return stored_original.open("rb")

    def compose(_plan, paths, _directory, _processor):
        return paths[ref.key].read_bytes()

    monkeypatch.setattr(layered_render, "compose_picture", compose)
    storage = SimpleNamespace(read=read)
    directory = tmp_path / "render"
    staged_original = cache / ref.sha256
    staged_original.write_bytes(original)
    assert layered_render.stage_v2(plan, storage, directory, settings) == original
    assert calls == []
    staged_original.write_bytes(b"changed bytes")
    with pytest.raises(DomainError) as error:
        layered_render.stage_v2(plan, storage, directory, settings)
    assert error.value.code == "MEDIA_HASH_MISMATCH"
    staged_original.unlink()
    assert layered_render.stage_v2(plan, storage, directory, settings) == original
    assert calls == [ref.key]


@pytest.fixture
def engine(client, tmp_path, monkeypatch):
    monkeypatch.setenv("API_ACCESS_TOKEN", "test-creative-token")
    monkeypatch.setenv("MEDIA_STORAGE_PATH", str(tmp_path / "store"))
    monkeypatch.setenv("CREATIVE_RECOMMENDATIONS_ENABLED", "true")
    monkeypatch.setenv("CREATIVE_ENGINE_REQUIRE_REACTION_AUDIO", "false")
    monkeypatch.setenv("CREATIVE_RECOMMENDATIONS_AUTO_RENDER", "true")
    monkeypatch.setenv("CREATIVE_RECOMMENDATIONS_DURATION_SECONDS", "6")
    monkeypatch.setenv("PIXABAY_API_KEY", "")
    get_settings.cache_clear()
    client.headers["Authorization"] = "Bearer test-creative-token"
    yield client, get_settings()
    get_settings.cache_clear()


def ingest(factory, settings, path, description, *, allowed=True, owner=None, dialogue=False):
    grants = Permissions(
        analyze_visual=True,
        analyze_audio=dialogue,
        store_dialogue=dialogue,
        transfer_frames=True,
        transfer_dialogue=dialogue,
        private_draft=allowed,
        private_audio=dialogue,
        private_dialogue=dialogue,
        license_reference="test private-use grant" if allowed or dialogue else None,
    )
    with factory() as session:
        library = library_for(session, owner)
        return (
            Intake(session, settings)
            .ingest(
                library,
                path,
                "BACKGROUND",
                {"source_type": "UPLOAD", "source_identity": path.name},
                description,
                [],
                grants.model_dump(mode="json"),
                {"test_fixture": True},
            )
            .id
        )


def clip(path, **options):
    create_clip(path, **options)
    return path


def clip_with_subject(path):
    run_local(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=0x00ff00:s=360x640:r=30:d=7",
            "-itsoffset",
            "0.45",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=600:duration=6",
            "-vf",
            "drawbox=x=95:y=100:w=170:h=360:color=red:t=fill",
            "-c:v",
            "libx264",
            "-threads",
            "2",
            "-c:a",
            "aac",
            str(path),
        ],
        20,
        "TEST_FIXTURE",
        "Could not generate the compositing fixture",
    )
    return path


def add_moment(factory, asset_id, *, keyed=False, dialogue=False, extra_speech=()):
    with factory.begin() as session:
        asset = session.get(MediaAsset, asset_id)
        framing = "green screen foreground" if keyed else "portrait desk scene"
        evidence = VisualEvidence(
            library_id=asset.library_id,
            frame_prefix="fixture",
            cache_key=asset.content_hash,
            source_hash=asset.content_hash,
            frames=[{"id": "f001", "at_ms": 2500}],
            observations=[
                {"frame_ids": ["f001"], "action": "Looks up from a study desk", "framing": framing}
            ],
        )
        session.add(evidence)
        session.flush()
        job = UnderstandingJob(
            asset_id=asset_id,
            source_hash=asset.content_hash,
            visual_id=evidence.id,
            model="mock",
            status="SUCCEEDED" if dialogue else "PARTIAL",
            moment_revision=1,
            consent={"allow_frame_transfer": True, "allow_dialogue_transfer": dialogue},
            audio_state="DIALOGUE" if dialogue else "UNCERTAIN_SPEECH",
        )
        speech = {
            "id": 1,
            "start_ms": 1000,
            "end_ms": 2450,
            "text": "Look up",
            "uncertain": False,
        }
        if dialogue:
            transcript = MachineTranscript(
                library_id=asset.library_id,
                cache_key=asset.content_hash,
                payload={
                    "audio": {"index": 1, "offset_ms": 450},
                    "segments": [speech, *extra_speech],
                },
            )
            session.add(transcript)
            session.flush()
            analysis = MediaAnalysis(
                asset_id=asset_id,
                config={},
                permissions={},
                status="SUCCEEDED",
                source_hash=asset.content_hash,
                transcript_revision=1,
                machine_id=transcript.id,
            )
            session.add(analysis)
            session.flush()
            job.transcript_analysis_id, job.transcript_revision = analysis.id, 1
        session.add(job)
        session.flush()
        session.add(
            MomentVersion(
                analysis_id=job.id,
                revision=1,
                key="m1",
                origin="MODEL",
                dialogue_evidence=[speech, *extra_speech] if dialogue else [],
                search_text="student study desk look up",
                payload={
                    "start_ms": 500,
                    "end_ms": 3400,
                    "frame_ids": ["f001"],
                    "action": "Looks up",
                    "expression": "Sudden recognition",
                    "composition": framing,
                    "interpretations": ["Realizes time passed"],
                    "creative_uses": ["Recognize distraction"],
                    "storytelling_mechanisms": ["timed reveal"],
                    "unsuitable_contexts": ["Calm scenic shot"],
                    "uncertainty": [],
                    "audio_dependence": "ESSENTIAL" if dialogue else "UNKNOWN",
                },
            )
        )


class MockCreative:
    """Build valid exact outputs from offered aliases and saved capability references."""

    name = "openai"

    def __init__(self, settings, *, state="SELECT", keyed=False, dialogue=False, fail=False):
        self.settings = settings
        self.calls, self.usage_records = [], []
        self.state, self.keyed, self.dialogue, self.fail = state, keyed, dialogue, fail

    async def request_structured(
        self, payload, schema, prompt, stage, model, effort, max_output_tokens
    ):
        self.calls.append(payload)
        self.usage_records.append(
            {"input_tokens": 100, "output_tokens": 50, "latency_seconds": 0.01}
        )
        if schema is EvaluationResult:
            if self.fail:
                raise DomainError("PROVIDER_TIMEOUT", "Simulated evaluator failure")
            return {
                "assessments": [
                    {
                        "key": plan["key"],
                        "decision": self.state,
                        "purpose_fit": "SUPPORTED",
                        "copy_grounding": "SUPPORTED",
                        "media_fit": "SUPPORTED",
                        "background_fit": "SUPPORTED" if self.keyed else "NOT_APPLICABLE",
                        "timing": "SUPPORTED",
                        "opening_second": "SUPPORTED",
                        "hook_media_alignment": "SUPPORTED",
                        "pacing": "SUPPORTED",
                        "storytelling": "SUPPORTED",
                        "payoff_fit": "SUPPORTED",
                        "reason": "The subject looks up at the reveal.",
                        "counterevidence": None,
                    }
                    for plan in payload["plans"]
                ],
                "overlap_groups": [],
                "no_fit_reason": None,
            }
        assert schema is PlannerResult
        brief = payload["research"]["brief"]
        duration = brief["duration_seconds"] * 1000
        items = [i for i in payload["research"]["items"] if i["proof_scope"] != "CONTEXT"]
        scope = brief["offering_key"]
        if scope:
            items = [
                i
                for i in items
                if i.get("offering_key") == scope
                or brief["promotion_scope"] == "FAMILY"
                and i.get("family_key") == scope
            ]
        else:
            items = [i for i in items if i["proof_scope"] == "BRAND"] or items
        evidence = min(items, key=lambda i: i["kind"] != "VERIFIED_SOURCE_OBSERVATION")
        ref = next(key for key in payload["media"] if key.startswith("m"))
        width_ms = 3400 if self.keyed else duration
        placement = 1000 if self.keyed else 0
        slot = {
            "ref": ref,
            "role": "FOREGROUND" if self.keyed else "PICTURE",
            "source": interval(0, width_ms),
            "output": interval(placement, placement + width_ms),
            "audio": "DIALOGUE" if self.dialogue else "MUTE",
            "segment_ids": [1] if self.dialogue else [],
        }
        slots = [slot]
        if self.keyed:
            background = next(key for key in payload["media"] if key.startswith("b"))
            slots.append(
                {
                    "ref": background,
                    "role": "BACKGROUND",
                    "source": interval(0, duration),
                    "output": interval(0, duration),
                    "audio": "MUTE",
                    "segment_ids": [],
                }
            )
        caption = "When you finally notice"
        return {
            "plans": [
                {
                    "key": "look",
                    "starting_point": "MEDIA",
                    "purpose": "Recognize a familiar situation",
                    "objective": brief["objective"] or "Awareness",
                    "audience": brief["audience"] or "Students",
                    "audience_origin": "BRIEF" if brief["audience"] else "HYPOTHESIS",
                    "audience_response": "Recognize the distraction",
                    "offering_key": scope or evidence.get("offering_key"),
                    "evidence_ids": [evidence["id"]],
                    "format": "KEYED_REACTION" if self.keyed else "FULL_FRAME_REACTION",
                    "duration_ms": duration,
                    "mechanism": "Delayed recognition",
                    "driver": "RECOGNITION",
                    "hook": caption,
                    "alternative_hooks": ["That distracted moment"],
                    "payoff": "Plan time to focus.",
                    "cta": None,
                    "slots": slots,
                    "claims": [],
                    "fit_reason": "The look is the payoff.",
                    "beats": [
                        {
                            "role": "HOOK",
                            "visual": "Set up the distraction",
                            "output": interval(0, 2000),
                            "caption": caption,
                            "caption_time": interval(0, 2000),
                            "anchor_ref": None,
                            "anchor_frame_id": None,
                            "anchor_output_ms": None,
                        },
                        {
                            "role": "PAYOFF",
                            "visual": "A look up completes the thought",
                            "output": interval(2000, duration),
                            "caption": "Make a plan to focus",
                            "caption_time": interval(2000, duration),
                            "anchor_ref": ref,
                            "anchor_frame_id": "f001",
                            "anchor_output_ms": placement + 2500,
                        },
                    ],
                }
            ],
            "no_fit_reason": None,
        }


def interval(start, end):
    return {"start_ms": start, "end_ms": end}


async def test_onboarding_evaluates_distinct_alternatives_after_a_rejected_draft(
    engine, factory, tmp_path
):
    client, settings = engine
    brand, _ = seed(factory)
    source = ingest(factory, settings, clip(tmp_path / "choices.mp4"), "Study desk")
    add_moment(factory, source)
    confirmed = client.post(f"/v1/brands/{brand}/profile/confirm", json={"expected_revision": 5})
    assert confirmed.status_code == 200, confirmed.text

    class Alternatives(MockCreative):
        async def request_structured(self, *args):
            result = await super().request_structured(*args)
            if args[1] is EvaluationResult:
                result["assessments"][1]["opening_second"] = "WEAK"
                result["assessments"][1]["background_fit"] = "SUPPORTED"
                return result
            idea = result["plans"][0]
            invalid = deepcopy(idea)
            invalid.update(key="unsupported", offering_key="not-an-offering")
            short = deepcopy(idea)
            short.update(duration_ms=3600, key="short")
            short["beats"][-1]["output"]["end_ms"] = 3600
            short["beats"][-1]["caption_time"]["end_ms"] = 3600
            short["slots"][0]["output"]["end_ms"] = 3600
            short["slots"][0]["source"]["end_ms"] = 3600
            text = deepcopy(short)
            text.update(
                key="caption-led",
                format="TEXT_OVER_BACKGROUND",
                starting_point="BRAND",
                driver="DESIRE",
                hook="Make room for study",
            )
            text["beats"][0]["caption"] = text["hook"]
            text["beats"][-1].update(anchor_ref=None, anchor_frame_id=None, anchor_output_ms=None)
            text["slots"][0].update(role="BACKGROUND", ref="b1")
            result["plans"] = [invalid, short, text]
            return result

    provider = Alternatives(settings)
    assert await RunWorker(factory, settings, provider).process_once()
    (brief,) = client.get(f"/v1/brands/{brand}/recommendation-runs").json()["items"]
    run = client.get(brief["poll_url"]).json()
    assert provider.calls[0]["research"]["duration_policy"]["mode"] == "FLEXIBLE"
    assert [p["key"] for p in provider.calls[1]["plans"]] == ["short", "caption-led"]
    assert [p["decision"]["state"] for p in run["plans"]] == [
        "REJECTED",
        "NEEDS_REVIEW",
        "NEEDS_REVIEW",
    ]
    assert [call["stage"] for call in run["calls"]] == ["PLANNER", "EVALUATOR"]
    assert len(run["renders"]) == 1
    assert run["renders"][0]["inputs"]["duration_frames"] == 108


@pytest.mark.parametrize(
    ("requests", "token_limit", "expected_stages", "expected_outcome", "recovery"),
    [
        (2, 50_000, ["PLANNER"], "PLAN_VALIDATION_FAILED", "SKIPPED_REQUEST_LIMIT"),
        (3, 27_000, ["PLANNER"], "PLAN_VALIDATION_FAILED", "SKIPPED_TOKEN_LIMIT"),
        (3, 50_000, ["PLANNER", "RECOVERY", "EVALUATOR"], "NEEDS_REVIEW", "AUTHORIZED"),
    ],
)
async def test_recovery_requires_request_and_token_room_for_evaluation(
    engine,
    factory,
    tmp_path,
    monkeypatch,
    requests,
    token_limit,
    expected_stages,
    expected_outcome,
    recovery,
):
    client, _ = engine
    monkeypatch.setenv("CREATIVE_ENGINE_INFERENCE_REQUESTS", "3")
    monkeypatch.setenv("CREATIVE_ENGINE_TOTAL_TOKENS", str(token_limit))
    # Keep test contexts small but reserve the configured evaluator envelope before a third call.
    monkeypatch.setenv("CREATIVE_ENGINE_EVALUATOR_INPUT_TOKENS", "18000")
    get_settings.cache_clear()
    settings = get_settings()
    brand, _ = seed(factory)
    setup = campaign(client, brand)
    asset = ingest(factory, settings, clip(tmp_path / "recovery.mp4"), "Study desk")
    add_moment(factory, asset)

    class SecondDirection(MockCreative):
        async def request_structured(self, *args):
            result = await super().request_structured(*args)
            if args[1] is PlannerResult:
                plan = result["plans"][0]
                if args[0].get("previous_attempt"):
                    assert "OBJECTIVE_MISMATCH" in args[0]["previous_attempt"]["blocking_codes"]
                    caption = "That moment you look up"
                    plan.update(key="another-story", hook=caption, driver="CURIOSITY")
                    plan["beats"][0]["caption"] = caption
                else:
                    plan["objective"] = "Change the objective"
            return result

    response = client.post(
        f"/v1/campaigns/{setup['id']}/creative-runs",
        json={"expected_revision": 1, "request_key": "recovery", "inference_requests": requests},
    )
    assert response.status_code == 202, response.text
    provider = SecondDirection(settings)
    assert await RunWorker(factory, settings, provider).process_once()
    run = client.get(response.json()["poll_url"]).json()
    assert run["outcome"] == expected_outcome
    assert run["diagnostics"]["recovery"] == recovery
    assert [call["stage"] for call in run["calls"]] == expected_stages
    assert len(provider.calls) == len(expected_stages)
    if recovery == "AUTHORIZED":
        assert run["plans"][0]["decision"]["state"] == "REJECTED"
        assert (
            run["plans"][1]["payload"]["plan"]["duration_ms"]
            == setup["brief"]["duration_seconds"] * 1000
        )


async def test_malformed_model_response_is_not_no_fit(engine, factory, tmp_path):
    client, settings = engine
    brand, _ = seed(factory)
    setup = campaign(client, brand)
    source = ingest(factory, settings, clip(tmp_path / "malformed.mp4"), "Study desk")
    add_moment(factory, source)

    class Malformed(MockCreative):
        async def request_structured(self, *args):
            await super().request_structured(*args)
            return {"unexpected": True}

    response = client.post(
        f"/v1/campaigns/{setup['id']}/creative-runs",
        json={"expected_revision": 1, "request_key": "malformed"},
    )
    provider = Malformed(settings)
    assert await RunWorker(factory, settings, provider).process_once()
    run = client.get(response.json()["poll_url"]).json()
    assert run["outcome"] == "MODEL_OUTPUT_INVALID"
    assert run["calls"][0]["error_code"] == "ENGINE_MODEL_OUTPUT_INVALID"
    assert len(provider.calls) == 1


async def test_shared_foreground_uses_pixabay_still(engine, factory, tmp_path, monkeypatch):
    client, settings = engine
    brand, _ = seed(factory)
    source = ingest(factory, settings, clip_with_subject(tmp_path / "subject.mp4"), "Reaction")
    add_moment(factory, source, keyed=True)
    with factory.begin() as session:
        row = session.get(MediaAsset, source)
        row.details = {**row.details, "composition_role": "KEYED_FOREGROUND"}
    searched = []

    def search(_provider, _session, query, media_type):
        searched.append((query, media_type))
        return (
            "fixture",
            [
                {
                    "media_type": "IMAGE",
                    "provider_asset_id": "42",
                    "width": 640,
                    "height": 640,
                    "tags": ["study desk"],
                    "source_url": "https://pixabay.com/photos/study-desk-42/",
                    "license_name": "Pixabay Content License",
                    "license_url": LICENSE,
                    "creator": None,
                }
            ],
            False,
        )

    def download(_provider, _candidate, path):
        run_local(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=s=640x640",
                "-frames:v",
                "1",
                "-threads",
                "1",
                "-f",
                "image2",
                "-update",
                "1",
                str(path),
            ],
            15,
            "TEST_FIXTURE",
            "Could not create test image",
        )

    monkeypatch.setattr(PixabayMediaProvider, "search", search)
    monkeypatch.setattr(PixabayMediaProvider, "download", download)
    response = client.post(f"/v1/brands/{brand}/profile/confirm", json={"expected_revision": 5})
    assert response.status_code == 200, response.text
    result = client.get(f"/v1/brands/{brand}/recommendation-runs").json()["items"][0]

    class KeyedStill(MockCreative):
        async def request_structured(self, *args):
            result = await super().request_structured(*args)
            if args[1] is PlannerResult:
                result["plans"][0]["format"] = "TEXT_OVER_BACKGROUND"
                for slot in result["plans"][0]["slots"]:
                    if slot["role"] == "BACKGROUND":
                        slot["source"] = None
            return result

    model = KeyedStill(settings, keyed=True)
    assert await RunWorker(factory, settings, model).process_once()
    run = client.get(result["poll_url"]).json()
    assert searched == [("minimal desk", "IMAGE")]
    assert (
        run["diagnostics"]["retrieval"]["stock_background_outcome"]
        == "PIXABAY_BACKGROUND_AVAILABLE"
    )
    media = model.calls[0]["media"]
    assert media["m1"]["keyable"] is True
    assert media["b1"]["media_type"] == "IMAGE" and media["b1"]["keyable"] is False
    assert run["outcome"] in {"READY", "NEEDS_REVIEW"}
    assert run["calls"][0]["stage"] == "PLANNER"
    plan = run["plans"][0]
    assert plan["payload"]["plan"]["format"] == "KEYED_REACTION"
    assert plan["decision"]["corrections"] == [
        {"code": "FORMAT_LABEL_NORMALIZED", "from": "TEXT_OVER_BACKGROUND", "to": "KEYED_REACTION"}
    ]

    # Exercise the production FFmpeg graph with the actual acquired still and pinned clip.
    with factory() as session:
        render = session.get(RenderJob, UUID(run["renders"][0]["id"]))
        timeline = VideoPlanV2.model_validate(render.inputs)
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    diagnostics = layered_render.stage_v2(
        timeline, LocalStorage(settings.media_storage_path), bundle, settings
    )
    assert len(diagnostics["chroma_matte_samples"]) == 3
    assert (bundle / "picture.mp4").stat().st_size > 0


class TestPictureRenderer:
    """Keep FFmpeg staging and MP4 checks real in the fast orchestration test."""

    def render(self, plan, folder, assets, output):
        shutil.copyfile(assets / "picture.mp4", output)


async def test_confirmation_auto_render_is_idempotent_and_private(engine, factory, tmp_path):
    client, settings = engine
    brand, _ = seed(factory)
    ref = ingest(factory, settings, clip(tmp_path / "focus.mp4"), "Study desk", allowed=False)
    asset = ingest(
        factory, settings, clip(tmp_path / "usable.mp4", background="0x996633"), "Study desk"
    )
    for acquisition in (ref, asset):
        add_moment(factory, acquisition)
    for revision in (5, 6):
        response = client.post(
            f"/v1/brands/{brand}/profile/confirm", json={"expected_revision": revision}
        )
        assert response.status_code == 200, response.text
    runs = client.get(f"/v1/brands/{brand}/recommendation-runs").json()["items"]
    assert len(runs) == 1 and runs[0]["campaign_id"] is None
    workspace_url = runs[0]["poll_url"] + "/workspace"
    pending = client.get(workspace_url).json()
    assert pending["stage"] == "QUEUED" and pending["plans"] == []
    transport = MockCreative(settings)
    assert await RunWorker(factory, settings, transport).process_once()
    run = client.get(runs[0]["poll_url"]).json()
    assert run["outcome"] == "READY", run["plans"][0]["decision"]
    assert len(transport.calls) == 2
    assert transport.calls[0]["media"]["m1"]["dependence"] == "UNKNOWN"
    assert not transport.calls[0]["media"]["m1"].get("speech")
    assert run["diagnostics"]["retrieval"]["eligible_moments"] == 1
    assert len(run["renders"]) == 1
    assert RenderWorker(factory, settings, TestPictureRenderer()).process_once()
    job = client.get(run["renders"][0]["poll_url"]).json()
    assert job["status"] == "SUCCEEDED", job
    link = job["artifact"]["play_url"]
    response = client.get(link, headers={"Range": "bytes=0-63"})
    assert response.status_code == 206 and len(response.content) == 64
    workspace = client.get(workspace_url).json()
    (plan,) = workspace["plans"]
    (render,) = workspace["renders"]
    assert plan["can_edit"] and not plan["approved"] and plan["can_render_without_review"]
    assert plan["captions"][0]["beat_index"] == 0
    assert plan["recommendation_status"] == "GENERATED"
    decision = run["plans"][0]["private_render_decision"]
    assert decision["policy"] == "CONFIRMED_CONTEXT_PRIVATE_RENDER_V1"
    assert "BRAND_RULES_REVIEW" in decision["advisory_flags"]
    assert render["playback"]["play_url"] == link
    assert not {"calls", "model", "diagnostics"} & workspace.keys()
    thumbnail = plan["media"][0]["selected"]["thumbnail_url"]
    assert client.get(thumbnail).headers["content-type"] == "image/jpeg"
    (card,) = client.get(f"/v1/brands/{brand}/renders").json()["items"]
    assert card["id"] == render["id"] and card["run_id"] == workspace["id"]
    assert card["plan_id"] == plan["plan_id"]
    feedback_url = f"/v1/creative-plans/{plan['plan_id']}/revisions/1/feedback"
    assert client.patch(feedback_url, json={"status": "SAVED"}).status_code == 200
    assert client.get(workspace_url).json()["plans"][0]["recommendation_status"] == "SAVED"
    assert (
        client.patch(
            feedback_url, json={"status": "DISCARDED", "reason": "Try a different joke"}
        ).status_code
        == 200
    )
    assert client.get(f"/v1/brands/{brand}/renders").json()["items"] == []
    historical = client.get(workspace_url).json()
    assert historical["plans"][0]["recommendation_status"] == "DISCARDED"
    assert historical["renders"][0]["playback"]["play_url"] == link
    saved_run = client.get(runs[0]["poll_url"]).json()
    assert saved_run["plans"][0]["feedback"]["reason"] == "Try a different joke"
    assert saved_run["plans"][0]["decision"] == run["plans"][0]["decision"]
    with factory.begin() as session:
        row = session.get(MediaAsset, asset)
        row.permissions = {**row.permissions, "private_draft": False}
    assert client.get(link).json()["error"]["code"] == "ENGINE_MEDIA_CHANGED"
    assert client.get(thumbnail).status_code == 404
    assert client.get(workspace_url).json()["renders"][0]["playback"] is None
    query = f"/v1/brands/{brand}/renders?render_id={render['id']}"
    assert client.get(query).json()["items"][0]["preview_url"] is None


@pytest.mark.parametrize("fixture_name", ["opal", "minimalist"])
def test_confirmation_queues_once_with_saved_model_and_marketing_defaults(
    engine, factory, fixture_name
):
    client, _ = engine
    brand, source = seed(factory, fixture_name)
    account_id = uuid4()
    with factory.begin() as session:
        extraction = session.get(ExtractionJob, source)
        extraction.chatgpt_account_id = account_id
        extraction.marketing_model = "fixture-model"
        profile = session.get(Profile, brand)
        profile.sections = {
            **profile.sections,
            "marketing_defaults": {
                "objectives": ["Awareness"],
                "target_channels": ["Instagram"],
                "target_regions": ["India"],
                "content_language": "English",
                "preferred_cta": "Learn more",
                "video_duration_seconds": 8,
            },
        }
    url = f"/v1/brands/{brand}/profile/confirm"
    assert client.post(url, json={"expected_revision": 5}).status_code == 200
    assert client.post(url, json={"expected_revision": 6}).status_code == 200
    with factory() as session:
        (run,) = session.scalars(select(CreativeRun).where(CreativeRun.brand_id == brand)).all()
        assert run.inputs["account_id"] == str(account_id)
        assert run.inputs["model"] == "fixture-model"
        assert {
            key: run.inputs["target"][key]
            for key in (
                "objective",
                "target_platform",
                "region",
                "language",
                "cta",
                "duration_seconds",
            )
        } == {
            "objective": "Awareness",
            "target_platform": "Instagram",
            "region": "India",
            "language": "English",
            "cta": "Learn more",
            "duration_seconds": 8,
        }


async def test_campaign_no_fit_idempotency_and_unknown_dispatch(engine, factory, tmp_path):
    client, settings = engine
    brand, _ = seed(factory, "minimalist")
    setup = campaign(client, brand, "minimalist")
    url = f"/v1/campaigns/{setup['id']}/creative-runs"
    asset = ingest(factory, settings, clip(tmp_path / "library.mp4"), "Desk scene")
    add_moment(factory, asset)
    body = {"expected_revision": 1, "request_key": "original"}
    first = client.post(url, json=body)
    assert first.status_code == 202, first.text
    assert client.post(url, json=body).json()["id"] == first.json()["id"]
    assert client.post(url, json={**body, "auto_render": True}).status_code == 409
    new_key = client.post(url, json={**body, "request_key": "concurrent"})
    assert new_key.json()["error"]["code"] == "ENGINE_RUN_ACTIVE"
    assert client.get(url).json()["items"][0]["id"] == first.json()["id"]
    transport = MockCreative(settings, state="REJECT")
    worker = RunWorker(factory, settings, transport)
    assert await worker.process_once()
    result = client.get(first.json()["poll_url"]).json()
    assert result["outcome"] == "NO_CREATIVE_FIT", result
    assert not result["renders"] and len(transport.calls) == 2
    assert result["plans"][0]["decision"]["state"] == "REJECTED"
    assert client.get(first.json()["poll_url"] + "/workspace").json()["plans"] == []

    new = client.post(url, json={**body, "request_key": "interrupted"}).json()
    key, token = worker.claim()
    assert str(key) == new["id"]
    with factory.begin() as session:
        session.get(CreativeRun, key).lease_until = now() - timedelta(seconds=1)
        session.add(
            CreativeRunCall(
                run_id=key,
                stage="PLANNER",
                state="DISPATCHING",
                input_digest="fixture",
                reserved_tokens=6000,
            )
        )
    assert not await worker.process_once()
    failure = client.get(new["poll_url"]).json()
    assert failure["error"]["code"] == "WORKER_LOST" and failure["calls"][0]["state"] == "UNKNOWN"
    assert len(transport.calls) == 2


@pytest.mark.parametrize("captions_requested", [True, False], ids=["subtitles", "default-audio"])
async def test_keyed_render_and_dialogue_sync(
    engine, factory, tmp_path, monkeypatch, captions_requested
):
    client, _ = engine
    monkeypatch.setenv("CREATIVE_ENGINE_REQUIRE_REACTION_AUDIO", "true")
    get_settings.cache_clear()
    settings = get_settings()
    brand, _ = seed(factory)
    campaign_response = client.post(
        f"/v1/brands/{brand}/campaigns",
        json={
            "objective": "Awareness",
            "audience": "Students",
            "duration_seconds": 6,
        },
    )
    assert campaign_response.status_code == 201, campaign_response.text
    key = campaign_response.json()["id"]
    asset = ingest(
        factory,
        settings,
        clip_with_subject(tmp_path / "reaction.mp4"),
        "Green screen reaction",
        dialogue=True,
    )
    add_moment(factory, asset, keyed=True, dialogue=True)
    if not captions_requested:
        # Playback is authorized. Recorded speech text is unavailable to the model.
        with factory.begin() as session:
            asset_row = session.get(MediaAsset, asset)
            asset_row.permissions = {**asset_row.permissions, "transfer_dialogue": False}
            card = session.scalar(select(MomentVersion))
            card.payload = {**card.payload, "audio_dependence": "HELPFUL"}
    ingest(
        factory,
        settings,
        clip(tmp_path / "library.mp4", background="0x396079"),
        "Study desk",
    )
    ingest(
        factory,
        settings,
        clip(tmp_path / "desert.mp4", background="0x996633"),
        "Empty rocky desert",
    )
    queued = client.post(
        f"/v1/campaigns/{key}/creative-runs",
        json={
            "expected_revision": 1,
            "request_key": "keyed",
        },
    ).json()
    transport = MockCreative(settings, keyed=True, dialogue=captions_requested)
    assert await RunWorker(factory, settings, transport).process_once()
    run = client.get(queued["poll_url"]).json()
    assert len(run["plans"]) == 1, run
    assert transport.calls[0]["media"]["b1"]["description"] == "Study desk"
    row = run["plans"][0]
    prefix = f"/v1/creative-plans/{row['plan_id']}/revisions"
    approved = client.post(f"{prefix}/1/approve", json={"acknowledge_claim_review": True})
    assert approved.status_code == 200, approved.text
    job = client.post(f"{prefix}/1/renders", json={"request_key": "first"})
    assert job.status_code == 202, job.text
    timeline = job.json()["inputs"]
    if captions_requested:
        assert timeline["subtitles"][0]["start_frame"] == 60
        assert timeline["subtitles"][0]["end_frame"] == 104
    else:
        assert timeline["subtitles"] == []
        assert "speech" not in transport.calls[0]["media"]["m1"]
        assert "ORIGINAL" in transport.calls[0]["media"]["m1"]["modes"]
        evaluator_slot = next(
            slot for slot in transport.calls[1]["plans"][0]["slots"] if slot["role"] == "FOREGROUND"
        )
        assert evaluator_slot["audio"] == "ORIGINAL"
        assert row["decision"]["corrections"] == [
            {"code": "FOREGROUND_AUDIO_DEFAULTED", "ref": "m1", "from": "MUTE", "to": "ORIGINAL"}
        ]
    (original_track,) = timeline["audio_layers"]
    assert original_track["role"] == "ORIGINAL" and original_track["stream_index"] == 1
    assert original_track["start_frame"] == 30
    assert original_track["source"] == interval(0, 3400)
    assert (
        timeline["visual_layers"][1]["end_frame"] == 180
        or timeline["visual_layers"][0]["end_frame"] == 180
    )
    assert max(layer["end_frame"] for layer in timeline["visual_layers"] if layer["keyed"]) == 132
    assert (
        job.json()["id"]
        == client.post(f"{prefix}/1/renders", json={"request_key": "first"}).json()["id"]
    )

    edit = client.post(prefix, json={"expected_revision": 1, "caption_y": 0.20})
    assert edit.status_code == 201 and edit.json()["revision"] == 2
    assert edit.json()["approval"]
    assert client.post(prefix, json={"expected_revision": 1, "caption_y": 0.21}).status_code == 409
    assert (
        client.post(
            prefix,
            json={
                "expected_revision": 2,
                "caption_edits": [{"beat_index": 0, "text": "A quieter routine"}],
            },
        ).json()["approval"]
        is None
    )
    assert len(transport.calls) == 2

    if os.environ.get("RUN_REAL_RENDER") == "1":
        assert RenderWorker(factory, settings).process_once()
        done = client.get(job.json()["poll_url"]).json()
        assert done["status"] == "SUCCEEDED", (done["error"], done["diagnostics"])
        assert done["artifact"]["metadata"]["media"]["audio_streams"] == 1
        assert len(done["diagnostics"]["chroma_matte_samples"]) == 3
        path = tmp_path / "keyed-output.mp4"
        path.write_bytes(client.get(done["artifact"]["download_url"]).content)
        samples = run_local(
            [
                "ffmpeg",
                "-v",
                "error",
                "-ss",
                "2",
                "-i",
                str(path),
                "-t",
                "0.1",
                "-map",
                "0:a:0",
                "-f",
                "s16le",
                "-c:a",
                "pcm_s16le",
                "pipe:1",
            ],
            15,
            "TEST_RENDER_AUDIO",
            "Could not decode the render's original audio",
        )
        assert any(
            abs(int.from_bytes(samples[i : i + 2], "little", signed=True)) > 500
            for i in range(0, len(samples), 2)
        )
        during = rendered_rgb(path, 2, "4:4:530:1000")[:3]
        after = rendered_rgb(path, 5, "4:4:530:1000")[:3]
        assert during[0] > during[2] and after[2] > after[0]
    else:
        with factory() as session:
            assert session.scalar(select(func.count()).select_from(RenderJob)) == 1


async def test_no_eligible_media_excludes_other_brands_and_reference_assets(
    engine, factory, tmp_path
):
    client, settings = engine
    brand, _ = seed(factory)
    other, _ = seed(factory, "minimalist")
    setup = campaign(client, brand)
    for owner, allowed, filename in [(other, True, "private.mp4"), (None, False, "reference.mp4")]:
        asset = ingest(
            factory, settings, clip(tmp_path / filename), "Study desk", owner=owner, allowed=allowed
        )
        add_moment(factory, asset)
    response = client.post(
        f"/v1/campaigns/{setup['id']}/creative-runs",
        json={
            "expected_revision": 1,
            "request_key": "no-eligible",
        },
    )
    assert response.status_code == 202, response.text
    transport = MockCreative(settings)
    assert await RunWorker(factory, settings, transport).process_once()
    detail = client.get(response.json()["poll_url"]).json()
    assert detail["outcome"] == "NO_ELIGIBLE_MEDIA"
    assert detail["diagnostics"]["retrieval"]["eligible_acquisitions"] == 0
    assert detail["diagnostics"]["retrieval"]["excluded_by_availability_or_permissions"] == 1
    assert transport.calls == []


async def test_saved_planner_receipt_resumes_only_evaluation(engine, factory, tmp_path):
    client, settings = engine
    brand, _ = seed(factory)
    setup = campaign(client, brand)
    clip_id = ingest(factory, settings, clip(tmp_path / "focus.mp4"), "Study desk")
    add_moment(factory, clip_id)
    response = client.post(
        f"/v1/campaigns/{setup['id']}/creative-runs",
        json={
            "expected_revision": 1,
            "request_key": "checkpoint",
        },
    )
    assert response.status_code == 202, response.text
    transport = MockCreative(settings, fail=True)
    original = RunWorker(factory, settings, transport)
    claim = original.claim()
    run = original.preflight(claim)
    await original.call(
        claim, original.bind(run), "PLANNER", run.diagnostics["planner_payload"], run.catalogue
    )
    with factory.begin() as session:
        from app.creative.engine.models import CreativeRun

        session.get(CreativeRun, claim[0]).lease_until = now() - timedelta(seconds=1)
    assert await RunWorker(factory, settings, transport).process_once()
    result = client.get(response.json()["poll_url"]).json()
    assert result["outcome"] == "PARTIAL"
    assert [receipt["state"] for receipt in result["calls"]] == ["SUCCEEDED", "FAILED"]
    assert len(transport.calls) == 2
    assert result["plans"][0]["decision"]["state"] == "PENDING_EVALUATION"
    assert not result["renders"]


async def test_campaign_constraint_rejects_model_before_evaluation(engine, factory, tmp_path):
    client, settings = engine
    brand, _ = seed(factory, "minimalist")
    setup = campaign(client, brand, "minimalist")
    asset = ingest(factory, settings, clip(tmp_path / "focus.mp4"), "Study desk")
    add_moment(factory, asset)

    class WrongObjective(MockCreative):
        async def request_structured(self, *args):
            result = await super().request_structured(*args)
            result["plans"][0].update(
                objective="Install a different app", offering_key="invented", duration_ms=3600
            )
            return result

    response = client.post(
        f"/v1/campaigns/{setup['id']}/creative-runs",
        json={"expected_revision": 1, "request_key": "wrong-offering"},
    )
    assert response.status_code == 202, response.text
    provider = WrongObjective(settings)
    assert await RunWorker(factory, settings, provider).process_once()
    result = client.get(response.json()["poll_url"]).json()
    assert result["outcome"] == "PLAN_VALIDATION_FAILED"
    flags = {f["code"] for f in result["plans"][0]["decision"]["flags"]}
    assert {"OBJECTIVE_MISMATCH", "UNGROUNDED_PAYOFF", "DURATION_MISMATCH"} <= flags
    assert len(provider.calls) == 1
    with factory.begin() as session:
        row = session.get(CreativeRun, UUID(response.json()["id"]))
        row.outcome = "NO_CREATIVE_FIT"
        row.diagnostics = {"planner_no_fit": None}
    assert client.get(response.json()["poll_url"]).json()["outcome"] == "NO_CREATIVE_FIT"
    workspace = client.get(response.json()["poll_url"] + "/workspace").json()
    assert workspace["outcome"] == "PLAN_VALIDATION_FAILED"
    recovery_disabled = client.post(
        f"/v1/campaigns/{setup['id']}/creative-runs",
        json={"expected_revision": 1, "request_key": "explicit-recovery", "inference_requests": 3},
    )
    assert recovery_disabled.json()["error"]["code"] == "ENGINE_RECOVERY_NOT_ENABLED"


async def test_text_over_background_uses_the_saved_source(engine, factory, tmp_path):
    client, settings = engine
    brand, _ = seed(factory)
    setup = campaign(client, brand)
    asset = ingest(factory, settings, clip(tmp_path / "background.mp4"), "Study desk")
    add_moment(factory, asset)

    class BackgroundOnly(MockCreative):
        async def request_structured(self, *args):
            result = await super().request_structured(*args)
            if args[1] is PlannerResult:
                plan = result["plans"][0]
                plan["format"] = "TEXT_OVER_BACKGROUND"
                plan["slots"][0].update(role="BACKGROUND", ref="b1")
                beat = plan["beats"][1]
                beat.update(anchor_ref=None, anchor_frame_id=None, anchor_output_ms=None)
            else:
                for decision in result["assessments"]:
                    decision["background_fit"] = "SUPPORTED"
            return result

    response = client.post(
        f"/v1/campaigns/{setup['id']}/creative-runs",
        json={
            "expected_revision": 1,
            "request_key": "text-overlay",
            "auto_render": True,
        },
    )
    assert response.status_code == 202, response.text
    provider = BackgroundOnly(settings)
    assert await RunWorker(factory, settings, provider).process_once()
    result = client.get(response.json()["poll_url"]).json()
    assert len(result["renders"]) == 1, result
    picture = result["renders"][0]["inputs"]["visual_layers"]
    assert len(picture) == 1 and picture[0]["role"] == "BACKGROUND"
    assert picture[0]["source"] == {"start_ms": 0, "end_ms": 15000}


def test_replay_saved_opal_caption_and_layer_failures():
    saved = json.loads((Path(__file__).parent / "fixtures/opal_creative_quality.json").read_text())
    plans = {data["key"]: Plan.model_validate(data) for data in saved["plans"]}
    blocks = {
        key: {
            flag["code"]
            for flag in validate_plan(plan, saved["research"], saved["catalogue"])
            if flag["severity"] == "BLOCK"
        }
        for key, plan in plans.items()
    }
    assert blocks == {
        "workday-reset": {"CAPTION_TOO_FAST"},
        "attention-zoom": {"CAPTION_TOO_FAST"},
        "work-scroll-double-take": {"FORMAT_ROLES", "CAPTION_TOO_FAST"},
        "focus-reset": {"FORMAT_ROLES", "CAPTION_TOO_FAST"},
        "focus-time": set(),
        "attention-peek": {"FORMAT_ROLES"},
    }
    assert caption_deficits(plans["workday-reset"])[0] == {
        "beat": 0,
        "available_frames": 51,
        "required_frames": 85,
    }
    # A valid reaction can use a metaphor. The evaluator still judges its strength.
    assert "need not literally depict the setup" in EVALUATOR
    assert "Do not infer sarcasm, tone or nonverbal sound" in " ".join(EVALUATOR.split())


@pytest.mark.parametrize(
    ("audio_state", "grant", "scope", "interpretation"),
    [
        ("DIALOGUE", False, "VISUAL_ONLY", None),
        ("UNCERTAIN_SPEECH", True, "VISUAL_ONLY", None),
        ("DIALOGUE_WITHHELD", False, "VISUAL_ONLY", "A saved visual reading"),
        ("DIALOGUE", True, "AUDIOVISUAL", "An authorized combined reading"),
    ],
)
def test_moment_projection_respects_dialogue_and_retains_visual_story(
    audio_state, grant, scope, interpretation
):
    lib = uuid4()
    visual = SimpleNamespace(
        library_id=lib,
        source_hash="source",
        frames=[{"id": "f001", "at_ms": 400}, {"id": "f002", "at_ms": 1900}],
        observations=[
            {
                "frame_ids": ["f002"],
                "action": "A hand enters and slowly pulls a chair out of frame",
                "expression": "Expression stays still",
                "framing": "Wide shot with space at the top",
                "limitations": [],
            },
            {
                "frame_ids": ["f001"],
                "action": "The cat turns toward the camera",
                "expression": "Eyes widen",
                "framing": "Close portrait",
                "limitations": ["Cut obscures the next action"],
            },
        ],
    )
    asset = SimpleNamespace(
        library_id=lib, permissions={"transfer_frames": True, "transfer_dialogue": grant}
    )
    job = SimpleNamespace(
        id=uuid4(),
        visual_id=uuid4(),
        source_hash="source",
        audio_state=audio_state,
        consent={"allow_frame_transfer": True, "allow_dialogue_transfer": True},
        transcript_analysis_id=uuid4(),
        transcript_revision=2,
    )
    speech = {
        "id": 1,
        "start_ms": 200,
        "end_ms": 700,
        "text": "SPEECH_TEXT",
        "uncertain": False,
        "reaction_frame_id": "f001",
        "timing": "AT_REACTION",
    }
    card = SimpleNamespace(
        key="m1",
        revision=1,
        origin="MODEL",
        dialogue_evidence=[speech],
        payload={
            "frame_ids": ["f001", "f002"],
            "audio_dependence": "HELPFUL",
            "start_ms": 0,
            "end_ms": 3000,
            "action": "Looks toward the camera",
            "expression": "Widened eyes",
            "composition": "Close portrait",
            "interpretations": [
                "A saved visual reading"
                if audio_state == "DIALOGUE_WITHHELD"
                else "An authorized combined reading"
                if scope == "AUDIOVISUAL"
                else "WITHHELD_TEXT"
            ],
            "creative_uses": ["Reveal a surprise"],
            "storytelling_mechanisms": ["Contrast"],
            "unsuitable_contexts": ["A calm finish"],
            "uncertainty": ["The setup is off camera"],
        },
    )
    item = {"keyable": False, "modes": ["MUTE", "SUBTITLES", "DIALOGUE"], "media_type": "VIDEO"}
    session = SimpleNamespace(
        get=lambda kind, _: {
            VisualEvidence: visual,
            MediaAnalysis: SimpleNamespace(machine_id=uuid4()),
            MachineTranscript: SimpleNamespace(payload={"audio": {"index": 1, "offset_ms": 0}}),
        }[kind]
    )
    row = moment_choice(session, job, card, asset, item)
    result = prompt_media(row)
    assert result["evidence_scope"] == scope
    if scope == "AUDIOVISUAL":
        assert result["audiovisual"]["interpretations"] == [interpretation]
        assert "interpretations" not in result
    elif interpretation:
        assert result["interpretations"] == [interpretation]
    else:
        assert "interpretations" not in result and "mechanisms" not in result
        assert result["end_action"] == "A hand enters and slowly pulls a chair out of frame"
    assert result["frames"] == {"f001": 400, "f002": 1900}
    assert [entry["frames"] for entry in result["observations"]] == [["f001"], ["f002"]]
    assert result["observations"][1]["framing"] == "Wide shot with space at the top"
    assert "WITHHELD_TEXT" not in str(result)
    if scope == "VISUAL_ONLY":
        assert not result.get("speech") and row["modes"] == ["MUTE"]
        assert row["dependence"] == "UNKNOWN"
        assert "SPEECH_TEXT" not in str(result)
    else:
        assert result["speech"][0]["reaction_frame_id"] == "f001"
        assert result["speech"][0]["text"] == "SPEECH_TEXT"
        assert row["transcript_revision"] == 2
    card.payload["audio_dependence"] = "ESSENTIAL"
    assert (moment_choice(session, job, card, asset, item) is None) == (scope == "VISUAL_ONLY")


def test_diversity_prefers_untapped_reaction_and_clip():
    def item(clip_name, expression, rank):
        return {
            "file": {"sha256": clip_name},
            "rank": rank,
            "expression": expression,
            "interpretations": [],
            "mechanisms": [],
        }

    first = item("a", "wide eyes", 10)
    repeated = item("b", "wide eyes", 9)
    fresh = item("c", "grin and laughter", 1)
    same_original = item("a", "a puzzled frown", 11)
    assert list(diverse_order([first, repeated, fresh, same_original], [first])) == [
        fresh,
        repeated,
        same_original,
    ]


@pytest.mark.parametrize(
    "mode",
    [
        "improved",
        "scored",
        "invalid",
        "unchanged",
        "no_baseline",
        "unavailable",
        "missing_initial_scores",
        "missing_final_scores",
        "strongest",
        "unexpected",
        "save_failed",
        "tradeoff",
    ],
)
async def test_paired_refinement_reuses_baseline_and_keeps_validation(
    engine, factory, tmp_path, monkeypatch, mode
):
    client, _ = engine
    monkeypatch.setenv("CREATIVE_ENGINE_INFERENCE_REQUESTS", "3")
    monkeypatch.setenv("CREATIVE_ENGINE_TOTAL_TOKENS", "50000")
    get_settings.cache_clear()
    settings = get_settings()
    brand, _ = seed(factory)
    setup = campaign(client, brand)
    source = ingest(factory, settings, clip(tmp_path / "paired.mp4"), "Study desk")
    add_moment(factory, source)

    class PairedProvider(MockCreative):
        async def request_structured(self, *args):
            payload, schema = args[:2]
            if schema is RefinementResult:
                self.calls.append(payload)
                with factory() as session:
                    # The evaluation is committed before the optional provider call.
                    saved = session.scalar(select(CreativeRun))
                    assert saved.status == "RUNNING"
                    assert (
                        session.get(CreativeRunCall, (saved.id, "EVALUATOR")).state == "SUCCEEDED"
                    )
                if mode == "unexpected":
                    raise RuntimeError("Simulated unexpected provider failure")
                if mode == "unavailable":
                    raise DomainError("PROVIDER_TIMEOUT", "Simulated refinement failure")
                revision = deepcopy(payload["plans"][0])
                if mode != "unchanged":
                    revision["hook"] = "Me when the library closes"
                    revision["beats"][0]["caption"] = revision["hook"]
                if mode == "invalid":
                    revision["slots"][0]["ref"] = "m999"
                after = {
                    **payload["initial_assessment"],
                    "opening_second": "SUPPORTED",
                    "decision": "SELECT",
                }
                after["scores"] = {**after["scores"], "hook": 4, "opening": 4}
                if mode == "tradeoff":
                    after["scores"]["pacing"] = 3
                if mode == "missing_final_scores":
                    del after["scores"]
                return {
                    "decision": "IMPROVED",
                    "revision": revision,
                    "final_assessment": after,
                    "reason": "The new hook makes the look feel like a specific realization.",
                }
            result = await super().request_structured(*args)
            if schema is PlannerResult:
                if mode == "no_baseline":
                    result["plans"][0]["slots"][0]["ref"] = "m999"
                if mode == "strongest":
                    second = deepcopy(result["plans"][0])
                    second.update(key="stronger", hook="When the last bus leaves")
                    second["beats"][0]["caption"] = second["hook"]
                    result["plans"].append(second)
            if schema is EvaluationResult and mode != "missing_initial_scores":
                for i, assessment in enumerate(result["assessments"]):
                    assessment["scores"] = dict.fromkeys(
                        ("opening", "hook", "synergy", "pacing", "payoff", "marketing_value"), 3
                    )
                    if i == 1:
                        assessment["scores"]["synergy"] = 5
                    if mode == "tradeoff":
                        assessment["scores"]["pacing"] = 4
                    if mode == "improved":
                        assessment["opening_second"] = "WEAK"
                        assessment["scores"]["opening"] = 2
            return result

    response = client.post(
        f"/v1/campaigns/{setup['id']}/creative-runs",
        json={
            "expected_revision": 1,
            "request_key": "paired",
            "inference_requests": 3,
            "third_call": "REFINEMENT",
            "auto_render": True,
        },
    )
    assert response.status_code == 202, response.text
    provider = PairedProvider(settings)
    worker = RunWorker(factory, settings, provider)
    if mode == "save_failed":

        def fail_save(*args):
            raise RuntimeError("Simulated failure while saving the revision")

        monkeypatch.setattr(worker, "record_refinement", fail_save)
    await worker.process_once()
    run = client.get(response.json()["poll_url"]).json()
    status = {
        "improved": "IMPROVED",
        "scored": "IMPROVED",
        "invalid": "REVISION_INVALID",
        "unchanged": "NO_IMPROVEMENT",
        "no_baseline": "INCONCLUSIVE_NO_VALID_BASELINE",
        "unavailable": "UNAVAILABLE",
        "unexpected": "UNAVAILABLE",
        "save_failed": "UNAVAILABLE",
        "missing_initial_scores": "INCONCLUSIVE_MISSING_SCORES",
        "missing_final_scores": "UNAVAILABLE",
        "strongest": "IMPROVED",
        "tradeoff": "IMPROVED",
    }
    assert run["diagnostics"]["refinement"]["status"] == status[mode], run
    stages = ["PLANNER", "EVALUATOR", "REFINEMENT"]
    expected_count = {"no_baseline": 1, "missing_initial_scores": 2}.get(mode, 3)
    assert [call["stage"] for call in run["calls"]] == stages[:expected_count]
    if mode == "unexpected":
        assert run["calls"][2]["state"] == "UNKNOWN"
    if mode == "missing_final_scores":
        assert run["calls"][2]["error_code"] == "ENGINE_MODEL_OUTPUT_INVALID"
    if expected_count >= 2:
        assert run["plans"][0]["decision"]["evaluation"]["key"] == "look"
    assert run["plans"][0]["payload"]["plan"]["hook"] == "When you finally notice"
    if expected_count == 3:
        chosen = 1 if mode == "strongest" else 0
        assert provider.calls[2]["plans"][0] == provider.calls[1]["plans"][chosen]
        assert provider.calls[2]["initial_assessment"]["opening_second"] == (
            "WEAK" if mode == "improved" else "SUPPORTED"
        )
        assert "One slot per role" in provider.calls[0]["constraints"]["layer_rules"]
        assert "ceil(30 * max" in provider.calls[0]["constraints"]["caption_frames"]
    if expected_count >= 2:
        assert provider.calls[1]["media"]["m1"].get("observations")
    assert len(run["renders"]) == {
        "scored": 2,
        "improved": 2,
        "strongest": 2,
        "tradeoff": 2,
        "no_baseline": 0,
    }.get(mode, 1)
    if mode in {"scored", "improved", "tradeoff", "strongest"}:
        revision = run["plans"][-1]
        assert revision["decision"]["state"] in {"SELECTED", "NEEDS_REVIEW"}
        assert revision["decision"]["evaluation"]["opening_second"] == "SUPPORTED"
    if mode == "strongest":
        assert run["diagnostics"]["refinement"]["baseline_candidate"] == "2"
        assert run["plans"][1]["decision"]["creative_weaknesses"] == []
        target = tmp_path / "comparison-export"
        with factory() as session:
            export(session, settings, UUID(response.json()["id"]), target)
        report = json.loads((target / "report.json").read_text())
        assert report["planner_input"] == provider.calls[0]
        assert report["evaluator_input"] == provider.calls[1]
        assert report["refinement_input"] == provider.calls[2]
        assert set(report["stage_contracts"]) == {"PLANNER", "EVALUATOR", "REFINEMENT"}
        arms = {entry["comparison_arm"]: entry["plan_id"] for entry in report["renders"]}
        assert arms == {"A": run["plans"][1]["plan_id"], "B": run["plans"][2]["plan_id"]}


def test_fourth_unoffered_speech_segment_still_blocks_a_cut():
    saved = json.loads((Path(__file__).parent / "fixtures/opal_creative_quality.json").read_text())
    raw = next(plan for plan in saved["plans"] if plan["key"] == "focus-time")
    foreground = next(slot for slot in raw["slots"] if slot["role"] == "FOREGROUND")
    foreground.update(audio="DIALOGUE", segment_ids=[1])
    item = saved["catalogue"][foreground["ref"]]
    item["modes"].append("DIALOGUE")
    item["speech"] = [
        {"id": i, "start_ms": start, "end_ms": end, "text": "Hi"}
        for i, (start, end) in enumerate([(0, 1500), (1500, 3000), (3100, 4700), (6500, 7500)], 1)
    ]
    wire = {"media": {alias: prompt_media(row) for alias, row in saved["catalogue"].items()}}
    catalogue = stage_catalogue(saved["catalogue"], wire)
    assert catalogue[foreground["ref"]]["offered_segment_ids"] == [1, 2, 3]
    assert len(catalogue[foreground["ref"]]["speech"]) == 4

    def flags():
        return {
            flag["code"]
            for flag in validate_plan(Plan.model_validate(raw), saved["research"], catalogue)
        }

    assert "DIALOGUE_CUT" in flags()
    foreground["segment_ids"] = [4]
    assert {"DIALOGUE_CUT", "DIALOGUE_EVIDENCE_INVALID"} <= flags()


def test_compact_catalogue_preserves_breadth_and_recovery_can_rotate():
    run = SimpleNamespace(
        entry_point="ONBOARDING",
        inputs={
            "intended_use": "PRIVATE_DRAFT",
            "input_tokens": [12000, 10000],
            "output_tokens": [3000, 2000],
        },
        research={"items": [], "duration_policy": {"mode": "FLEXIBLE"}},
    )
    settings = Settings(_env_file=None, creative_engine_catalogue_chars=3600)
    clip = {
        "action": "Hands set a book down beside a cup",
        "end_action": "A notebook falls onto the floor",
        "media_type": "VIDEO",
        "range": [0, 4200],
        "duration_ms": 4200,
        "frames": {"f001": 1000, "f002": 2000},
        "keyable": False,
        "modes": ["MUTE"],
    }
    run.catalogue = {
        f"m{i}": {
            **clip,
            "recovery_only": i > 10,
            "observations": [
                {
                    "frame_ids": [f"f{j:03}"],
                    "action": "A person crosses the room " * 12,
                    "expression": "A steady gaze " * 12,
                    "framing": "Portrait " * 12,
                }
                for j in range(1, 3)
            ],
        }
        for i in range(1, 13)
    }
    payload = planner_payload(run, run.catalogue, settings)
    assert len(payload["media"]) >= 8
    assert any("observations" in row for row in payload["media"].values())
    assert "m11" not in payload["media"]
    run.diagnostics = {"planner_payload": payload}
    alternate = recovery_payload(run, {"blocking_codes": ["CAPTION_TOO_FAST"]}, settings)
    assert {"m11", "m12"} <= set(alternate["media"]) - payload["media"].keys()


async def test_worker_keeps_unoffered_dialogue_for_trim_validation(engine, factory, tmp_path):
    client, settings = engine
    brand, _ = seed(factory)
    setup = campaign(client, brand)
    reaction = ingest(
        factory,
        settings,
        clip_with_subject(tmp_path / "spoken.mp4"),
        "Green screen reaction",
        dialogue=True,
    )
    extra_speech = [
        {"id": i, "start_ms": a, "end_ms": b, "text": "Yes", "uncertain": False}
        for i, (a, b) in enumerate([(0, 500), (2450, 2800), (3200, 4100)], 2)
    ]
    add_moment(factory, reaction, keyed=True, dialogue=True, extra_speech=extra_speech)
    ingest(factory, settings, clip(tmp_path / "desk.mp4"), "Study desk")
    pending = client.post(
        f"/v1/campaigns/{setup['id']}/creative-runs",
        json={"expected_revision": 1, "request_key": "cut-dialogue"},
    ).json()
    provider = MockCreative(settings, keyed=True, dialogue=True)
    assert await RunWorker(factory, settings, provider).process_once()
    result = client.get(pending["poll_url"]).json()
    assert [entry["id"] for entry in provider.calls[0]["media"]["m1"]["speech"]] == [1, 2, 3]
    assert len(provider.calls) == 1
    assert result["outcome"] == "PLAN_VALIDATION_FAILED"
    assert "DIALOGUE_CUT" in {flag["code"] for flag in result["plans"][0]["decision"]["flags"]}
    with factory() as session:
        saved = session.get(CreativeRun, UUID(pending["id"]))
        assert [line["id"] for line in saved.catalogue["m1"]["speech"]] == [1, 2, 3, 4]


@pytest.mark.parametrize("mode", ["advisory", "unsupported", "rewrite"])
async def test_private_policy_replays_an_evaluated_plan_without_approval_or_inference(
    engine, factory, tmp_path, mode
):
    client, settings = engine
    brand, _ = seed(factory)
    source = ingest(factory, settings, clip(tmp_path / "policy.mp4"), "Study desk")
    add_moment(factory, source)
    setup = campaign(client, brand)

    class ReviewCopy(MockCreative):
        async def request_structured(self, *args):
            result = await super().request_structured(*args)
            if args[1] is EvaluationResult:
                assessment = result["assessments"][0]
                assessment.update(
                    decision="REJECT",
                    opening_second="WEAK",
                    copy_grounding="REVIEW" if mode == "advisory" else "UNSUPPORTED",
                )
                if mode == "rewrite":
                    assessment["claim_free_copy"] = {
                        "captions": ["My study break", "Back to the books"],
                        "payoff": "Back to the books",
                        "reason": "Retains the situation without a claim",
                    }
            return result

    provider = ReviewCopy(settings)
    request = client.post(
        f"/v1/campaigns/{setup['id']}/creative-runs",
        json={"expected_revision": 1, "request_key": mode, "auto_render": mode == "rewrite"},
    ).json()
    assert await RunWorker(factory, settings, provider).process_once()
    result = client.get(request["poll_url"]).json()
    original = result["plans"][0]
    path = f"/v1/creative-plans/{original['plan_id']}/revisions/1/renders"
    if mode == "rewrite":
        assert result["outcome"] == "READY" and len(result["renders"]) == 1
        revised = next(row for row in result["plans"] if row["candidate_key"] == "claim-free-1")
        assert revised["payload"]["plan"]["hook"] == "My study break"
        assert revised["private_render_decision"]["policy"] == "CONFIRMED_CONTEXT_PRIVATE_RENDER_V1"
    else:
        queued = client.post(path, json={"request_key": "policy-replay"})
        if mode == "unsupported":
            assert queued.status_code == 422
            assert queued.json()["error"]["code"] == "ENGINE_UNSUPPORTED_COPY"
        else:
            assert queued.status_code == 202, queued.text
            assert client.post(path, json={"request_key": "policy-replay"}).json() == queued.json()
            replay = client.get(request["poll_url"]).json()["plans"][0]
            assert replay["decision"] == original["decision"] and replay["approval"] is None
            assert replay["private_render_decision"]["copy_grounding"] == "REVIEW"
    assert len(provider.calls) == 2


def test_default_foreground_audio_preserves_grants_and_complete_speech():
    fixture = json.loads(
        (Path(__file__).parent / "fixtures/opal_creative_quality.json").read_text()
    )
    plan = Plan.model_validate(next(p for p in fixture["plans"] if p["key"] == "focus-time"))
    item = fixture["catalogue"]["m2"]
    item["speech_boundaries"] = [interval(6300, 7500)]
    item["modes"].append("ORIGINAL")
    assert default_foreground_audio(plan, fixture["catalogue"]) == (plan, [])
    item["speech_boundaries"] = [interval(6300, 6800)]
    item["original_requires_full_clip"] = True
    assert default_foreground_audio(plan, fixture["catalogue"]) == (plan, [])
    item["original_requires_full_clip"] = False
    audible, changes = default_foreground_audio(plan, fixture["catalogue"])
    foreground = next(slot for slot in audible.slots if slot.role == "FOREGROUND")
    assert foreground.audio == "ORIGINAL"
    assert changes[0]["code"] == "FOREGROUND_AUDIO_DEFAULTED"
    assert next(slot for slot in audible.slots if slot.role == "BACKGROUND").audio == "MUTE"
    item["modes"].remove("ORIGINAL")
    assert default_foreground_audio(plan, fixture["catalogue"]) == (plan, [])


def test_private_reaction_policy_blocks_a_muted_reaction():
    fixture = json.loads(
        (Path(__file__).parent / "fixtures/opal_creative_quality.json").read_text()
    )
    plan = Plan.model_validate(next(p for p in fixture["plans"] if p["key"] == "focus-time"))
    flags = validate_plan(
        plan, fixture["research"], fixture["catalogue"], require_reaction_audio=True
    )
    assert {"code": "REACTION_AUDIO_REQUIRED", "severity": "BLOCK"} in flags
