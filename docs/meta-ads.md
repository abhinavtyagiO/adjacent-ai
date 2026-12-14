# Prepare a Meta video ad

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
3. Reconnect the existing Instagram account from Settings and select the same account. If Meta's
   new authorization drops an existing organic permission, Adjacent keeps the old grant. Missing
   Page or ad-account access doesn't block organic linking or publishing.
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
