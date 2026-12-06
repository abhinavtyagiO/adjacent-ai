"""Exercise both real API entry points against saved BIP fixtures and PostgreSQL."""

import os
import shutil
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.config import get_settings
from app.creative.engine.models import CreativeRun, CreativeRunCall
from app.creative.engine.schemas import EvaluationResult, PlannerResult
from app.creative.engine.worker import RunWorker
from app.errors import DomainError
from app.media_library.intake import Intake, library_for
from app.media_library.schemas import Permissions
from app.media_understanding.models import MomentVersion, UnderstandingJob, VisualEvidence
from app.models import ExtractionJob, Profile, now
from app.transcription.models import MachineTranscript, MediaAnalysis
from app.video.models import MediaAsset, RenderJob
from app.video.process import run_local
from app.video.worker import RenderWorker
from tests.test_creative_workflow import campaign, seed
from tests.test_video import create_clip, rendered_rgb


@pytest.fixture
def engine(client, tmp_path, monkeypatch):
    monkeypatch.setenv("API_ACCESS_TOKEN", "test-creative-token")
    monkeypatch.setenv("MEDIA_STORAGE_PATH", str(tmp_path / "store"))
    monkeypatch.setenv("CREATIVE_RECOMMENDATIONS_ENABLED", "true")
    monkeypatch.setenv("CREATIVE_RECOMMENDATIONS_AUTO_RENDER", "true")
    monkeypatch.setenv("CREATIVE_ENGINE_AUTO_DRAFT_REVIEWABLE", "true")
    monkeypatch.setenv("CREATIVE_RECOMMENDATIONS_DURATION_SECONDS", "6")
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


def add_moment(factory, asset_id, *, keyed=False, dialogue=False):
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
                payload={"audio": {"index": 1, "offset_ms": 450}, "segments": [speech]},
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
                dialogue_evidence=[speech] if dialogue else [],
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
        items = [i for i in payload["research"]["items"] if i["capability"]]
        # Prefer a sourced claim within the requested offering scope.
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
                    "offering_key": brief["offering_key"],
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
    assert run["outcome"] == "NEEDS_REVIEW", run["plans"][0]["decision"]
    assert len(transport.calls) == 2
    assert transport.calls[0]["media"]["m1"]["dependence"] == "UNKNOWN"
    assert transport.calls[0]["media"]["m1"]["speech"] == []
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
    assert plan["can_edit"] and plan["approved"] and plan["captions"][0]["beat_index"] == 0
    assert render["playback"]["play_url"] == link
    assert not {"calls", "model", "diagnostics"} & workspace.keys()
    thumbnail = plan["media"][0]["selected"]["thumbnail_url"]
    assert client.get(thumbnail).headers["content-type"] == "image/jpeg"
    (card,) = client.get(f"/v1/brands/{brand}/renders").json()["items"]
    assert card["id"] == render["id"] and card["run_id"] == workspace["id"]
    assert card["plan_id"] == plan["plan_id"]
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


async def test_keyed_render_and_dialogue_sync(engine, factory, tmp_path):
    client, settings = engine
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
    transport = MockCreative(settings, keyed=True, dialogue=True)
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
    assert timeline["subtitles"][0]["start_frame"] == 60
    assert timeline["subtitles"][0]["end_frame"] == 104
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
            result["plans"][0].update(objective="Install a different app", offering_key="invented")
            return result

    response = client.post(
        f"/v1/campaigns/{setup['id']}/creative-runs",
        json={"expected_revision": 1, "request_key": "wrong-offering"},
    )
    assert response.status_code == 202, response.text
    provider = WrongObjective(settings)
    assert await RunWorker(factory, settings, provider).process_once()
    result = client.get(response.json()["poll_url"]).json()
    assert result["outcome"] == "NO_CREATIVE_FIT"
    flags = {f["code"] for f in result["plans"][0]["decision"]["flags"]}
    assert {"OBJECTIVE_MISMATCH", "UNGROUNDED_PAYOFF"} <= flags
    assert len(provider.calls) == 1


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
