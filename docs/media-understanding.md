# Understand a video's moments

Use the private media API to find useful moments in an uploaded video. Each card shows what happens on screen, how nearby dialogue relates to it, what it might mean, and where the moment could work. You can inspect the exact frames, correct a card, and search the current cards in the brand library.

## Start the worker

Apply migration `0010`. Run the [transcription worker](media-transcription.md) when you need a transcript. The understanding worker uses the same database and media storage. It can sample frames on its own. For model analysis, set `MEDIA_UNDERSTANDING_ENABLED=true` on the API and understanding worker and connect the existing local ChatGPT-plan account.

```sh
# Local Python from the repository root
alembic upgrade head
python -m app.media_understanding.worker

# Or Docker Compose with settings in .env.local
docker compose --profile understanding up -d --build api understanding-worker
```

The worker needs FFmpeg and FFprobe. It uses the existing Python dependencies. Docker shares the private media and ChatGPT credential volumes with the corresponding services.

| Setting | Default and purpose |
| --- | --- |
| `MEDIA_UNDERSTANDING_ENABLED` | `false`. Local sampling can run, and any model request needs this setting enabled. |
| `MEDIA_UNDERSTANDING_MODEL` | `gpt-6.1-terra`. The worker checks supported image-capable model IDs and the bound account's model list. The built-in list also includes `gpt-6.2-sol` and `gpt-6.2-astra`. |
| `MEDIA_UNDERSTANDING_TIMEOUT_SECONDS` | `90` per inference stage. Set a value from 10 to 180 seconds. |
| `MEDIA_PROCESS_TIMEOUT_SECONDS` | The existing FFmpeg and FFprobe timeout per command. |

