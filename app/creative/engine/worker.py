"""Lease the shared creative pipeline and checkpoint each potentially billed request."""

import asyncio
import copy
import logging
import time
from datetime import timedelta
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import select

from app.creative.engine.inference import STAGES, evaluation_payload, planner_payload, reservation
from app.creative.engine.models import CreativePlanRevision, CreativeRun, CreativeRunCall
from app.creative.engine.retrieval import catalog, check_live
from app.creative.engine.schemas import Plan
from app.creative.engine.service import RunService, approval, save_media
from app.creative.engine.validation import decide, evaluation_map, validate_plan
from app.creative.validation import normalized
from app.errors import DomainError
from app.media_library.intake import digest_json
from app.models import now

logger = logging.getLogger(__name__)
PRIVATE_DRAFT_REVIEW_FLAGS = {"BRAND_RULES_REVIEW", "PROVISIONAL_BRAND_SUPPORT"}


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
            run.lease_until = now() + timedelta(
                seconds=max(self.settings.job_lease_seconds, sum(run.inputs["timeouts"]) + 90)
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
        schema, prompt, provider_stage = STAGES[stage]
        with self.factory.begin() as session:
            run = self.owned(session, claim)
            previous = session.get(CreativeRunCall, (run.id, stage))
            if previous and previous.state == "SUCCEEDED":
                return schema.model_validate(previous.result)
            RunService(session, self.settings).current(run)
            for ref in payload["media"]:
                check_live(session, run, catalogue[ref], transfer=True)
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

    def preflight(self, claim):
        """Freeze just the aliases actually sent, with counts for omitted candidates."""
        with self.factory.begin() as session:
            run = self.owned(session, claim)
            RunService(session, self.settings).current(run)
            if run.catalogue is None:
                items, diagnostics = catalog(session, run, self.settings)
                payload = planner_payload(run, items, self.settings)
                run.catalogue = {key: items[key] for key in payload["media"]}
                run.diagnostics = {
                    **run.diagnostics,
                    "retrieval": {
                        **diagnostics,
                        "included": list(run.catalogue),
                        "omitted_by_context": len(items) - len(run.catalogue),
                    },
                    "schema_version": 1,
                    "build_revision": self.settings.app_build_revision or None,
                    "planner_payload": payload,
                }
            run.stage = "PLANNER"
            if not any(key.startswith(("m", "b")) for key in run.catalogue):
                self.finish(run, "NO_ELIGIBLE_MEDIA")
                return None
            if run.inputs["requests"] == 0:
                self.finish(run, "PREFLIGHT_READY")
                return None
            return run

    def checkpoint_plans(self, claim, result):
        """Retain actual candidates, including rejects and their blocking reasons."""
        with self.factory.begin() as session:
            run = self.owned(session, claim)
            existing = list(
                session.scalars(
                    select(CreativePlanRevision).where(CreativePlanRevision.run_id == run.id)
                )
            )
            if not existing:
                keys, hooks = set(), set()
                for index, plan in enumerate(result.plans, 1):
                    flags = validate_plan(plan, run.research, run.catalogue)
                    if plan.key in keys or normalized(plan.hook) in hooks:
                        flags.append({"code": "DUPLICATE_PLAN", "severity": "BLOCK"})
                    if index > run.diagnostics["planner_payload"]["max_plans"]:
                        flags.append({"code": "PLAN_LIMIT", "severity": "BLOCK"})
                    blocked = any(flag["severity"] == "BLOCK" for flag in flags)
                    row = CreativePlanRevision(
                        run_id=run.id,
                        candidate_key=str(index),
                        payload={"plan": plan.model_dump(mode="json")},
                        decision={
                            "state": "REJECTED" if blocked else "PENDING_EVALUATION",
                            "flags": flags,
                        },
                    )
                    session.add(row)
                    if not blocked:
                        save_media(session, row, plan, run.catalogue)
                        keys.add(plan.key)
                        hooks.add(normalized(plan.hook))
                    existing.append(row)
            accepted = [row for row in existing if row.decision["state"] == "PENDING_EVALUATION"]
            if not accepted:
                run.diagnostics = {**run.diagnostics, "planner_no_fit": result.no_fit_reason}
                self.finish(run, "NO_CREATIVE_FIT")
            return accepted

    def checkpoint_evaluation(self, claim, rows, result):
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
            selected, review = [], []
            for saved in rows:
                row = session.get(CreativePlanRevision, (saved.plan_id, saved.revision))
                plan = plans[row.payload["plan"]["key"]]
                assessment = assessments[plan.key]
                state = decide(plan, assessment, row.decision["flags"])
                row.decision = {
                    **row.decision,
                    "state": state,
                    "evaluation": assessment.model_dump(mode="json"),
                }
                if state == "SELECTED":
                    selected.append(row)
                elif state == "NEEDS_REVIEW":
                    review.append(row)
            renders, errors = [], []
            if run.inputs["auto_render"] and run.inputs["intended_use"] == "PRIVATE_DRAFT":
                auto_drafts = list(selected)
                if run.inputs.get("allow_reviewable_draft"):
                    auto_drafts.extend(
                        row
                        for row in review
                        if row.decision["evaluation"]["decision"] == "SELECT"
                        and row.decision["evaluation"]["copy_grounding"] == "SUPPORTED"
                        and {flag["code"] for flag in row.decision["flags"]}
                        <= PRIVATE_DRAFT_REVIEW_FLAGS
                    )
                for row in auto_drafts[: run.inputs["max_auto_renders"]]:
                    try:
                        with session.begin_nested():
                            row.approval = approval(run, row, "AUTO_PRIVATE_DRAFT_POLICY")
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
            self.finish(
                run, "READY" if selected else "NEEDS_REVIEW" if review else "NO_CREATIVE_FIT"
            )
            session.commit()

    async def process_once(self):
        claim = self.claim()
        if not claim:
            return False
        try:
            run = self.preflight(claim)
            if not run:
                return True
            provider = self.bind(run)
            output = await self.call(
                claim, provider, "PLANNER", run.diagnostics["planner_payload"], run.catalogue
            )
            rows = self.checkpoint_plans(claim, output)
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
                self.checkpoint_evaluation(claim, rows, evaluation)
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
                saved = session.get(CreativeRunCall, (run.id, "PLANNER"))
                self.finish(
                    run,
                    "PARTIAL" if saved and saved.state == "SUCCEEDED" else "FAILED",
                    {
                        "code": code,
                        "message": "Planning stopped. Saved results are available for review.",
                    },
                )
        return True
