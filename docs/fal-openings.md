# Generate one private opening from the editor

Use the [normal local setup](silent-ugc.md#try-it-locally) with a confirmed Opal profile. The API, CLI and render worker must share private storage, PostgreSQL and a stable `CREATIVE_WORKSPACE_ID`. Run `alembic upgrade head`. The existing 0018 generation ledger holds requests, attempts, costs, receipts and timing. No new tables are needed.

## Configure the backend

Copy the optional opening settings from `.env.example` into backend `.env.local`. Keep credentials out of frontend settings. Use a separate fal account budget as a second safeguard.

1. Set `FAL_KEY`. Check current [HappyWan pricing and model limits](https://fal.ai/models/alibaba/happy-wan/prime/reference-to-video/api) for the chosen tier. Set `UGC_OUTPUT_CENTS_PER_SECOND` and `UGC_INPUT_CENTS_PER_SECOND` to conservative positive rates in whole US cents, rounding up. Recheck rates after any setting change.
2. Keep both durations at 3, resolution 720p, aspect 9:16 and audio off. A five-second performance costs an estimated three output seconds plus five input seconds. The input range rounds up to whole seconds. A longer configured generation minimum increases output cost before approval.
3. Set `UGC_MAX_CENTS` to that estimate and `UGC_WORKSPACE_MAX_CENTS` to prior settled and held spend plus that estimate. Use concurrency 1 and attempts 1. Enable `UGC_LIVE_GENERATION_ENABLED=true` only for the supervised run. Start or restart these processes in separate shells.

```sh
uvicorn app.main:app --no-access-log
python -m app.video.worker
npm --prefix frontend run dev
```

The existing application worker handles ordinary onboarding and optional AI hooks. Keep hook inference disabled for this test.

## Register the cleared assets

Run each line separately through `python -m app.ugc.cli < command.json`. Substitute real absolute paths and written license references. Only grant provider transfer, identity replacement, preview and derivative use with explicit permission. Replace the portrait ID in the second command. Skip the first two commands for an existing eligible identity. For an existing identity with changed portraits, retain the same creator key and other metadata when updating its version.

```json
{"action":"asset","data":{"kind":"portrait","path":"/secure/Mia.png","source":"Original synthetic portrait","generation_authorized":true,"fal_authorized":true,"rights":{"license_reference":"PORTRAIT RELEASE","customer_preview":true,"transfer_frames":true,"analyze_visual":true}}}
{"action":"creator","key":"mia","state":"active","data":{"name":"Mia","description":"Synthetic creator","portraits":["PORTRAIT_UUID"],"appearance":{"hair":"dark, tied back with loose wisps","eyes":"dark"}}}
{"action":"asset","data":{"kind":"reference","path":"/secure/Silent-UGC.mp4","source":"Authorized performance","generation_authorized":true,"replacement_authorized":true,"fal_authorized":true,"rights":{"license_reference":"PERFORMANCE RELEASE","customer_preview":true,"transfer_frames":true,"analyze_visual":true},"moment":{"activity":"Reading then looking up","expression":"surprised","camera":"selfie drift","transition":"neutral to surprised to smiling","sequence":["reading gaze","blink","look to lens","eyebrows rise","closed-mouth smile and head tilt"]}}}
```

Confirm the observations against the source. For longer material set `moment.start_ms` and `moment.end_ms` around the entire useful transition (2–45 seconds). The adapter strips audio and metadata, prepares a 30 fps segment and sends only it and the portrait as inline data. Each prepared input is limited to 10 MB. The model prompt adapts the sequence to the requested length. No automatic highlight detection or additional language model is used. The original five-second experiment `01a28752-a693-73b1-b560-4909be0fc47c` is preserved in [the prompt fixture](../tests/fixtures/ugc/mia-prompt.txt).

## Run once

1. Upload the feature recording in profile review or later under **Add an application recording**. Supply the feature, visible action, problem and benefit. Verify that no private information appears.
2. Open Videos → Recommendations → **Use Silent UGC**. Expand **Choose a new opening**, select Mia and the performance, preview it and check the hook and three-second setting. Choose **Check reuse and cost**. Reuse compatible footage free or confirm the displayed estimate once.
3. Return to this brand after refresh to check progress. Review the private preview and approve only if the identity and movement are correct. This allows private drafts for this brand only. Rejected takes stay private.
4. Select the recording, set the opening to 3 seconds and total to 8. Choose the recording start and check the derived end. A fixed campaign keeps its saved total. Edit the hook and optional payoff text, then **Create private draft**. Preview the complete cut and download. Reopen **Edit scenes** to change the cut without paying again.
5. Turn live generation off after intake and restart both backend processes. Keep the accepted clip for reuse. No commercial release is granted.

## Recover without a second purchase

Use the operator CLI with `{"action":"list","kind":"job"}` then `{"action":"get","kind":"job","key":"JOB_KEY"}`. Keep its output private. The [queue adapter](https://docs.fal.ai/model-apis/model-endpoints/queue) uses direct HTTP so submission has no library retries. The render worker polls on its normal loop. Retry limits govern status and result recovery. Rate limits back off. Cancellation is a request and may still incur charges.

A lost submission receipt, failure or timeout keeps the reservation. Check the provider history first. For a verified matching request use `{"action":"reconcile","key":"JOB_KEY","ticket":"ORIGINAL_REQUEST_ID"}` to resume polling or download. Never guess a ticket. After billing is final use `{"action":"settle","key":"JOB_KEY","actual_cents":12,"evidence":"INVOICE_REFERENCE"}` with the actual amount. Zero releases a failed job for a new confirmation only after verified non-billing. The workspace ceiling is cumulative and relies on configured estimates until settlement.

Only trusted CLI operators may force a fresh benchmark. Use `{"action":"benchmark","key":"UNIQUE_EXPERIMENT","brand":"BRAND_UUID","creator":"mia","reference":"REFERENCE_UUID","seconds":3,"confirmed_cents":12}` with the actual quoted estimate. This reserves paid work. Never use it for the one-generation UI acceptance test.

[Bulk creator and reaction import](ugc-folder.md)
