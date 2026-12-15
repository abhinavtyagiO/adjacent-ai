# Prepare a Meta video ad

## Release status

Meta Ads is deferred. Keep `META_ADS_ENABLED=false` and `META_ADS_DELIVERY_ENABLED=false`
in the main environment. Ads setup is hidden with preparation disabled, and existing ads
remain available for delivery inspection and emergency pause. Organic Instagram publishing
uses its own flag and saved authorization.

### Live authorization blocker

Meta issued a valid Unified Login `SYSTEM_USER` token for the correct app and business
portfolio. It granted `instagram_content_publish` and `pages_manage_ads`, and Meta verified
the Page's `ADVERTISE` and `MANAGE` tasks. Meta's token inspection showed neither
`ads_read` nor `ads_management` in scopes or granular scopes. Direct reads of both
`/me/adaccounts` and the exact test ad account returned HTTP 403 with Meta code 200.

The separate Graph API Explorer token belonged to a different `USER` principal in the
same app. Meta granted `ads_read` and both ad-account reads succeeded. That token lacked
`ads_management`. Reconnecting after adding the Page expanded the business integration
for the Page, and ad-account scopes were still absent. The consent screen requested both
Ads scopes and displayed the shared account. The app's permission parsing passed mocked
responses carrying those scopes.

The dashboard showed Limited Marketing API access and both Ads permissions Ready for
testing. It listed the saved configuration under Facebook Login for Business, but the
Instagram Unified Login setup reported no compatible configuration and generated no login
URL. Adjacent's request and code exchange matched the documented flow. The test used the
app-owning portfolio as the client portfolio, while Meta documents separate portfolios
for this business integration system-user flow. The provider's reason for omitting the
scopes remains unconfirmed. Live paused creation, activation, delivery and spend remain
unverified. No ads were created in the authorization diagnostics.

### When Ads testing resumes

1. Create a fresh Instagram Login Compatible configuration from Meta's Unified Login
   setup in the existing app. Confirm it generates a login URL. Use a separate test
   client portfolio with test assets and inspect the grant before binding it. Keep the
   existing organic connection and its grants in place.
2. If needed, compare against a short-lived, read-only `ads_read` token for a regular
   system user assigned only the test ad account's Analyze task. This checks ordinary
   system-user read access independently of Unified Login. It does not verify creation.
3. After discovery succeeds with the intended grant, verify the paid source rights for
   the exact render and run the paused acceptance below in isolation.

