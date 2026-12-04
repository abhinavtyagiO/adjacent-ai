"""Offline coverage of platform intake, the real workers and internal evidence search."""

import asyncio
import hashlib
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.config import get_settings
from app.errors import DomainError
from app.media_library.bulk import Batches, BatchRunner
from app.media_library.cli import execute, load_manifest, parser
from app.media_library.models import ImportBatch, ImportItem, MediaFile, MediaLibrary
from app.media_library.review import Review, operator_access
from app.media_library.schemas import ImportSource, Manifest, MomentFilters, Permissions
from app.media_library.search import MomentAccess, MomentRetriever
from app.media_library.storage import media_storage
from app.media_understanding.models import UnderstandingJob
from app.media_understanding.worker import UnderstandingWorker
from app.models import Brand, now
from app.transcription.models import MachineTranscript
from app.transcription.worker import TranscriptionWorker
from app.video.models import MediaAsset
from tests.test_media_understanding import CONSENT, FixtureVision, SpeechFixture, start
from tests.test_transcription import AUTH, brand, ffmpeg, sound_fixture, upload

INTERNAL = Permissions(analyze_visual=True, analyze_audio=True, store_dialogue=True)
TRANSFER = Permissions(
    **INTERNAL.model_dump(exclude={"transfer_frames", "transfer_dialogue"}),
    transfer_frames=True,
    transfer_dialogue=True,
)


class RecordedVision(FixtureVision):
    """Return structured fixture results and synthetic provider usage."""

    async def observations(self, payload, images):
        self.usage_records.append({"input_tokens": 8, "output_tokens": 2})
        return await super().observations(payload, images)

    async def moments(self, payload, images):
        self.usage_records.append({"input_tokens": 12, "output_tokens": 3})
        return await super().moments(payload, images)


def manifest(path, *others, budget=0, key="test", permissions=INTERNAL):
    return Manifest(
        key=key,
        inference_requests=budget,
        operator_account=uuid4() if budget else None,
        items=[ImportSource(key="a", path=path, permissions=permissions), *others],
    )


def submit(factory, settings, data):
    with factory.begin() as session:
        return Batches(session, settings).submit(data, "test-operator").id


def summary(factory, settings, batch):
    with factory() as session:
        return Batches(session, settings).summary(batch)


def runner(factory, settings, *, decoder=None, vision=None):
    model = vision if vision is not None else RecordedVision()
    worker = BatchRunner(
        factory,
        settings,
        transcription=TranscriptionWorker(factory, settings, decoder or SpeechFixture()),
        understanding=UnderstandingWorker(factory, settings, analyzer=lambda *_: model),
    )
    return worker, model


@pytest.fixture
def fake_accounts(monkeypatch):
    """Record account bindings with no access to local credentials or any live provider."""
    ids = []
    monkeypatch.setattr(Batches, "authorize_account", lambda self, account: ids.append(account))
    return ids


def test_manifest_requires_explicit_rights_and_operator_account(tmp_path):
    with pytest.raises(ValueError, match="explicit operator account"):
        Manifest(
            key="paid",
            items=[ImportSource(key="clip", path=tmp_path, permissions=INTERNAL)],
            inference_requests=1,
        )
    with pytest.raises(ValueError, match="license reference"):
        Permissions(commercial_picture=True)
    with pytest.raises(ValueError, match="Frame transfer"):
        Permissions(transfer_frames=True)
    with pytest.raises(ValueError, match="Dialogue transfer"):
        Permissions(analyze_visual=True, transfer_frames=True, transfer_dialogue=True)


def test_operator_can_submit_file_directory_and_manifest(tmp_path):
    clip = tmp_path / "item.mp4"
    clip.touch()
    (tmp_path / "notes.txt").touch()
    (tmp_path / "linked.mp4").symlink_to(clip)
    commands = parser()
    single = load_manifest(commands.parse_args(["submit", "--file", str(clip), "--key", "one"]))
    folder = load_manifest(
        commands.parse_args(["submit", "--directory", str(tmp_path), "--key", "many"])
    )
    assert [item.path for item in single.items] == [clip.resolve()]
    assert [item.key for item in folder.items] == [clip.name]
    data = single.model_dump(mode="json")
    data["items"][0]["path"] = clip.name
    import json

    path = tmp_path / "batch.json"
    path.write_text(json.dumps(data))
    received = load_manifest(commands.parse_args(["submit", "--manifest", str(path)]))
    assert received == single


