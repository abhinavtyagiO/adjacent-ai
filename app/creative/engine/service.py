"""Build immutable inputs and transact creation, review and edits for a creative run."""

from uuid import UUID

from sqlalchemy import select

from app.config import get_settings
from app.creative.engine.models import CreativePlanMedia, CreativePlanRevision, CreativeRun
from app.creative.engine.retrieval import check_live
from app.creative.engine.schemas import Plan, RunRequest
from app.creative.engine.validation import validate_plan
from app.creative.models import Campaign
from app.creative.research import build_context
from app.creative.schemas import MIN_VIDEO_SECONDS, CampaignBrief, ResearchTarget
from app.creative.service import require, revision
from app.errors import DomainError
from app.media_library.intake import digest_json
from app.models import Brand, CustomerConcern, ExtractionJob, Profile, SourceDocument, now
from app.repository import Repository


def save_media(session, revision_row, plan, catalogue):
    """Resolve model aliases to acquisitions and exact moment versions."""
    session.flush()
    for slot in plan.slots:
        item = catalogue[slot.ref]
        selection = {
            **item,
            "slot": slot.model_dump(mode="json"),
            "mode": "MUSIC" if slot.role == "MUSIC" else slot.audio,
        }
        session.add(
            CreativePlanMedia(
                plan_id=revision_row.plan_id,
                revision=revision_row.revision,
                slot=slot.role,
                asset_id=UUID(item["asset_id"]),
                analysis_id=UUID(item["analysis_id"]) if item.get("analysis_id") else None,
                moment_key=item.get("moment_key"),
                moment_revision=item.get("moment_revision"),
                source_hash=item["file"]["sha256"],
                selection=selection,
            )
        )


