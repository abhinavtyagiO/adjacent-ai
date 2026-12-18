"""Lease the shared creative pipeline and checkpoint each potentially billed request."""

import asyncio
import copy
import logging
import time
from datetime import timedelta
from uuid import uuid4

from openai.lib._pydantic import to_strict_json_schema
from pydantic import ValidationError
from sqlalchemy import select

from app.creative.engine.inference import (
    evaluation_payload,
    planner_payload,
    recovery_payload,
    refinement_payload,
    reservation,
    stage_catalogue,
    stage_contract,
)
from app.creative.engine.models import CreativePlanRevision, CreativeRun, CreativeRunCall
from app.creative.engine.retrieval import catalog, check_live
from app.creative.engine.schemas import Plan
from app.creative.engine.service import RunService, save_media
from app.creative.engine.validation import (
    caption_deficits,
    creative_weaknesses,
    decide,
    default_foreground_audio,
    duration_bounds,
    evaluation_map,
    normalize_format,
    private_render_block,
    quality_rank,
    refinement_gain,
    validate_plan,
)
from app.creative.research import terms
from app.creative.validation import normalized
from app.errors import DomainError
from app.media_library.intake import digest_json
from app.models import now
from app.video.automatic_media import acquire_stock, stock_license
from app.video.pixabay import PixabayMediaProvider

logger = logging.getLogger(__name__)
INVALID_MODEL_OUTPUT = {
    "ENGINE_MODEL_OUTPUT_INVALID",
    "LLM_INVALID_OUTPUT",
    "CHATGPT_OUTPUT_INVALID",
    "ENGINE_EVALUATION_INVALID",
}


def can_auto_draft(row, run):
    """Private draft eligibility depends on the copy and permissions, not creative scores."""
    decision = row.decision
    if row.feedback and row.feedback["status"] == "DISCARDED":
        return False
    return (
        private_render_block(
            Plan.model_validate(row.payload["plan"]),
            decision.get("evaluation"),
            decision["flags"],
            run.research,
        )
        is None
    )


def draft_rank(row):
    """Prefer measured creative quality and use the saved evaluator preference as a tiebreak."""
    assessment = row.decision["evaluation"]
    scores = assessment.get("scores")
    return (
        sum(scores.values()) + scores["opening"] + scores["synergy"] + scores["payoff"]
        if scores
        else 0,
        {"SELECT": 2, "REVIEW": 1, "REJECT": 0}[assessment["decision"]],
        -len(row.decision.get("creative_weaknesses", [])),
    )