@pytest.mark.integration
def test_recover_moments_queues_only_named_audio_failures_and_only_one_joint_call(
    transcription_client,
    factory,
    tmp_path,
    fake_accounts,
    monkeypatch,
):
    settings = get_settings()
    source = sound_fixture(tmp_path)
    other = ImportSource(
        key="b", path=source, source_ref="another acquisition", permissions=TRANSFER
    )
    data = manifest(source, other, budget=4, permissions=TRANSFER)
    original = submit(factory, settings, data)
    worker, model = runner(factory, settings)

    def old_validator(*_):
        raise DomainError(
            "MOMENT_AUDIO_UNSUPPORTED", "Sound dependence needs reliable linked dialogue"
        )

    with monkeypatch.context() as legacy:
        legacy.setattr("app.media_understanding.worker.validate_moments", old_validator)
        assert worker.process_once(original)
    assert worker.process_once(original)
    saved = summary(factory, settings, original)
    failed, succeeded = saved["items"]
    assert failed["error"]["code"] == "MOMENT_AUDIO_UNSUPPORTED"
    assert succeeded["status"] == "SUCCEEDED"
    call_count = len(model.calls)

    def recover(*options):
        args = parser().parse_args(["recover-moments", str(original), "--item", "a", *options])
        return execute(args, factory, settings)

    plan = recover()
    assert plan["maximum_joint_requests"] == 1
    assert plan["items"][0]["analysis_id"] == failed["understanding_id"]
    assert plan["items"][0]["transcript_id"] == failed["transcript_id"]
    with pytest.raises(DomainError, match="cardless audio failure"):
        recover("--item", "b")
    with pytest.raises(DomainError, match="approved request count"):
        recover("--key", "recover")
    with pytest.raises(DomainError, match="one request per item"):
        recover("--key", "recover", "--inference-requests", "2")
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(ImportBatch)) == 1
    assert len(model.calls) == call_count

    queued = recover("--key", "recover", "--inference-requests", "1")
    assert queued["request_budget"] == 1 and queued["requests_reserved"] == 0
    assert len(model.calls) == call_count and fake_accounts == [data.operator_account] * 2

    def no_reprocessing(*_):
        pytest.fail("Recovery must use the saved original, frames and transcript")

    monkeypatch.setattr(worker, "intake", no_reprocessing)
    monkeypatch.setattr(worker.transcription, "process_once", no_reprocessing)
    monkeypatch.setattr("app.media_understanding.worker.extract_frames", no_reprocessing)
    assert worker.process_once(queued["id"])
    assert not worker.process_once(queued["id"])
    result = summary(factory, settings, queued["id"])
    assert result["status"] == "SUCCEEDED" and result["requests_reserved"] == 1
    assert [stage for stage, _ in model.calls[call_count:]] == ["joint"]
    assert summary(factory, settings, original) == saved

    item = result["items"][0]
    assert (
        item["asset_id"] == failed["asset_id"] and item["transcript_id"] == failed["transcript_id"]
    )
    assert item["diagnostics"]["understanding"]["visual_cache_hit"]
    assert recover("--key", "recover", "--inference-requests", "1")["id"] == queued["id"]
    with factory() as session:
        job = session.get(UnderstandingJob, item["understanding_id"])
        assert job.parent_id == failed["understanding_id"]
        assert job.visual_id == plan["items"][0]["visual_evidence_id"]
        assert job.transcript_revision == plan["items"][0]["transcript_revision"]
        assert (
            len(MomentRetriever(session).search(operator_access(session, []), MomentFilters())) == 4
        )


