# Generate a video from a saved brand or campaign

The media-aware engine uses a saved Brand Intelligence Profile (BIP) and searchable moment cards to propose a video. It can start from a brand opportunity or a distinctive visual beat. The evaluator checks whether the chosen footage, caption and brand payoff work together. It ranks valid ideas and makes a playable private draft when the profile, copy and footage support it.

## Local setup

1. Use one PostgreSQL database containing both the saved profiles and the asset, transcript, card and object catalogue records. Verify the database with the preflight below. If they live in different databases, restore a copy of the brand database into a new validation database, migrate it, and import the library metadata with its original IDs. Keep both source databases available as backups.
2. Run `alembic upgrade head` with the validation database configured as `DATABASE_URL`. Migration 0012 adds creative runs, call receipts, plans and selected media. VideoSpec v1 rows retain their campaign and concept owners. A v2 spec belongs to a plan revision. Downgrading 0012 requires an empty creative-run table.
3. Set `API_ACCESS_TOKEN` and configure the existing authorized model and account. The new routes use the trusted local workspace token. Only expose this setup in a trusted environment. A separately authenticated workspace boundary is required before offering it to unrelated customers.
4. Start the API, the existing `python -m app.worker` process and `python -m app.video.worker`. The API and renderer need the same private `MEDIA_STORAGE_PATH` for outputs. For library inputs on S3, run the renderer on the host or give its deployment access to the saved private object store and versioned originals. The default isolated Compose renderer network has no S3 egress. Install the renderer's locked Node dependencies, FFmpeg and a local Chrome or Chromium. Set `RENDER_BROWSER_EXECUTABLE`.

The renderer stages the exact saved original from the object catalogue and checks SHA-256. It reads only through the configured storage adapter. Final MP4s and thumbnails use the existing private output directory. Playback checks rights on each request and supports HTTP byte ranges.

For an isolated local renderer, an operator can stage approved originals using an authorized host process. Save each original under its full SHA-256 filename in a private directory. Mount that directory read-only in the renderer and set `CREATIVE_ENGINE_ORIGINAL_CACHE_PATH` to the mount path. The renderer checks the staged bytes against the pinned hash and applies the usual media permission checks. If a file is missing, it uses the configured storage adapter.

## Which media qualifies

An existing brand upload marked for campaign use may provide a muted private draft. A platform or research acquisition needs an explicit private draft grant and its written authorization reference. Record the reviewed private grant with the operator command below. Keep existing commercial grants independent. Use `private_audio` and `private_dialogue` only when the same authorization covers sound and dialogue. Research status alone provides no right to render.

Record a private test grant only after the rights holder or authorized operator has documented the permitted use. This command updates the named acquisitions in the configured database. Pass separate flags for audio and dialogue if both are covered by the authorization.

```sh
python -m evaluations.creative_engine private-draft-grant \
  --asset "$ASSET_ID" --authorization-ref "$PRIVATE_AUTHORIZATION_REF"
```

Commercial delivery requires a reviewed license reference and both `customer_preview` and `commercial_picture`. Original audio and dialogue have separate permissions and source evidence. The engine applies any expiry, territory, channel and workspace restrictions. It also checks permission to send evidence to the model. For a workspace-specific license, set `CREATIVE_WORKSPACE_ID` to its approved workspace identifier. A card with uncertain speech can still supply a muted visual beat. When the joint card may contain
withheld dialogue, the engine uses the independent frame observations. It gives the model
the observed opening and later action, expressions, framing, source times and uncertainties.
The model can build a creative reading from those changes. Saved dialogue-dependent
interpretations are in a separate section available only when the asset and analysis allow
transfer. A moment that needs dialogue still requires authorized audio and supporting words.
New drafts keep the original audio of the foreground clip or full-frame reaction by default
when the asset is permitted for both audio and dialogue. A saved transcript can provide trim
boundaries without sharing its text. If the boundaries are unavailable, the original track can be
used only with the full clip. New private runs require original sound for reaction shots.
The engine skips clips without permission or a usable audio trim. An eligible background-only
treatment can still be generated when no audible reaction fits. The editor can mute an existing
draft as an explicit edit.

Use the following operator command when private sound reuse has been authorized for shared
foreground clips that already have private picture permission.

