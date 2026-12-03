"""Run Faster Whisper from provisioned files in a bounded, credential-free subprocess."""

import hashlib
import json
import os
import resource
import sys
import time
import wave
from functools import lru_cache
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from app.errors import DomainError
from app.transcription.schemas import (
    MODEL_REVISION,
    AudioTrack,
    SpeechFlag,
    TimedWord,
    TranscriptData,
    TranscriptionConfig,
    TranscriptSegment,
)
from app.video.process import run_local

WEIGHTS_SHA = "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671"
MODEL_FILES = ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt")


@lru_cache(maxsize=16)
def file_digest(path: Path, mtime_ns: int, size: int) -> str:
    """Hash a model file again if its filesystem version changes."""
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def verify_decoder_install():
    """Report missing or mismatched decoder packages without exposing subprocess logs."""
    expected = {"faster-whisper": "1.2.1", "ctranslate2": "4.7.1"}
    try:
        compatible = all(version(name) == release for name, release in expected.items())
    except PackageNotFoundError:
        compatible = False
    if not compatible:
        raise DomainError(
            "TRANSCRIPTION_DEPENDENCIES_REQUIRED",
            "Install the pinned transcription worker dependencies",
            503,
        )


class LocalWhisper:
    """Load only the configured model directory and isolate decoder deadlines from the worker."""

    def __init__(self, settings):
        self.settings = settings
        self.model_dir = settings.transcription_model_dir.resolve()

    def identity(self, config: TranscriptionConfig) -> str:
        """Bind the cache to actual model bytes and verify the default pinned weights."""
        if (config.model_name, config.model_revision) != (
            self.settings.transcription_model_name,
            self.settings.transcription_model_revision,
        ):
            raise DomainError(
                "TRANSCRIPTION_MODEL_CHANGED", "Queue an analysis with the configured model", 409
            )
        digests = {}
        for name in MODEL_FILES:
            path = self.model_dir / name
            if not path.is_file() or path.stat().st_size == 0:
                raise DomainError(
                    "TRANSCRIPTION_MODEL_MISSING",
                    "Provision the local Faster Whisper model files",
                    503,
                )
            stat = path.stat()
            digests[name] = file_digest(path, stat.st_mtime_ns, stat.st_size)
        if config.model_revision == MODEL_REVISION and digests["model.bin"] != WEIGHTS_SHA:
            raise DomainError(
                "TRANSCRIPTION_MODEL_CHECKSUM", "The pinned local model failed checksum checks", 503
            )
        return hashlib.sha256(json.dumps(digests, sort_keys=True).encode()).hexdigest()

    def decode(self, path: Path, config: TranscriptionConfig, track: AudioTrack):
        """Invoke an offline subprocess without passing parent API credentials."""
        verify_decoder_install()
        # The child loads a directory, never a Hub model name.
        payload = run_local(
            [
                sys.executable,
                "-m",
                "app.transcription.engine",
                str(self.model_dir),
                str(path),
                config.model_dump_json(),
                track.model_dump_json(),
                str(self.settings.transcription_cpu_threads),
            ],
            self.settings.transcription_timeout_seconds,
            "TRANSCRIPTION_FAILED",
            "Local speech decoding did not complete",
            env={
                "PATH": os.environ.get("PATH", ""),
                "HF_HUB_OFFLINE": "1",
                "HF_HUB_DISABLE_TELEMETRY": "1",
                "PYTHONUTF8": "1",
            },
        )
        result = json.loads(payload)
        return TranscriptData.model_validate(result["transcript"]), result["metrics"]


def bounds(start, end, lower, upper):
    """Round decoder seconds, clamp to the playable range and drop empty intervals."""
    start_ms = min(upper, max(lower, round(start * 1000)))
    end_ms = min(upper, max(lower, round(end * 1000)))
    return (start_ms, end_ms) if start_ms < end_ms else None