@pytest.mark.integration
def test_library_import_deduplicates_bytes_and_analysis_without_combining_rights(
    transcription_client, factory, tmp_path, fake_accounts
):
    settings = get_settings()
    source = sound_fixture(tmp_path)
    licensed = ImportSource(
        key="b",
        path=source,
        source_ref="licensed copy",
        permissions=Permissions.model_validate(
            TRANSFER.model_dump() | {"commercial_picture": True, "license_reference": "receipt 2"}
        ),
    )
    data = manifest(source, licensed, budget=2, permissions=TRANSFER)
    batch = submit(factory, settings, data)
    assert submit(factory, settings, data) == batch
    assert fake_accounts == [data.operator_account]
    with pytest.raises(DomainError, match="new batch key"):
        submit(factory, settings, data.model_copy(update={"concurrency": 2}))

    decoder = SpeechFixture()
    worker, vision = runner(factory, settings, decoder=decoder)
    assert worker.process_once(batch) and worker.process_once(batch)
    assert not worker.process_once(batch)
    result = summary(factory, settings, batch)
    assert result["status"] == "SUCCEEDED", result
    assert result["requests_reserved"] == result["requests_with_usage"] == len(vision.calls) == 2
    assert (result["input_tokens"], result["output_tokens"]) == (20, 5)
    assert decoder.calls == 1
    assert result["items"][1]["diagnostics"]["transcription_cache_hit"]
    assert result["items"][1]["diagnostics"]["understanding"]["moment_cache_hit"]
    asset_id = result["items"][0]["asset_id"]
    with factory.begin() as session:
        assert session.scalar(select(func.count()).select_from(Brand)) == 0
        rows = session.scalars(select(MediaAsset)).all()
        assert len(rows) == 2 and len({a.original_key for a in rows}) == 1
        assert all(row.brand_id is None for row in rows)
        assert all(row.details["usage_permission"] == "PRIVATE_REFERENCE" for row in rows)
        assert session.scalar(select(func.count()).select_from(MediaFile)) == 1
        assert all(
            job.account_id == data.operator_account
            for job in session.scalars(select(UnderstandingJob))
        )
        access = operator_access(session, [])
        search = MomentRetriever(session)
        filters = MomentFilters(
            q="intentional",
            dialogue="exam clock",
            language="en",
            min_duration_ms=600,
            max_duration_ms=800,
            composition="center",
            audio_dependence="HELPFUL",
            analysis_status="SUCCEEDED",
            permission="PRIVATE_REFERENCE",
        )
        assert [job.asset_id for job, _ in search.search(access, filters)] == [asset_id]
        assert [
            job.asset_id
            for job, _ in search.search(
                access, filters.model_copy(update={"permission": "COMMERCIAL_PICTURE"})
            )
        ] == [result["items"][1]["asset_id"]]
        assert search.search(MomentAccess(frozenset()), filters) == []
        destination = tmp_path / "private-review"
        review = Review(session, settings, media_storage(settings, factory), access)
        report = review.inspect(asset_id, export_dir=destination)
        assert report["transcript"]["segments"][0]["text"] == "exam clock"
        assert len(report["moments"]) == 2 and list(destination.glob("f*.jpg"))
        exported = next(destination.glob("original.*"))
        assert hashlib.sha256(exported.read_bytes()).hexdigest() == report["asset"]["sha256"]

    client = transcription_client
    other = brand(client, "private-library")
    assert client.get(f"/v1/brands/{other}/media/{asset_id}", headers=AUTH).status_code == 404
    owned_asset = upload(client, other, source)
    owned_base = f"/v1/brands/{other}/media/{owned_asset}/understandings"
    start(client, owned_base, {**CONSENT, "allow_dialogue_transfer": False})
    assert asyncio.run(
        UnderstandingWorker(factory, settings, analyzer=lambda *_: vision).process_once()
    )
    with factory.begin() as session:
        owned_library = session.scalar(
            select(MediaLibrary.id).where(MediaLibrary.brand_id == UUID(other))
        )
        assert owned_library is not None
        access = operator_access(session, [])
        search = MomentRetriever(session)
        assert all(
            job.asset_id != UUID(owned_asset) for job, _ in search.search(access, MomentFilters())
        )
        with pytest.raises(DomainError, match="selected libraries"):
            Review(session, settings, worker.storage, access).inspect(owned_asset)
        combined = operator_access(session, [owned_library])
        assert len(search.search(combined, MomentFilters())) == 6


@pytest.mark.integration
def test_pause_expired_lease_and_zero_budget_keep_missing_audio_partial(
    transcription_client, factory, tmp_path
):
    settings = get_settings()
    clip = ffmpeg(tmp_path / "silent.mov")
    batch = submit(factory, settings, manifest(clip))
    worker, fake = runner(factory, settings)
    lease = worker.claim(batch)
    assert lease and worker.claim(batch) is None
    with factory.begin() as session:
        Batches(session, settings).pause(batch, True)
        session.get(ImportItem, lease.item_id).lease_until = now() - timedelta(seconds=1)
    assert not worker.process_once(batch)
    assert summary(factory, settings, batch)["status"] == "PAUSED"
    with factory.begin() as session:
        Batches(session, settings).pause(batch, False)
    assert worker.process_once(batch)
    result = summary(factory, settings, batch)
    assert result["requests_reserved"] == 0 and not fake.calls
    item = result["items"][0]
    assert item["status"] == "PARTIAL" and item["diagnostics"]["audio_state"] == "NO_AUDIO"
    assert item["diagnostics"]["transcript"]["outcome"] == "NO_AUDIO"
    assert item["diagnostics"]["understanding"]["frame_count"] > 0