```sh
python -m evaluations.creative_engine private-foreground-sound \
  --authorization-ref "$PRIVATE_SOUND_AUTHORIZATION_REF"
```

This writes the authorization and preserves earlier muted drafts. Commercial sound and dialogue
permissions are separate.

The planner gets a few exact lines to choose from. The backend uses the full saved speech
boundaries to reject a trim that cuts a line, even when that line was omitted from the prompt.

A background can come from eligible brand media, saved analysis, or imported stock. Set `details.composition_role` to `KEYED_FOREGROUND` for a confirmed green-screen clip to keep it out of background selection. If a private draft lacks a background, the worker uses the existing Pixabay integration. It tries a still first when keyed footage is available and video first otherwise. It can try the other media type if the first search returns no suitable result. It saves at most one licensed background for that brand. Set `PIXABAY_API_KEY` on the worker. The planner and evaluator check whether the scene serves the story. The renderer checks the matte, removes spill and keeps the exact foreground interval. An explicitly tagged `background music` video can supply licensed background audio. Mark an instrumental source `instrumental` when it contains no dialogue.

## Trigger and review a run

Use a local bearer token from your trusted environment. The examples expect `ADJACENT_TOKEN` to already contain it.

### Onboarding recommendations

Confirming a profile queues a recommendation run for the current revision if one does not already exist. The ChatGPT-plan provider uses the account and model saved by extraction. Set `CREATIVE_RECOMMENDATIONS_ACCOUNT_ID` and `CREATIVE_RECOMMENDATIONS_MODEL` to override them, or set `CREATIVE_RECOMMENDATIONS_ENABLED=false` to turn off automatic queueing. Automatic private rendering is on by default. Set `CREATIVE_RECOMMENDATIONS_AUTO_RENDER=false` to pause rendering after confirmation. The worker uses the saved research and catalogue. Listing runs makes no inference requests.

Explicitly request recommendations for a profile that is already confirmed.

```sh
curl -fsS -X POST "$ADJACENT_API/v1/brands/$BRAND_ID/recommendation-runs" \
  -H "Authorization: Bearer $ADJACENT_TOKEN" -H 'Content-Type: application/json' \
  -d '{"expected_revision":6,"request_key":"opal-private-01","inference_requests":2,"auto_render":true}'
```

Substitute the profile's current revision. Optional `region` and `channel` set the intended use. A request with `duration_seconds` fixes the duration, as does a campaign brief. Otherwise, recommendations use the saved marketing default or the workspace's 15-second preference as guidance. The planner can choose a duration from 3 seconds up to the workspace's maximum. A short reaction can land its payoff in 3 or 4 seconds. The planner can also use a longer treatment if each beat earns its time. You can list both automatic and explicit runs at `GET /v1/brands/{id}/recommendation-runs`.

### Campaign video

Create the brief through the existing campaign endpoint. Put region, channel, audience, selected offering and duration in that brief. Submit a run with the current brief revision.

```sh
curl -fsS -X POST "$ADJACENT_API/v1/campaigns/$CAMPAIGN_ID/creative-runs" \
  -H "Authorization: Bearer $ADJACENT_TOKEN" -H 'Content-Type: application/json' \
  -d '{"expected_revision":1,"request_key":"aspen-private-01","inference_requests":2,"auto_render":true}'
```

Repeat a request key with the same body to return the same run. A different body with that key returns HTTP 409. Set `parent_run_id` and use a fresh key to generate another direction. Set `inference_requests: 0` to queue a no-cost research and retrieval check. Use `intended_use: "COMMERCIAL"` only with the appropriate asset grants. Commercial runs require an explicit review before rendering.

### What happens when a concept fails

The planner tries up to three distinct treatments in one response. A valid treatment can move on even if another draft is rejected. The worker corrects a format label when the saved layer roles identify one format. It then checks the full plan again. The worker keeps the original model response and records any changes and rejections.

The planner can start with a brand opportunity or work backward from a visible reaction to a
recognizable audience situation. The catalogue uses both relevance and variety, and keeps a
mix of both routes when trimming context. It puts a compact summary for each option ahead of
expanded observations, and reserves some context for those observations. The evaluator gets
the details for the selected moments. The evaluator can accept a reaction, contrast or metaphor
when the footage contributes to the hook or punchline.

