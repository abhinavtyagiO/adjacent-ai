# Connect Instagram to a brand

Open a brand’s **Settings → Connected accounts**. Choose **Connect Instagram**, complete Meta’s login and select the account to link. The workspace reads the profile and up to six recent posts when you connect or click **Refresh**. You can generate private videos without linking an account. Instagram linking requires neither a Page nor an ad account.

This is an internal, single-operator integration for the existing local workspace. Account linking does not create ads, spend money or import video files. See [Publish and schedule Instagram Reels](instagram-reels.md) for the separate organic publishing workflow. The [Figma screens](https://www.figma.com/design/p6G4fHiU9lD71OOTK1VyKG/Adjacent-AI?node-id=28-237) show the three Settings states.

## Before the first live check

The developer app, portfolio ownership and Instagram test account already exist. These are manual checks for the app administrator. Do not post a token, code, secret or login URL in an issue or screenshot.

1. Open [Adjacent AI in Meta for Developers](https://developers.facebook.com/apps/1550380160475756/dashboard). Keep the app unpublished for role testing. Verify the correct portfolio owns it and the person testing has an app role and access to the Instagram asset.
2. Confirm that the test Instagram account is a **Business** or **Creator** account. Use a dedicated test asset. Check portfolio assignment and any ownership transfer warnings before adding it. Add the tester role for that account and accept the invitation in Instagram under **Website permissions → Apps and websites → Tester Invites**. An existing post helps verify retrieval. An account with no posts should show an empty state.
3. Open **Use cases → Manage messaging & content on Instagram → Customize → API setup with Unified login**. Check Facebook Login for Business is available. Create or select the compatible system-user configuration and copy its numeric configuration ID. Require Instagram account selection. Make ad account selection optional or omit it. Do not require a Page. Record the token expiration setting.
4. Enable Standard Access for `instagram_basic` and any mandatory login dependencies. The default Unified configuration also marks `instagram_manage_messages` required. Use the narrowest configuration Meta permits. This slice does not call messaging endpoints. Omit optional comment, publish and insights access where possible. For an independent optional ad discovery test, authorize `ads_read` or an existing `ads_management` grant and share a test ad account. Missing or declined ads access is expected in the first test.
5. Arrange an HTTPS address you control that forwards **only** `GET /v1/integrations/meta/oauth/callback` to the API at `http://127.0.0.1:8000`, preserving its query and 303 response. Disable query string, request header, response Location and body logging on that path. Do not expose the whole local app, API, database or debugging console. The browser must run on the workspace machine.
6. Register the exact public URL, for example `https://auth.example.com/v1/integrations/meta/oauth/callback`, as the Unified Login redirect and in **Facebook Login for Business → Settings → Valid OAuth Redirect URIs** as applicable. Replace the example host with the real domain. Check app domains, HTTPS, strict URI matching and Web OAuth. No trailing slash. The local `/meta-return` page is internal and is never the registered Meta redirect.
7. Verify any remaining setup prompts, including HTTPS webhook verification if required by the dashboard. This slice uses request-time reads and has no webhook, deletion or deauthorization endpoint. Never point those fields at the OAuth callback. Business Verification, external-customer setup, App Review, production policies, user-level tenancy and lifecycle callbacks remain production gates. Page and advertising account setup can wait for paid testing.

See Meta’s [Unified Login guide](https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-unified-login/get-started), [permissions](https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-unified-login/permissions), [authentication](https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-unified-login/authentication) and [eligibility guide](https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-unified-login/eligibility-and-troubleshooting).

## Configure the local workspace

Use the [frontend setup](phase2c.md) and a single existing brand. The ID is the UUID after `/workspace/` in the brand URL. Use the existing workspace UUID if available or generate a stable UUID with `python -c "import uuid; print(uuid.uuid4())"`. Leave `CREATIVE_WORKSPACE_ID` unchanged. The social workspace key is independent so enabling Instagram will not invalidate earlier drafts.

Put the following in the repository root’s ignored `.env.local`. Replace all bracketed examples. Use independent secrets generated locally with `openssl rand -hex 32` for the gateway and `openssl rand -base64 32` for encryption. Keep the encryption key stable and backed up separately from PostgreSQL. Do not reuse the app secret, session signing key or API token.

```dotenv
API_ACCESS_TOKEN=<existing-strong-backend-token>
SOCIAL_WORKSPACE_ID=<stable-workspace-uuid>
SOCIAL_BRAND_IDS=["<brand-uuid>"]
SOCIAL_GATEWAY_SECRET=<random-64-hex-characters>
SOCIAL_ENCRYPTION_KEY=<base64-of-32-random-bytes>
SOCIAL_WORKSPACE_ORIGIN=http://127.0.0.1:3000
META_APP_ID=1550380160475756
META_LOGIN_CONFIG_ID=<numeric-config-id>
META_APP_SECRET=<meta-app-secret>
META_REDIRECT_URI=https://auth.example.com/v1/integrations/meta/oauth/callback
META_GRAPH_VERSION=v27.0
```

In `frontend/.env.local` keep the existing local login configuration and add the matching gateway secret. The frontend server never needs Meta’s app secret or the encryption key.

```dotenv
ADJACENT_API_URL=http://127.0.0.1:8000
ADJACENT_API_TOKEN=<same-as-API_ACCESS_TOKEN>
ADJACENT_LOCAL_AUTH=true
ADJACENT_LOCAL_ORIGIN=http://127.0.0.1:3000
ADJACENT_LOCAL_PASSPHRASE=<separate-passphrase-at-least-12-characters>
ADJACENT_SESSION_SECRET=<independent-random-secret-at-least-32-bytes>
SOCIAL_GATEWAY_SECRET=<same-as-backend-gateway-secret>
```

Do not mix localhost and 127.0.0.1. Both origins must match exactly. Add further allowed brand UUIDs to the JSON array only when this operator is allowed to manage them. An empty array disables social access. Keep the workspace ID fixed across restarts.

From the repository root, run `docker compose up --build -d api worker`. Compose runs Alembic before the services start. In a direct Python deployment run `alembic upgrade head`, start FastAPI with `uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log` and run `python -m app.worker`. From `frontend` run `npm ci` then `npm run dev` using Node 24. Restart both servers and the worker after changing configuration.

## Live verification results

On December 12–13, 2026, the operator completed Meta Unified Login with an Instagram professional test account in the isolated workspace on port 3017. The consent flow returned to Adjacent AI, discovered the account and showed its profile and recent posts after the operator selected it. The test used no Facebook Page or ad account.

A fresh backend process recovered the same connected row from PostgreSQL. The backend running in the operator’s terminal used the stored grant for a live refresh. The refresh advanced the stored version and sync timestamp. The fresh process in the managed session could read the connection and hit the refresh route, but it could not reach Graph from that network. The operator also confirmed the connection persisted across a backend restart.

The automated suite covers reconnect and disconnect. Verify these actions with live Meta after changing the workspace origin. Perform the live disconnect on a disposable binding so it does not remove the working connection.

## Live verification checklist

Record the date, Graph version, account type, granted scope names, result and redacted error code for each check.

- [ ] Open the selected brand in the signed-in loopback workspace. Check that other brands still generate content normally.
- [ ] Cancel login first. Return to Settings and confirm nothing was bound. Retry using the same browser. Select the intended professional account and skip ads. Confirm the dialog returns the original state, and the callback takes you to account selection without exposing a token.
- [ ] Choose the test handle. Match the username, name and latest available captions, dates and links against Instagram. Confirm **Refresh** works. If the account has no posts, repeat with an authorized populated account before claiming post retrieval was live-tested.
- [ ] Inspect only metadata with the query below. Restart the API, worker and frontend, sign in again if needed, then refresh. A successful refresh proves the durable grant can still be decrypted and used.
- [ ] Check another brand. It must not show this binding. A brand outside the allowlist cannot manage social accounts. The local operator can manage every explicitly allowed brand.
- [ ] Reconnect the same account. Cancel once and verify the old connection survives. A different account cannot replace it. Confirm the successful reconnect produces a single row. With an optional ad grant, check the account names and status. Do not create ads.
- [ ] Disconnect and confirm removal from the UI and database after reload. Disconnect deletes this brand’s local credential and cached posts. It preserves the remote integration because a Meta grant may cover other brands. For full provider revocation use Meta’s business integration settings after checking shared impact. Test loss of access on a dedicated grant by refreshing after removal.

```sql
SELECT brand_id, provider, status, version, synced_at, expires_at,
       octet_length(credential) AS encrypted_bytes
FROM social_connections;
```

## How the flow works

The Next.js gateway checks the signed local cookie, host and write origin. It signs the request method, path, time and session hash for FastAPI. FastAPI requires its bearer credential, a fresh assertion, a configured workspace and an allowlisted brand. It scopes each operation by workspace, brand and local resource ID. This grants one local operator access to the configured brands. It does not provide independent customer identities. Do not expose it as a public multi-tenant service.

The login URL uses the selected `config_id`. The callback consumes a ten-minute state once and seals the returned code. Only a random two-minute ticket travels in the loopback URL fragment. The return page clears that fragment and posts the ticket under the original signed-in session. This keeps the Strict session cookie policy intact. The server consumes the ticket before exchanging the code, then reads `/me/assigned_instagram_accounts`. A five-minute choice uses opaque local keys. Starting a new login replaces the previous pending attempt for that brand. No saved credential changes until a selection succeeds.

The adapter reads the selected profile and `/{ig-id}/media`. It checks token scopes when available and probes `/me/adaccounts` when authorized or scopes are unknown. Discovery is bounded to five Instagram pages and the first 25 ad accounts. A missing optional response does not block the profile. Scope visibility is separate from effective capabilities. No write capability is enabled. Profile and post summaries are cached in PostgreSQL, without media downloads. Refresh is manual. On an expired or rejected grant the UI requests reconnect.

Migration `0014` adds `social_login_attempts` and `social_connections`. AES-256-GCM authenticates ciphertext against workspace, brand and record identity. The worker periodically removes expired attempts. API reads enforce expiry immediately. A wrong encryption key fails closed. Restore the original key or reconnect. Use a secure secret manager for deployment. Downgrading to `0013` drops all social credentials and snapshots and requires relinking.

| Symptom | Action |
|---|---|
| Instagram setup incomplete | Check the gateway secret on both servers, workspace and allowed brand UUIDs, encryption key, configuration ID and exact callback. Restart after changes. |
| Login expired | Retry within the same signed-in browser and brand. Check state round-trip, server clocks, private forwarding and the two origins. Never disable state validation. |
| No professional account | Check tester acceptance, account type, portfolio selection and assigned assets. A Facebook Page is unnecessary for this path. |
| Profile visible, posts unavailable | Verify the approved scope and Graph media fields. An empty list is a valid response. Unavailable data is shown separately. |
| Meta unavailable | Retry from Settings. Verify code exchange parameters, Graph version and account tasks. Inspect only redacted provider information. |

## Offline checks

Use disposable PostgreSQL databases ending in `_test` for pytest and `_frontend_test` for browser tests. Never point these commands at development data. Set `TEST_DATABASE_URL` for each run. Use the existing [CI workflow](../.github/workflows/ci.yml) for the full suite.

```sh
pytest -q tests/test_social.py
npm --prefix frontend test
npm --prefix frontend run build
npm --prefix frontend run test:e2e -- social.spec.ts
```

The browser test intercepts the consent dialog and uses an offline Graph adapter. The route tests use real encryption, the migration and a fresh application instance. None of these checks establishes Meta acceptance of the login configuration or token.

The next slices cover Reel publishing and scheduling, then managed ads with controlled activation for awareness, engagement and website traffic, then broader historical sync and reporting. Private generation and external authorization stay separate.
