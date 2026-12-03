# Transcribe a private video

Upload a video, allow private audio analysis and dialogue storage, and start a background job. Read the timestamped transcript through FastAPI. You can correct its text and still read the original machine result.

## Set up the worker

Use Python 3.12, PostgreSQL, FFmpeg and FFprobe. The API, brand worker and render worker use their usual dependencies. Install the optional speech packages in the transcription worker environment only. For a local Python worker, run these commands from the repository root.

```sh
python3.12 -m venv .local/transcription-venv
.local/transcription-venv/bin/pip install -r requirements.lock -r requirements-transcription.lock
.local/transcription-venv/bin/hf download Systran/faster-whisper-small config.json model.bin tokenizer.json vocabulary.txt \
  --revision 536b0662742c02347bc0e980a01041f333bce120 \
  --local-dir .local/models/faster-whisper-small
.local/transcription-venv/bin/alembic upgrade head
.local/transcription-venv/bin/python -m app.transcription.worker
```

Keep the API and worker pointed at the same `DATABASE_URL` and `MEDIA_STORAGE_PATH`. Set the existing `API_ACCESS_TOKEN` on the API before using private routes. The worker does not need this token or a model API key.

The one-time setup downloads about 486 MB of public model files under the MIT license. For offline setup, copy the four files from that exact revision instead. The worker requires a local tokenizer, checks the default weights against their published SHA-256, and runs with Hub access disabled. A missing model produces a failed job with a setup message. Model weights, clips and transcripts belong in private local storage. [Pinned Whisper small model](https://huggingface.co/Systran/faster-whisper-small/tree/536b0662742c02347bc0e980a01041f333bce120) · [Faster Whisper](https://github.com/SYSTRAN/faster-whisper)

For Docker, download the same model files on the host first. Copy them into a named volume once. This works on Docker installations that cannot mount the host folder directly. The optional worker mounts the originals and weights read-only and shares the existing internal PostgreSQL network. Compose applies migration `0009` before the worker starts.

```sh
docker compose --profile transcription build transcription-worker
docker volume create adjacent-whisper-models
tar -C .local/models -cf - faster-whisper-small/config.json faster-whisper-small/model.bin \
  faster-whisper-small/tokenizer.json faster-whisper-small/vocabulary.txt \
  | docker compose --profile transcription run --no-deps --rm -T --user root \
      -v adjacent-whisper-models:/provision transcription-worker tar -xf - -C /provision
docker compose --profile transcription up -d --build api transcription-worker
```

| Setting | Default and purpose |
| --- | --- |
| `TRANSCRIPTION_MODEL_DIR` | `.local/models/faster-whisper-small` for Python. Compose uses the read-only model mount. |
| `TRANSCRIPTION_MODEL_NAME` | `small`, the multilingual model. Set the same value on API and worker for a different provisioned model. |
| `TRANSCRIPTION_MODEL_REVISION` | `536b0662742c02347bc0e980a01041f333bce120`. Set a new revision when changing model files and keep it consistent on API and worker. |
| `TRANSCRIPTION_DEVICE` / `TRANSCRIPTION_COMPUTE_TYPE` | `cpu` / `int8`. The API records both when queueing. Use a compatible CTranslate2 installation if changing the device. |
| `TRANSCRIPTION_CPU_THREADS` | `2` threads for a decoder subprocess. One job per worker. |
| `TRANSCRIPTION_BEAM_SIZE` | `5`, the number of candidate decodings explored at each step. |
| `TRANSCRIPTION_WORD_TIMESTAMPS` | `true`. The request can set this per analysis. |
| `TRANSCRIPTION_VAD_FILTER` | `true`. Voice activity detection helps skip silence and music. |
| `TRANSCRIPTION_TIMEOUT_SECONDS` | `180` for model loading and decoding together. FFmpeg uses `MEDIA_PROCESS_TIMEOUT_SECONDS`. |

For Docker, you can set `TRANSCRIPTION_MODELS_VOLUME` to a different volume name and `TRANSCRIPTION_MODEL_FOLDER` to the model directory inside it. Use that volume name in the copy command. Pass model revision and worker overrides via Compose environment interpolation as well as setting the API's model settings. The supplied image is configured for CPU transcription.

## Use the API

Send `Authorization: Bearer <API_ACCESS_TOKEN>` with every request. You can inspect body types in FastAPI's `/docs`. All analysis routes are scoped to the given brand and media asset under the app's current private workspace token. Use this deployment in its existing trusted workspace. The token grants workspace access.

1. Upload a video through the existing `POST /v1/brands/{brand_id}/media?purpose=BACKGROUND&confirm_rights=true`, or use `POST /v1/brands/{brand_id}/media/references?confirm_rights=true` if you have permission for private research only. Both accept the raw file with `Content-Type: application/octet-stream`. The reference upload stays in the existing asset library with `PRIVATE_REFERENCE` permission and is ineligible for a campaign render.
2. Queue an analysis using the asset ID from the upload. The API returns `202` and a `Location` header you can poll. Upload and analysis are separate requests so consent and worker errors are independent of file storage.

   ```json
   {
     "allow_audio_analysis": true,
     "allow_dialogue_storage": true
   }
   ```

3. After the job reports `SUCCEEDED`, read its transcript. Each segment has a stable ID, source start and end in milliseconds, and optional words with their own times and probabilities.
4. To correct a line, send the revision you read and its segment ID. An empty string removes the words from the current revision while keeping the timestamp and the machine revision available.

   ```json
   {
     "expected_revision": 1,
     "changes": [{"segment_id": 1, "text": "The corrected words."}]
   }
   ```

| Method and route suffix | Result |
| --- | --- |
| POST `/analyses` | Queue or reuse the same request. A different request for a busy video returns `409`. Re-submit a failed request to create a new attempt. |
| GET `/analyses` | List jobs for this asset. Accepts `limit` and `offset`. |
| GET `/analyses/{analysis_id}` | Read job status, model settings, permissions, error code and processing measurements. |
| GET `/analyses/{analysis_id}/transcript` | Read the latest revision. Set `?revision=1` to get the original machine result. |
| PATCH `/analyses/{analysis_id}/transcript` | Apply text corrections. A stale `expected_revision` returns `409`. Fetch the latest revision before retrying. |

These suffixes follow `/v1/brands/{brand_id}/media/{asset_id}`. The optional analysis fields are `stream_index` (the absolute stream index from FFprobe), `language_hint` (a Whisper language code, such as `en` or `hi`), and `word_timestamps` (boolean). By default, the worker selects the audio track marked default, or the first audio track. A language hint forces transcription in that language. Omit it for language detection and multilingual decoding.

## Read statuses and timing

A job moves from `PENDING` to `RUNNING` to `SUCCEEDED` or `FAILED`. A completed job reports `NO_AUDIO` if the source has no audio track, `NO_RELIABLE_SPEECH` if it does not yield reliable speech, or `TRANSCRIBED`. Review uncertainty flags even in a transcribed result. For a noisy clip the decoder may retain tentative text. Its language estimate covers the recording as a whole. Whisper transcribes speech in the spoken language. It does not identify speakers reliably or establish sarcasm, song rights or permission to quote someone.

Times are half-open integer millisecond ranges on the original video timeline. The worker probes the original audio and video clocks, then pads late audio and trims early audio so the speech samples start at video zero. `audio.offset_ms` records the signed stream offset when available. `audio.video_duration_ms` caps every cue. Slice 2 can join by source hash and overlapping time range, then pin `analysis_id`, transcript revision and segment ID. Corrections preserve source timing. Corrected words have no machine word alignments.

Visual use, audio processing and dialogue storage have separate permissions. Both audio and dialogue confirmations are for private analysis and review. Neither grants campaign audio or subtitle use. The original file is left in the media library after a timeout, decode failure or interrupted job. The API can still read that asset. Requeue the analysis after fixing the cause.

## How the backend works

- `VideoService.ingest` reuses the upload size checks, media probe, checksums, thumbnail and storage paths. It keeps the private-reference permission in the original asset record.
- `AnalysisService.enqueue` locks the asset while saving the request. It stores private grants and exact decoder settings. `status`, `transcript` and `correct` read only through the brand and asset. `correct` uses a revision check, stores a new text overlay and clears word timings for the changed line.
- `TranscriptionWorker` claims work with the same PostgreSQL leasing pattern as rendering. It stages the original object and verifies its hash. `choose_audio` identifies the original stream and its offset. `extract_audio` writes aligned temporary 16 kHz mono PCM. `LocalWhisper` decodes the samples in a time-limited subprocess without API credentials or runtime downloads. The temporary audio is removed at job exit.
- Machine results are keyed within a brand by original file hash, resolved stream, model revision, actual model file fingerprint and decoding settings. One machine result is stored even if workers finish the same cache key concurrently. Corrections belong to the analysis that received them. A cache hit never copies another analysis's corrections. No transcript text or storage key is included in job logs.
- Migration `0009` adds `media_analyses` for jobs and model settings, `machine_transcripts` for immutable segments and probabilities, and `transcript_edits` for revision history. It leaves existing BIPs, uploads and VideoSpec v1 data intact.

## Test it

Run the FFmpeg timing checks and offline API tests against a disposable PostgreSQL database. The integration tests use fixture decoder output. The real worker uses the separately provisioned model.

```sh
TEST_DATABASE_URL=postgresql+psycopg://brand:brand@127.0.0.1:5433/brand_intelligence_test \
  python -m pytest -q tests/test_transcription.py
```

For a local functional check, upload a permitted clip, poll the job, inspect its timed transcript and correct a line. Check that revision 1 remains available. Queue the same track explicitly to exercise cache reuse. The job diagnostics report decoding time, CPU time, peak decoder memory and cache use. A container without the model mount can still serve existing videos and transcript revisions.
