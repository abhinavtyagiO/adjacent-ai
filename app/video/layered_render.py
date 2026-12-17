"""Materialize a frame-accurate picture and authorized audio for the v2 composition."""

from pathlib import Path

from app.errors import DomainError
from app.media_library.intake import sha256
from app.transcription.audio import choose_audio, extract_audio
from app.video.process import INPUT, MediaProcessor, run_local
from app.video.storage import LocalStorage

CHROMA = "format=yuv444p,chromakey=0x00ff00:0.24:0.09,format=yuva444p"
STILL_DEMUXERS = {".jpg": "jpeg_pipe", ".png": "png_pipe", ".webp": "webp_pipe"}


def original_source(ref, storage, cache):
    """Prefer a prepared local copy of the pinned bytes when one is available."""
    if cache is not None:
        try:
            return cache.read(ref.sha256)
        except DomainError as error:
            if error.code != "MEDIA_FILE_MISSING":
                raise
    return storage.read(ref.key)


def stage_v2(plan, storage, directory, settings):
    """Read exact originals and prepare a private render bundle within a byte budget."""
    refs = {layer.file.key: layer.file for layer in (*plan.visual_layers, *plan.audio_layers)}
    paths, remaining = {}, settings.creative_engine_max_staged_bytes
    cache_path = settings.creative_engine_original_cache_path
    cache = LocalStorage(cache_path) if cache_path is not None else None
    for index, (key, ref) in enumerate(refs.items()):
        path = directory.parent / f"original-{index}.{ref.extension}"
        with original_source(ref, storage, cache) as source, path.open("wb") as target:
            while chunk := source.read(1024 * 1024):
                remaining -= len(chunk)
                if remaining < 0:
                    raise DomainError(
                        "ENGINE_STAGING_BUDGET",
                        "Original media exceeded the staging allowance",
                        422,
                    )
                target.write(chunk)
        if sha256(path) != ref.sha256:
            raise DomainError("MEDIA_HASH_MISMATCH", "Media differs from the frozen input", 409)
        paths[key] = path
    processor = MediaProcessor(settings.media_process_timeout_seconds)
    diagnostics = compose_picture(plan, paths, directory, processor)
    if plan.audio_layers:
        compose_audio(plan, paths, directory, processor)
    return diagnostics


def chroma_check(processor, path, layer, directory):
    """Require both a keyable background and a retained subject in sampled frames."""
    ratios = []
    for i, fraction in enumerate((0.15, 0.50, 0.85)):
        at = layer.source.start_ms + layer.source.duration * fraction
        matte = directory.parent / f"matte-{i}.gray"
        processor.ffmpeg(
            path,
            "-ss",
            f"{at / 1000:.6f}",
            "-vf",
            f"{CHROMA},alphaextract,scale=32:32",
            "-frames:v",
            "1",
            "-an",
            "-f",
            "rawvideo",
            matte,
            code="ENGINE_CHROMA_FAILED",
        )
        data = matte.read_bytes() if matte.is_file() else b""
        if len(data) != 1024:
            raise DomainError("ENGINE_CHROMA_FAILED", "Could not check the foreground matte", 422)
        clear = sum(value < 32 for value in data) / len(data)
        solid = sum(value > 223 for value in data) / len(data)
        if clear < 0.05 or solid < 0.03:
            raise DomainError(
                "ENGINE_CHROMA_UNSUITABLE", "The sampled foreground cannot be keyed", 422
            )
        ratios.append({"clear": round(clear, 3), "solid": round(solid, 3)})
    return ratios


def local_input(path):
    """Select a safe still-image demuxer instead of FFmpeg's filename-based image sequence."""
    if path.suffix == ".wav":
        return ["-protocol_whitelist", "file,pipe", "-f", "wav"]
    if demuxer := STILL_DEMUXERS.get(path.suffix):
        return [*INPUT, "-f", demuxer]
    return INPUT


def ffmpeg_graph(inputs, filters, mapping, output: Path, processor, args, code):
    """Run FFmpeg over local inputs under the same bounded process policy as v1."""
    run_local(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-xerror",
            "-filter_complex_threads",
            "2",
            *[
                argument
                for path in inputs
                for argument in (
                    *local_input(path),
                    "-threads",
                    "2",
                    "-i",
                    str(path),
                )
            ],
            "-filter_complex",
            ";".join(filters),
            "-map",
            mapping,
            *args,
            str(output),
        ],
        processor.timeout,
        code,
        "Could not prepare the creative timeline",
    )


