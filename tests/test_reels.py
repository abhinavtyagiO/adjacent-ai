"""Exercise the durable Reel state machine and real Graph request shaping offline."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from urllib.parse import parse_qs
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select

from app.config import get_settings
from app.errors import DomainError
from app.models import now
from app.social.meta import Meta
from app.social.models import ReelPublication, SocialConnection
from app.social.reel_worker import ReelWorker
from app.social.reels import PUBLISH_SCOPE, Schedule
from tests.social_fixture import TEST_TOKEN, GraphFixture
from tests.test_social import Workspace


class ReelGraph(GraphFixture):
    def __init__(self):
        super().__init__()
        self.scopes.append(PUBLISH_SCOPE)
        self.status = "FINISHED"
        self.timeout = False
        self.permalink_error = False
        self.publish_writes = 0

    def __call__(self, request):
        path = request.url.path.removeprefix("/v27.0/")
        if request.method == "POST":
            assert request.headers["Authorization"] == "Bearer " + TEST_TOKEN
            body = parse_qs(request.content.decode())
            assert body.get("appsecret_proof")
            if path == "501/media":
                assert body["media_type"] == ["REELS"]
                assert body["video_url"] == ["https://delivery.example/signed.mp4"]
                return httpx.Response(200, json={"id": "701"})
            assert path == "501/media_publish" and body["creation_id"] == ["701"]
            self.publish_writes += 1
            if self.timeout:
                raise httpx.ReadTimeout("provider response lost")
            return httpx.Response(200, json={"id": "702"})
        if path == "501/content_publishing_limit":
            return httpx.Response(
                200, json={"data": [{"quota_usage": 0, "config": {"quota_total": 100}}]}
            )
        if path == "701":
            return httpx.Response(200, json={"status_code": self.status})
        if path == "702":
            if self.permalink_error:
                return httpx.Response(500, json={"error": {"code": 1}})
            return httpx.Response(
                200,
                json={
                    "permalink": "https://www.instagram.com/reel/sample/",
                    "timestamp": "2026-12-13T07:00:00+00:00",
                },
            )
        return super().__call__(request)


@pytest.fixture
def reel(factory, client, monkeypatch, request, tmp_path):
    w = Workspace(factory, client, monkeypatch)
    w.graph = ReelGraph()
    from app.social.meta import provider

    client.app.dependency_overrides[provider] = w.graph.provider
    for key, value in {
        "SOCIAL_WORKSPACE_ORIGIN": "http://127.0.0.1:3000",
        "INSTAGRAM_PUBLISHING_ENABLED": "true",
        "MEDIA_S3_BUCKET": "private-test",
        "MEDIA_S3_REGION": "us-east-1",
        "MEDIA_S3_BUCKET_OWNER": "123456789012",
    }.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    account = w.link()
    render = uuid4()
    release = {"sha256": "a" * 64, "spec_revision": 2}

    def verified(db, brand, render_id, **kwargs):
        if brand != w.brand or render_id != render:
            raise DomainError("REEL_INELIGIBLE", "No approved organic rights.", 422)
        return release, "Example hook"

    if getattr(request, "param", "") == "actual_release":
        import shutil

        from app.video.worker import RenderWorker
        from tests.reel_smoke_fixture import seed_commercial

        class StagedPicture:
            def render(self, plan, directory, assets, output):
                shutil.copyfile(assets / "picture.mp4", output)

        monkeypatch.setenv("MEDIA_STORAGE_PATH", str(tmp_path))
        monkeypatch.setenv("MEDIA_STORAGE_BACKEND", "local")
        get_settings.cache_clear()
        settings = get_settings()
        _, render, w.asset = seed_commercial(factory, settings, brand_id=w.brand)
        assert RenderWorker(factory, settings, renderer=StagedPicture()).process_once()
    else:
        monkeypatch.setattr("app.social.reels.resolve_release", verified)
        monkeypatch.setattr("app.social.reel_worker.resolve_release", verified)
    w.body = {
        "render_id": str(render),
        "connection_id": account["id"],
        "request_id": str(uuid4()),
        "caption": "A freshly rendered Reel.",
        "approved": True,
    }
    w.account = UUID(account["id"])
    yield w
    get_settings.cache_clear()


def worker(w):
    return ReelWorker(
        w.factory,
        Meta(get_settings(), httpx.Client(transport=httpx.MockTransport(w.graph))),
        stage=lambda *_: "https://delivery.example/signed.mp4",
    )


def enqueue(w, **overrides):
    r = w.call("reels", {**w.body, **overrides})
    assert r.status_code == 202, r.text
    return r.json()["id"]


def make_due(w, *, schedule=False):
    with w.factory.begin() as db:
        row = db.scalar(select(ReelPublication))
        row.next_at = now() - timedelta(seconds=1)
        if schedule:
            row.schedule_at = row.next_at


def read(w):
    return max(
        w.call("reels?render_id=" + w.body["render_id"]).json(),
        key=lambda item: item["schedule_at"],
    )


def test_publish_once_across_restart_and_link_failure(reel):
    w = reel
    post = enqueue(w)
    assert enqueue(w) == post
    assert w.call("reels", {**w.body, "request_id": str(uuid4())}).status_code == 409
    assert worker(w).run_once()
    assert read(w)["status"] == "PROCESSING"
    make_due(w)
    assert worker(w).run_once()
    assert read(w)["media_id"] == "702"
    w.graph.permalink_error = True
    assert worker(w).run_once()
    assert read(w)["status"] == "PUBLISHED"
    w.graph.permalink_error = False
    make_due(w)
    assert worker(w).run_once()
    assert read(w)["permalink"].endswith("/sample/")
    assert read(w)["published_at"] == "2026-12-13T07:00:00Z"
    assert read(w)["processing_ms"] >= 0
    assert w.graph.publish_writes == 1


def test_timeout_reconciles_without_resending(reel):
    w = reel
    enqueue(w)
    worker(w).run_once()
    make_due(w)
    w.graph.timeout = True
    worker(w).run_once()
    assert read(w)["status"] == "VERIFYING"
    make_due(w)
    w.graph.status = "PUBLISHED"
    worker(w).run_once()
    assert read(w)["status"] == "PUBLISHED"
    assert read(w)["error_code"] == "REEL_MEDIA_ID_UNAVAILABLE"
    assert w.graph.publish_writes == 1


def test_schedule_reschedule_cancel_and_brand_isolation(reel):
    future = (now() + timedelta(hours=2)).isoformat()
    post = enqueue(reel, scheduled_at=future)
    assert not worker(reel).run_once()
    assert reel.call(f"reels/{post}/cancel", {}, brand=reel.other).status_code == 404
    revised = (now() + timedelta(hours=4)).isoformat()
    assert reel.call(f"reels/{post}/reschedule", {"scheduled_at": revised}).status_code == 200
    assert not worker(reel).run_once()
    assert reel.call(f"reels/{post}/cancel", {}).json()["status"] == "CANCELLED"
    assert not worker(reel).run_once()


def test_scheduled_job_dispatches_only_when_due(reel):
    post = enqueue(reel, scheduled_at=(now() + timedelta(hours=2)).isoformat())
    assert not worker(reel).run_once()
    make_due(reel, schedule=True)
    worker(reel).run_once()
    make_due(reel)
    worker(reel).run_once()
    assert read(reel)["status"] == "PUBLISHED"
    assert reel.call(f"reels/{post}/cancel", {}).status_code == 409


@pytest.mark.parametrize("status", ["EXPIRED", "ERROR"])
def test_failed_container_has_no_publish(reel, status):
    enqueue(reel)
    worker(reel).run_once()
    reel.graph.status = status
    make_due(reel)
    worker(reel).run_once()
    assert read(reel)["error_code"] == f"REEL_CONTAINER_{status}"
    assert reel.graph.publish_writes == 0


def test_scope_and_media_validation(reel):
    assert reel.call("reels", {**reel.body, "render_id": str(uuid4())}).status_code == 422
    with reel.factory.begin() as db:
        r = db.get(SocialConnection, reel.account)
        r.snapshot = {**r.snapshot, "scopes": ["instagram_basic"]}
    refused = reel.call("reels", reel.body)
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "REEL_SCOPE_REQUIRED"


def test_live_scope_loss_or_expiry_blocks_dispatch(reel):
    enqueue(reel)
    reel.graph.scopes = ["instagram_basic"]
    worker(reel).run_once()
    assert read(reel)["error_code"] == "REEL_SCOPE_REQUIRED"
    reel.graph.scopes.append(PUBLISH_SCOPE)
    enqueue(reel, request_id=str(uuid4()))
    with reel.factory.begin() as db:
        db.get(SocialConnection, reel.account).expires_at = now()
    worker(reel).run_once()
    assert read(reel)["error_code"] == "RECONNECT_REQUIRED"
    assert reel.graph.publish_writes == 0


def test_missed_window_requires_rescheduling(reel):
    enqueue(reel)
    with reel.factory.begin() as db:
        row = db.scalar(select(ReelPublication))
        row.next_at = row.schedule_at = now() - timedelta(minutes=16)
    worker(reel).run_once()
    assert read(reel)["status"] == "MISSED"
    assert reel.graph.publish_writes == 0


def test_timezone_requires_consistent_offset():
    assert Schedule(scheduled_at=now() + timedelta(days=1), timezone="UTC").execution_time() > now()
    with pytest.raises(DomainError, match="offset"):
        Schedule(scheduled_at=now() + timedelta(days=1), timezone="Asia/Kolkata").execution_time()


def test_private_reference_cannot_be_released(monkeypatch):
    from types import SimpleNamespace

    from app.creative.engine.models import CreativePlanRevision, CreativeRun
    from app.social.releases import resolve_release
    from app.video.models import RenderJob, VideoSpec

    brand = uuid4()
    workspace = get_settings().creative_workspace_id
    rows = {
        RenderJob: SimpleNamespace(spec_id=uuid4()),
        VideoSpec: SimpleNamespace(schema_version=2, plan_id=uuid4(), plan_revision=1),
        CreativePlanRevision: SimpleNamespace(run_id=uuid4()),
        CreativeRun: SimpleNamespace(
            brand_id=brand,
            inputs={
                "intended_use": "PRIVATE_DRAFT",
                "workspace_id": str(workspace) if workspace else None,
            },
        ),
    }
    database = SimpleNamespace(get=lambda cls, _: rows[cls])
    with pytest.raises(DomainError, match="commercially approved"):
        resolve_release(database, brand, uuid4())
    with pytest.raises(DomainError, match="outside this brand"):
        resolve_release(database, uuid4(), uuid4())


def test_delivery_checks_bytes_before_writing_s3(reel, monkeypatch):
    import hashlib
    from types import SimpleNamespace

    from app.social.releases import stage_reel

    data = b"exact approved bytes"
    staged = []

    class FakeStorage:
        def __init__(self, *_):
            pass

        def write(self, key, handle, **metadata):
            staged.append((key, handle.read(), metadata))
            return "object-version"

    def signed(operation, Params, ExpiresIn):
        assert operation == "get_object"
        assert Params["VersionId"] == "object-version"
        assert Params["Key"].startswith("reel-delivery/")
        assert ExpiresIn == 1800
        return "https://delivery.example/short-lived"

    monkeypatch.setattr("app.social.releases.S3Storage", FakeStorage)
    monkeypatch.setattr(
        "app.social.releases.s3_client", lambda _: SimpleNamespace(generate_presigned_url=signed)
    )
    monkeypatch.setattr(
        "app.social.releases.media_storage", lambda _: SimpleNamespace(stream=lambda _: [data])
    )
    release = {
        "output_key": "render/output.mp4",
        "sha256": hashlib.sha256(data).hexdigest(),
        "file_bytes": len(data),
    }
    assert stage_reel(release, uuid4(), get_settings()).startswith("https://")
    assert staged[0][1] == data
    with pytest.raises(DomainError, match="bytes changed"):
        stage_reel({**release, "sha256": "a" * 64}, uuid4(), get_settings())
    assert len(staged) == 1


def test_reel_export_preserves_exact_frame_rate_and_packages_audio(tmp_path):
    import shutil

    from app.video.process import MediaProcessor, run_local

    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("The media-tool smoke test needs FFmpeg and FFprobe")
    source = tmp_path / "render.mp4"
    output = tmp_path / "reel.mp4"
    run_local(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=blue:s=1080x1920:r=30:d=3.5",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=220:sample_rate=48000:duration=3.5",
            "-threads",
            "2",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(source),
        ],
        30,
        "FIXTURE_RENDER_FAILED",
        "Could not create the original audiovisual test clip",
    )
    processor = MediaProcessor(30)
    processor.prepare_reel(source, output)
    metadata = processor.validate_render(output, 105, True)
    payload = output.read_bytes()
    assert metadata["media"]["frame_rate"] == 30
    assert payload.index(b"moov") < payload.index(b"mdat")
    assert b"elst" not in payload


@pytest.mark.parametrize("action", ["cancel", "reschedule"])
def test_concurrent_workers_discard_cancelled_or_rescheduled_preparation(reel, action):
    post = enqueue(reel)
    first = worker(reel)
    started, finish = Event(), Event()

    def stage(*_):
        started.set()
        assert finish.wait(10)
        return "https://delivery.example/signed.mp4"

    first.stage = stage
    with ThreadPoolExecutor(max_workers=2) as pool:
        task = pool.submit(first.run_once)
        try:
            assert started.wait(10)
            assert read(reel)["status"] == "PROCESSING"
            assert not pool.submit(worker(reel).run_once).result(5)
            fields = (
                {"scheduled_at": (now() + timedelta(hours=1)).isoformat()}
                if action == "reschedule"
                else {}
            )
            result = reel.call(f"reels/{post}/{action}", fields)
            assert result.status_code == 200
        finally:
            finish.set()
        assert task.result(5)

    with reel.factory() as db:
        job = db.get(ReelPublication, UUID(post))
        assert job.status == ("CANCELLED" if action == "cancel" else "QUEUED")
        assert job.container_id is None
    assert reel.graph.publish_writes == 0


def test_concurrent_workers_only_send_one_publish(reel):
    enqueue(reel)
    worker(reel).run_once()
    make_due(reel)
    first = worker(reel)
    send = first.provider.publish_reel
    sending, finish = Event(), Event()

    def publish(*args):
        sending.set()
        assert finish.wait(10)
        return send(*args)

    first.provider.publish_reel = publish
    with ThreadPoolExecutor(max_workers=2) as pool:
        task = pool.submit(first.run_once)
        try:
            assert sending.wait(10)
            assert not pool.submit(worker(reel).run_once).result(5)
        finally:
            finish.set()
        assert task.result(5)
    assert reel.graph.publish_writes == 1


@pytest.mark.parametrize("remote_status", ["EXPIRED", "ERROR", "FINISHED"])
def test_ambiguous_write_cannot_be_queued_again(reel, remote_status):
    post = enqueue(reel)
    worker(reel).run_once()
    make_due(reel)
    reel.graph.timeout = True
    worker(reel).run_once()
    reel.graph.status = remote_status
    for _ in range(5):
        if read(reel)["status"] == "REVIEW_REQUIRED":
            break
        make_due(reel)
        worker(reel).run_once()
    assert read(reel)["status"] == "REVIEW_REQUIRED"
    assert reel.call(f"reels/{post}/cancel", {}).status_code == 409
    future = (now() + timedelta(hours=1)).isoformat()
    assert reel.call(f"reels/{post}/reschedule", {"scheduled_at": future}).status_code == 409
    assert reel.call("reels", {**reel.body, "request_id": str(uuid4())}).status_code == 409
    assert reel.graph.publish_writes == 1


@pytest.mark.parametrize("reel", ["actual_release"], indirect=True)
def test_rights_revocation_after_scheduling_and_container_creation(reel):
    from app.video.models import MediaAsset

    enqueue(reel, scheduled_at=(now() + timedelta(hours=1)).isoformat())
    assert not worker(reel).run_once()
    make_due(reel, schedule=True)
    worker(reel).run_once()
    assert read(reel)["status"] == "PROCESSING"
    with reel.factory.begin() as db:
        asset = db.get(MediaAsset, reel.asset)
        asset.permissions = {**asset.permissions, "commercial_picture": False}
    make_due(reel)
    worker(reel).run_once()
    assert read(reel)["error_code"] == "ENGINE_MEDIA_CHANGED"
    assert reel.graph.publish_writes == 0


@pytest.mark.parametrize("reel", ["actual_release"], indirect=True)
def test_real_release_and_export_can_publish_with_mocked_graph(reel, monkeypatch):
    import boto3
    from botocore.stub import ANY, Stubber

    from app.social.releases import resolve_release, stage_reel

    with reel.factory() as db:
        release, _ = resolve_release(db, reel.brand, UUID(reel.body["render_id"]))
    client = boto3.client(
        "s3", region_name="us-east-1", aws_access_key_id="fixture", aws_secret_access_key="fixture"
    )
    monkeypatch.setattr("app.social.releases.s3_client", lambda _: client)
    with Stubber(client) as stub:
        stub.add_response(
            "put_object",
            {"VersionId": "test-version"},
            {
                "Bucket": "private-test",
                "Key": ANY,
                "ExpectedBucketOwner": "123456789012",
                "Body": ANY,
                "ContentLength": release["file_bytes"],
                "ChecksumSHA256": ANY,
                "IfNoneMatch": "*",
                "ContentType": "video/mp4",
            },
        )
        real_sign = client.generate_presigned_url

        def signed(*args, **kwargs):
            url = real_sign(*args, **kwargs)
            assert "versionId=test-version" in url
            return "https://delivery.example/signed.mp4"

        monkeypatch.setattr(client, "generate_presigned_url", signed)
        process = worker(reel)
        process.stage = stage_reel
        enqueue(reel)
        assert process.run_once()
        stub.assert_no_pending_responses()
    make_due(reel)
    assert process.run_once()
    assert process.run_once()
    result = read(reel)
    assert result["media_id"] == "702"
    assert result["published_at"] == "2026-12-13T07:00:00Z"
    assert result["permalink"].endswith("/sample/")


def test_cancel_wins_against_ready_container_response(reel):
    post = enqueue(reel)
    worker(reel).run_once()
    make_due(reel)
    first = worker(reel)
    polling, finish = Event(), Event()

    def status(*_):
        polling.set()
        assert finish.wait(10)
        return "FINISHED"

    first.provider.container_status = status
    with ThreadPoolExecutor(max_workers=2) as pool:
        task = pool.submit(first.run_once)
        try:
            assert polling.wait(10)
            assert reel.call(f"reels/{post}/cancel", {}).json()["status"] == "CANCELLED"
        finally:
            finish.set()
        assert task.result(5)
    assert read(reel)["dispatched_at"] is None
    assert reel.graph.publish_writes == 0
