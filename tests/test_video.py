"""Media and render tests use locally generated files and no model or stock requests."""

import os
import subprocess
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.creative.models import CreativeConcept
from app.creative.schemas import SingleCaption
from app.creative.service import require
from app.errors import DomainError
from app.main import create_app
from app.models import Brand, now
from app.video.captions import social_white_layout
from app.video.models import RenderJob, VideoSpec
from app.video.process import MediaProcessor, run_local
from app.video.service import compile_captions
from app.video.storage import LocalStorage
from app.video.worker import RenderWorker
from tests.creative_helpers import MockCreativeTransport
from tests.test_creative_workflow import campaign, enqueue, seed

HEADERS = {"Authorization": "Bearer media-test-token"}


@pytest.fixture
def media_settings(factory, monkeypatch, tmp_path):
    monkeypatch.setenv("MEDIA_STORAGE_PATH", str(tmp_path / "private"))
    get_settings.cache_clear()
    return get_settings()


@pytest.fixture
def media_client(media_settings, monkeypatch):
    monkeypatch.setenv("API_ACCESS_TOKEN", "media-test-token")
    get_settings.cache_clear()
    with TestClient(create_app(), headers=HEADERS) as client:
        yield client


def create_clip(path, duration=16, codec="libx264", size="360x640", background=None):
    source = f"color=c={background}:s={size}" if background else f"testsrc2=s={size}"
    run_local(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-f",
            "lavfi",
            "-i",
            f"{source}:r=30:d={duration}",
            "-c:v",
            codec,
            "-threads",
            "2",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        45,
        "FIXTURE_FAILED",
        "Could not generate the local test clip",
    )
    return path.read_bytes()


def test_private_storage_atomic_reads_and_key_isolation(tmp_path):
    from io import BytesIO

    storage = LocalStorage(tmp_path / "store")
    storage.write("media/brand/test.mp4", BytesIO(b"123456"))
    assert b"".join(storage.stream("media/brand/test.mp4", 1, 2)) == b"23"
    with pytest.raises(DomainError):
        storage.read("media/../test.mp4")
    storage.delete("media/brand/test.mp4")
    with pytest.raises(DomainError) as error:
        storage.size("media/brand/test.mp4")
    assert error.value.code == "MEDIA_FILE_MISSING"


def test_caption_frames_and_readability():
    frames = compile_captions(
        SingleCaption(
            treatment="SINGLE_CAPTION",
            text="Focus on one thing.",
            closing_brand_message="Opal",
        ),
        450,
    )
    assert frames[0]["start_frame"] == 0
    assert frames[0]["end_frame"] == frames[1]["start_frame"]
    assert frames[1]["end_frame"] == 450
    with pytest.raises(DomainError) as error:
        compile_captions(
            SingleCaption(treatment="SINGLE_CAPTION", text="A long phrase. " * 12), 150
        )
    assert error.value.code == "CAPTION_TOO_LONG"


def test_media_processing_normalizes_only_incompatible_inputs(tmp_path):
    source = tmp_path / "source.mp4"
    original = create_clip(source, codec="mpeg4", duration=2)
    metadata, derivative, thumb = MediaProcessor(30).process(source, tmp_path)
    assert derivative.is_file() and thumb.is_file()
    assert metadata["codec"] == "mpeg4" and metadata["normalized"]["codec"] == "h264"
    assert source.read_bytes() == original
    with pytest.raises(DomainError) as error:
        MediaProcessor(30).validate_render(derivative, 450, False)
    assert error.value.code == "INVALID_OUTPUT"


def test_media_processing_remuxes_compatible_quicktime(tmp_path):
    source = tmp_path / "source.mov"
    original = create_clip(source, duration=2)
    metadata, derivative, _ = MediaProcessor(30).process(source, tmp_path)
    assert metadata["extension"] == "mov"
    assert metadata["normalized"]["extension"] == "mp4"
    assert metadata["normalized"]["codec"] == metadata["codec"] == "h264"
    assert derivative.is_file()
    assert source.read_bytes() == original


def upload(client, brand, data):
    return client.post(
        f"/v1/brands/{brand}/media?purpose=BACKGROUND&confirm_rights=true",
        content=data,
        headers={"Content-Type": "application/octet-stream"},
    )