[Meta Unified Login setup](https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-unified-login/get-started)
· [Facebook Login for Business](https://developers.facebook.com/documentation/facebook-login/facebook-login-for-business)
· [Marketing API authorization](https://developers.facebook.com/documentation/ads-commerce/marketing-api/get-started/authorization)

## Workflow for isolated verification

Open a commercially approved generated video and select **Create ad**. Choose the ad account,
Facebook Page, objective, audience, placements, budget, dates and copy. **Save draft** keeps the setup in this browser tab without making a Meta write. Review the exact video before
selecting **Prepare paused ad**. The dedicated worker uploads the existing video, creates one
campaign, one ad set and one ad. It compares the saved configuration with Meta and checks that all three are paused. In **Videos → Advertisements**,
open Meta Ads Manager to inspect the result or use **Refresh delivery and spend** to see Meta's delivery and spend
data. Meta may return no insights for a new or paused ad.

A paid release requires a written source license covering Meta advertising. Add the `meta_ads`
channel to each licensed source only after verifying the grant. Local eligibility checks the same
approved render and revision used by the preview, as well as current paid rights for every picture
and audio source. A general commercial clearance or an organic Instagram grant alone does not
authorize ads. The first workflow uses full-coverage paid licenses and standard ad categories.
Restricted territories, time-limited rights and Special Ad Categories require a different workflow.

## Set up a dedicated test account

1. In Meta Business Settings, assign the app, tester, active ad account and Facebook Page to the
   test business portfolio. Give the tester permission to advertise on the Page and manage ads in
   the ad account. Link the professional Instagram account to that Page for Instagram Reels.
2. In the Meta developer dashboard, confirm the existing app has Marketing API access for the
   test account. In the Unified Login configuration used by Adjacent AI, include the ad account
   and Page alongside the existing Instagram asset. Confirm `ads_management` for creation,
   `pages_show_list` for user Page discovery and `pages_read_engagement` for the Page read
   fields where required. Keep the existing Instagram scopes. `ads_read` enables ad-account discovery
   but does not authorize creation. If the portfolio setup needs Business Management API calls,
   check `business_management` separately. For customer-owned assets, confirm the applicable
   Advanced Access, App Review and business-verification requirements with Meta first.
3. Link the isolated test Instagram account from Settings. If a reconnect drops an existing
   organic permission, Adjacent keeps the old grant. Organic linking and publishing work without
   Page or ad-account access.
4. Run `alembic upgrade head` on the designated environment. Set `META_ADS_ENABLED=true` for the
   API and ad worker. Set it for the isolated render worker to package new commercial exports
   as vertical MP4s. The render worker only needs the flag and existing render inputs. Start
   `python -m app.ads.worker` with the existing database, Meta credential configuration, and access
   to render storage. With Compose, run the worker under the `advertising` profile.
5. Keep `META_ADS_DELIVERY_ENABLED=false` in the API and worker for the entire paused test.
   `META_ADS_OBJECTIVES` defaults to `["WEBSITE_TRAFFIC"]`. Enable the other objective values one at a time
   for controlled tests after the preceding path passes. Currency comes from the ad account, and the
   API accepts the lifetime budget as a whole number of minor currency units.

## Verify real paused creation

Use a dedicated account and a new, approved exact render. Prepare a single Website Traffic ad with link clicks, a CTA, an HTTPS destination, and a
future start, finite end and lifetime budget. Inspect the campaign objective, ad set optimization,
audience, Reels placements, budget, dates, identity, thumbnail, video and ad copy in Ads Manager.
Record all three delivery statuses and confirm spend is zero in Meta. Then repeat the paused check
for Awareness with reach and Engagement with ThruPlay.
Before accepting a paused ad, Adjacent verifies the account currency, lifetime budget, targeting and placements, dates, creative and identities, and that no other ad sets or ads share the campaign. Each combination needs live verification. The option in the wizard is not evidence of acceptance
by the selected Meta account and placement.

An unanswered creation request moves the ad to **Review required**. Search Ads Manager for the
`Adjacent <preparation ID>` name and inspect the saved provider IDs. The worker retains each
confirmed ID and never repeats a reserved write. Validate provider changes against the actual
paused objects. The mocked tests exercise request and response handling without contacting Meta.

## Separately authorize live delivery

A separate deployment flag enables **Review activation**. The review shows the saved video,
identity, audience, placements, dates, copy and budget. An approval applies to that exact setup and expires after five minutes.
Activation checks grants, paid rights and the paused Meta configuration, including the budget,
selected targeting and that the campaign contains only the expected ad set and ad. The worker
rechecks the approval expiry, flight window and paid rights immediately before enabling the campaign last. If a read returns a different configuration or Meta adds a targeting
override, the worker stops. Verify the returned configuration shape on the paused test account
before enabling this flag.

Use **Pause ad** to pause the selected ad. Adjacent also pauses its campaign when the campaign still
contains only the original ad set and ad. Delivery inspection and emergency pause stay available
with ad creation and activation disabled. Adjacent reads both statuses back from Meta. If either
pause is unconfirmed, the ad stays on hold. Refresh delivery, retry **Pause ad**, or check both
switches and spend in Ads Manager. If the campaign contains other ads, Adjacent pauses only the
selected ad and asks you to review the campaign separately. Resume requires a new authorization within the original ad flight. If the activation outcome is uncertain, treat delivery as
potentially active. Check Ads Manager immediately and pause the campaign as needed. An uncertain
attempt requires manual review and stays ineligible for another activation in Adjacent. Pausing
does not change the approved budget or create a replacement campaign.

The first delivery workflow covers standard-category, new-video ads. Promoting an existing Reel,
using an existing Meta campaign or ad set, special categories, and expanded reporting are outside
this workflow. Only the dedicated paused verification test should run until the exact live test
configuration receives separate spending authorization.

## References

- [Meta Marketing API v27.0](https://developers.facebook.com/docs/marketing-api/reference/v27.0)
- [Meta ad set destination types](https://developers.facebook.com/docs/marketing-api/adset/destination_type/)
- [Ad creative story spec](https://developers.facebook.com/docs/marketing-api/reference/ad-creative-object-story-spec/)
- [Ad account video upload](https://developers.facebook.com/docs/marketing-api/reference/ad-account/advideos/)
