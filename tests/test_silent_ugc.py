"""Local fixture creation doubles as the full API + real render acceptance test."""

import os
import subprocess
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.creative.engine.models import CreativePlanMedia, CreativePlanRevision
from app.creative.models import Campaign
from app.creative.schemas import CampaignBrief
from app.models import Profile
from app.ugc.cli import execute
from app.ugc.models import Generation, Hook
from app.video.models import RenderJob
from app.video.worker import RenderWorker
from tests.test_creative_workflow import seed

FILES = Path("frontend/public/formats")


def setup_library(factory, config, folder, fitness=False):
    brand, _ = seed(factory, "fitness" if fitness else "opal")
    feature = "workout timer" if fitness else "app blocking"
    problem = "losing count" if fitness else "endless scrolling"
    with factory.begin() as db:
        profile = db.get(Profile, brand)
        profile.status = "CONFIRMED"

    def op(action, **kwargs):
        with factory() as db:
            result = execute(db, config, dict(action=action, **kwargs))
            db.commit()
            return result

    rights = dict(
        analyze_visual=True, license_reference="Original local illustration", customer_preview=True
    )

    def asset(kind, path, **kwargs):
        return op(
            "asset",
            data=dict(
                kind=kind,
                path=str(path),
                source="Local illustration",
                rights={**rights, "private_draft": kind == "footage"},
                generation_authorized=True,
                **kwargs,
            ),
        )

    for i, name in enumerate(["Kai", "Alex"]):
        path = FILES / ("creator.mp4" if not i else "alternate.mp4")
        portrait = folder / f"{name}.png"
        subprocess.run(
            [
                "ffmpeg",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(path),
                "-frames:v",
                "1",
                str(portrait),
            ],
            check=True,
        )
        image = asset("portrait", portrait)
        op(
            "creator",
            key=name,
            state="active",
            data=dict(name=name, description="Illustration", portraits=[image]),
        )
        moment = dict(
            activity="Checking a phone",
            expression="surprised" if not i else "curious",
            environment="Study desk",
            patterns=["discovery", "curiosity", "frustration", "regret", "comparison"],
            contexts=["phone", feature],
            feature=feature,
            problem=problem,
        )
        ref = asset("reference", path, moment=moment)
        req = dict(
            creator=name,
            version=1,
            images=[image],
            reference=ref,
            mode="reference_guided",
            model="illustration",
            prompt="Look up",
            seconds=6,
        )
        op("submit", key=name, data=req)
        asset("footage", path, moment=moment, job=name)
        op("review", key=name, by="Fixture reviewer", approve=True)
    return brand, req