def to_segment(raw, position: int, video_duration_ms: int, word_timestamps: bool):
    """Keep questionable speech with explicit flags and never guess missing word timings."""
    interval = bounds(raw.start, raw.end, 0, video_duration_ms)
    if not interval or not raw.text.strip():
        return None
    start, end = interval
    words = [] if word_timestamps else None
    if words is not None:
        for word in raw.words or []:
            word_range = bounds(word.start, word.end, start, end)
            if word_range and word.word.strip():
                words.append(
                    TimedWord(
                        start_ms=word_range[0],
                        end_ms=word_range[1],
                        text=word.word,
                        probability=word.probability,
                    )
                )
    flags: list[SpeechFlag] = []
    if raw.avg_logprob < -1.0:
        flags.append("LOW_LOG_PROBABILITY")
    if raw.no_speech_prob > 0.6:
        flags.append("POSSIBLE_NON_SPEECH")
    if raw.compression_ratio > 2.4:
        flags.append("REPETITION")
    if words and any(word.probability is not None and word.probability < 0.5 for word in words):
        flags.append("LOW_WORD_PROBABILITY")
    return TranscriptSegment(
        id=position,
        start_ms=start,
        end_ms=end,
        text=raw.text.strip(),
        avg_logprob=raw.avg_logprob,
        no_speech_probability=raw.no_speech_prob,
        compression_ratio=raw.compression_ratio,
        flags=flags,
        words=words,
    )


def transcribe(
    model_dir: Path, path: Path, config: TranscriptionConfig, track: AudioTrack, threads
):
    """Use multilingual transcription with VAD and keep decoder evidence for review."""
    started, cpu = time.monotonic(), time.process_time()
    verify_decoder_install()
    if not model_dir.is_dir() or not all((model_dir / name).is_file() for name in MODEL_FILES):
        raise RuntimeError("Provision model weights and tokenizer locally")
    import numpy as np
    from faster_whisper import WhisperModel

    # FFmpeg has already decoded and aligned the source. Pass samples directly instead
    # of asking Faster Whisper's PyAV helper to decode a second time.
    with wave.open(str(path)) as wav:
        if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (16000, 1, 2):
            raise ValueError("Expected mono 16 kHz PCM from FFmpeg")
        samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
    audio = samples.astype(np.float32) / 32768.0

    model = WhisperModel(
        str(model_dir),
        local_files_only=True,
        device=config.device,
        compute_type=config.compute_type,
        cpu_threads=threads,
    )
    decoded, info = model.transcribe(
        audio,
        task="transcribe",
        language=config.language_hint,
        multilingual=config.language_hint is None,
        beam_size=config.beam_size,
        word_timestamps=config.word_timestamps,
        vad_filter=config.vad_filter,
        vad_parameters={"min_silence_duration_ms": 500},
        condition_on_previous_text=False,
    )
    segments = []
    for raw in decoded:
        segment = to_segment(
            raw, len(segments) + 1, track.video_duration_ms, config.word_timestamps
        )
        if segment is not None:
            segments.append(segment)

    reliable = any(
        not set(row.flags).intersection(
            {"LOW_LOG_PROBABILITY", "POSSIBLE_NON_SPEECH", "REPETITION"}
        )
        for row in segments
    )
    language_probability = (
        info.language_probability if segments and not config.language_hint else None
    )
    warnings = []
    if any(row.flags for row in segments):
        warnings.append("REVIEW_UNCERTAIN_SPEECH")
    if language_probability is not None and language_probability < 0.6:
        warnings.append("LOW_LANGUAGE_CONFIDENCE")
    outcome = "TRANSCRIBED" if reliable else "NO_RELIABLE_SPEECH"
    transcript = TranscriptData(
        outcome=outcome,
        audio=track,
        language=(config.language_hint or info.language) if segments else None,
        language_probability=language_probability,
        warnings=warnings,
        segments=segments,
    )
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        "transcript": transcript.model_dump(mode="json"),
        "metrics": {
            "decode_seconds": round(time.monotonic() - started, 3),
            "decode_cpu_seconds": round(time.process_time() - cpu, 3),
            "decode_peak_rss_bytes": peak if sys.platform == "darwin" else peak * 1024,
            "cpu_threads": threads,
        },
    }


if __name__ == "__main__":
    directory, audio, settings, stream, cpu_threads = sys.argv[1:]
    print(
        json.dumps(
            transcribe(
                Path(directory),
                Path(audio),
                TranscriptionConfig.model_validate_json(settings),
                AudioTrack.model_validate_json(stream),
                int(cpu_threads),
            )
        )
    )