@pytest.mark.integration
def test_media_upload_deduplication_auth_limits_and_brand_boundary(
    media_client,
    factory,
    tmp_path,
):
    first, _ = seed(factory)
    with factory.begin() as db:
        other = Brand(website_url="https://example.org/")
        db.add(other)
        db.flush()
        second = other.id
    data = create_clip(tmp_path / "fixture.mp4", duration=2)
    result = upload(media_client, first, data)
    assert result.status_code == 201, result.text
    asset = result.json()
    assert asset["details"]["width"] == 360
    assert asset["details"]["duration_seconds"] == 2
    assert not asset["has_normalized_derivative"]
    assert upload(media_client, first, data).json()["id"] == asset["id"]
    assert upload(media_client, second, data).json()["id"] != asset["id"]
    assert media_client.get(f"/v1/brands/{second}/media/{asset['id']}").status_code == 404
    assert (
        media_client.get(asset["thumbnail_url"], headers={"Authorization": ""}).status_code == 401
    )
    assert media_client.get(asset["thumbnail_url"]).headers["content-type"] == "image/jpeg"
    assert upload(media_client, first, b"not media").status_code == 422


async def approve_fixture(factory, client, settings):
    """Use mock Phase 2A output to exercise the existing campaign review workflow."""
    from app.creative.worker import CreativeWorker

    brand, _ = seed(factory)
    c = campaign(client, brand)
    j = enqueue(client, c["id"])
    assert await CreativeWorker(factory, settings, MockCreativeTransport(settings)).process_once()
    rows = client.get(f"/v1/campaigns/{c['id']}/concepts?job_id={j['id']}").json()["items"]
    concept = rows[0]
    response = client.post(
        f"/v1/concepts/{concept['id']}/approve",
        json={
            "expected_revision": 1,
            "human_review_completed": True,
            "acknowledge_claim_risks": True,
            "acknowledge_asset_requirements": True,
        },
    )
    assert response.status_code == 200, response.text
    return brand, response.json()


@pytest.mark.integration
async def test_spec_permissions_stale_claim_and_worker_failure(
    media_client, factory, settings, tmp_path
):
    brand, concept = await approve_fixture(factory, media_client, settings)
    data = create_clip(tmp_path / "fixture.mp4")
    asset = upload(media_client, brand, data).json()
    route = f"/v1/concepts/{concept['id']}/video-specs"
    payload = {
        "expected_concept_revision": concept["revision"],
        "background_asset_id": asset["id"],
        "confirm_media_use": True,
    }
    assert media_client.post(route, json={**payload, "confirm_media_use": False}).status_code == 422
    assert (
        media_client.post(route, json={**payload, "expected_concept_revision": 1}).status_code
        == 409
    )
    unreviewed_copy = {"treatment": "SINGLE_CAPTION", "text": "Unreviewed copy"}
    rejected = media_client.post(route, json={**payload, "final_captions": unreviewed_copy})
    assert rejected.status_code == 422 and rejected.json()["error"]["code"] == "CAPTION_OVERRIDE"
    rejected = media_client.post(route, json={**payload, "brand_label": "Unreviewed label"})
    assert rejected.status_code == 422
    assert rejected.json()["error"]["code"] == "BRAND_OVERLAY_NOT_APPROVED"

    # Older approved concepts must go through concept review to add caption copy.
    with factory.begin() as db:
        row = require(db, CreativeConcept, UUID(concept["id"]))
        row.content = {key: value for key, value in row.content.items() if key != "on_screen_copy"}
    legacy = media_client.post(
        route, json={**payload, "final_captions": unreviewed_copy, "confirm_legacy_captions": True}
    )
    assert legacy.status_code == 422 and legacy.json()["error"]["code"] == "FINAL_CAPTIONS_REQUIRED"
    with factory.begin() as db:
        require(db, CreativeConcept, UUID(concept["id"])).content = concept["content"]

    response = media_client.post(route, json={**payload, "brand_label": "Opal"})
    assert response.status_code == 201, response.text
    spec = response.json()
    assert spec["payload"]["captions"][0]["text"] == concept["content"]["on_screen_copy"]["text"]
    base = f"/v1/video-specs/{spec['id']}"
    asset_url = f"{base}/media/{asset['id']}"
    assert media_client.get(asset_url, headers={"Authorization": ""}).status_code == 401
    assert media_client.get(f"{base}/media/{uuid4()}").status_code == 404
    ranged = media_client.get(asset_url, headers={"Range": "bytes=0-31"})
    assert ranged.status_code == 206 and len(ranged.content) == 32
    rejected = media_client.patch(
        base,
        json={
            "expected_revision": 1,
            "confirm_media_use": True,
            "changes": {"brand_label": "Unreviewed label"},
        },
    )
    assert rejected.status_code == 422
    assert rejected.json()["error"]["code"] == "BRAND_OVERLAY_NOT_APPROVED"
    with factory.begin() as db:
        row = require(db, VideoSpec, UUID(spec["id"]))
        first, *rest = spec["payload"]["captions"]
        row.payload = {**row.payload, "captions": [{**first, "text": "Unreviewed copy"}, *rest]}
    tampered = media_client.post(f"{base}/renders", json={"expected_revision": 1})
    assert tampered.status_code == 422 and tampered.json()["error"]["code"] == "CAPTION_OVERRIDE"
    with factory.begin() as db:
        require(db, VideoSpec, UUID(spec["id"])).payload = spec["payload"]

    job = media_client.post(
        f"/v1/video-specs/{spec['id']}/renders", json={"expected_revision": 1}
    ).json()
    assert job["status"] == "PENDING"
    assert (
        media_client.post(
            f"/v1/video-specs/{spec['id']}/renders", json={"expected_revision": 1}
        ).json()["id"]
        == job["id"]
    )
    with factory.begin() as db:
        row = require(db, VideoSpec, UUID(spec["id"]))
        row.payload = {**row.payload, "fit": "contain"}
    renderer = SimpleNamespace(render=lambda *_: pytest.fail("Stale work must not render"))
    worker = RenderWorker(factory, get_settings(), renderer=renderer)
    assert worker.process_once()
    failed = media_client.get(job["poll_url"]).json()
    assert failed["status"] == "FAILED" and failed["error"]["code"] == "VIDEO_SPEC_STALE"
    assert not worker.process_once()


