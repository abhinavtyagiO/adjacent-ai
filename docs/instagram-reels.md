# Publish and schedule Instagram Reels

Open a ready commercial render in **My videos** and choose **Post Reel**. The composer previews the exact output, lets you edit the caption and hashtags, and asks you to confirm the destination and timing. **Videos → Scheduled** shows queued Reels and offers rescheduling and cancellation until dispatch starts. Both campaign videos and standalone recommendations use this flow.

Choose **Generate for commercial use** on a campaign or standalone recommendation when you need a new publishable version. Approve the exact creative plan and render it. A private draft is still available for review. It needs a separately approved commercial render with verifiable media rights before posting. Older renders with incomplete provenance stay in the video library.

## Enable the test workspace

1. Apply Alembic migration `0015` and keep the workspace ID, brand allowlist, encryption key and OAuth redirect used by Connected Accounts.
2. Confirm `instagram_basic` and `instagram_content_publish` in the Instagram-compatible Unified Login configuration. Confirm the test account is professional, has a role on the app and is assigned to the selected portfolio. Use **Reconnect** in [Connected Accounts](instagram-accounts.md) if the existing grant lacks the publishing scope. Reconnect verifies the original account ID before replacing the credential. White-listing the tester and enabling a scope in the dashboard are separate from the tester granting it. An Instagram-only Unified Login flow needs neither a Facebook Page nor an advertising account. External customers require the appropriate reviewed access.
3. On the API, render worker and Reel worker, set `INSTAGRAM_PUBLISHING_ENABLED=true`. Configure `MEDIA_S3_BUCKET`, `MEDIA_S3_REGION` and `MEDIA_S3_BUCKET_OWNER`. The render worker must see the same private render storage and the Reel worker needs read access to it. Previously rendered files remain available for private playback. Render a new commercial export for publication.
4. Keep S3 Block Public Access enabled. Allow the worker to put and sign reads of only the dedicated `reel-delivery/` copies in the configured private bucket. A versioned bucket also needs permission to read the version named in the signed URL. Ensure S3's lifecycle expires current and noncurrent objects under this prefix. Use an AWS role or the existing credential chain. The signed GET lasts 30 minutes. Do not record its URL, access tokens or credentials in logs.
5. Run `python -m app.social.reel_worker` alongside the existing services. With Compose, run `docker compose --profile publishing up -d --build api reel-worker production-worker` along with the existing workspace services. Enable the flag before starting the worker.

## Behavior and recovery

Migration `0015` adds one table. Each publication stores the render and creative revisions, SHA-256 of the finished bytes, target and approval. Schedule edits record who authorized the new instant. The worker prepares the file at or after that instant. It checks rights, token scopes, account assignment and publishing quota again before sending the publication request. If it cannot dispatch within 15 minutes, schedule another time. Suggested times are convenience presets.

The source must be a commercial revision with current approval and verifiable rights for its visual and audio tracks. This slice accepts compatible vertical H.264 MP4 exports of 3–60 seconds. Commercial renders are packaged before they appear in the composer. The final file uses fast-start MP4 without edit lists, H.264 video and optional AAC audio. The worker hashes it again before making the temporary copy. The approval checkbox records the operator's review of the claims and disclosure obligations. Choose the AI disclosure when it applies. Use Instagram directly for a post that needs a paid partnership label.

The worker uses Meta's [content publishing flow](https://developers.facebook.com/documentation/instagram-platform/content-publishing) and [Reel media requirements](https://developers.facebook.com/documentation/instagram-platform/instagram-graph-api/reference/ig-user/media). Meta fetches the presigned GET URL. Resumable upload via `rupload.facebook.com` is supported by this login family and can be evaluated if Meta cannot fetch the signed object reliably. The worker uses [the quota returned for this account](https://developers.facebook.com/documentation/instagram-platform/instagram-graph-api/reference/ig-user/content_publishing_limit) instead of assuming a fixed limit. Containers expire after 24 hours. It checks their status about once a minute and stops the initial processing check after five polls.

The worker commits a dispatch record before sending `media_publish`. If the response is lost, a restarted worker checks the same container and never sends the publish request again. A confirmed publication without a recovered media ID still appears as Published. If the outcome is unclear, the publication is held for manual review on Instagram. Stopping at an uncertain result can leave a publication that never went out. It prevents a second Reel when Meta received the first request. Permalink retrieval runs separately. A missing link cannot trigger another post.

## Live verification

The existing test grant has `instagram_content_publish` in its recorded scopes. Complete these checks with the operator before enabling broader use.

| Check | Test | Evidence |
| --- | --- | --- |
| A · Post now | Select a commercially approved original render and confirm **Post now** after the operator explicitly approves the exact render, caption and handle. | One published Reel, saved media ID, matching Instagram permalink and visible outcome in Adjacent AI. |
| B · Schedule | Use a different approved render. Confirm the caption, handle, local time and IANA timezone. Use a near-future slot and restart the Reel worker before it becomes due. | The Reel stays queued before its selected instant, then publishes automatically once. The scheduled view and Instagram agree. |

During preflight, verify the delivery bucket, actual scope and publishing-limit endpoint on the live grant. Use figures or footage the operator owns or has explicitly licensed for organic posting. Keep private-reference clips out of the test. A separate disposable unpublished slot can verify cancellation and rescheduling without posting. Record only approved inputs and redacted results. No live publication has been attempted for Slice 2.

[Figma composer, agenda and published state](https://www.figma.com/design/p6G4fHiU9lD71OOTK1VyKG/Adjacent-AI?node-id=37-298)
