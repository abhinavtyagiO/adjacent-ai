# Phase 2C · The Adjacent AI workspace

Use the local workspace to research a brand and make videos from a confirmed profile or a saved campaign. FastAPI runs these workflows and stores the records in PostgreSQL.

## Start the frontend

1. Start FastAPI, PostgreSQL, and the workers using the [backend quick start](../README.md#quick-start-with-docker-compose). Rebuild the API and workers if you ran an earlier version. Set `API_ACCESS_TOKEN` in the repository's `.env.local`.
2. Use Node.js 22.18 or 24. Copy `frontend/.env.example` to `frontend/.env.local` if you have not set it up. Use the same FastAPI token for `ADJACENT_API_TOKEN`, enable `ADJACENT_LOCAL_AUTH=true`, and choose a separate local passphrase of at least 12 characters. Generate a random secret with `openssl rand -hex 32` and set it as `ADJACENT_SESSION_SECRET`.
3. Install the frontend and shared renderer dependencies from the repository root.

```sh
npm --prefix frontend ci
npm --prefix video-renderer ci
npm --prefix frontend run dev
```

4. Open [the local sign-in page](http://127.0.0.1:3000/sign-in). Enter the **frontend passphrase**. Use the exact address in `ADJACENT_LOCAL_ORIGIN`. To use a different port, update the origin and pass the same port to Next.js.

Local sign-in gives access to the workspace configured on the server. To run brand research or generate videos, connect your account and select a model. The new engine uses eligible saved footage. For stock search in the media library or past workflow, set `PIXABAY_API_KEY` in the backend's `.env.local`. [ChatGPT provider setup](chatgpt-plan.md)

Set `CREATIVE_RECOMMENDATIONS_ENABLED=true` to start recommendations when a profile is first confirmed. Set `CREATIVE_RECOMMENDATIONS_AUTO_RENDER=true` to make playable drafts when the selected plan passes the private draft policy. For the ChatGPT-plan provider, set `CREATIVE_RECOMMENDATIONS_ACCOUNT_ID` and `CREATIVE_RECOMMENDATIONS_MODEL` or the configured marketing model in the backend. Restart the API and workers after changing these settings. Both automatic settings default to false. Manual generation works with the connected account and model selected for the workspace. [Creative engine setup and media permissions](media-aware-creative.md)

| Server-only setting | Purpose |
| --- | --- |
| `ADJACENT_API_URL` | FastAPI origin. Defaults to `http://127.0.0.1:8000`. |
| `ADJACENT_API_TOKEN` | Existing FastAPI bearer token. |
| `ADJACENT_LOCAL_AUTH` | Enables local sign-in when set to `true`. Defaults to disabled. |
| `ADJACENT_LOCAL_ORIGIN` | Exact loopback origin for local browser access. |
| `ADJACENT_LOCAL_PASSPHRASE` | Separate secret entered on the local sign-in page. |
| `ADJACENT_SESSION_SECRET` | Random signing secret of 32 bytes or more. |

A successful sign-in sets an eight-hour HttpOnly cookie. Sign-out clears the browser's cookie and query cache. The gateway checks the local session and allows specific FastAPI reads and writes. It checks the request origin on writes and keeps the FastAPI token on the server. Changing the passphrase, session secret, or token expires existing sessions.

## Make an ad

1. **Add a brand.** Choose **Add a brand** and enter the website. **Analyze my brand** registers the brand and starts the research job. You can refresh the progress page or find the last job on the brand page.
2. **Review the profile.** Check the product catalog, sources, claims, and audience. You can edit the brand summary, positioning, audiences, customer psychology, and voice. Use **Confirm profile** when you have reviewed it. The claims panel shows provisional claims and source references for review.
3. **Pick a starting point.** Open **Video recommendations** after confirmation or from an existing brand. Select **Generate recommendations** to use the saved profile. For a custom campaign, enter the objective, audience, platform and duration. Save the brief, then select **Generate videos**.
4. **Follow progress.** The run is saved when you leave or refresh. The workspace shows when it is finding footage, reviewing ideas or preparing a video. If the engine saves partial results or finds no fit, the run explains what you can review or change.
5. **Review and play.** Play private drafts and review their purpose and captions. If a plan needs review, check the copy and selected footage, then select **Approve plan** and **Render video**. Open **My videos** to play or download saved MP4s, including recommendations that have no campaign.
6. **Make another version.** Edit caption text or position, mute audio or choose a compatible saved clip when one is available. Copy, sound and footage changes require review of the new version. To change the direction of a campaign, edit the brief and start a new run. For a recommendation, select **Generate fresh recommendations**. Previous videos remain in the gallery while their media grants allow playback.

Opening a page only loads saved records and polls active jobs. Use **Past ideas** in a campaign to reopen legacy ideas and their studio. Historical VideoSpec v1 outputs remain in **My videos**.

The updated designs cover recommendations, campaign generation, progress, plan and video review, editing and gallery layouts, including mobile recommendations. [Figma creative engine screens](https://www.figma.com/design/p6G4fHiU9lD71OOTK1VyKG?node-id=15-176)

## Follow the code

- `frontend/src/app/` holds the Next.js routes and gateway. `frontend/src/lib/server/` checks sessions, origins, and allowed API routes.
- `frontend/src/styles/globals.css` and `frontend/src/components/` hold the shared colors, spacing, Inter typography, shadcn/ui controls, and navigation from the [Figma design](https://www.figma.com/design/p6G4fHiU9lD71OOTK1VyKG).
- `frontend/src/features/` groups each part of the workflow. React Hook Form and Zod handle form input. TanStack Query loads records, caches them, and polls jobs. Routes and query parameters keep the selected brand, job, and video setup through page refreshes.
- `frontend/src/features/video-studio/` uses Zustand for the local media and appearance choices. The preview uses Remotion Player with the same compositions as `video-renderer/`. FastAPI serves only the assets bound to the saved VideoSpec through the private gateway.
- `frontend/src/features/creatives/engine.tsx` loads recommendations and campaign runs. `engine-review.tsx` polls run and render status and sends approval, edit and render requests for a specific plan revision.
- `frontend/src/api/generated/` contains the Orval client and query hooks for `workspace-dashboard`, `workspace-workflow` and `workspace-creative-engine`. The browser gateway permits the customer view of a run. The operator API retains full evidence and inference diagnostics.
- `app/creative/engine/workspace.py` prepares the customer view, checks clip permissions and filters compatible replacements. The render worker makes and validates the MP4. The backend checks its media permissions every time a browser requests playback.

### Refresh the API client

From the repository root with the Python environment active, run:

```sh
PYTHONPATH=. python frontend/scripts/export_openapi.py
npm --prefix frontend run api:generate
```

Review the changes to `frontend/openapi.json` and the generated client together.

## Run the tests

Install FFmpeg and FFprobe. Start the test PostgreSQL service and create the separate frontend test database before starting Playwright.

```sh
docker compose --profile test up -d test-db
docker compose exec -T test-db createdb -U brand phase2c_frontend_test
npm --prefix frontend run typecheck
npm --prefix frontend run build
npm --prefix frontend test
npm --prefix frontend exec -- playwright install chromium
TEST_DATABASE_URL=postgresql+psycopg://brand:brand@localhost:5433/phase2c_frontend_test \
  npm --prefix frontend run test:e2e
```

Run the `createdb` command once. Playwright starts Next.js and FastAPI with test credentials and migrates the test database. The browser tests cover sign-in, automatic and manual recommendations, campaign generation, saved video playback, edits, a no-fit outcome and legacy video production. The website, model and Pixabay responses are fixtures. PostgreSQL, FastAPI, job processing, playback and Remotion rendering all run locally. [Backend media and renderer tests](phase2b.md#run-the-offline-checks)

## Production sign-in and ownership proposal

Production sign-in is deferred. The proposed approach uses an OpenID Connect provider chosen by the workspace owner. Next.js would manage the user's session. FastAPI would verify the user's identity and check workspace membership in PostgreSQL on protected requests.

Add workspace and membership tables and a workspace ID on each brand. Move existing records into a legacy workspace and scope website uniqueness to each workspace. Apply ownership checks to every descendant route, including extraction, campaigns, creative jobs, source snapshots, media assets, previews, renders, and downloads. Resolve workspace membership on the server. Bind background jobs and connected provider credentials to the workspace that created them. Add integration tests that prove separate workspaces cannot use each other's resources or jobs.

The local passphrase is a private development option. Public account creation, invitations, recovery, and workspace isolation depend on the approved production authentication design.