@pytest.mark.integration
async def test_caption_edit_preserves_legacy_render_and_review(
    media_client, factory, settings, tmp_path, monkeypatch
):
    brand, concept = await approve_fixture(factory, media_client, settings)
    asset = upload(media_client, brand, create_clip(tmp_path / "legacy.mp4")).json()
    target = f"/v1/concepts/{concept['id']}"
    response = media_client.post(
        target + "/video-specs",
        json={
            "expected_concept_revision": concept["revision"],
            "confirm_media_use": True,
            "background_asset_id": asset["id"],
            "brand_label": "Opal",
            "style": {"position": "TOP"},
        },
    )
    assert response.status_code == 201, response.text
    spec = response.json()
    prior = spec["payload"]
    assert prior["renderer_version"] == "1.0.0" and prior["caption_layout"] is None
    spec_route = f"/v1/video-specs/{spec['id']}"
    old_job = media_client.post(spec_route + "/renders", json={"expected_revision": 1}).json()
    caption_route = spec_route + "/caption-render"
    layout = social_white_layout(prior["captions"]).model_dump(mode="json")
    layer = layout["layers"][0]
    layer["position"] = {"x": 0.35, "y": 0.41}
    body = {"expected_revision": 1, "layout": layout}
    assert media_client.post(caption_route, json=body).json()["error"]["code"] == "RENDER_ACTIVE"
    with factory.begin() as session:
        job = session.get(RenderJob, UUID(old_job["id"]))
        job.status, job.finished_at = "SUCCEEDED", now()
    monkeypatch.setattr(
        "app.video.automatic_media.select_media",
        lambda *_a, **_kw: pytest.fail("Media must be reused"),
    )
    for invalid in (
        {**layer, "text": "Unreviewed promise"},
        {**layer, "position": {"x": -0.1, "y": 1}},
        {**layer, "style": {"font_family": "ARIAL", "font_weight": 800}},
        {**layer, "style": {"color": "red", "font_size": 200}},
        {**layer, "end_frame": 1800},
    ):
        rejected_layout = {**layout, "layers": [invalid, *layout["layers"][1:]]}
        assert (
            media_client.post(caption_route, json={**body, "layout": rejected_layout}).status_code
            == 422
        )
    timed = {
        **layout,
        "timing": "CUSTOM",
        "layers": [{**layer, "end_frame": layer["end_frame"] - 1}, *layout["layers"][1:]],
    }
    assert (
        media_client.post(caption_route, json={**body, "layout": timed}).json()["error"]["code"]
        == "CAPTION_TIMING_CONFIRMATION_REQUIRED"
    )
    update = media_client.post(caption_route, json=body)
    assert update.status_code == 202, update.text
    updated = update.json()
    assert updated["spec_revision"] == 2
    assert updated["inputs"]["caption_layout"] == layout
    assert updated["inputs"]["renderer_version"] == "1.1.0"
    for field in ("background", "brand_label", "cta_overlay", "captions", "concept_revision"):
        assert updated["inputs"][field] == prior[field]
    assert media_client.get(old_job["poll_url"]).json()["inputs"] == prior
    assert media_client.get(spec_route).json()["payload"] == updated["inputs"]
    assert media_client.get(target + "/productions").json()["items"] == []
    assert media_client.post(caption_route, json=body).status_code == 409

    with factory.begin() as session:
        session.get(RenderJob, UUID(updated["id"])).status = "FAILED"
        session.get(CreativeConcept, UUID(concept["id"])).revision += 1
    layer["position"]["x"] = 0.6
    assert (
        media_client.post(caption_route, json={**body, "expected_revision": 2}).status_code == 409
    )
    assert media_client.get(spec_route).json()["revision"] == 2