@pytest.mark.integration
def test_budget_exhaustion_never_dispatches_a_second_request(
    transcription_client, factory, tmp_path, fake_accounts
):
    settings = get_settings()
    clip = ffmpeg(tmp_path / "budget.mov")
    batch = submit(factory, settings, manifest(clip, budget=1, permissions=TRANSFER))
    worker, fake = runner(factory, settings)
    assert worker.process_once(batch)
    result = summary(factory, settings, batch)
    assert result["requests_reserved"] == 1 and len(fake.calls) == 1
    assert result["items"][0]["error"]["code"] == "IMPORT_INFERENCE_BUDGET"
    with factory.begin() as session:
        batches = Batches(session, settings)
        with pytest.raises(DomainError, match="Acknowledge"):
            batches.retry(batch, "a")
        batches.retry(batch, "a", acknowledge_inference=True)
    assert worker.process_once(batch)
    retry = summary(factory, settings, batch)
    assert retry["requests_reserved"] == 1 and len(fake.calls) == 1
    assert retry["items"][0]["diagnostics"]["understanding"]["visual_cache_hit"]


@pytest.mark.integration
def test_resume_does_not_send_a_request_reserved_by_a_crashed_job(
    transcription_client, factory, tmp_path, fake_accounts
):
    settings = get_settings()
    clip = ffmpeg(tmp_path / "interrupted.mov")
    batch = submit(factory, settings, manifest(clip, budget=2, permissions=TRANSFER))
    worker, fake = runner(factory, settings)
    lease = worker.claim(batch)
    item = worker.checkpoint(lease, "INTAKE")
    asset = worker.intake(lease, item)
    speech = worker.transcribe(lease, asset)

    class Interrupt:
        async def process_once(self, _):
            raise KeyboardInterrupt

    actual = worker.understanding
    worker.understanding = Interrupt()
    with pytest.raises(KeyboardInterrupt):
        worker.understand(lease, asset, speech)
    with factory.begin() as session:
        saved = session.get(ImportItem, lease.item_id)
        saved.lease_until = now() - timedelta(seconds=1)
        job_id = saved.understanding_id
    claim = actual.claim(job_id)
    with factory.begin() as session:
        job = actual.owned(session, claim)
        actual.reserve_batch_request(session, job)
        job.usage = [{"stage": "observations", "status": "reserved"}]
        job.lease_until = now() - timedelta(seconds=1)
    worker.understanding = actual
    assert worker.process_once(batch)
    result = summary(factory, settings, batch)
    assert not fake.calls and result["requests_reserved"] == result["requests_without_usage"] == 1
    assert result["items"][0]["understanding_id"] == job_id
    assert result["items"][0]["error"]["code"] == "UNDERSTANDING_LEASE_EXPIRED"


@pytest.mark.integration
def test_permission_scope_and_hosted_block_are_checked_before_any_inference(
    transcription_client, factory, tmp_path
):
    settings = get_settings().model_copy(update={"chatgpt_deployment_mode": "hosted"})
    with pytest.raises(DomainError) as error, factory.begin() as session:
        Batches(session, settings).authorize_account(uuid4())
    assert error.value.code == "CHATGPT_HOSTED_APPROVAL_REQUIRED"
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(MachineTranscript)) == 0
    with pytest.raises(IntegrityError), factory.begin() as session:
        session.add(MediaLibrary(kind="BRAND", brand_id=None))


@pytest.mark.integration
def test_dialogue_filter_can_use_private_speech_without_sending_it(
    transcription_client, factory, tmp_path, fake_accounts
):
    settings = get_settings()
    source = sound_fixture(tmp_path)
    grant = TRANSFER.model_copy(update={"transfer_dialogue": False})
    batch = submit(factory, settings, manifest(source, budget=2, permissions=grant))
    worker, fake = runner(factory, settings)
    assert worker.process_once(batch)
    result = summary(factory, settings, batch)
    assert result["items"][0]["status"] == "PARTIAL"
    assert fake.calls[-1][1]["speech"] == []
    with factory.begin() as session:
        matches = MomentRetriever(session).search(
            operator_access(session, []), MomentFilters(dialogue="exam clock", language="en")
        )
        assert len(matches) == 1 and not matches[0][1].dialogue_evidence


@pytest.mark.integration
def test_missing_source_can_be_retried_without_recreating_the_batch(
    transcription_client, factory, tmp_path
):
    settings = get_settings()
    source = tmp_path / "supplied-later.mov"
    batch = submit(factory, settings, manifest(source))
    worker, fake = runner(factory, settings)
    assert worker.process_once(batch)
    failed = summary(factory, settings, batch)
    assert failed["items"][0]["error"]["code"] == "MEDIA_INPUT_MISSING"
    ffmpeg(source)
    with factory.begin() as session:
        Batches(session, settings).retry(batch, "a")
    assert worker.process_once(batch)
    item = summary(factory, settings, batch)["items"][0]
    assert item["asset_id"] and item["diagnostics"]["retry_count"] == 1
    assert not fake.calls