class RunWorker:
    """A lost dispatched stage is terminal. A saved response can resume without dispatch."""

    def __init__(self, factory, settings, provider):
        self.factory, self.settings, self.provider = factory, settings, provider

    @staticmethod
    def finish(run, outcome, error=None):
        run.status, run.stage, run.outcome = "FINISHED", "DONE", outcome
        run.error, run.finished_at = error, now()
        run.lease_token = run.lease_until = None

    def claim(self):
        with self.factory.begin() as session:
            expired = session.scalars(
                select(CreativeRun)
                .where(
                    CreativeRun.status == "RUNNING",
                    CreativeRun.lease_until <= now(),
                )
                .with_for_update(skip_locked=True)
            )
            for run in expired:
                pending = session.scalar(
                    select(CreativeRunCall).where(
                        CreativeRunCall.run_id == run.id, CreativeRunCall.state == "DISPATCHING"
                    )
                )
                if pending:
                    pending.state, pending.error_code, pending.finished_at = (
                        "UNKNOWN",
                        "WORKER_LOST",
                        now(),
                    )
                    if pending.stage == "REFINEMENT":
                        # Resume the saved baseline without redispatching an unknown third call.
                        run.status, run.lease_token, run.lease_until = "PENDING", None, None
                        continue
                    self.finish(
                        run,
                        "PARTIAL" if pending.stage == "EVALUATOR" else "FAILED",
                        {
                            "code": "WORKER_LOST",
                            "message": "Inference outcome is unknown. Use a new request.",
                        },
                    )
                else:
                    run.status, run.lease_token, run.lease_until = "PENDING", None, None
            session.flush()
            run = session.scalar(
                select(CreativeRun)
                .where(CreativeRun.status == "PENDING")
                .order_by(CreativeRun.created_at, CreativeRun.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if not run:
                return None
            run.status, run.lease_token = "RUNNING", uuid4()
            model_seconds = sum(run.inputs["timeouts"])
            if run.inputs["requests"] >= 3:
                model_seconds += run.inputs["timeouts"][0]
            run.lease_until = now() + timedelta(
                seconds=max(self.settings.job_lease_seconds, model_seconds + 90)
            )
            return run.id, run.lease_token

    @staticmethod
    def owned(session, claim):
        run = session.scalar(
            select(CreativeRun)
            .where(
                CreativeRun.id == claim[0],
                CreativeRun.lease_token == claim[1],
                CreativeRun.status == "RUNNING",
                CreativeRun.lease_until > now(),
            )
            .with_for_update()
        )
        if not run:
            raise DomainError("ENGINE_LEASE_LOST", "The creative run lease expired", 409)
        return run

    def bind(self, run):
        """Keep the queued provider, plan account, model, effort and stage limits."""
        if self.provider.name != run.inputs["provider"]:
            raise DomainError("ENGINE_PROVIDER_CHANGED", "The configured provider changed", 409)
        inputs = run.inputs
        provider = self.provider
        if bind := getattr(provider, "for_job", None):
            if not inputs["account_id"] or not inputs["model"]:
                raise DomainError(
                    "ENGINE_ACCOUNT_REQUIRED", "Configure the recommendation account and model", 422
                )
            provider = bind(inputs["account_id"], inputs["model"], inputs["model"])
        bound = copy.copy(provider)
        bound.settings = provider.settings.model_copy(
            update={
                "llm_max_attempts": 1,
                "llm_max_total_tokens": inputs["token_budget"],
                "creative_generator_timeout_seconds": inputs["timeouts"][0],
                "creative_evaluator_timeout_seconds": inputs["timeouts"][1],
            }
        )
        bound.usage_records = []
        return bound

    async def call(self, claim, provider, stage, payload, catalogue):
        """Commit the reservation before dispatch and save the result before advancing."""
        with self.factory.begin() as session:
            run = self.owned(session, claim)
            schema, prompt, provider_stage = stage_contract(run, stage)
            previous = session.get(CreativeRunCall, (run.id, stage))
            if previous and previous.state == "SUCCEEDED":
                return schema.model_validate(previous.result)
            if previous and previous.state in {"FAILED", "UNKNOWN"}:
                raise DomainError(
                    previous.error_code or "ENGINE_STAGE_FAILED", "This stage already failed", 502
                )
            RunService(session, self.settings).current(run)
            for ref in payload["media"]:
                check_live(session, run, catalogue[ref], transfer=True)
            if stage == "HOOKS":
                for asset in run.catalogue.values():
                    check_live(session, run, asset)
            budget = reservation(run, stage, payload)
            receipts = list(
                session.scalars(select(CreativeRunCall).where(CreativeRunCall.run_id == run.id))
            )
            if (
                previous
                or len(receipts) >= run.inputs["requests"]
                or sum(row.reserved_tokens for row in receipts) + budget
                > run.inputs["token_budget"]
            ):
                raise DomainError(
                    "ENGINE_INFERENCE_BUDGET", "Creative inference allowance exhausted", 422
                )
            run.stage = stage
            if run.inputs.get("third_call") == "REFINEMENT":
                diagnostics = {
                    **run.diagnostics,
                    "stage_contracts": {
                        **run.diagnostics.get("stage_contracts", {}),
                        stage: {
                            "prompt": prompt,
                            "schema": to_strict_json_schema(schema),
                            "provider_stage": provider_stage,
                            "output_token_limit": run.inputs["output_tokens"][
                                int(stage == "EVALUATOR")
                            ],
                            "reasoning_effort": run.inputs["effort"],
                        },
                    },
                }
                if stage in {"EVALUATOR", "REFINEMENT"}:
                    diagnostics[f"{stage.lower()}_payload"] = payload
                run.diagnostics = diagnostics
            inputs = run.inputs
            session.add(
                CreativeRunCall(
                    run_id=run.id,
                    stage=stage,
                    state="DISPATCHING",
                    input_digest=digest_json(payload),
                    reserved_tokens=budget,
                )
            )
        index = int(stage == "EVALUATOR")
        started = time.monotonic()
        baseline = len(provider.usage_records)
        try:
            async with asyncio.timeout(inputs["timeouts"][index]):
                raw = await provider.request_structured(
                    payload,
                    schema,
                    prompt,
                    provider_stage,
                    inputs["model"],
                    inputs["effort"],
                    inputs["output_tokens"][index],
                )
                result = schema.model_validate(raw)
        except (TimeoutError, DomainError, ValidationError) as exc:
            code = (
                "ENGINE_MODEL_TIMEOUT"
                if isinstance(exc, TimeoutError)
                else (exc.code if isinstance(exc, DomainError) else "ENGINE_MODEL_OUTPUT_INVALID")
            )
            with self.factory.begin() as session:
                run = self.owned(session, claim)
                receipt = session.get(CreativeRunCall, (run.id, stage))
                receipt.state, receipt.error_code, receipt.finished_at = "FAILED", code, now()
                receipt.usage = self.usage(provider, baseline, started)
            raise DomainError(
                code, "Creative inference did not complete with a valid response", 502
            ) from exc
        except Exception:
            if stage == "REFINEMENT":
                with self.factory.begin() as session:
                    run = self.owned(session, claim)
                    receipt = session.get(CreativeRunCall, (run.id, stage))
                    receipt.state, receipt.error_code, receipt.finished_at = (
                        "UNKNOWN",
                        "ENGINE_REFINEMENT_FAILED",
                        now(),
                    )
                    receipt.usage = self.usage(provider, baseline, started)
            raise
        with self.factory.begin() as session:
            run = self.owned(session, claim)
            receipt = session.get(CreativeRunCall, (run.id, stage))
            receipt.state, receipt.result = "SUCCEEDED", result.model_dump(mode="json")
            receipt.usage, receipt.finished_at = self.usage(provider, baseline, started), now()
        return result

    @staticmethod
    def usage(provider, baseline, started):
        usage = provider.usage_records[baseline:]
        return usage or [
            {"latency_seconds": round(time.monotonic() - started, 3), "tokens_reported": False}
        ]

    def prepare_background(self, claim):
        """Try the existing stock provider when a private run lacks a background."""
        with self.factory() as session:
            run = self.owned(session, claim)
            if (
                run.catalogue is not None
                or run.inputs["intended_use"] != "PRIVATE_DRAFT"
                or not run.inputs["requests"]
            ):
                return None
            RunService(session, self.settings).current(run)
            items, _ = catalog(session, run, self.settings)
            if any(k.startswith("b") for k in items):
                return None
            keyed = any(k.startswith("m") and item["keyable"] for k, item in items.items())
            media_types = ("IMAGE", "VIDEO") if keyed else ("VIDEO", "IMAGE")
            minimum_ms, _ = duration_bounds(run.research)
            brand_id = run.brand_id
            target = run.inputs["target"]
            signals = terms(" ".join(target.get(key) or "" for key in ("audience", "concern")))
            query = next(
                (
                    query
                    for words, query in (
                        ({"student", "study", "school", "exam"}, "study desk"),
                        ({"travel", "commuter", "hiking"}, "outdoor commute"),
                        ({"fitness", "training", "workout"}, "fitness studio"),
                        ({"cook", "cooking", "recipe"}, "home kitchen"),
                        ({"work", "office", "focus", "attention"}, "minimal desk"),
                    )
                    if signals & words
                ),
                "minimal desk" if keyed else "abstract textures",
            )
            session.rollback()
            provider = PixabayMediaProvider(self.settings)
            try:
                for media_type in media_types:
                    _, hits, _ = provider.search(session, query, media_type)
                    candidate = next(
                        (
                            item
                            for item in hits
                            if min(item["width"], item["height"]) >= 480
                            and stock_license(item)
                            and item.get("tags")
                            and (
                                media_type == "IMAGE"
                                or item["duration_seconds"] * 1000 >= minimum_ms
                            )
                        ),
                        None,
                    )
                    if candidate:
                        acquire_stock(session, self.settings, brand_id, candidate, provider)
                        return "PIXABAY_BACKGROUND_AVAILABLE"
                return "PIXABAY_NO_SUITABLE_BACKGROUND"
            except DomainError as exc:
                logger.warning(
                    "creative_background_unavailable run_id=%s code=%s", claim[0], exc.code
                )
                return exc.code

    def preflight(self, claim, stock_outcome=None):
        """Freeze just the aliases actually sent, with counts for omitted candidates."""
        with self.factory.begin() as session:
            run = self.owned(session, claim)
            RunService(session, self.settings).current(run)
            if run.catalogue is None:
                items, diagnostics = catalog(session, run, self.settings)
                payload = planner_payload(run, items, self.settings)
                run.catalogue = items
                run.diagnostics = {
                    **run.diagnostics,
                    "retrieval": {
                        **diagnostics,
                        "stock_background_outcome": stock_outcome,
                        "included": list(payload["media"]),
                        "omitted_by_context": len(items) - len(payload["media"]),
                    },
                    "schema_version": 2,
                    "build_revision": self.settings.app_build_revision or None,
                    "planner_payload": payload,
                }
            run.stage = "PLANNER"
            minimum_ms, _ = duration_bounds(run.research)
            media = run.diagnostics["planner_payload"]["media"]
            has_background = any(key.startswith("b") for key in media)
            has_full_frame = any(
                key.startswith("m") and not item["keyable"] and item["duration_ms"] >= minimum_ms
                for key, item in media.items()
            )
            if not (has_background or has_full_frame):
                unavailable = stock_outcome not in {
                    None,
                    "PIXABAY_NOT_CONFIGURED",
                    "PIXABAY_NO_SUITABLE_BACKGROUND",
                }
                self.finish(
                    run,
                    "MEDIA_UNAVAILABLE"
                    if unavailable
                    else "BACKGROUND_REQUIRED"
                    if any(item["keyable"] for item in run.catalogue.values())
                    else "NO_ELIGIBLE_MEDIA",
                )
                return None
            if run.inputs["requests"] == 0:
                self.finish(run, "PREFLIGHT_READY")
                return None
            return run

    def checkpoint_plans(self, claim, result, stage):
        """Retain actual candidates, including rejects and their blocking reasons."""
        with self.factory.begin() as session:
            run = self.owned(session, claim)
            recovery = stage == "RECOVERY"
            recovery_key = CreativePlanRevision.candidate_key.startswith("recovery-")
            existing = list(
                session.scalars(
                    select(CreativePlanRevision)
                    .where(
                        CreativePlanRevision.run_id == run.id,
                        recovery_key
                        if recovery
                        else (
                            ~recovery_key
                            & ~CreativePlanRevision.candidate_key.startswith("refinement-")
                            & ~CreativePlanRevision.candidate_key.startswith("claim-free-")
                        ),
                    )
                    .order_by(CreativePlanRevision.candidate_key)
                )
            )
            if not existing:
                payload = run.diagnostics["recovery_payload" if recovery else "planner_payload"]
                offered = stage_catalogue(run.catalogue, payload)
                keys, hooks = set(), set()
                for index, plan in enumerate(result.plans, 1):
                    plan, corrections = normalize_format(plan)
                    plan, audio_corrections = default_foreground_audio(plan, offered)
                    corrections.extend(audio_corrections)
                    flags = validate_plan(
                        plan,
                        run.research,
                        offered,
                        require_reaction_audio=run.inputs.get("require_reaction_audio", False),
                    )
                    if plan.key in keys or normalized(plan.hook) in hooks:
                        flags.append({"code": "DUPLICATE_PLAN", "severity": "BLOCK"})
                    if index > run.diagnostics["planner_payload"]["max_plans"]:
                        flags.append({"code": "PLAN_LIMIT", "severity": "BLOCK"})
                    blocked = any(flag["severity"] == "BLOCK" for flag in flags)
                    row = CreativePlanRevision(
                        run_id=run.id,
                        candidate_key=f"recovery-{index}" if recovery else str(index),
                        payload={"plan": plan.model_dump(mode="json")},
                        decision={
                            "state": "REJECTED" if blocked else "PENDING_EVALUATION",
                            "flags": flags,
                            "corrections": corrections,
                            "planner_stage": stage,
                        },
                    )
                    session.add(row)
                    if not blocked:
                        save_media(session, row, plan, offered)
                        keys.add(plan.key)
                        hooks.add(normalized(plan.hook))
                    existing.append(row)
            accepted = [
                row
                for row in existing
                if not any(flag["severity"] == "BLOCK" for flag in row.decision["flags"])
            ]
            reason = result.no_fit_reason.strip() if result.no_fit_reason else None
            attempt = {
                "outcome": "VALID"
                if accepted
                else "NO_FIT"
                if not result.plans and reason
                else "INVALID",
                "proposed": len(result.plans),
                "accepted": len(accepted),
                "blocking_codes": sorted(
                    {
                        flag["code"]
                        for row in existing
                        for flag in row.decision["flags"]
                        if flag["severity"] == "BLOCK"
                    }
                ),
                "no_fit_reason": reason,
                "treatments": [
                    {
                        "hook": plan.hook,
                        "purpose": plan.purpose,
                        "mechanism": plan.mechanism,
                        "format": plan.format,
                        "aliases": [slot.ref for slot in plan.slots],
                        "caption_deficits": caption_deficits(plan),
                        "blocking_codes": [
                            flag["code"]
                            for flag in row.decision["flags"]
                            if flag["severity"] == "BLOCK"
                        ],
                    }
                    for row in existing[:3]
                    for plan in [Plan.model_validate(row.payload["plan"])]
                ],
            }
            run.diagnostics = {
                **run.diagnostics,
                "planner_attempts": {**run.diagnostics.get("planner_attempts", {}), stage: attempt},
            }
            logger.info(
                "creative_plans_validated run_id=%s stage=%s outcome=%s proposed=%s accepted=%s",
                run.id,
                stage,
                attempt["outcome"],
                attempt["proposed"],
                attempt["accepted"],
            )
            return accepted, attempt

    def prepare_recovery(self, claim, attempt):
        """Authorize one fresh plan only if a separate evaluation still fits."""
        with self.factory.begin() as session:
            run = self.owned(session, claim)
            saved = session.get(CreativeRunCall, (run.id, "RECOVERY"))
            if saved and saved.state != "SUCCEEDED":
                raise DomainError(
                    saved.error_code or "ENGINE_RECOVERY_INTERRUPTED",
                    "The recovery request could not be resumed",
                )
            existing = run.diagnostics.get("recovery_payload")
            if existing:
                return existing
            if run.inputs.get("third_call") == "REFINEMENT":
                run.diagnostics = {
                    **run.diagnostics,
                    "refinement": {"status": "INCONCLUSIVE_NO_VALID_BASELINE"},
                }
                return None
            if run.inputs["requests"] < 3:
                state = "SKIPPED_REQUEST_LIMIT"
            else:
                payload = recovery_payload(run, attempt, self.settings)
                initial = session.get(CreativeRunCall, (run.id, "PLANNER"))
                evaluator_limit = run.inputs["input_tokens"][1] + run.inputs["output_tokens"][1]
                try:
                    reserved = initial.reserved_tokens + reservation(run, "RECOVERY", payload)
                except DomainError:
                    state = "SKIPPED_INPUT_LIMIT"
                else:
                    if reserved + evaluator_limit <= run.inputs["token_budget"]:
                        run.diagnostics = {
                            **run.diagnostics,
                            "recovery": "AUTHORIZED",
                            "recovery_payload": payload,
                            "recovery_new_aliases": sorted(
                                payload["media"].keys()
                                - run.diagnostics["planner_payload"]["media"].keys()
                            ),
                        }
                        return payload
                    state = "SKIPPED_TOKEN_LIMIT"
            run.diagnostics = {**run.diagnostics, "recovery": state}
            return None

    async def plan_candidates(self, claim, run, provider):
        try:
            initial = await self.call(
                claim, provider, "PLANNER", run.diagnostics["planner_payload"], run.catalogue
            )
        except DomainError as error:
            if error.code not in INVALID_MODEL_OUTPUT:
                raise
            rows = []
            attempt = {"outcome": "INVALID_RESPONSE", "blocking_codes": [error.code]}
            with self.factory.begin() as session:
                saved = self.owned(session, claim)
                saved.diagnostics = {**saved.diagnostics, "planner_attempts": {"PLANNER": attempt}}
        else:
            rows, attempt = self.checkpoint_plans(claim, initial, "PLANNER")
        if rows:
            return rows
        recovery = self.prepare_recovery(claim, attempt)
        if recovery:
            result = await self.call(claim, provider, "RECOVERY", recovery, run.catalogue)
            rows, attempt = self.checkpoint_plans(claim, result, "RECOVERY")
        if not rows:
            with self.factory.begin() as session:
                saved = self.owned(session, claim)
                outcome = {
                    "NO_FIT": "NO_CREATIVE_FIT",
                    "INVALID_RESPONSE": "MODEL_OUTPUT_INVALID",
                    "INVALID": "PLAN_VALIDATION_FAILED",
                }[attempt["outcome"]]
                self.finish(saved, outcome)
        return rows

    def refinement_failure(self, claim, error):
        """Close an optional failed dispatch without losing the committed baseline."""
        code = error.code if isinstance(error, DomainError) else "ENGINE_REFINEMENT_FAILED"
        logger.warning(
            "creative_refinement_unavailable run_id=%s code=%s type=%s",
            claim[0],
            code,
            type(error).__name__,
        )
        with self.factory.begin() as session:
            run = self.owned(session, claim)
            pending = session.get(CreativeRunCall, (run.id, "REFINEMENT"))
            if pending and pending.state == "DISPATCHING":
                pending.state, pending.error_code, pending.finished_at = "UNKNOWN", code, now()
            return (
                {
                    **run.diagnostics.get("refinement", {}),
                    "status": "UNAVAILABLE",
                    "error_code": code,
                },
                None,
                None,
                {},
            )

    async def refine(self, claim, provider, run, rows, plans, evaluation):
        """Choose the highest scoring comparable plan, preferring playable baselines."""
        assessments = evaluation_map(evaluation, (p.key for p in plans))
        if any(a.scores is None for a in assessments.values()):
            return {"status": "INCONCLUSIVE_MISSING_SCORES"}, None, None, {}
        eligible = [
            (row, plan)
            for row, plan in zip(rows, plans, strict=True)
            if assessments[plan.key].copy_grounding != "UNSUPPORTED"
        ]
        if not eligible:
            return {"status": "INCONCLUSIVE_NO_COMPARABLE_BASELINE"}, None, None, {}
        row, baseline = max(
            eligible,
            key=lambda pair: (
                bool(can_auto_draft(pair[0], run)),
                quality_rank(assessments[pair[1].key]),
            ),
        )
        report = {"baseline_candidate": row.candidate_key}
        with self.factory.begin() as session:
            saved = self.owned(session, claim)
            saved.diagnostics = {**saved.diagnostics, "refinement": report}
        initial = assessments[baseline.key]
        payload = refinement_payload(run, baseline, initial, row.decision["flags"])
        result = await self.call(claim, provider, "REFINEMENT", payload, run.catalogue)
        report = {**report, "status": result.decision, "reason": result.reason}
        if result.revision is None:
            return report, None, None, {}
        return report, result, baseline, stage_catalogue(run.catalogue, payload)

    def record_refinement(self, session, run, evidence, assessments, run_plans):
        """Keep the revised draft and judge it against the exact saved baseline."""
        report, result, baseline, offered = evidence
        if result is None:
            return report, None
        plan, corrections = normalize_format(result.revision)
        final = result.final_assessment
        flags = validate_plan(
            plan,
            run.research,
            offered,
            require_reaction_audio=run.inputs.get("require_reaction_audio", False),
        )
        if default_foreground_audio(plan, offered)[1]:
            # The third call judged the exact proposed creative. Preserve the baseline instead
            # of changing the soundtrack after its final assessment.
            flags.append({"code": "FOREGROUND_AUDIO_DEFAULT_REQUIRED", "severity": "BLOCK"})
        if plan.key != baseline.key or final.key != plan.key:
            flags.append({"code": "REFINEMENT_KEY_MISMATCH", "severity": "BLOCK"})
        cited = set(baseline.evidence_ids).union(*(claim.evidence_ids for claim in baseline.claims))
        revision_cites = set(plan.evidence_ids).union(
            *(claim.evidence_ids for claim in plan.claims)
        )
        if revision_cites - cited:
            flags.append({"code": "REFINEMENT_EVIDENCE_NOT_OFFERED", "severity": "BLOCK"})
        blocked = any(flag["severity"] == "BLOCK" for flag in flags)
        state = "REJECTED" if blocked else decide(plan, final, flags)
        initial = assessments[baseline.key]
        old_flags = next(
            entry.decision["flags"]
            for entry in run_plans
            if entry.candidate_key == report["baseline_candidate"]
        )
        improved = (
            result.decision == "IMPROVED"
            and state != "REJECTED"
            and (state == "SELECTED" or decide(baseline, initial, old_flags) != "SELECTED")
            and refinement_gain(baseline, plan, initial, final)
        )
        report = {
            **report,
            "status": "IMPROVED"
            if improved
            else ("REVISION_INVALID" if blocked else "NO_IMPROVEMENT"),
            "revised_candidate": "refinement-1",
        }
        row = CreativePlanRevision(
            run_id=run.id,
            candidate_key="refinement-1",
            payload={"plan": plan.model_dump(mode="json")},
            decision={
                "state": state if improved else "REJECTED",
                "flags": flags,
                "corrections": corrections,
                "evaluation": final.model_dump(mode="json"),
                "creative_weaknesses": sorted(creative_weaknesses(plan, final)),
                "planner_stage": "REFINEMENT",
            },
        )
        session.add(row)
        if not blocked:
            save_media(session, row, plan, offered)
        return report, row if improved else None

    def claim_free_drafts(self, session, run, evaluated, assessments):
        """Save checked nonfactual rewrites separately from the original assessments."""
        if run.inputs["intended_use"] != "PRIVATE_DRAFT":
            return []
        replacements = []
        for row in evaluated:
            original = Plan.model_validate(row.payload["plan"])
            assessment = assessments[original.key]
            copy = getattr(assessment, "claim_free_copy", None)
            if assessment.copy_grounding != "UNSUPPORTED" or copy is None:
                continue
            beats = [beat for beat in original.beats if beat.caption is not None]
            if len(beats) != len(copy.captions):
                continue
            for beat, caption in zip(beats, copy.captions, strict=True):
                beat.caption = caption
            plan = original.model_copy(
                update={
                    "hook": copy.captions[0],
                    "payoff": copy.payoff,
                    "claims": [],
                    "alternative_hooks": [],
                }
            )
            source_payload = run.diagnostics[
                "recovery_payload"
                if row.decision["planner_stage"] == "RECOVERY"
                else "planner_payload"
            ]
            offered = stage_catalogue(run.catalogue, source_payload)
            flags = validate_plan(plan, run.research, offered)
            review = assessment.model_dump(mode="json")
            review.update(copy_grounding="REVIEW", claim_free_copy=None)
            if private_render_block(plan, review, flags, run.research):
                continue
            if Plan.model_validate(row.payload["plan"]).hook == plan.hook and all(
                current.caption == previous.caption
                for current, previous in zip(
                    plan.beats, Plan.model_validate(row.payload["plan"]).beats, strict=True
                )
            ):
                continue
            draft = CreativePlanRevision(
                run_id=run.id,
                candidate_key=f"claim-free-{row.candidate_key}",
                payload={"plan": plan.model_dump(mode="json")},
                decision={
                    "state": "NEEDS_REVIEW",
                    "flags": flags,
                    "evaluation": review,
                    "creative_weaknesses": row.decision["creative_weaknesses"],
                    "planner_stage": "EVALUATOR_ALTERNATIVE",
                    "reason": copy.reason,
                    "source_candidate": row.candidate_key,
                },
            )
            session.add(draft)
            save_media(session, draft, plan, offered)
            replacements.append(draft)
        return replacements

    def checkpoint_evaluation(self, claim, rows, result, refinement=None, *, baseline_only=False):
        """Finish selection and atomically queue permitted private drafts."""
        from app.video.layered import enqueue_v2

        plans = {
            row.payload["plan"]["key"]: Plan.model_validate(row.payload["plan"]) for row in rows
        }
        assessments = evaluation_map(result, plans)
        with self.factory() as session:
            initial = session.get(CreativeRun, claim[0])
            # Preserve brand -> campaign -> run ordering for approval and rendering.
            RunService(session, self.settings).current(initial, lock=True)
            run = self.owned(session, claim)
            selected, review, evaluated = [], [], []
            for saved in rows:
                row = session.get(CreativePlanRevision, (saved.plan_id, saved.revision))
                plan = plans[row.payload["plan"]["key"]]
                assessment = assessments[plan.key]
                state = decide(plan, assessment, row.decision["flags"])
                row.decision = {
                    **row.decision,
                    "state": state,
                    "evaluation": assessment.model_dump(mode="json"),
                    "creative_weaknesses": sorted(creative_weaknesses(plan, assessment)),
                }
                evaluated.append(row)
                if state == "SELECTED":
                    selected.append(row)
                elif state == "NEEDS_REVIEW":
                    review.append(row)
            if baseline_only:
                session.commit()
                return evaluated
            refined = None
            if refinement is not None:
                try:
                    with session.begin_nested():
                        report, refined = self.record_refinement(
                            session, run, refinement, assessments, evaluated
                        )
                except Exception as error:
                    logger.warning(
                        "creative_refinement_save_failed run_id=%s type=%s",
                        run.id,
                        type(error).__name__,
                    )
                    report = {
                        **refinement[0],
                        "status": "UNAVAILABLE",
                        "error_code": "ENGINE_REFINEMENT_FAILED",
                    }
                    refined = None
                run.diagnostics = {**run.diagnostics, "refinement": report}
            renders, errors = [], []
            if run.inputs["auto_render"] and run.inputs["intended_use"] == "PRIVATE_DRAFT":
                limit = run.inputs["max_auto_renders"]

                def render_priority(row):
                    audible_reaction = any(
                        slot["role"] in {"FOREGROUND", "PICTURE"}
                        and slot["audio"] in {"ORIGINAL", "DIALOGUE"}
                        for slot in row.payload["plan"]["slots"]
                    )
                    return (
                        bool(run.inputs.get("require_reaction_audio") and audible_reaction),
                        draft_rank(row),
                    )

                auto_drafts = sorted(
                    (row for row in evaluated if can_auto_draft(row, run)),
                    key=render_priority,
                    reverse=True,
                )
                if refinement and (baseline := report.get("baseline_candidate")):
                    auto_drafts = [row for row in auto_drafts if row.candidate_key == baseline]
                if not auto_drafts and limit > 0:
                    auto_drafts = sorted(
                        self.claim_free_drafts(session, run, evaluated, assessments),
                        key=draft_rank,
                        reverse=True,
                    )
                if refined is not None and limit > 0 and can_auto_draft(refined, run):
                    auto_drafts.append(refined)
                for row in auto_drafts:
                    if row is not refined and len(renders) >= limit:
                        continue
                    try:
                        with session.begin_nested():
                            renders.append(
                                str(enqueue_v2(session, self.settings, run, row, "automatic").id)
                            )
                    except DomainError as exc:
                        errors.append({"plan_id": str(row.plan_id), "code": exc.code})
            run.diagnostics = {
                **run.diagnostics,
                "overlap_groups": result.overlap_groups,
                "evaluator_no_fit": result.no_fit_reason,
                "auto_render_jobs": renders,
                "auto_render_errors": errors,
            }
            if refined is not None:
                (selected if refined.decision["state"] == "SELECTED" else review).append(refined)
            if renders:
                outcome = "READY"
            elif errors:
                outcome = "RENDER_PREPARATION_FAILED"
            elif (
                run.inputs["intended_use"] == "PRIVATE_DRAFT"
                and run.inputs["auto_render"]
                and run.inputs["max_auto_renders"]
            ):
                outcome = "NO_CREATIVE_FIT"
            else:
                outcome = "READY" if selected else "NEEDS_REVIEW" if review else "NO_CREATIVE_FIT"
            self.finish(run, outcome)
            session.commit()

    async def process_once(self):
        claim = self.claim()
        if not claim:
            return False
        try:
            with self.factory() as db:
                candidate = db.get(CreativeRun, claim[0])
                hooks = bool(candidate.inputs.get("hook_selection"))
            if hooks:
                from app.ugc.adapt import process

                await process(self, claim, candidate)
                return True
            stock_outcome = await asyncio.to_thread(self.prepare_background, claim)
            run = self.preflight(claim, stock_outcome)
            if not run:
                return True
            provider = self.bind(run)
            rows = await self.plan_candidates(claim, run, provider)
            if rows:
                plans = [Plan.model_validate(row.payload["plan"]) for row in rows]
                payload = evaluation_payload(
                    run,
                    plans,
                    {
                        plan.key: row.decision["flags"]
                        for plan, row in zip(plans, rows, strict=True)
                    },
                    run.catalogue,
                )
                evaluation = await self.call(claim, provider, "EVALUATOR", payload, run.catalogue)
                refinement = None
                if run.inputs.get("third_call") == "REFINEMENT":
                    baseline = self.checkpoint_evaluation(
                        claim, rows, evaluation, baseline_only=True
                    )
                    try:
                        refinement = await self.refine(
                            claim, provider, run, baseline, plans, evaluation
                        )
                    except Exception as error:
                        refinement = self.refinement_failure(claim, error)
                self.checkpoint_evaluation(claim, rows, evaluation, refinement)
        except Exception as exc:
            code = exc.code if isinstance(exc, DomainError) else "ENGINE_PIPELINE_FAILED"
            logger.warning(
                "creative_run_failed run_id=%s code=%s type=%s", claim[0], code, type(exc).__name__
            )
            with self.factory.begin() as session:
                try:
                    run = self.owned(session, claim)
                except DomainError:
                    return True
                dispatched = session.scalar(
                    select(CreativeRunCall).where(
                        CreativeRunCall.run_id == run.id, CreativeRunCall.state == "DISPATCHING"
                    )
                )
                if dispatched:
                    dispatched.state, dispatched.error_code, dispatched.finished_at = (
                        "UNKNOWN",
                        code,
                        now(),
                    )
                saved_plan = session.scalar(
                    select(CreativePlanRevision.plan_id)
                    .where(
                        CreativePlanRevision.run_id == run.id,
                        CreativePlanRevision.decision["state"].astext == "PENDING_EVALUATION",
                    )
                    .limit(1)
                )
                if code in INVALID_MODEL_OUTPUT and not saved_plan:
                    outcome = "MODEL_OUTPUT_INVALID"
                elif code.startswith("ENGINE_MEDIA_") or code in {
                    "ENGINE_MOMENT_CHANGED",
                    "ENGINE_TRANSCRIPT_CHANGED",
                }:
                    outcome = "MEDIA_UNAVAILABLE"
                else:
                    outcome = "PARTIAL" if saved_plan else "FAILED"
                self.finish(
                    run,
                    outcome,
                    {
                        "code": code,
                        "message": "Planning stopped. Saved results are available for review.",
                    },
                )
        return True