The planner sees which evidence can support a brand-wide or a specific offering claim. Audience hypotheses and customer opinions can shape the story. They cannot prove product facts. A campaign keeps its saved scope and other hard requirements. The evaluator checks the opening second, hook and footage together, pacing, story and payoff. The timeline validator checks caption reading time, rejects excess time on still frames and rejects padding after the payoff.

| Result | What it means |
| --- | --- |
| `NO_CREATIVE_FIT` | The planner explained the lack of a treatment, or the evaluator rejected the viable ideas. Try a different direction. |
| `PLAN_VALIDATION_FAILED` | The model returned plans but none passed the technical and evidence checks. Review the saved reasons or try a different direction. |
| `MODEL_OUTPUT_INVALID` | The creative service returned a response the worker could not parse. Use a fresh request. |
| `NO_ELIGIBLE_MEDIA` / `BACKGROUND_REQUIRED` | The run needs permitted footage or a background for its green-screen footage. Check the media library. |
| `MEDIA_UNAVAILABLE` | The stock service or a selected source could not be accessed. Check the media and try again. |
| `RENDER_PREPARATION_FAILED` | A concept passed review and its render could not be queued. The reviewed plan is still available. |

The workspace also recognizes older saved runs whose only concepts failed validation. The operator endpoint keeps their original outcome and diagnostics.

### Model call budget

| Request | Behavior |
| --- | --- |
| 0 | Read saved research and media. No stock downloads or model calls. |
| 1 | Plan only. Valid ideas stay saved for inspection without rendering. |
| 2 (default) | One planner call and one evaluator call if any ideas pass validation. Automatic confirmation and the standard frontend stay within this limit. |
| 3 (explicit recovery) | Set `CREATIVE_ENGINE_INFERENCE_REQUESTS=3` on the server and send `inference_requests: 3`. If no initial draft validates, the worker may try a fresh direction while leaving room for separate evaluation. |
| 3 (private refinement comparison) | Also send `third_call: "REFINEMENT"`. The worker first saves the same plan and evaluation for both test arms, then may refine one validated plan and assess the revision within the third call. |

A recovery call gets the rejected treatments, including exact caption timing deficits, and can
prioritize previously unoffered eligible moments from a small saved reserve. It has the same
permission checks and must leave enough budget for evaluation. An interrupted call is never
retried automatically. Creative weaknesses affect the ranking. A lower-ranked option can still render privately if
the exact copy, timing and media are eligible. If a draft contains unsupported factual copy,
the engine tries another eligible idea or a short claim-free version returned by the evaluator.
The worker checks that version against the same timing, evidence and brief rules.

### Read, edit and render

| Endpoint | Result |
| --- | --- |
| `GET /v1/creative-runs/{id}` | Saved candidates, revision and decision history, coverage counts, model usage and render links. |
| `GET /v1/creative-runs/{id}/workspace` | Customer-facing progress, reviewable captions, compatible media options and authorized playback. |
| `GET /v1/campaigns/{id}/creative-runs` | Saved runs for a campaign, including older brief revisions. |
| `GET /v1/brands/{id}/renders` | v1 and v2 video history, including recommendations without a campaign. Optionally filter by `render_id`. |
| `POST /v1/creative-plans/{id}/revisions/{n}/approve` | Send `{"acknowledge_claim_review":true}` after checking the final copy and selection. Approval covers that revision and its recorded use. |
| `POST /v1/creative-plans/{id}/revisions/{n}/renders` | Send `{"request_key":"render-01"}` to compile the exact saved revision without inference. The server records a separate private policy decision for eligible evaluated drafts. |
| `PATCH /v1/creative-plans/{id}/revisions/{n}/feedback` | Save or discard a playable recommendation. Send `{"status":"SAVED"}` or `{"status":"DISCARDED","reason":"Try a different joke"}`. |
| `POST /v1/creative-plans/{id}/revisions` | Send the `expected_revision` and `caption_y`, `caption_edits`, `replace_media` or `mute_audio`. Caption edits take `beat_index` and `text`. Media replacements map a role to an alias in that run's frozen catalogue. |
| `GET /v1/renders/{id}` | Render status, compiled timeline and output links. The private video endpoint handles playback and download. |

