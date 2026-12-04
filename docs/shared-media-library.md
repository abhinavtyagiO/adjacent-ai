# Build and search the internal media library

Use the operator command to import your team's clips without creating a brand, onboarding job, or campaign. An import preserves the original video, records its source and permissions, and can run local Whisper and the existing audiovisual worker. Moment cards are private to the libraries selected for review.

## Set up the operator environment

Use a trusted application shell with access to the intended PostgreSQL database and private media store. The command has operator access through the database connection. Use the same database and local media path as the application when reviewing existing brand assets. For a container deployment, give the operator process a read-write mount of the same private media volume when using local storage.

1. Set `DATABASE_URL` to the intended PostgreSQL database. Set `MEDIA_STORAGE_PATH` to its existing local media directory.
2. Install the backend and apply migration `0011`. Back up the database and stop old application processes before upgrading an existing deployment.
3. Install FFmpeg and FFprobe. Provision the pinned multilingual Faster Whisper model on this worker before enabling audio analysis. The model runs locally and requires no inference credentials. [Whisper setup](media-transcription.md)

```sh
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.lock
pip install -c requirements.lock -r requirements-transcription.lock
alembic upgrade head
python -m app.media_library.cli libraries
```

The application keeps the original brand upload and analysis routes. Listen on the existing local deployment only if you also need those routes. Run the operator command directly against PostgreSQL from the trusted shell.

## Import one file, a directory, or a manifest

Submitting saves the batch and returns its ID. Run that ID when you want to start processing. The default request budget is zero. With these options the app saves the video and frames, and transcribes permitted dialogue locally.

```sh
python -m app.media_library.cli submit --key research-clip-001 \
  --file /path/to/clip.mp4 --analyze-visual --analyze-audio --store-dialogue

python -m app.media_library.cli submit --key research-directory-001 \
  --directory /path/to/clips --analyze-visual --analyze-audio --store-dialogue \
  --concurrency 2

cp docs/examples/media-import.json ./media-import.json
# Edit each path and permission in media-import.json for the actual clips.
python -m app.media_library.cli submit --manifest ./media-import.json

python -m app.media_library.cli run <batch-id>
python -m app.media_library.cli status <batch-id>
```

Directory import reads video files immediately inside the directory. It skips symbolic links and recognizes MP4, MOV, MKV, and WebM. The existing probe checks the actual file format and applies the existing upload size, duration, and resolution limits. In a manifest, relative file paths start at the manifest directory. Each item needs a stable key and its own permission record. You can specify its SHA-256 as `sha256`. If you leave it out, the worker pins the hash before the first storage attempt.

Use separate acquisition records when the same video comes with different rights. The file bytes and permitted analysis can be reused. The manifest supports separate flags for visual analysis, audio analysis, dialogue storage, frame transfer, dialogue transfer, customer preview, and commercial use of the picture, audio, or dialogue. Customer and commercial grants require a `license_reference`. A manifest can also record `reviewed_by`, `valid_from`, `valid_until`, `territories`, `channels`, and `workspace_ids`. The search permission filters describe the recorded grants for internal review. Campaign eligibility rules are outside this slice.

### Authorize model analysis for a batch

For a batch that should generate moment cards, enable `MEDIA_UNDERSTANDING_ENABLED=true` and configure a supported image-capable model. Use the ID of the authorized operator account from the existing private `GET /v1/chatgpt/accounts` endpoint. The budget and account are saved with the batch. Set frame and dialogue transfer independently based on the source permissions. [Local account setup](chatgpt-plan.md)

```sh
python -m app.media_library.cli submit --key approved-analysis-001 \
  --file /path/to/clip.mp4 --analyze-visual --analyze-audio --store-dialogue \
  --transfer-frames --transfer-dialogue --inference-requests 2 \
  --operator-account <operator-account-uuid>

python -m app.media_library.cli run <batch-id>
```

For a manifest, set `operator_account` and `inference_requests` at the top of the file and set the transfer flags per item. A new clip can use two requests, one for visual observations and one for joint analysis. A compatible cached result can reduce that number. Each request is reserved in PostgreSQL before sending it. Status reports the reservations, returned usage, timing, and cache hits. An interrupted request can have a reservation and no reported usage. Reserved requests still count against the batch allowance. Hosted ChatGPT-plan usage continues to be blocked by the existing deployment rules.