def rendered_rgb(path, second, crop):
    """Read a representative region at the actual 1080 × 1920 export resolution."""
    return subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-ss",
            str(second),
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-vf",
            f"crop={crop}",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "-",
        ],
        capture_output=True,
        check=True,
        timeout=25,
    ).stdout


@pytest.mark.integration
@pytest.mark.skipif(os.environ.get("RUN_REAL_RENDER") != "1", reason="Set RUN_REAL_RENDER=1")
async def test_real_text_over_broll_render_and_seek(media_client, factory, settings, tmp_path):
    brand, concept = await approve_fixture(factory, media_client, settings)
    asset = upload(
        media_client, brand, create_clip(tmp_path / "fixture.mp4", background="0x396079")
    ).json()
    response = media_client.post(
        f"/v1/concepts/{concept['id']}/video-specs",
        json={
            "expected_concept_revision": concept["revision"],
            "background_asset_id": asset["id"],
            "confirm_media_use": True,
            "brand_label": "Opal",
        },
    )
    assert response.status_code == 201, response.text
    job = media_client.post(
        f"/v1/video-specs/{response.json()['id']}/renders", json={"expected_revision": 1}
    ).json()
    assert RenderWorker(factory, get_settings()).process_once()
    done = media_client.get(job["poll_url"]).json()
    assert done["status"] == "SUCCEEDED", done
    assert done["artifact"]["metadata"]["decoded"]
    assert done["artifact"]["metadata"]["media"]["duration_seconds"] == 15
    assert done["artifact"]["metadata"]["media"]["audio_streams"] == 0
    assert done["diagnostics"]["caption_fonts"] == ["TIKTOK_SANS:700"]
    path = tmp_path / "portrait-clip-export.mp4"
    path.write_bytes(media_client.get(done["artifact"]["download_url"]).content)
    center = rendered_rgb(path, 1, "140:100:470:468")
    assert len(center) == 140 * 100 * 3
    assert sum(min(center[i : i + 3]) > 235 for i in range(0, len(center), 3)) > 5000
    # The background reaches an edge of the portrait frame.
    corner = rendered_rgb(path, 1, "4:4:0:0")[:3]
    assert corner[2] > corner[1] > corner[0] > 30
    played = media_client.get(done["artifact"]["play_url"], headers={"Range": "bytes=0-31"})
    assert played.status_code == 206 and len(played.content) == 32
    assert media_client.get(done["artifact"]["preview_url"]).status_code == 200
    history = media_client.get(f"/v1/brands/{brand}/renders?status=SUCCEEDED")
    assert history.status_code == 200
    assert history.json()["items"] == [
        {
            "id": done["id"],
            "spec_id": done["spec_id"],
            "spec_revision": 1,
            "status": "SUCCEEDED",
            "concept_title": concept["content"]["title"],
            "duration_seconds": 15,
            "preview_url": done["artifact"]["preview_url"],
            "created_at": history.json()["items"][0]["created_at"],
        }
    ]
    assert not media_client.get(f"/v1/brands/{brand}/renders?status=FAILED").json()["items"]
    other = media_client.post("/v1/brands", json={"website_url": "https://other-history.example/"})
    assert other.status_code == 201
    assert not media_client.get(f"/v1/brands/{other.json()['id']}/renders").json()["items"]