class RunService:
    """Share the saved BIP workflow without creating a campaign for recommendations."""

    def __init__(self, session, settings):
        self.session, self.settings = session, settings

    def submit(self, request, binding, *, brand_id=None, campaign_id=None, automatic=False):
        """Insert or reuse one request while the brand and brief revisions are locked."""
        from app.services import BrandService

        parent_id = request.parent_run_id
        if campaign_id:
            brand_id = require(self.session, Campaign, campaign_id).brand_id
        brand = require(self.session, Brand, brand_id, True)
        request_key = (
            f"auto.{request.request_key}" if automatic else f"manual.{request.request_key}"
        )
        request_data = request.model_dump(mode="json")
        if not request.preferred_format:
            request_data.pop("preferred_format")
        if request.third_call == "RECOVERY":
            request_data.pop("third_call")  # Preserve existing idempotency fingerprints.
        fingerprint = digest_json([str(campaign_id), str(parent_id), request_data])
        existing = self.session.scalar(
            select(CreativeRun).where(
                CreativeRun.brand_id == brand.id, CreativeRun.request_key == request_key
            )
        )
        if existing:
            if existing.request_hash != fingerprint:
                raise DomainError(
                    "ENGINE_REQUEST_CONFLICT", "Request key was used for different inputs", 409
                )
            return existing
        campaign = require(self.session, Campaign, campaign_id, True) if campaign_id else None
        revision(campaign or brand, request.expected_revision)
        s = self.settings
        if request.third_call == "REFINEMENT" and (
            automatic or request.inference_requests != 3 or request.intended_use != "PRIVATE_DRAFT"
        ):
            raise DomainError(
                "ENGINE_REFINEMENT_REQUIRES_PRIVATE_TEST",
                "Refinement requires an explicit three-call private draft request",
                422,
            )
        if request.inference_requests == 3 and s.creative_engine_inference_requests < 3:
            raise DomainError(
                "ENGINE_RECOVERY_NOT_ENABLED", "This workspace allows two creative model calls", 422
            )
        workspace = str(s.creative_workspace_id) if s.creative_workspace_id else None
        workspace_column = CreativeRun.inputs["workspace_id"].astext
        if not automatic and self.session.scalar(
            select(CreativeRun.id)
            .where(
                CreativeRun.brand_id == brand.id,
                CreativeRun.campaign_id == campaign_id,
                CreativeRun.brand_revision == brand.revision,
                CreativeRun.brief_revision == (campaign.revision if campaign else None),
                CreativeRun.status.in_(("PENDING", "RUNNING")),
                CreativeRun.inputs["hook_selection"].astext.is_(None),
                workspace_column == workspace if workspace else workspace_column.is_(None),
            )
            .limit(1)
        ):
            raise DomainError(
                "ENGINE_RUN_ACTIVE", "Generation is already in progress for this version", 409
            )
        profile = self.session.get(Profile, brand.id)
        if profile is None or (campaign is None and profile.status != "CONFIRMED"):
            raise DomainError(
                "ENGINE_PROFILE_REQUIRED", "Save a profile and confirm it for recommendations", 409
            )
        if request.auto_render and request.intended_use != "PRIVATE_DRAFT":
            raise DomainError(
                "ENGINE_APPROVAL_REQUIRED", "Commercial rendering needs plan approval", 422
            )
        if campaign and (request.region or request.channel or request.duration_seconds):
            raise DomainError(
                "ENGINE_BRIEF_REQUIRED", "Set campaign rendering constraints in the brief", 422
            )
        defaults = profile.sections.get("marketing_defaults") or {}

        def preference(value):
            value = value.strip() if isinstance(value, str) else ""
            return value if 0 < len(value) <= 200 else None

        duration = defaults.get("video_duration_seconds")
        if (
            not isinstance(duration, int)
            or not MIN_VIDEO_SECONDS <= duration <= s.creative_engine_max_duration_seconds
        ):
            duration = None
        target = (
            CampaignBrief.model_validate(campaign.brief)
            if campaign
            else ResearchTarget(
                objective=preference(next(iter(defaults.get("objectives") or []), None)),
                region=request.region
                or preference(next(iter(defaults.get("target_regions") or []), None)),
                target_platform=request.channel
                or preference(next(iter(defaults.get("target_channels") or []), None)),
                language=preference(defaults.get("content_language")),
                cta=preference(defaults.get("preferred_cta")),
                duration_seconds=request.duration_seconds
                or duration
                or min(
                    s.creative_recommendations_duration_seconds,
                    s.creative_engine_max_duration_seconds,
                ),
            )
        )
        if target.duration_seconds > self.settings.creative_engine_max_duration_seconds:
            raise DomainError(
                "ENGINE_DURATION_LIMIT", "The requested video exceeds the configured duration", 422
            )
        fixed_duration = campaign is not None or request.duration_seconds is not None
        preferred_ms = target.duration_seconds * 1000
        duration_policy = {
            "mode": "FIXED" if fixed_duration else "FLEXIBLE",
            "preferred_ms": preferred_ms,
            "min_ms": preferred_ms if fixed_duration else MIN_VIDEO_SECONDS * 1000,
            "max_ms": preferred_ms
            if fixed_duration
            else s.creative_engine_max_duration_seconds * 1000,
        }
        prior_direction = None
        if parent_id:
            parent = require(self.session, CreativeRun, parent_id)
            if (
                parent.brand_id != brand.id
                or parent.campaign_id != campaign_id
                or parent.inputs.get("workspace_id") != workspace
            ):
                raise DomainError("NOT_FOUND", "Parent run is outside this request's scope", 404)
            prior_plans = self.session.scalars(
                select(CreativePlanRevision)
                .where(CreativePlanRevision.run_id == parent.id, CreativePlanRevision.revision == 1)
                .order_by(CreativePlanRevision.candidate_key)
                .limit(3)
            )
            prior_direction = {
                "outcome": parent.outcome,
                "treatments": [
                    {
                        "hook": row.payload["plan"]["hook"],
                        "format": row.payload["plan"]["format"],
                        "mechanism": row.payload["plan"]["mechanism"],
                        "blocking_codes": [
                            flag["code"]
                            for flag in row.decision.get("flags", [])
                            if flag["severity"] == "BLOCK"
                        ],
                    }
                    for row in prior_plans
                ],
            }
        inputs = {
            "target": target.model_dump(mode="json"),
            "intended_use": request.intended_use,
            "require_reaction_audio": (
                request.intended_use == "PRIVATE_DRAFT" and s.creative_engine_require_reaction_audio
            ),
            "region": target.region,
            "channel": target.target_platform,
            "workspace_id": workspace,
            "auto_render": request.auto_render,
            "max_auto_renders": s.creative_engine_auto_render_limit,
            "requests": min(request.inference_requests, s.creative_engine_inference_requests),
            "third_call": request.third_call,
            "provider": s.llm_provider,
            "account_id": str(binding["chatgpt_account_id"])
            if binding.get("chatgpt_account_id")
            else None,
            "model": binding.get("marketing_model") or s.marketing_model or s.openai_model,
            "output_tokens": [
                s.creative_engine_planner_output_tokens,
                s.creative_engine_evaluator_output_tokens,
            ],
            "input_tokens": [
                s.creative_engine_planner_input_tokens,
                s.creative_engine_evaluator_input_tokens,
            ],
            "timeouts": [
                s.creative_engine_planner_timeout_seconds,
                s.creative_engine_evaluator_timeout_seconds,
            ],
            "token_budget": min(s.creative_engine_total_tokens, s.llm_max_total_tokens),
            "effort": s.marketing_reasoning_effort,
            "previous_direction": prior_direction,
        }
        research_version = digest_json(
            [brand.revision, inputs["target"], s.creative_engine_research_chars, duration_policy, 3]
        )
        inputs["research_version"] = research_version
        previous = self.session.scalar(
            select(CreativeRun)
            .where(
                CreativeRun.brand_id == brand.id,
                CreativeRun.inputs["research_version"].astext == research_version,
                CreativeRun.research != {},
            )
            .order_by(CreativeRun.created_at.desc())
            .limit(1)
        )
        research = previous.research if previous else {}
        error = None
        if not research:
            try:
                source_id = BrandService(self.session).source_snapshot_id(profile)
                docs = list(
                    self.session.scalars(
                        select(SourceDocument)
                        .where(
                            SourceDocument.brand_id == brand.id, SourceDocument.job_id == source_id
                        )
                        .order_by(SourceDocument.fetched_at, SourceDocument.id)
                    )
                )
                concerns = list(
                    self.session.scalars(
                        select(CustomerConcern)
                        .where(
                            CustomerConcern.brand_id == brand.id,
                            CustomerConcern.source_job_id == source_id,
                        )
                        .order_by(CustomerConcern.concern_key)
                    )
                )
                research = build_context(
                    Repository(self.session).bip(profile),
                    profile.provenance,
                    docs,
                    target,
                    [row.details for row in concerns],
                    s.creative_engine_research_chars,
                    allow_positioning=True,
                    confirmed_profile=profile.status == "CONFIRMED",
                )
                research["source_job_id"] = str(source_id)
                research["duration_policy"] = duration_policy
            except DomainError as exc:
                error = {"code": exc.code, "message": exc.message}
        if research:
            research = {k: v for k, v in research.items() if k != "required_format"}
            if request.preferred_format:
                research["required_format"] = request.preferred_format
        from app.ugc.hooks import retrieve

        if request.preferred_format:
            inputs["preferred_format"] = request.preferred_format
        from app.ugc.patterns import APPROVED

        existing = retrieve(self.session, [inputs["target"], brand.name])
        # General ideation has no verified demo yet. Send directions, never research text.
        directions = [
            dict(id=p.key, category=p.angle, structure=p.direction)
            for p in APPROVED
            if not p.demo
            and not p.expressions
            and (not request.preferred_format or request.preferred_format in p.formats)
        ]
        inputs["hook_patterns"] = (existing[:3] + directions + existing[3:])[:5]
        run = CreativeRun(
            brand_id=brand.id,
            campaign_id=campaign_id,
            parent_id=parent_id,
            entry_point="CAMPAIGN" if campaign else "ONBOARDING",
            brand_revision=brand.revision,
            brief_revision=campaign.revision if campaign else None,
            request_key=request_key,
            request_hash=fingerprint,
            inputs=inputs,
            research=research,
            diagnostics={
                "research_reused": bool(previous),
                "policy_version": s.creative_recommendations_policy_version,
            },
        )
        if error:
            run.status, run.stage, run.outcome = "FINISHED", "DONE", "INSUFFICIENT_EVIDENCE"
            run.error, run.finished_at = error, now()
        self.session.add(run)
        self.session.flush()
        return run

    def current(self, run, *, lock=False):
        """Reject new approval or production after later brand or brief edits."""
        brand = require(self.session, Brand, run.brand_id, lock)
        revision(brand, run.brand_revision)
        if run.campaign_id:
            revision(require(self.session, Campaign, run.campaign_id, lock), run.brief_revision)

    def plan(self, plan_id, number, *, lock=False):
        query = select(CreativePlanRevision).where(
            CreativePlanRevision.plan_id == plan_id,
            CreativePlanRevision.revision == number,
        )
        if lock:
            query = query.with_for_update()
        row = self.session.scalar(query)
        if not row:
            raise DomainError("NOT_FOUND", "Creative plan revision was not found", 404)
        return row

    def approve(self, plan_id, number):
        """Apply operator review to exact copy and media for the run's intended use."""
        initial = self.plan(plan_id, number)
        run = require(self.session, CreativeRun, initial.run_id)
        self.current(run, lock=True)
        row = self.plan(plan_id, number, lock=True)
        if run.status != "FINISHED" or row.decision["state"] not in {"SELECTED", "NEEDS_REVIEW"}:
            raise DomainError("ENGINE_PLAN_NOT_READY", "Select a validated plan for review", 409)
        if any(flag["severity"] == "BLOCK" for flag in row.decision.get("flags", [])):
            raise DomainError(
                "ENGINE_PLAN_BLOCKED", "Resolve blocking plan flags before approval", 422
            )
        sources = self.session.scalars(
            select(CreativePlanMedia).where(
                CreativePlanMedia.plan_id == plan_id,
                CreativePlanMedia.revision == number,
            )
        )
        for source in sources:
            check_live(self.session, run, source.selection)
        row.approval = row.approval or approval(run, row, "WORKSPACE_OPERATOR")
        return row

    def regenerate(self, plan_id, request):
        """Save an edit with fresh validation, retaining the original evaluated revision."""
        initial = self.plan(plan_id, request.expected_revision)
        run = require(self.session, CreativeRun, initial.run_id)
        self.current(run, lock=True)
        latest = self.session.scalar(
            select(CreativePlanRevision)
            .where(CreativePlanRevision.plan_id == plan_id)
            .order_by(CreativePlanRevision.revision.desc())
            .limit(1)
            .with_for_update()
        )
        revision(latest, request.expected_revision)
        if run.status != "FINISHED" or (
            latest.decision["state"] not in {"SELECTED", "NEEDS_REVIEW"}
            and not latest.private_render_decision
        ):
            raise DomainError("ENGINE_PLAN_NOT_READY", "Only validated plans can be revised", 409)
        changes = Plan.model_validate(latest.payload["plan"]).model_dump(mode="json")
        for edit in request.caption_edits:
            if (
                edit.beat_index >= len(changes["beats"])
                or not changes["beats"][edit.beat_index]["caption"]
            ):
                raise DomainError(
                    "ENGINE_EDIT_INVALID", "Choose an existing marketing caption", 422
                )
            beat = changes["beats"][edit.beat_index]
            if beat["caption"] == changes["hook"]:
                changes["hook"] = edit.text
            if beat["caption"] == changes["cta"]:
                changes["cta"] = edit.text
            beat["caption"] = edit.text
        catalogue = run.catalogue
        if request.replace_media:
            replace_slots(changes, request.replace_media, catalogue)
        if request.mute_audio:
            changes["slots"] = [slot for slot in changes["slots"] if slot["role"] != "MUSIC"]
            for slot in changes["slots"]:
                if slot["audio"] == "DIALOGUE":
                    slot["audio"] = "SUBTITLES"
                elif slot["audio"] == "ORIGINAL":
                    slot["audio"] = "MUTE"
        plan = Plan.model_validate(changes)
        flags = validate_plan(plan, run.research, catalogue)
        if any(flag["severity"] == "BLOCK" for flag in flags):
            raise DomainError(
                "ENGINE_EDIT_INVALID",
                "The revised plan does not pass validation",
                422,
                details={"flags": flags},
            )
        for slot in plan.slots:
            check_live(
                self.session,
                run,
                {**catalogue[slot.ref], "mode": "MUSIC" if slot.role == "MUSIC" else slot.audio},
            )
        content_changed = bool(request.caption_edits or request.replace_media or request.mute_audio)
        row = CreativePlanRevision(
            plan_id=plan_id,
            revision=latest.revision + 1,
            run_id=run.id,
            candidate_key=latest.candidate_key,
            payload={
                **latest.payload,
                "plan": changes,
                "caption_y": request.caption_y
                if request.caption_y is not None
                else latest.payload.get("caption_y", 0.25),
            },
            decision={"state": "NEEDS_REVIEW", "flags": flags, "edited_from": latest.revision}
            if content_changed
            else {**latest.decision, "edited_from": latest.revision},
        )
        if run.inputs.get("ugc") and plan.hook != latest.payload["plan"]["hook"]:
            original = latest.payload.get("hook_generation", {})
            row.payload.update(
                hook_category="custom",
                hook_generation=dict(
                    method="user",
                    derived_from=original.get("pattern") or latest.payload.get("hook_pattern"),
                    source_revision=latest.revision,
                ),
                hook_pattern=None,
            )
        if latest.approval and not content_changed:
            row.approval = approval(run, row, latest.approval["authority"])
        self.session.add(row)
        save_media(self.session, row, plan, catalogue)
        return row