### Pause, resume, or retry

```sh
python -m app.media_library.cli pause <batch-id>
python -m app.media_library.cli resume <batch-id>
python -m app.media_library.cli run <batch-id> --once
python -m app.media_library.cli retry <batch-id> <item-key>
```

- Pause prevents new item claims. Work already claimed can finish within the batch allowance. Resume permits new claims the next time an operator runs the batch.
- `--once` takes one wave of work. The concurrency limit applies across processes running the same batch. Keep the supplied files accessible from those processes until storage completes.
- If a process stops, run the same batch again after its item lease expires. The runner continues from the saved asset and job IDs. If another batch is already analyzing matching footage, finish that batch and then resume the waiting one.
- Retry one failed or partial item after fixing its cause. A prior inference reservation requires `--acknowledge-inference` to retry the item. The original allowance still applies. Start a new explicitly authorized batch if you need more requests.
- A zero-request video can end as `PARTIAL` with `VISION_INFERENCE_NOT_AUTHORIZED`. The original and evidence frames remain available. An available audio track is a separate concern. Whisper can report `NO_AUDIO`, `NO_RELIABLE_SPEECH`, or a transcript with uncertainty flags. An audio failure can leave usable visual evidence.

### Recover cards from an earlier audio validation failure

Use `recover-moments` to check named items that ended with `MOMENT_AUDIO_UNSUPPORTED` and have no saved cards. The preview reports the saved frame, observation, and transcript records and the maximum request count.

```sh
python -m app.media_library.cli recover-moments <original-batch-id> \
  --item <first-item-key> --item <second-item-key>
```

After getting approval for that count, add `--key <new-batch-key> --inference-requests 2` to queue the two items. Run the returned batch ID to start the work. Recovery uses the original operator account, model, transfer permissions, saved frames, and pinned transcript. Each selected item can use one joint request. An unavailable visual cache or changed transcript blocks recovery before inference. Each recovery job links to its original analysis for review.

Replaying old model responses requires the response bodies. The worker held them in memory during validation and saved the usage receipts and errors. Recovery uses a new joint request to recreate the missing cards.

## Search, inspect, and correct

The command searches the platform library by default. Use `libraries` to find IDs and pass `--library <library-id>` for each private brand library the operator is authorized to review. The search uses PostgreSQL full-text ranking for actions, expressions, interpretations, creative uses, and linked dialogue. The dialogue filter also checks stored speech near the moment when external dialogue transfer was withheld. The filters apply to the latest non-stale cards for each acquisition.

```sh
python -m app.media_library.cli assets
python -m app.media_library.cli search 'surprised reaction' \
  --language en --max-duration-ms 6000 --audio-dependence HELPFUL
python -m app.media_library.cli search --dialogue 'exam clock' \
  --composition 'center frame' --analysis-status SUCCEEDED \
  --permission PRIVATE_REFERENCE \
  --library <authorized-brand-library-id>

python -m app.media_library.cli inspect <asset-id>
python -m app.media_library.cli inspect <asset-id> --analysis <analysis-id> \
  --export-dir ./private-clip-review
```

The export creates a new private directory with the original bytes, thumbnail, saved evidence frames, and a JSON report. The report includes the selected card revision and its pinned dialogue. Use `--transcript <transcription-id>` to read a current transcript explicitly. For brand footage, include its library ID when inspecting or correcting it.

```sh
python -m app.media_library.cli correct-transcript <asset-id> <transcription-id> \
  --file corrected-transcript.json
python -m app.media_library.cli correct-moment <asset-id> <analysis-id> m1 \
  --file corrected-moment.json
```

The transcript edit file uses the [existing transcript correction format](media-transcription.md). A moment edit file contains `expected_revision` and the full revised `moment` object from inspection. Both commands use the existing revision checks and preserve earlier versions. A transcript correction makes dependent cards stale. Submit another authorized import of that acquisition when you want fresh cards. It reuses matching saved visual evidence.

