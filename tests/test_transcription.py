"""Original-clock audio extraction and private, PostgreSQL-backed transcription."""

import subprocess
import wave
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.errors import DomainError
from app.models import now
from app.transcription.audio import choose_audio, extract_audio
from app.transcription.engine import LocalWhisper, to_segment
from app.transcription.models import MachineTranscript, MediaAnalysis
from app.transcription.schemas import TranscriptData, TranscriptionConfig, TranscriptSegment
from app.transcription.worker import TranscriptionWorker
from app.video.automatic_media import authorized
from app.video.models import MediaAsset
from app.video.process import MediaProcessor
from app.video.storage import LocalStorage

AUTH = {"Authorization": "Bearer transcription-test"}
PERMISSIONS = {"allow_audio_analysis": True, "allow_dialogue_storage": True}


def ffmpeg(output: Path, *audio, video_offset_ms=0):
    """Generate short synthetic media without touching supplied or historical footage."""
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-copyts",
            "-itsoffset",
            str(video_offset_ms / 1000),
            "-f",
            "lavfi",
            "-i",
            "color=c=gray:size=256x256:rate=30:duration=2",
            *audio,
            "-map",
            "0:v:0",
            *(["-map", "1:a:0"] if audio else []),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "pcm_s16le",
            str(output),
        ],
        check=True,
        timeout=20,
    )
    return output


def test_default_track_override_and_signed_timeline():
    probe = {
        "streams": [
            {"codec_type": "video", "start_pts": 4500, "time_base": "1/9000"},
            {"codec_type": "audio", "index": 2, "start_pts": 12000, "time_base": "1/48000"},
            {
                "codec_type": "audio",
                "index": 3,
                "start_time": "0.9",
                "disposition": {"default": 1},
                "tags": {"language": "spa"},
            },
        ]
    }
    default = choose_audio(probe, 2, None).track
    assert (default.index, default.offset_ms, default.language_tag) == (3, 400, "spa")
    assert choose_audio(probe, 2, 2).track.offset_ms == -250
    with pytest.raises(DomainError, match="no such audio track"):
        choose_audio(probe, 2, 0)


