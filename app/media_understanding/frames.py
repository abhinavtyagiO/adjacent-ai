"""Pick bounded frames from an original video, using motion to place extra samples."""

from bisect import bisect_left
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from app.errors import DomainError
from app.media_understanding.schemas import MAX_FRAMES, Frame
from app.transcription.audio import stream_start
from app.video.process import INPUT, run_local
from app.video.service import sha256

PIXELS = 32 * 32
PROBE_RATE = 4


@dataclass(frozen=True)
class ExtractedFrame:
    """A staged JPEG and a content-addressed point on the original clock."""

    frame: Frame
    path: Path


def frame_times(processor, path: Path, duration_ms: int) -> list[int]:
    """Read source PTS in decode order, relative to the first displayed video frame."""
    output = run_local(
        [
            "ffprobe",
            "-v",
            "error",
            *INPUT,
            "-select_streams",
            "v:0",
            "-show_frames",
            "-show_entries",
            "frame=best_effort_timestamp_time",
            "-of",
            "csv=p=0",
            str(path),
        ],
        processor.timeout,
        "FRAME_TIMELINE_FAILED",
        "Could not read original frame timestamps",
    )
    try:
        times = [
            Fraction(line.partition(b",")[0].decode())
            for line in output.splitlines()
            if line and line.partition(b",")[0]
        ]
    except (ValueError, ZeroDivisionError) as exc:
        raise DomainError(
            "FRAME_TIMELINE_INVALID", "Original frames lack valid timestamps"
        ) from exc
    if not times:
        raise DomainError("NO_VIDEO_FRAMES", "The original video contains no readable frame")
    video = next(row for row in processor.probe(path)["streams"] if row["codec_type"] == "video")
    origin = stream_start(video)
    origin = times[0] if origin is None else origin
    return [max(0, min(round((ts - origin) * 1000), duration_ms - 1)) for ts in times]


def sample_indices(times: list[int], preview: bytes) -> list[int]:
    """Keep whole-clip coverage and spend spare samples around the largest visible changes."""
    if len(times) <= MAX_FRAMES:
        return list(range(len(times)))
    base = 8
    picked = {
        min(bisect_left(times, times[-1] * i / (base - 1)), len(times) - 1) for i in range(base - 1)
    } | {len(times) - 1}
    mono = memoryview(preview)
    scores = []
    for i in range(1, len(mono) // PIXELS):
        before, after = mono[(i - 1) * PIXELS : i * PIXELS], mono[i * PIXELS : (i + 1) * PIXELS]
        score = sum(abs(a - b) for a, b in zip(before, after, strict=True)) / PIXELS
        if score > 2:
            scores.append((score, i))
    for _, i in sorted(scores, key=lambda s: (-s[0], s[1])):
        center = round(i * 1000 / PROBE_RATE)
        for ts in (center - 250, center, center + 250):
            index = min(bisect_left(times, ts), len(times) - 1)
            if all(abs(times[index] - times[j]) >= 65 for j in picked):
                picked.add(index)
            if len(picked) == MAX_FRAMES:
                return sorted(picked)
    return sorted(picked)


def extract_frames(
    processor, original: Path, folder: Path, duration_ms: int
) -> list[ExtractedFrame]:
    """Sample a miniature motion preview, then save at most twelve actual original frames."""
    times = frame_times(processor, original, duration_ms)
    preview = run_local(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-filter_threads",
            "1",
            *INPUT,
            "-i",
            str(original),
            "-map",
            "0:v:0",
            "-an",
            "-vf",
            f"fps={PROBE_RATE},scale=32:32,format=gray",
            "-frames:v",
            str(180 * PROBE_RATE),
            "-threads:v",
            "1",
            "-f",
            "rawvideo",
            "-",
        ],
        processor.timeout,
        "FRAME_PREVIEW_FAILED",
        "Could not sample original video motion",
    )
    chosen = sample_indices(times, preview)
    selector = "+".join(f"eq(n,{i})" for i in chosen)
    processor.ffmpeg(
        original,
        "-map",
        "0:v:0",
        "-an",
        "-vf",
        f"select='{selector}',scale=512:512:force_original_aspect_ratio=decrease,setsar=1",
        "-fps_mode",
        "vfr",
        "-frames:v",
        len(chosen),
        "-q:v",
        "5",
        "-threads:v",
        "1",
        folder / "frame-%03d.jpg",
        code="FRAME_EXTRACTION_FAILED",
    )
    evidence = []
    for i, index in enumerate(chosen, 1):
        path = folder / f"frame-{i:03d}.jpg"
        if not path.is_file() or path.stat().st_size > 128 * 1024:
            raise DomainError("FRAME_EXTRACTION_FAILED", "A sampled frame was missing or oversized")
        evidence.append(
            ExtractedFrame(Frame(id=f"f{i:03d}", at_ms=times[index], sha256=sha256(path)), path)
        )
    return evidence