## Store library media in S3

New objects go to local storage by default. To store new platform imports in S3 while keeping the current brand services on their local setup, apply the S3 settings to the operator process running the import. An application-wide switch also applies to new brand uploads and evidence. In that setup, any API or worker that reads those assets needs AWS access to S3. Final video renders keep their existing local storage path.

```sh
export MEDIA_STORAGE_BACKEND=s3
export MEDIA_S3_BUCKET=your-private-media-bucket
export MEDIA_S3_REGION=ap-south-1
export MEDIA_S3_BUCKET_OWNER=123456789012  # Replace with the bucket owner's AWS account ID.
# Use the role attached to this worker, or set AWS_PROFILE for your local AWS session.
python -m app.media_library.cli run <batch-id>
```

Set the bucket and worker permissions as follows:

- Use a private bucket and leave S3 Block Public Access on. Configure default encryption and require TLS in the bucket policy.
- Give the reader role `s3:GetObject` and, for versioned reads, `s3:GetObjectVersion` on `arn:aws:s3:::your-private-media-bucket/libraries/*`. Give the import worker `s3:PutObject` on the same allowed prefix. Scope the prefix to the required libraries when deploying different roles.
- Give the role that runs reconciliation `s3:DeleteObject` and, when versioning is enabled, `s3:DeleteObjectVersion` on the allowed prefixes. For an AWS KMS-encrypted bucket, also allow the worker role to use `kms:GenerateDataKey` for uploads and `kms:Decrypt` for reads on the chosen key.
- Keep credentials in the normal AWS credential chain. The catalog stores the bucket, region, expected bucket owner, exact key, content checksum, byte size, and version ID when S3 returns one. Existing local objects keep their keys and continue to load from the local root. Private brand playback uses the existing authenticated range response. Operator exports read S3 objects directly with the operator role. [AWS policy examples](https://docs.aws.amazon.com/AmazonS3/latest/userguide/amazon-s3-policy-keys.html) · [AWS upload checksums](https://docs.aws.amazon.com/AmazonS3/latest/userguide/checking-object-integrity-upload.html)

Every new object has a database reservation before the upload. A successful catalog transaction publishes the keys together with the media file or frame manifest. When storage or database writes are interrupted, the reservation becomes removable after one hour. This command removes expired unpublished objects and leaves a failed deletion available for the next run.

```sh
python -m app.media_library.cli reconcile --limit 100
```

For versioned buckets, set a lifecycle policy for noncurrent versions and expired delete markers. If a worker stops after S3 writes a version but before the database records its version ID, reconciliation can hide the unpublished key with a delete marker. The lifecycle policy handles the retained noncurrent version. Published keys are excluded from reconciliation. [AWS versioning and lifecycle](https://docs.aws.amazon.com/AmazonS3/latest/userguide/Versioning.html)

## How the pieces fit

| Component | Responsibility |
| --- | --- |
| `MediaLibrary` | Owns the platform collection or one private brand collection. Migration `0011` backfills existing brand libraries and preserves asset IDs, object keys, transcripts, and card revisions. |
| `Intake` and `MediaFile` | Reuse file verification, FFmpeg processing, and SHA-256 deduplication inside one library. `MediaAsset` records the acquisition and its independent permissions. |
| `CatalogStorage` | Resolves exact private object locations and registers new objects before writing them. Reuses the local storage provider and adds S3 using the AWS SDK. |
| `Batches` and `BatchRunner` | Store batch authorization and item leases. Save each asset and job ID before continuing with the existing transcription and understanding workers. |
| `AnalysisService` and `UnderstandingWorker` | Keep cache keys within the owning library. Reuse machine transcripts and visual observations and reuse compatible model card snapshots. User edits stay on the acquisition that received them. |
| `MomentRetriever` and `Review` | Read explicitly authorized libraries and current cards. Use the existing validation and revision services for corrections. |

Future discovery and generated media can submit acquired files through the same manifest interface with `source_type` and `source_ref` identifying their origin. Campaign retrieval can use the library scope after checking customer identity and permissions. This slice provides no campaign selection or shared-media rendering path.