@pytest.mark.parametrize("video_offset,audio_offset", [(0, 0), (0, 380), (500, 900), (700, 200)])
def test_ffmpeg_audio_is_aligned_to_original_picture(tmp_path, video_offset, audio_offset):
    original = ffmpeg(
        tmp_path / "original.mov",
        "-itsoffset",
        str(audio_offset / 1000),
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=400:sample_rate=48000:duration=1",
        video_offset_ms=video_offset,
    )
    offset_ms = audio_offset - video_offset
    processor = MediaProcessor(20)
    source = choose_audio(processor.probe(original), 2, None)
    assert source.track.offset_ms == offset_ms
    output = tmp_path / "speech.wav"
    assert extract_audio(processor, original, source, output)
    with wave.open(str(output)) as audio:
        assert (audio.getframerate(), audio.getnchannels()) == (16000, 1)
        samples = audio.readframes(audio.getnframes())
    first = next(i // 2 for i in range(0, len(samples), 2) if samples[i : i + 2] != b"\0\0")
    assert abs(first - max(0, offset_ms) * 16) <= 16
    assert abs(len(samples) // 2 - (1000 + offset_ms) * 16) <= 16


def test_uncertainty_and_word_bounds():
    raw = SimpleNamespace(
        start=-0.1,
        end=2.05,
        text=" Test ",
        avg_logprob=-1.2,
        no_speech_prob=0.7,
        compression_ratio=1.0,
        words=[SimpleNamespace(start=-0.02, end=0.2, word=" Test", probability=0.4)],
    )
    row = to_segment(raw, 1, 2000, True)
    assert (row.start_ms, row.end_ms, row.words[0].start_ms) == (0, 2000, 0)
    assert row.flags == ["LOW_LOG_PROBABILITY", "POSSIBLE_NON_SPEECH", "LOW_WORD_PROBABILITY"]
    assert to_segment(raw, 1, 2000, False).words is None


def test_missing_weights_fail_locally(tmp_path, settings):
    settings = settings.model_copy(update={"transcription_model_dir": tmp_path})
    config = TranscriptionConfig(
        model_name=settings.transcription_model_name,
        model_revision=settings.transcription_model_revision,
        device="cpu",
        compute_type="int8",
        beam_size=5,
        vad_filter=True,
        word_timestamps=True,
        language_hint=None,
    )
    with pytest.raises(DomainError) as error:
        LocalWhisper(settings).identity(config)
    assert error.value.code == "TRANSCRIPTION_MODEL_MISSING"


class FakeDecoder:
    """Stand in for model inference while exercising real FFmpeg and storage."""

    def __init__(self, error=None, empty=False):
        self.error, self.empty, self.calls = error, empty, 0

    def identity(self, _):
        return "test-model"

    def decode(self, path, config, track):
        self.calls += 1
        if self.error:
            raise self.error
        if self.empty:
            return TranscriptData(outcome="NO_RELIABLE_SPEECH", audio=track), {}
        with wave.open(str(path)) as wav:
            assert wav.getframerate() == 16000
        return TranscriptData(
            outcome="TRANSCRIBED",
            audio=track,
            language=config.language_hint or "en",
            language_probability=0.9,
            segments=[
                TranscriptSegment(
                    id=1,
                    start_ms=track.offset_ms or 0,
                    end_ms=1100,
                    text="machine text",
                    words=[{"start_ms": 500, "end_ms": 1000, "text": "machine", "probability": 0.9}]
                    if config.word_timestamps
                    else None,
                )
            ],
        ), {"decode_seconds": 0.01}


@pytest.fixture
def transcription_client(factory, client, monkeypatch, tmp_path):
    monkeypatch.setenv("API_ACCESS_TOKEN", "transcription-test")
    monkeypatch.setenv("MEDIA_STORAGE_PATH", str(tmp_path / "storage"))
    get_settings.cache_clear()
    return client


def brand(client, name):
    response = client.post(
        "/v1/brands", json={"website_url": f"https://{name}.example/"}, headers=AUTH
    )
    assert response.status_code == 201, response.json()
    return response.json()["id"]


def upload(client, brand_id, path, *, reference=True):
    route = "media/references" if reference else "media"
    response = client.post(
        f"/v1/brands/{brand_id}/{route}",
        params={"purpose": "BACKGROUND", "confirm_rights": "true"},
        content=path.read_bytes(),
        headers=AUTH | {"Content-Type": "application/octet-stream"},
    )
    assert response.status_code == 201, response.json()
    return response.json()["id"]


def media_path(brand_id, asset_id):
    return f"/v1/brands/{brand_id}/media/{asset_id}/analyses"


def queue(client, base, **options):
    response = client.post(base, headers=AUTH, json=PERMISSIONS | options)
    assert response.status_code == 202, response.json()
    return response.headers["Location"]


def sound_fixture(tmp_path):
    return ffmpeg(
        tmp_path / "with-audio.mov",
        "-itsoffset",
        "0.4",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=400:sample_rate=48000:duration=1",
    )


@pytest.mark.integration
def test_analysis_queue_cache_isolation_and_revision(transcription_client, factory, tmp_path):
    client = transcription_client
    first, second = brand(client, "first"), brand(client, "second")
    video = sound_fixture(tmp_path)
    a = upload(client, first, video)
    b = upload(client, first, video, reference=False)
    c = upload(client, second, video)
    assert len({a, b, c}) == 3

    base = media_path(first, a)
    assert client.post(base, json=PERMISSIONS).status_code == 401
    for permission in PERMISSIONS:
        blocked = client.post(base, headers=AUTH, json=PERMISSIONS | {permission: False})
        assert blocked.status_code == 422
    job = queue(client, base)
    assert queue(client, base) == job
    assert (
        client.post(base, headers=AUTH, json=PERMISSIONS | {"word_timestamps": False}).status_code
        == 409
    )
    pending = client.get(job, headers=AUTH).json()
    assert pending["status"] == "PENDING"
    assert pending["permissions"] == {
        "visual": "PRIVATE_REFERENCE",
        "audio": "PRIVATE_ANALYSIS",
        "dialogue": "PRIVATE_STORAGE_AND_REVIEW",
    }
    assert client.get(job + "/transcript", headers=AUTH).status_code == 409

    # The worker does not read the playback derivative, even when it exists.
    with factory() as session:
        reference = session.get(MediaAsset, UUID(a))
        assert reference.normalized_key
    broken = tmp_path / "derivative"
    broken.write_bytes(b"not a video")
    with broken.open("rb") as file:
        LocalStorage(get_settings().media_storage_path).write(reference.normalized_key, file)

    decoder = FakeDecoder()
    worker = TranscriptionWorker(factory, get_settings(), decoder)
    assert worker.process_once()
    response = client.get(job + "/transcript", headers=AUTH)
    assert response.headers["Cache-Control"] == "private, no-store"
    original = response.json()
    assert original["audio"]["offset_ms"] == 400
    assert original["segments"][0]["start_ms"] == 400
    assert original["segments"][0]["words"] is not None
    changed = client.patch(
        job + "/transcript",
        headers=AUTH,
        json={"expected_revision": 1, "changes": [{"segment_id": 1, "text": "actual words"}]},
    ).json()
    assert changed["revision"] == 2 and changed["segments"][0]["text"] == "actual words"
    assert changed["segments"][0]["origin"] == "USER_CORRECTED"
    assert changed["segments"][0]["start_ms"] == 400 and changed["segments"][0]["words"] is None
    assert client.get(job + "/transcript?revision=1", headers=AUTH).json() == original
    stale = client.patch(
        job + "/transcript",
        headers=AUTH,
        json={"expected_revision": 1, "changes": [{"segment_id": 1, "text": "old edit"}]},
    )
    assert (
        stale.status_code == 409 and stale.json()["error"]["code"] == "TRANSCRIPT_REVISION_CONFLICT"
    )
    assert client.get(job + "/transcript?revision=3", headers=AUTH).status_code == 404
    assert client.get(job.replace(first, second) + "/transcript", headers=AUTH).status_code == 404
    assert client.get(job.replace(a, b) + "/transcript", headers=AUTH).status_code == 404
    assert client.get(base, headers=AUTH).json()["items"][0]["transcript_revision"] == 2
    assert queue(client, base) == job

    same_track = queue(client, media_path(first, b), stream_index=original["audio"]["index"])
    different_brand = queue(client, media_path(second, c))
    different_config = queue(client, base, word_timestamps=False, language_hint="es")
    for _ in range(3):
        assert worker.process_once()
    assert decoder.calls == 3
    assert client.get(same_track, headers=AUTH).json()["cache_hit"] is True
    assert (
        client.get(same_track + "/transcript", headers=AUTH).json()["segments"][0]["text"]
        == "machine text"
    )
    assert client.get(different_brand, headers=AUTH).json()["cache_hit"] is False
    changed_config = client.get(different_config + "/transcript", headers=AUTH).json()
    assert changed_config["language"] == "es" and changed_config["segments"][0]["words"] is None
    with factory() as session:
        ref = session.get(MediaAsset, UUID(a))
        assert not authorized(ref)
        assert len(list(session.scalars(select(MachineTranscript)))) == 3


@pytest.mark.integration
def test_silent_and_failed_analysis_keep_the_asset(transcription_client, factory, tmp_path):
    client = transcription_client
    owner = brand(client, "silent")
    quiet = upload(client, owner, ffmpeg(tmp_path / "silent.mov"))
    sound = upload(client, owner, sound_fixture(tmp_path))
    hint = queue(client, media_path(owner, quiet))
    error = queue(client, media_path(owner, sound))
    decoder = FakeDecoder(DomainError("TRANSCRIPTION_FAILED_TIMEOUT", "Speech decoding timed out"))
    worker = TranscriptionWorker(factory, get_settings(), decoder)
    assert worker.process_once()
    quiet_transcript = client.get(hint + "/transcript", headers=AUTH).json()
    assert quiet_transcript["outcome"] == "NO_AUDIO" and quiet_transcript["segments"] == []
    assert decoder.calls == 0
    assert worker.process_once()
    failed = client.get(error, headers=AUTH).json()
    assert (
        failed["status"] == "FAILED" and failed["error"]["code"] == "TRANSCRIPTION_FAILED_TIMEOUT"
    )
    assert failed["diagnostics"]["failed_stage"] == "transcribing"
    stored = client.get(f"/v1/brands/{owner}/media/{sound}", headers=AUTH)
    assert stored.status_code == 200 and stored.json()["status"] == "READY"
    retry = queue(client, media_path(owner, sound))
    assert retry != error
    assert TranscriptionWorker(factory, get_settings(), FakeDecoder(empty=True)).process_once()
    assert client.get(retry + "/transcript", headers=AUTH).json()["outcome"] == "NO_RELIABLE_SPEECH"


@pytest.mark.integration
def test_changed_original_and_lost_lease(transcription_client, factory, tmp_path):
    client = transcription_client
    owner = brand(client, "fenced")
    asset_id = upload(client, owner, sound_fixture(tmp_path))
    route = queue(client, media_path(owner, asset_id))
    worker = TranscriptionWorker(factory, get_settings(), FakeDecoder())
    claim = worker.claim()
    with factory.begin() as session:
        row = session.get(MediaAnalysis, claim.id)
        row.lease_until = now() - timedelta(seconds=1)
    worker.complete(claim, "test-key", TranscriptData(outcome="NO_AUDIO", audio=None), {})
    assert not worker.process_once()
    assert client.get(route, headers=AUTH).json()["error"]["code"] == "TRANSCRIPTION_LEASE_EXPIRED"
    with factory() as session:
        original = session.get(MediaAsset, row.asset_id)
        with (tmp_path / "changed").open("wb") as f:
            f.write(b"wrong bytes")
        with (tmp_path / "changed").open("rb") as f:
            LocalStorage(get_settings().media_storage_path).write(original.original_key, f)
    second = queue(client, media_path(owner, asset_id))
    assert worker.process_once()
    assert client.get(second, headers=AUTH).json()["error"]["code"] == "ORIGINAL_MEDIA_CHANGED"