def replace_slots(plan, replacements, catalogue):
    """Retarget only the requested roles and remap compatible reaction anchors."""
    slots = {slot["role"]: slot for slot in plan["slots"]}
    for role, ref in replacements.items():
        slot, item = slots.get(role), catalogue.get(ref)
        if slot is None or item is None:
            raise DomainError(
                "ENGINE_EDIT_INVALID", "Choose a saved eligible media alias and role", 422
            )
        old_ref = slot["ref"]
        slot["ref"] = ref
        slot["audio"] = "MUTE"
        slot["segment_ids"] = []
        length = slot["output"]["end_ms"] - slot["output"]["start_ms"]
        begin = min(item.get("range", [0])[0], max(0, item["duration_ms"] - length))
        slot["source"] = (
            {"start_ms": begin, "end_ms": begin + length} if item["media_type"] == "VIDEO" else None
        )
        for beat in plan["beats"]:
            if beat["anchor_ref"] != old_ref:
                continue
            possible = [
                (key, slot["output"]["start_ms"] + at - begin)
                for key, at in item.get("frames", {}).items()
                if begin <= at < begin + length
                and beat["output"]["start_ms"]
                <= slot["output"]["start_ms"] + at - begin
                < beat["output"]["end_ms"]
            ]
            if not possible:
                raise DomainError(
                    "ENGINE_EDIT_INVALID",
                    "The replacement has no evidence inside that story beat",
                    422,
                )
            key, at = min(possible, key=lambda pair: abs(pair[1] - beat["anchor_output_ms"]))
            beat.update(anchor_ref=ref, anchor_frame_id=key, anchor_output_ms=at)


