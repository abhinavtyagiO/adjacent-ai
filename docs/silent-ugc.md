# Create Silent UGC with approved footage

Use a confirmed brand or saved campaign to make a vertical reaction video. Choose an existing creator, edit the text and optionally show a real recording of the feature. This path needs no social login or paid model call. The examples in the gallery are original illustrations.

For optional paid openings, follow the [supervised generation runbook](fal-openings.md).

## Try it locally

1. Follow the [workspace setup](phase2c.md) and [renderer setup](media-aware-creative.md). Use Python 3.12+, PostgreSQL, FFmpeg, FFprobe, a local Chrome executable and both locked Node dependency trees. Set `DATABASE_URL`, `API_ACCESS_TOKEN`, `MEDIA_STORAGE_PATH` and `RENDER_BROWSER_EXECUTABLE`. Use the same private object store and `CREATIVE_WORKSPACE_ID` on the API, operator shell and workers. Run `alembic upgrade head` after backing up your database.
2. Start the normal API and `python -m app.video.worker`. Keep the existing application worker for other creative jobs. For S3, use the [shared library setup](shared-media-library.md) and give the renderer access to originals. Do not make a bucket public.
3. Import at least one approved clip as described below. Open Videos → Recommendations, or a saved campaign, then choose **Use Silent UGC**. Existing generation buttons retain their normal model budget. For an offline test use the fixture commands below.
4. Select an activity. The combined control lists observed expression and setting. Use **Add an application recording** for an optional owner-authorized upload. Enter the feature, visible action, user problem and benefit. A matching clip can use the recording as a second scene. Check the actual recording for personal data before upload.
5. Start with one private draft. Check the rendered cut, caption placement and claims before increasing variations. Choose **Edit scenes** to reuse selections in a new run. The usual caption editor saves new revisions. Download from the render panel. Commercial mode requires separate grants and single-version approval. Existing Instagram eligibility and scheduling checks still apply.

## Import real media

Use an authenticated operator shell with the application database and storage credentials. Never expose this CLI to customers. Each example below is one JSON command. Save each as a separate file and run `python -m app.ugc.cli < command.json`. Substitute real local paths, stable internal keys, source records and written permissions. The asset command returns a UUID. Keep it for later steps.

1. Import each original synthetic portrait independently. Grant customer preview only for images cleared for display.

```json
{"action":"asset","data":{"kind":"portrait","path":"/secure/front.png","source":"Internal portrait record 47","generation_authorized":true,"rights":{"license_reference":"Rights record 47","customer_preview":true}}}
```

2. Register the identity. The first portrait is primary. Append other UUIDs in the same array. Repeat with the same key and complete data to edit it. State may be `draft`, `active` or `archived`. Changed identity data increments the version and makes prior footage ineligible. Changing clothes or locations belongs on the clip.

```json
{"action":"creator","key":"internal-47","state":"active","data":{"name":"Display name","description":"Synthetic presenter","portraits":["PORTRAIT_UUID"],"personality":"Curious","presentation":"Quiet reactions","contexts":["study"],"appearance":{"hair":"brown"}}}
```

3. Import a reference only after confirming authorization. Identity replacement needs a separate `replacement_authorized` grant on the reference. A URL alone supplies neither permission. Use `start_ms` and `end_ms` on the original clock. Omit the end to use the file end. Import separate annotations for disjoint usable segments.

```json
{"action":"asset","data":{"kind":"reference","path":"/secure/reference.mp4","source":"Owned studio take 8","generation_authorized":true,"rights":{"license_reference":"Release 8","analyze_visual":true},"moment":{"activity":"Checking a phone","expression":"surprised","emotion":"curiosity","transition":"neutral to surprised","movement":"raises phone","camera":"static","environment":"desk","framing":"medium","lighting":"daylight","contexts":["study"],"start_ms":0,"end_ms":4000}}}
```

4. Record a manual request before importing the result. Use the actual model, prompt, input IDs and settings. Never put credentials in prompts or settings. Repeating the same key and inputs returns the same job. Changed inputs require a new key.

```json
{"action":"submit","provider":"manual","key":"take-47-8","data":{"creator":"internal-47","version":1,"images":["PORTRAIT_UUID"],"reference":"REFERENCE_UUID","mode":"reference_guided","model":"actual-model-name","prompt":"Look up from the phone","seconds":6,"aspect":"9:16","resolution":"1080x1920","audio":"off","settings":{}}}
```

5. Import the finished file. Describe what actually happened. Select an unobstructed caption center using `caption_y` between 0.18 and 0.65. Describe visible actions, emotion, props, framing and environment. Optional quality labels are high, good or poor. Keep customer features and problems on the private demo. Older shared annotations still contribute a small preference. Omit `actual_cents` when unknown. The private example below cannot be published.