A layout edit keeps the approved text and bindings. Changing copy or footage needs review of the updated revision. Queued approval and rendering check the brand and brief revisions. Earlier artifacts can still be reviewed while their original grants remain valid. Failed renders can use a new render request key after the cause is fixed. An interrupted model request with an unknown result is recorded and cannot be retried automatically.

The workspace starts private drafts. The separate commercial submission contract remains available to authorized operators. The frontend edits v2 plans and plays saved renders. The interactive legacy studio remains available for v1 videos.

Generated recommendations play first. A customer can save a video, discard it with an optional
reason, or request another using the same brand profile. Discarding hides the revision from the
video gallery and preserves it in run history. Regeneration links the new run to the previous one.
It leaves the original feedback and video in history.

Brand confirmation accepts positioning as creative context. Saved provenance and exact website
matches are recorded separately from related excerpts and from customer-confirmed messaging.
Related excerpts can inform creative direction. Factual claims still need evidence for the exact
brand or offering. Unsupported copy, invalid specs, and missing media rights block rendering.

The private policy records the exact revision and reason separately from the evaluator's scores.
Commercial use still requires approval before rendering. Customer edits can use the existing
explicit review path when they introduce new, unevaluated copy.

## Configurable limits

| Setting | Default |
| --- | --- |
| `CREATIVE_ENGINE_MAX_MOMENTS`, `CREATIVE_ENGINE_RELEVANT_MOMENTS`, `CREATIVE_ENGINE_DIVERSE_MOMENTS`, `CREATIVE_ENGINE_MOMENTS_PER_CLIP` | 24 initial candidates, 16 relevant and 8 varied, normally at most 2 per clip. An authorized replan can use up to 8 separately reserved candidates under the same per-clip limit. |
| `CREATIVE_ENGINE_MAX_BACKGROUNDS`, `CREATIVE_ENGINE_MAX_PLANS` | 8 backgrounds and up to 3 plans. |
| `CREATIVE_ENGINE_CATALOGUE_CHARS`, `CREATIVE_ENGINE_RESEARCH_CHARS` | 12,000 and 9,000 characters. Counts cover omitted results. |
| `CREATIVE_ENGINE_PLANNER_INPUT_TOKENS`, `CREATIVE_ENGINE_EVALUATOR_INPUT_TOKENS` | Estimated caps of 12,000 and 10,000 tokens including instructions and schema. |
| `CREATIVE_ENGINE_PLANNER_OUTPUT_TOKENS`, `CREATIVE_ENGINE_EVALUATOR_OUTPUT_TOKENS`, `CREATIVE_ENGINE_TOTAL_TOKENS` | 3,000, 2,000 and 27,000 estimated total. The existing provider limit can reduce this. |
| `CREATIVE_ENGINE_INFERENCE_REQUESTS`, `CREATIVE_ENGINE_PLANNER_TIMEOUT_SECONDS`, `CREATIVE_ENGINE_EVALUATOR_TIMEOUT_SECONDS` | 2 requests by default, with 120 seconds for each planner attempt and 90 seconds for evaluation. |
| `CREATIVE_ENGINE_AUTO_RENDER_LIMIT`, `CREATIVE_ENGINE_MAX_DURATION_SECONDS`, `CREATIVE_ENGINE_MAX_STAGED_BYTES` | 1 automatic draft per run, up to 60 seconds, and up to 192 MiB of originals. Existing render and media process timeouts apply. |

## Validate with saved data

Run the preflight before enabling any inference. Use the existing Opal brand ID and the existing or newly created Aspen campaign brief. For a product-specific check, use a Minimalist offering and its exact saved key.

```sh
python -m evaluations.creative_engine preflight --brand "$OPAL_ID"
python -m evaluations.creative_engine preflight --campaign "$ASPEN_CAMPAIGN_ID"
python -m evaluations.creative_engine preflight --campaign "$OFFERING_CAMPAIGN_ID"
```