def approval(run, row, authority):
    """Record who authorized this exact revision and for which use."""
    return {
        "authority": authority,
        "use": run.inputs["intended_use"],
        "payload_hash": digest_json(row.payload),
        "at": now().isoformat(),
    }


def queue_on_confirmation(session, brand):
    """Queue once for the confirmed revision using the saved extraction's model binding."""
    settings = get_settings()
    if not settings.creative_recommendations_enabled:
        return
    workspace = settings.creative_workspace_id
    column = CreativeRun.inputs["workspace_id"].astext
    if session.scalar(
        select(CreativeRun.id)
        .where(
            CreativeRun.brand_id == brand.id,
            CreativeRun.campaign_id.is_(None),
            CreativeRun.brand_revision == brand.revision,
            column == str(workspace) if workspace else column.is_(None),
        )
        .limit(1)
    ):
        return
    profile = session.get(Profile, brand.id)
    source = session.get(ExtractionJob, profile.source_job_id) if profile.source_job_id else None
    account = settings.creative_recommendations_account_id or (
        source.chatgpt_account_id if source else None
    )
    model = (
        settings.creative_recommendations_model
        or settings.marketing_model
        or (source.marketing_model if source else None)
    )
    request = RunRequest(
        expected_revision=brand.revision,
        request_key=f"{brand.revision}.{settings.creative_recommendations_policy_version}",
        inference_requests=min(2, settings.creative_engine_inference_requests),
        auto_render=settings.creative_recommendations_auto_render,
        region=settings.creative_recommendations_region,
        channel=settings.creative_recommendations_channel,
        chatgpt_account_id=account,
        marketing_model=model,
    )
    RunService(session, settings).submit(
        request,
        {"chatgpt_account_id": account, "marketing_model": model},
        brand_id=brand.id,
        automatic=True,
    )