The existing account and sign-in settings apply. Use the existing API bearer token to access the private routes. The worker uses ChatGPT plan usage only. Each initial job reserves at most two calls. A transcript refresh reserves at most one. There are no automatic model retries, paid fallback or model submissions from ordinary reads. The plan API accepts images with a supported model and streams responses. This path sends bounded JPEG frames and permitted transcript text. It never sends the raw audio or video. See [plan input limits](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations) and [GPT-6.1 Terra](https://developers.openai.com/api/docs/models/gpt-6.1-terra).

## Analyze a clip

1. Upload a video with permission for its intended use. For private research, use the private reference upload. Its picture, audio and dialogue permissions stay separate from campaign rights.
2. Run transcription if speech matters. Use the source transcript analysis ID, or let the request choose the newest completed transcript for this exact asset. A linked job must be complete.
3. Send a request under `/v1/brands/{brand_id}/media/{asset_id}/understandings`. An empty body `{}` queues private frame sampling. Confirm both plan usage and frame transfer to allow model analysis. Confirm dialogue transfer separately before letting the worker include a transcript.

   ```json
   {
     "allow_plan_inference": true,
     "allow_frame_transfer": true,
     "allow_dialogue_transfer": true
   }
   ```

4. Poll the returned `Location`. See the frame IDs and original-video timestamps in the status response. When cards are available, open `/moments` below that location.

| Method and route | Result |
| --- | --- |
| POST `/understandings` | Queue a job for the current source and transcript revision. Successful requests with the same inputs reuse the saved job. |
| GET `/understandings/{id}` | Read status, provenance, cached observations, frame times, processing timings and model usage. |
| GET `/understandings/{id}/frames/{frame_id}` | Retrieve one private evidence JPEG. |
| GET `/understandings/{id}/moments?revision=1` | Read a pinned card revision, or omit the query to read the latest. |
| PATCH `/understandings/{id}/moments/{key}` | Save a corrected card. Send `expected_revision` and the full edited `moment` from the read response. Only real source frames and transcript segments can be cited. |
| POST `/understandings/{id}/refresh` | Use the same model and cached visuals to reconsider affected cards after a transcript correction. Send the three confirmations above. |
| GET `/v1/brands/{brand_id}/media/moments/search?q=...` | Search the latest non-stale cards for each available asset, scoped to this brand. Use `limit` and `offset` to page. |

Except for search, these paths follow `/v1/brands/{brand_id}/media/{asset_id}`. Read the exact request and response schema in FastAPI's `/docs`.

The app can also queue the refresh in the same request that corrects a Slice 1 transcript. Add the following fields to the existing transcript PATCH body with `expected_revision` and `changes`.

```json
{
  "refresh_understanding_id": "<previous understanding ID>",
  "confirm_refresh_plan_usage": true
}
```

This approves sending the corrected dialogue and cached frame evidence for one joint call. Read the response's `Link` header with relation `moment-refresh` for the new job. A normal transcript edit requires no inference. Its dependent cards remain available in history and disappear from current search until the new revision is ready. If a change falls outside the existing moment ranges, the refresh reports it. Run a fresh analysis when you need to discover new moments outside those ranges.

## Read the evidence and limits

- `SUCCEEDED` means the job saved cards with the available image and speech evidence. `PARTIAL` can mean that sampling or visual observations succeeded but joint analysis did not, or that cards were made with unavailable or uncertain dialogue. Check `audio_state`, `error`, and diagnostics. An empty card list can be a valid model decision. `FAILED` means the job has no saved frame evidence.
- `NO_AUDIO` means the source lacks an audio track. `TRANSCRIPT_MISSING`, `DIALOGUE_WITHHELD` and `UNCERTAIN_SPEECH` preserve the difference between silence and missing knowledge. Cards cite exact saved dialogue text and original segment times. The server computes whether a line fell before, during, or after a cited frame.
- The model sees sampled frames and text. It can propose a reading such as hesitation or relief based on visible behavior. Speech text alone cannot establish delivery, sarcasm, speaker identity, music or sounds. A dialogue link is an interpretation, even when its timing is verified.
- FFmpeg picks up to twelve actual original frames. Samples cover the clip and cluster around strong visual changes seen in a cheap motion preview. Subtle expressions can fall between frames, especially in long clips. Review the evidence before relying on a detailed interpretation.
- Search uses PostgreSQL full-text terms. It indexes descriptive words and linked permitted dialogue, with one current analysis per asset. It does not imply product proof, commercial permission, or a recommendation to use the clip.

## Data flow

`UnderstandingService` freezes the asset hash, account, model, transcript revision and per-job consent. `UnderstandingWorker` claims a job with a database lease and verifies the bytes when staging an original. `extract_frames` samples motion and extracts JPEGs from the original, preserving its time origin. `VisualEvidence` keeps the private frame manifest and visual-only observations independently of transcription. The cache is scoped to the brand, source hash, model and evidence version.

`PlanVision` reuses the streamed Responses provider. Its first call observes JPEGs without speech. Its joint call sees the frames, visual observations and any permitted timed dialogue together, then proposes cards tying visible reactions to surrounding lines. `validate_moments` checks each card's frame and speech references. Accepted model cards and human corrections are kept as separate `MomentVersion` snapshots. The GIN index supports brand-scoped search.

A refresh compares the pinned and corrected transcripts. It resubmits only affected ranges, with a short lead-in and follow-on for dialogue. It uses the same saved frame bytes and observations and keeps unaffected cards, including human edits, as they were. The older analysis remains available for review. The worker records reserved calls and provider token and latency data without logging frames or dialogue text.

### Read card validation results

Grounded visual moments can be searchable when speech is uncertain or unavailable. If the model gives an audio classification the evidence cannot support, the worker sets `audio_dependence` to `UNKNOWN` and clears the unsupported audio links. The original transcript and its uncertainty remain available for private review. A card still needs real frames inside its time range. Dialogue citations must point to real source segments and in-range reaction frames.

Read `diagnostics.moment_validation` in the analysis status. It shows how many cards were generated, accepted, and rejected, and which audio classifications were changed. Rejections include the card key when available, its zero-based position in the response, and a reason. Accepted cards from a partial result stay searchable. If a transcript refresh fails to replace an affected card, its earlier version stays in history and the refresh reports the missing key.

## Run the offline checks

```sh
TEST_DATABASE_URL=postgresql+psycopg://brand:brand@127.0.0.1:5433/brand_intelligence_test \
  python -m pytest -q tests/test_media_understanding.py tests/test_transcription.py tests/test_chatgpt.py
```

These checks use real FFmpeg extraction and PostgreSQL. Model responses are controlled fixtures so tests exercise validation, search, consent, corrections and refresh without spending plan usage. Authorize any functional test with real media separately.