```json
{"action":"asset","data":{"kind":"footage","job":"take-47-8","path":"/secure/output.mp4","source":"Manual export 47-8","rights":{"license_reference":"Output grant 47-8","private_draft":true,"customer_preview":true,"analyze_visual":true},"moment":{"activity":"Checking a phone","expression":"surprised","environment":"study desk","styling":"blue sweater","props":["phone"],"framing":"medium","quality":"high","caption_y":0.22}}}
```

6. Check identity consistency, hands and motion, artifacts, safe text space, rights and the usable trim. Approve only after review. Submit `false` to reject or withdraw the clip. Playback rechecks eligibility.

```json
{"action":"review","key":"take-47-8","by":"operator-id","approve":true}
```

For optional music import a licensed video container with an audio stream as `kind: music`. Grant private picture and audio use (`private_draft`, `private_audio`) or commercial picture and audio use as appropriate. The compiler uses only the music track. The operator must verify the track contains no dialogue. Audio-only files are outside this intake.

## Hook suggestions and costs

All default suggestions, scene changes, revisions and renders use zero new model calls. Filtering matches all typed words within the same available activity before grouping by creator. Clear the search to see every approved activity again.

The optional **Request AI suggestions** button needs a confirmed profile, the usual application worker, a configured marketing account or explicitly enabled provider, and `UGC_HOOK_INFERENCE_ENABLED=true` on API and worker. Keep it off for a zero-inference deployment. It permits one structured text request per explicit click, subject to the creative engine request and token ceilings. Usage may incur provider charges or consume plan quota, including when the answer is unusable. The model receives brand research, selected scene descriptions and patterns. It gets no video or portrait bytes. Review the metadata for sensitive text before enabling the option.

Clients POST to `/v1/brands/{brand_id}/ugc/hooks` with `allow_inference: true`, a unique key, revision, footage UUID, seconds and optional demo, campaign and commercial settings. Poll GET on the same path plus `/{run_id}`. Retry a lost POST with the original key and identical selection. Do not automatically resubmit on timeout. Check the creative run and its HOOKS receipt for pending, failed or uncertain dispatch. The editor reuses the same successful batch for an unchanged selection during the session. An explicit retry after a reported fallback can authorize another request. The UI keeps the current text while waiting. Choose a returned line to use it, or edit it. Preserve the batch ID as `hook_run` on the matching draft. Local copy remains available on failure, rejection or budget exhaustion.

## Offline hook research

Apply migration 0019 with `alembic upgrade head`. Extract the library JSON outside the repository. Use the same source namespace for successive exports.

```sh
python -m app.ugc.research /private/path/library-500.json --dry-run
python -m app.ugc.research /private/path/library-500.json --apply
```

The default source is `ugcformats`. Pass `--source` for other publishers with the same JSON layout. Each hook links to a pattern within its export. A rejected row prevents the entire commit. Incomplete metadata produces a warning. Newer post snapshots append metrics. Older or same-day observations leave existing rows intact. Original post copy is discarded. The importer grants no rights.

All imported structures stay pending review. Review and version original adaptations in `app/ugc/patterns.py`. The ranker uses capped post rates from matching platforms and industries as a weak signal. These rates describe whole posts. They cannot establish hook effectiveness.

At draft submission the editor reports visible options, explicit selection and edits. The server records the final copy and its matching structure on the revision. A download request is recorded once per render. Neither event contributes to observed completion.

## Hooks and outcomes

Use `{"action":"list","kind":"job"}` or `{"action":"get","kind":"creator","key":"internal-47"}`. The available kinds are `job`, `creator` and `hook`. The planner includes 17 original structures. Add an authored pattern with a supported placeholder such as `{feature}` or `{problem}`.

```json
{"action":"hook","data":{"category":"curiosity","structure":"What makes {problem} so hard to spot?","provenance":"Editorial team","format":"SILENT_UGC","expressions":["surprised"]}}
```

For an external observation add `source` (URL), `observed` (ISO date), and any available `platform`, `published`, `industry`, `audience`, `activities`, `metrics` and `relative`. Store original copy only with `permission`. Reimport the same source and structure to update the latest reading. Older dates are rejected. No external hook site is called.

Use `action: observe` with the exact `plan_id`, `revision`, `source`, ISO timestamp `at`, numeric `metrics`, optional `published_id` and `kind` of `observed` or `attributed`. Attributed outcomes require `attribution_method`. Use fractional completion rates. Only observed completion rates from this brand and workspace can break hook relevance ties. Conversions, creative suitability and observation records remain separate.

## Database and operations

Migration 0018 adds four tables. It leaves old media, campaigns, grants and render records in place. Downgrading drops these four tables. Back them up first.