@pytest.mark.parametrize("fitness", [False, True])
def test_render(client, factory, tmp_path, monkeypatch, fitness):
    monkeypatch.setenv("API_ACCESS_TOKEN", "test-creative-token")
    monkeypatch.setenv("MEDIA_STORAGE_PATH", os.getenv("UGC_STORE", str(tmp_path / "media")))
    monkeypatch.setenv("UGC_MOCK_ENABLED", "true")
    get_settings.cache_clear()
    config = get_settings()
    client.headers["Authorization"] = "Bearer test-creative-token"
    brand, req = setup_library(factory, config, tmp_path, fitness)
    print("Brand", brand)
    base = f"/v1/brands/{brand}/ugc"

    def op(action, **kwargs):
        with factory.begin() as db:
            return execute(db, config, dict(action=action, key="fixture", **kwargs))

    req["settings"] = {"fail_first": True}
    assert op("submit", provider="mock", data=req) == op("submit", provider="mock", data=req)
    assert op("poll")["status"] == "FAILED"
    op("retry")
    assert len(op("poll")["attempts"]) == 2
    assert op("poll")["actual_cents"] == 0
    assert len(client.get(base).json()) == 2
    feature = "workout timer" if fitness else "app blocking"
    problem = "losing count" if fitness else "endless scrolling"
    source = FILES / ("fitness.mp4" if fitness else "demo.mp4")
    recording = tmp_path / "recording.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-i",
            str(source),
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=6",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            str(recording),
        ],
        check=True,
    )
    res = client.post(
        base + "/demo",
        params=dict(
            feature=feature,
            problem=problem,
            activity="Start phone " + feature,
            benefit="Focus",
            owned=True,
            start_ms=1000,
            end_ms=5000,
        ),
        content=recording.read_bytes(),
    )
    assert res.status_code == 200, res.text
    demo = res.json()["id"]
    preview = tmp_path / "preview.mp4"
    preview.write_bytes(client.get(base + "/media/" + demo).content)
    from app.video.process import MediaProcessor

    processor = MediaProcessor(20)
    details = processor.describe(processor.probe(preview), preview.stat().st_size)
    assert details["audio_streams"] == 0
    assert details["duration_seconds"] == pytest.approx(4, abs=0.08)
    rows = client.get(base).json()
    clip = next(i for i in rows if i["kind"] == "footage")
    draft = dict(
        key="baseline",
        revision=5,
        footage=clip["asset_id"],
        demo=demo,
        hook="Wait, Stride Lab has a workout timer?" if fitness else "Wait, Opal has app blocking?",
        seconds=6,
        approved=True,
    )
    res = client.post(base, json=draft)
    assert res.status_code == 200, res.text
    assert client.post(base, json=draft).json() == res.json()
    run = "/v1/creative-runs/" + res.json()["id"] + "/workspace"
    assert client.get(run).json()["plans"][0]["hook"] == draft["hook"]
    if os.getenv("UGC_RENDER"):
        assert RenderWorker(factory, config).process_once()
        with factory() as db:
            job = db.scalar(select(RenderJob))
            assert job.status == "SUCCEEDED", vars(job)
        links = client.get(run).json()["renders"][0]["playback"]
        video = client.get(links["download_url"])
        assert video.content[4:8] == b"ftyp"
        if os.getenv("UGC_SAMPLE"):
            Path(os.environ["UGC_SAMPLE"]).with_name(
                "fitness.mp4" if fitness else "opal.mp4"
            ).write_bytes(video.content)
    plan = client.get(run).json()["plans"][0]["plan_id"]
    edit = client.post(
        f"/v1/creative-plans/{plan}/revisions",
        json=dict(
            expected_revision=1,
            caption_edits=[dict(beat_index=0, text="How does " + feature + " work?")],
        ),
    )
    assert edit.status_code == 201, edit.text
    with factory.begin() as db:
        assert len(list(db.scalars(select(Generation)))) == 3
        pinned = list(
            db.scalars(select(CreativePlanMedia).where(CreativePlanMedia.plan_id == UUID(plan)))
        )
        assert len(pinned) == 4 and len({x.asset_id for x in pinned}) == 2
        assert all(x.analysis_id for x in pinned)
        campaign = Campaign(
            brand_id=brand,
            brief=CampaignBrief(
                objective="Awareness",
                audience="Students",
                duration_seconds=6,
                target_platform="Instagram",
            ).model_dump(mode="json"),
        )
        db.add(campaign)
        db.flush()
        cid = str(campaign.id)
    batch = dict(draft, key="batch", campaign=cid, revision=1, variations=2, rotate=True)
    assert client.post(base, json=dict(batch, seconds=5)).status_code == 422
    result = client.post(base, json=batch)
    assert result.status_code == 200, result.text
    with factory() as db:
        plans = list(
            db.scalars(select(CreativePlanRevision).filter_by(run_id=UUID(result.json()["id"])))
        )
        assert len({row.payload["plan"]["hook"] for row in plans}) == 2
        assert (
            len(
                {
                    db.scalar(
                        select(CreativePlanMedia).filter_by(plan_id=row.plan_id, slot="BACKGROUND")
                    ).asset_id
                    for row in plans
                }
            )
            == 2
        )
    other, _ = seed(factory, "opal" if fitness else "fitness")
    assert client.get(f"/v1/brands/{other}/ugc/media/{demo}").status_code == 404
    assert client.post(base, json=dict(draft, key="solo", demo=None)).status_code == 200
    monkeypatch.setenv("CREATIVE_WORKSPACE_ID", str(brand))
    get_settings.cache_clear()
    assert client.get(base + "/media/" + demo).status_code == 404


def test_hooks(factory):
    data = dict(
        category="discovery",
        structure="What changes with {feature}?",
        provenance="Authored fixture",
    )
    with factory.begin() as db:
        for i in range(2):
            execute(db, get_settings(), dict(action="hook", data=dict(data, industry=str(i))))
            db.flush()
        assert db.scalar(select(Hook)).data["industry"] == "1"
        assert len(list(db.scalars(select(Hook)))) == 1
        with pytest.raises(ValueError):
            execute(db, get_settings(), dict(action="hook", data=dict(data, metrics={"views": 1})))


def test_generation_contract():
    from uuid import uuid4

    from app.ugc.providers import Request

    inputs = dict(
        creator="actor", version=1, images=[uuid4()], model="local", prompt="turn", seconds=5
    )
    assert Request(**inputs, mode="animation").reference is None
    with pytest.raises(ValueError):
        Request(**inputs, mode="identity_replacement")
    with pytest.raises(ValueError):
        Request(**inputs, mode="animation", reference=uuid4())


def test_review_and_provider_controls(factory, tmp_path):
    from app.ugc.library import authorize, review
    from app.ugc.planner import options
    from app.ugc.providers import Request, transition

    config = get_settings().model_copy(update={"ugc_mock_enabled": True})
    brand, req = setup_library(factory, config, tmp_path)
    with factory.begin() as db:
        request = Request.model_validate(req)
        with pytest.raises(ValueError, match="replacement"):
            authorize(db, request.model_copy(update={"mode": "identity_replacement"}))
        review(db, req["creator"], "QA", False)
        db.flush()
        assert len(options(db, config, brand)) == 1
        job = transition(db, config, "cancel", "submit", "mock", request)
        assert job.status == "RUNNING"
        assert transition(db, config, "cancel", "cancel").status == "CANCELLED"
        with pytest.raises(ValueError, match="already bound"):
            transition(
                db, config, "cancel", "submit", "mock", request.model_copy(update={"seconds": 4})
            )
        with pytest.raises(ValueError, match="Mock disabled"):
            transition(
                db,
                config.model_copy(update={"ugc_mock_enabled": False}),
                "new",
                "submit",
                "mock",
                request,
            )