def create_photo(path, color):
    run_local(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-f",
            "lavfi",
            "-i",
            f"color={color}:s=360x640",
            "-frames:v",
            "1",
            "-threads",
            "1",
            "-update",
            "1",
            str(path),
        ],
        20,
        "FIXTURE_FAILED",
        "Could not generate the local test image",
    )
    return path.read_bytes()


@pytest.mark.integration
@pytest.mark.skipif(os.environ.get("RUN_REAL_RENDER") != "1", reason="Set RUN_REAL_RENDER=1")
async def test_real_product_reveal_with_sequential_captions(
    media_client,
    factory,
    settings,
    tmp_path,
):
    brand, concept = await approve_fixture(factory, media_client, settings)
    target = f"/v1/concepts/{concept['id']}"
    approved = media_client.patch(
        target,
        json={
            "expected_revision": concept["revision"],
            "changes": {
                "on_screen_copy": {
                    "treatment": "SEQUENTIAL_CAPTIONS",
                    "captions": [
                        {"beat": "HOOK", "text": "A closer look."},
                        {"beat": "DEVELOPMENT", "text": "Meet the first look."},
                        {"beat": "PRODUCT_CONNECTION", "text": "Compare the next view."},
                        {"beat": "PAYOFF", "text": "Find the details you like."},
                    ],
                }
            },
        },
    )
    assert approved.status_code == 200, approved.text
    reviewed = media_client.post(
        target + "/approve",
        json={
            "expected_revision": approved.json()["revision"],
            "human_review_completed": True,
            "acknowledge_claim_risks": True,
            "acknowledge_asset_requirements": True,
        },
    )
    assert reviewed.status_code == 200, reviewed.text
    photo_ids = []
    for i, color in enumerate(("teal", "gray")):
        response = media_client.post(
            f"/v1/brands/{brand}/media?purpose=PRODUCT&confirm_rights=true",
            content=create_photo(tmp_path / f"photo-{i}.png", color),
        )
        assert response.status_code == 201, response.text
        photo_ids.append(response.json()["id"])
    response = media_client.post(
        target + "/video-specs",
        json={
            "expected_concept_revision": reviewed.json()["revision"],
            "template": "PRODUCT_REVEAL",
            "product_asset_ids": photo_ids,
            "confirm_media_use": True,
            "fit": "contain",
        },
    )
    assert response.status_code == 201, response.text
    spec = response.json()
    assert len(spec["payload"]["captions"]) == 4 and len(spec["payload"]["products"]) == 2
    layout = spec["payload"]["caption_layout"]
    layout["timing"] = "CUSTOM"
    opening, support = layout["layers"][:2]
    opening["end_frame"] = support["start_frame"] + 60
    support["position"] = {"x": 0.54, "y": 0.55}
    support["style"].update(font_family="PUBLIC_SANS", font_weight=800, background="#FFF284")
    request = {"expected_revision": 1, "layout": layout, "confirm_timing_changes": True}
    overlap = {
        **layout,
        "layers": [opening, {**support, "position": opening["position"]}, *layout["layers"][2:]],
    }
    endpoint = f"/v1/video-specs/{spec['id']}/caption-render"
    assert media_client.post(endpoint, json={**request, "layout": overlap}).status_code == 422
    queued = media_client.post(endpoint, json=request)
    assert queued.status_code == 202, queued.text
    job = queued.json()
    assert RenderWorker(factory, get_settings()).process_once()
    done = media_client.get(job["poll_url"]).json()
    assert done["status"] == "SUCCEEDED", done.get("error")
    assert done["artifact"]["metadata"]["decoded"]
    assert done["diagnostics"]["caption_fonts"] == ["PUBLIC_SANS:800", "TIKTOK_SANS:700"]
    path = tmp_path / "portrait-product-export.mp4"
    path.write_bytes(media_client.get(done["artifact"]["download_url"]).content)
    second = (support["start_frame"] + 10) / 30
    top = rendered_rgb(path, second, "160:110:460:464")
    lower = rendered_rgb(path, second, "200:112:480:1000")
    assert sum(min(top[i : i + 3]) > 235 for i in range(0, len(top), 3)) > 5000
    assert (
        sum(
            lower[i] > 225 and lower[i + 1] > 210 and 90 < lower[i + 2] < 160
            for i in range(0, len(lower), 3)
        )
        > 5000
    )
    assert (
        media_client.get(done["artifact"]["download_url"])
        .headers["content-disposition"]
        .startswith("attachment")
    )