| Record | Purpose |
| --- | --- |
| ugc_creators | Stable key, current version, state and ordered portrait IDs |
| ugc_generation | Unique request key, fingerprint, exact generation inputs, result, attempt and review history, cost in cents |
| ugc_hooks | Source and structure digest, editorial metadata and latest observation |
| ugc_observations | Source and time keyed metrics with a foreign key to the exact creative plan revision |

The API uses the existing trusted single-workspace deployment. Set distinct credentials and a workspace UUID per deployment. This does not provide public multi-user tenant authentication. Demos live in brand libraries, carry the workspace scope and are excluded from legacy browsing and shared retrieval. Video previews use silent MP4 derivatives restricted to the annotated interval through the authenticated same-origin streaming gateway. Raw storage keys stay server-side in this editor.

The existing intake hashes and validates originals. The local frame sampler measures motion and saves timestamped evidence. Operator and owner labels supply the semantics. Cards preserve the distinction between absent audio and a missing transcript. There is no new speech inference. Existing authorized audiovisual workflows remain independent.

The [planner](media-aware-creative.md#silent-creator-footage) ranks eligible footage using saved research, moment evidence, prior use and the recording’s intended payoff. It runs the normal plan validator, then enqueues the existing VideoSpec v2 render in the same transaction. FFmpeg concatenates visuals and Remotion draws timed text. The normal planner receives hook structures within its existing request. No additional evaluator call is made. Review labels and claims manually. Semantic matching uses English terms and metadata, and caption placement depends on human review.

Trace a publication from `reel_publications.render_id` through `render_jobs.spec_id` and `video_specs.(plan_id, plan_revision)`. The plan and run preserve copy, angle, timing, audience, campaign, brand revision, planner and variation group. Selected media pin the moment revision, creator version and job key. Count costs once per generation key, even across edits. Artifact creation records render time.

### Recover a job

- Check `{"action":"capabilities"}`. Manual import is always available. `UGC_MOCK_ENABLED=true` enables fixture tickets. `UGC_MAX_CENTS` defaults to zero.
- Manual jobs wait at `AWAITING_IMPORT`. Repeat an interrupted import with the same file and metadata. Intake can commit the acquisition before evidence or review. Incomplete footage stays unavailable. For a different completed result use a new key.
- For mock jobs use `{"action":"poll","key":"job-key"}`. Polling advances status. Use `retry` after failure or `cancel` while running. Mock attempts expire after ten minutes and stop after three tries. `settings.fail_first` exercises retry. Mock results are identifiers only. No provider is contacted.
- If a choice disappears, check grants, creator version, approval, the recording’s relevance to the saved profile, range length and campaign timing. Shorten the hook or select longer footage. No generation is dispatched on a miss.

## Offline verification

Use disposable databases. Backend tests truncate data. Browser tests need a fresh database ending in `_frontend_test`. Set `RENDER_BROWSER_EXECUTABLE` to the local Chrome executable and install development dependencies first.

```sh
export TEST_DATABASE_URL=postgresql+psycopg://localhost/adjacent_test
RUN_REAL_RENDER=1 python -m pytest -q
mkdir -p /tmp/ugc-stories
UGC_SHOWCASE=/tmp/ugc-stories python -m pytest -q tests/test_ugc_refinement.py
UGC_RENDER=1 UGC_SAMPLE=/tmp/opal.mp4 python -m pytest -q tests/test_silent_ugc.py
npm --prefix frontend test
npm --prefix frontend run build
export TEST_DATABASE_URL=postgresql+psycopg://localhost/adjacent_frontend_test
export PLAYWRIGHT_CHROMIUM_EXECUTABLE="$RENDER_BROWSER_EXECUTABLE"
export PYTHON="$(command -v python)"
cd frontend
UGC_BROWSER=1 UGC_BROWSER_AI=1 UGC_SHOTS=/tmp npx playwright test silent.spec.ts
```

The render test writes Opal and Stride Lab examples as `opal.mp4` and `fitness.mp4` in the selected directory. The browser test uses real PostgreSQL, FastAPI, the local gateway, Chrome and the render worker. Rebuild the illustrations from the frontend directory with `node scripts/ugc-fixtures.mjs`. No generated human quality, production credentials, actual posting or paid provider behavior is verified by these tests.


The showcase writes four seven-second videos and the saved plan metadata, including all local hook alternatives. It uses one generic illustrated phone reaction and original demo fixtures. Rebuild the additional recordings from the frontend directory with `node scripts/ugc-fixtures.mjs ../tests/fixtures/ugc budget travel strength`. The optional browser flag `UGC_BROWSER_AI` exercises the fixture provider only. Omit it to test the default disabled state. Use a fresh disposable database ending in `_frontend_test` per browser run. Run render-heavy suites sequentially on resource-constrained machines.