def compose_picture(plan, paths, directory, processor):
    """Stage independent shot ranges and key only the declared foreground."""
    # The canvas-covering layer always comes first.
    layers = sorted(plan.visual_layers, key=lambda x: x.role != "BACKGROUND")
    filters, diagnostics = [], {}
    for index, layer in enumerate(layers):
        chain = ["setpts=PTS-STARTPTS"]
        if layer.source:
            chain += [
                f"trim=start={layer.source.start_ms / 1000:.3f}:"
                f"end={layer.source.end_ms / 1000:.3f}",
                "setpts=PTS-STARTPTS",
                "fps=30",
                # Frame rounding can add one output frame at the boundary.
                "tpad=stop_mode=clone:stop=1",
            ]
        else:
            chain += ["loop=loop=-1:size=1:start=0", "setpts=N/(30*TB)", "fps=30"]
        count = layer.end_frame - layer.start_frame
        chain += [
            f"trim=end_frame={count}",
            "setpts=PTS-STARTPTS"
            if plan.format == "SILENT_UGC"
            else f"setpts=PTS+{layer.start_frame}/(30*TB)",
        ]
        if layer.keyed:
            diagnostics["chroma_matte_samples"] = chroma_check(
                processor,
                paths[layer.file.key],
                layer,
                directory,
            )
            chain += [
                "scale=980:1650:force_original_aspect_ratio=decrease:force_divisible_by=2",
                CHROMA,
                "despill=type=green",
                "format=yuva420p",
                "setsar=1",
            ]
        elif layer.fit == "cover":
            chain += [
                "scale=1080:1920:force_original_aspect_ratio=increase",
                "crop=1080:1920",
                "setsar=1",
            ]
        else:
            chain += [
                "scale=1080:1920:force_original_aspect_ratio=decrease:force_divisible_by=2",
                "pad=1080:1920:(ow-iw)/2:(oh-ih)/2",
                "setsar=1",
            ]
        filters.append(f"[{index}:v]" + ",".join(chain) + f"[v{index}]")
    output = "[v0]"
    if len(layers) == 2 and plan.format == "SILENT_UGC":
        filters.append("[v0][v1]concat=n=2:v=1:a=0[out]")
        output = "[out]"
    elif len(layers) == 2:
        foreground = layers[1]
        y = "H-h-48" if foreground.keyed else "0"
        filters.append(
            f"[v0][v1]overlay=x=(W-w)/2:y={y}:eof_action=pass:repeatlast=0:"
            f"enable='between(n,{foreground.start_frame},{foreground.end_frame - 1})'[out]"
        )
        output = "[out]"
    ffmpeg_graph(
        [paths[layer.file.key] for layer in layers],
        filters,
        output,
        directory / "picture.mp4",
        processor,
        [
            "-an",
            "-frames:v",
            str(plan.duration_frames),
            "-pix_fmt",
            "yuv420p",
            "-c:v",
            "libx264",
            "-threads",
            "2",
            "-preset",
            "veryfast",
            "-crf",
            "18",
        ],
        "ENGINE_PICTURE_FAILED",
    )
    return diagnostics


def compose_audio(plan, paths, directory, processor):
    """Align original streams to video zero and then mix authorized timeline tracks."""
    files, filters = [], []
    duration = plan.duration_frames / 30
    for index, layer in enumerate(plan.audio_layers):
        path = paths[layer.file.key]
        source = choose_audio(
            processor.probe(path), layer.source_duration_ms / 1000, layer.stream_index
        )
        target = directory.parent / f"aligned-audio-{index}.wav"
        if (
            not source
            or source.track.offset_ms is None
            or not extract_audio(
                processor,
                path,
                source,
                target,
                sample_rate=48000,
                channels=2,
            )
        ):
            raise DomainError(
                "ENGINE_AUDIO_MISSING", "The selected original stream could not be aligned", 422
            )
        files.append(target)
        delay_samples = layer.start_frame * 1600
        filters.append(
            f"[{index}:a]atrim=start={layer.source.start_ms / 1000:.3f}:"
            f"end={layer.source.end_ms / 1000:.3f},"
            f"asetpts=PTS-STARTPTS,volume={layer.gain},adelay={delay_samples}S:all=1,"
            f"apad,atrim=duration={duration:.6f}[a{index}]"
        )
    filters.append(
        "".join(f"[a{i}]" for i in range(len(files)))
        + f"amix=inputs={len(files)}:normalize=0,alimiter=limit=0.95:level=0:latency=1[out]"
    )
    ffmpeg_graph(
        files,
        filters,
        "[out]",
        directory / "sound.wav",
        processor,
        ["-c:a", "pcm_s16le"],
        "ENGINE_AUDIO_FAILED",
    )