The preflight transaction is rolled back. It can inspect the saved Opal draft as a proposed confirmation and reports the original profile status. Try a brief whose required usage and region genuinely leave no media as the fourth case. That case should return `NO_ELIGIBLE_MEDIA` before any model request. If footage is eligible but none fits the actual story, expect `NO_CREATIVE_FIT` after planning or review.

The saved Opal run `cbddf2e1-54ab-4074-a1a1-2fb5e3a97960` is covered by an offline fixture. It had an eligible Pixabay still and green-screen footage. Its single draft paired layers for one format with the label for another. It cited a brand benefit as proof for a specific offering and held a still more than 12 seconds after the reaction. The tests confirm the format label can be repaired while the evidence and timing issues still block the saved draft.

Replay saved runs in read-only mode to check the original model output against the current
validator and preview the new context. This uses PostgreSQL records and sends no model requests.

```sh
PGOPTIONS='-c default_transaction_read_only=on' \
  python -m evaluations.creative_engine replay 34ca96f0-9e4b-4dda-a077-1edb7394911e
PGOPTIONS='-c default_transaction_read_only=on' \
  python -m evaluations.creative_engine replay 5a8e1786-34df-47bb-b9b2-43c5146b1aab
```

### Run a controlled Opal comparison after authorization

Use the confirmed Opal revision, the configured account and model, and the saved footage. Confirm
the originals are available to the renderer and that an eligible background already exists.
Set the server request limit to three and allow enough total tokens for the three stages. With
the default stage limits, `CREATIVE_ENGINE_TOTAL_TOKENS=42000` leaves room for the authorized check.

Submit **one run**. Both arms use the same first response and baseline evaluation to control for
model variation. Test A ends at that evaluation. Test B also receives a critical review and,
if the model finds a better treatment, a revised plan with a final quality decision.

```sh
curl -fsS -X POST "$ADJACENT_API/v1/brands/$OPAL_ID/recommendation-runs" \
  -H "Authorization: Bearer $ADJACENT_TOKEN" -H 'Content-Type: application/json' \
  -d '{"expected_revision":5,"request_key":"opal-paired-refinement-01",
       "inference_requests":3,"third_call":"REFINEMENT","auto_render":true}'
```

Substitute the saved revision if it changed and use an unused comparison request key. Leave
duration flexible for this onboarding test. A candidate has to pass the backend's factual, media,
and timeline checks before refinement can run. If none passes, the comparison records
`INCONCLUSIVE_NO_VALID_BASELINE` and spends no call on a new direction. The comparison needs all
six quality scores on each initial assessment and on the revision. The worker saves the initial
evaluation, then picks the highest-scoring eligible baseline. It gives extra weight to the opening,
caption and footage fit, and payoff. It prefers a plan that can render privately when available.

The third call reviews its own revision. The backend validates the result and requires a
viewer-facing change with a net quality gain. A one-point tradeoff is acceptable when it adds no
new creative weakness or loss of copy grounding. If the optional call or revision save fails,
the original evaluation and eligible baseline render remain available. One pair measures this
brief, model and run.

Use the returned run ID to poll `GET /v1/creative-runs/{id}`. If applicable, wait for the render
jobs to finish. The same private rendering policy applies to both arms. The baseline uses the
normal automatic render allowance and an eligible revision can add one private render.
Either arm can have no video if it falls short or requires further review.

```sh
python -m evaluations.creative_engine export "$RUN_ID" ".local/creative-validation/$RUN_ID"
```

The private export contains the exact planner, evaluator and refinement inputs and prompts,
original and revised hooks and captions, selected media, validation flags, assessments, timings
and token receipts. It labels renders by comparison arm and includes authorized MP4s when available. Permission changes may
block export. Watch available videos at normal speed and judge whether the opening, caption and
footage make the brand connection memorable.

## Implementation map

- `app/creative/engine/service.py` freezes research and handles submits, approvals and revision edits. It reuses the existing research builder and caches exact research snapshots.
- `app/creative/engine/retrieval.py` scopes the indexed moment search, checks acquisition rights and assembles the short list. The compact local rank uses action, expression, creative use, audience signals and unsuitable contexts.
- `app/creative/engine/worker.py` claims PostgreSQL jobs, uses the configured provider for planning and evaluation, and saves one receipt per stage. A restart reuses completed receipts. The evaluator judges the final copy with the selected moments and can reject every option.
- `app/video/layered.py` converts source and output intervals into frames, pins sources and performs rights checks. `layered_render.py` stages originals, composes the visual layers and aligns permitted audio tracks with FFmpeg. Remotion draws independent text tracks and encodes the validated artifact through the existing render worker.


## Backlog

- Improve the detail of visual interpretations when existing saved observations are too sparse.
- Add semantic retrieval and improve background discovery when the current catalogue misses a
  useful choice.
- Use saved and discarded recommendations to personalize future ranking after enough feedback
  has been collected.

## Silent creator footage

[Import creators, review footage and trace Silent UGC renders](silent-ugc.md).

### Silent UGC planning and hook lineage

The media catalogue checks the current creator version, approval, grants, workspace, brand, original and analysis. A preview and a technically usable interval are required for editor selection. A generic reaction can stand alone. A recording needs evidence of product fit from the profile or campaign. A clearly contradictory activity or unrelated demonstration can be declined. The planner never writes brand context onto shared assets.

The planner reads the pinned moment card, existing opportunity terms and operator labels. English concept groups relate distraction to focus, exercise to recovery, purchases to budgeting and fares to travel. An expression supplies preferred angles such as surprise for a discovery or annoyance for a familiar frustration. A visible device supports a reveal across categories. Additional preferences cover action, story role, intended audience, setting, product payoff, usable time, quality and past use. A different setting reduces fit without excluding the clip. Explicit eligible selections take priority. The saved revision includes the score components and the available opening window. These numbers describe suitability only. The current rules cannot recognize every niche, verify an annotation from pixels or judge humor reliably.

The library ranks patterns by audience, format, platform, topic, expression and action. Local writing uses situations and reviewed structures. For example, a focus session can open with “POV: The reading gets hard. Your thumb opens Instagram.” A compatible recording shows the blocking control. The limited English situation library can repeat across similar products. Editors can add new structures through the operator CLI.

On explicit consent the existing worker runs one HOOKS stage with up to seven candidates and at most 850 output tokens within the configured budget. It uses the same provider binding, strict structured response, lease, timeout, reservation and receipt recovery as generation. The extra request is optional because assembling imported footage has no other model stage. The planner filters unknown patterns, duplicate angles, repeated phrasing, disallowed terms, claim and testimonial cues, unrelated topics and lines exceeding the caption reading window. The editor makes the final decision. Heuristics cannot guarantee claim safety. The normal creative planner still receives pattern suggestions inside its existing request.

### Observations and recommendation limits

| Information | Existing record |
| --- | --- |
| Workspace, brand and revision, campaign, brief, platform | Creative run and frozen inputs |
| Objective, audience, format, angle, final copy, pattern, method, variation and group | Plan revision, candidate key and variation group. Model suggestions link to their hook run and receipt. Caption edits retain the prior revision. |
| Identity version, activity, footage and demo | Plan media selection with acquisition, moment version and generation job |
| Publication ID and timestamp | Reel publication media_id and published_at via render and versioned video spec |
| Observation time and engagement | UGC observation at the exact plan revision with source, optional published_id and numeric metrics. Examples include views, reach, impressions, watch_seconds, completion_rate, likes, comments, shares, saves and clicks. |
| Credited installs and conversions | Separate attributed observation with attribution_method and metrics |

No schema change beyond 0018 is required. Use fractional completion rates and cumulative views. Within the latest 500 observed samples for the workspace and brand, only Silent UGC for the same objective and platform contributes. Keep the latest valid snapshot per published ID, falling back to plan and revision when unavailable. Custom copy, invalid rates and attributed conversions do not train a hook category. Weight each publication by up to 100 views, using one for missing views. Center rates on 0.5, divide the weighted sum of deviations by total weight plus 100 and multiply by the publication count divided by four, capped at one. This neutral prior is a ranking convention. Missing history contributes zero. A single publication contributes at most 0.0625 and aggregate influence stays within half a relevance point. Raw observations remain intact.

Backlog work includes recency weighting, finer contextual performance ranking by audience and placement, exploration versus exploitation, conversion optimization with validated attribution, automated creative experiments, and organic winner identification with paid promotion recommendations. There is no historical platform sync or automated promotion in this release.
