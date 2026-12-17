"""An opt-in, single-stage creative run. No imagery, audio, URLs or transcripts are sent."""

import re
from uuid import UUID

from pydantic import Field, StrictBool

from app.api.routes import extraction_binding
from app.creative.engine.models import CreativeRun
from app.creative.engine.retrieval import check_live
from app.creative.engine.schemas import RequestKey, RunRequest
from app.creative.engine.service import RunService
from app.creative.service import require
from app.errors import DomainError
from app.media_library.intake import digest_json
from app.media_library.schemas import Record
from app.models import Profile

from .hooks import acceptable, terms
from .matching import domains
from .planner import check, selection


class Adapt(Record):
    key: RequestKey
    revision: int = Field(ge=1)
    campaign: UUID | None = None
    footage: UUID
    demo: UUID | None = None
    seconds: int = Field(ge=3, le=60)
    commercial: bool = False
    allow_inference: StrictBool


def signature(body):
    return digest_json([str(body.footage), str(body.demo), body.seconds, body.commercial])


def enabled(config):
    return config.ugc_hook_inference_enabled and config.creative_engine_inference_requests > 0


def queue(db, config, brand_id, body):
    check(body.allow_inference, "Explicit approval required for one model request")
    _, clip, demo, _, key = selection(db, config, brand_id, body)
    match = clip["matches"][key]
    fallback = dict(status="fallback", hooks=list(clip["hooks"][key]))
    if not enabled(config) or db.get(Profile, brand_id).status != "CONFIRMED":
        return dict(fallback, reason="HOOK_INFERENCE_DISABLED")
    request = RunRequest(
        request_key="hooks." + digest_json([str(config.creative_workspace_id), body.key]),
        expected_revision=body.revision,
        inference_requests=1,
        duration_seconds=None if body.campaign else body.seconds,
        channel=None if body.campaign else "Instagram",
        intended_use="COMMERCIAL" if body.commercial else "PRIVATE_DRAFT",
    )
    try:
        binding = extraction_binding(request, marketing_only=True)
    except DomainError as exc:
        return dict(fallback, reason=exc.code)
    run = RunService(db, config).submit(
        request, binding, brand_id=brand_id, campaign_id=body.campaign
    )
    if "hook_selection" in run.inputs:
        check(
            run.inputs["hook_selection"] == signature(body), "Use a new key for different footage"
        )
        return status(db, run)
    check(
        run.research and run.research["brief"]["duration_seconds"] == body.seconds,
        "Review the saved brief and duration",
    )
    context = clip["context"]
    request_data = dict(
        media={},
        context={k: v for k, v in context.items() if k != "vocabulary"},
        creator={
            k: v
            for k, v in clip["moment"].items()
            if k not in ("feature", "problem", "benefit", "angles")
        },
        demo=demo["moment"] if demo else None,
        patterns=match["patterns"],
        preferred_angles=match["cues"],
        opening_ms=match["window_ms"],
        evidence=[
            i["text"][:300]
            for i in run.research["items"]
            if i.get("capability") and i["kind"] not in ("CUSTOMER_OPINION", "AI_HYPOTHESIS")
        ][:8],
        restrictions=run.research["restrictions"],
    )
    run.inputs = dict(
        run.inputs,
        hook_selection=signature(body),
        hook_context=request_data,
        hook_fallback=fallback["hooks"],
        output_tokens=[min(850, run.inputs["output_tokens"][0]), run.inputs["output_tokens"][1]],
    )
    run.catalogue = {
        i["kind"]: {
            field: i[field] for field in ("file", "asset_id", "grant_digest", "analysis_id")
        }
        for i in [clip, demo]
        if i
    }
    db.commit()
    return status(db, run)


def evaluate(payload, result):
    """Keep distinct, grounded situations. Product claims belong in a reviewed payoff."""
    patterns = {r["id"]: r["category"] for r in payload["patterns"]}
    context = payload["context"]
    topic = set(context["areas"])
    words = terms(
        [
            context["description"],
            context["capabilities"],
            context["problems"],
            payload["demo"],
            payload["evidence"],
        ]
    ) - {
        "time",
        "phone",
        "people",
        "help",
        "helps",
        "screen",
        "more",
        "make",
        "mobile",
        "application",
        "get",
        "how",
        "when",
        "why",
    }
    accepted = {}
    preferred = payload["preferred_angles"]

    def priority(candidate):
        # Prefer matching reactions, then concrete details of this demonstration.
        return (
            patterns.get(candidate.pattern_id) in preferred,
            len(terms(candidate.text) & terms(payload["demo"])),
            len(terms(candidate.text) & words),
        )

    for candidate in sorted(result.hooks, key=priority, reverse=True):
        text = candidate.text.strip()
        category = patterns.get(candidate.pattern_id)
        if not category or category in {r["category"] for r in accepted.values()}:
            continue
        if not acceptable(text, payload["opening_ms"], accepted):
            continue
        if not (domains(text) & topic or terms(text) & words):
            continue
        if topic and domains(text) - topic:
            continue
        if len(text.split()) < 4 or re.search(r"\s{2,}|[!?]{2,}|\b(\w+)\s+\1\b", text, re.I):
            continue
        if context["brand"] and re.search(r"\b" + re.escape(context["brand"]) + r"\b", text, re.I):
            continue
        if re.search(
            r"\b(customers?|always|installs?|download|profits?|cured?|reviews?|"
            r"said|says|eliminates?|increases?|transforms?|reduces?|fixes?)\b",
            text,
            re.I,
        ):
            continue
        if not (
            text.endswith("?")
            or text.casefold().startswith(
                ("pov:", "when ", "that moment ", "me ", "imagine ", "you ")
            )
        ):
            continue
        blocked = payload["restrictions"]
        if any(
            v and v.casefold() in text.casefold()
            for k in ("prohibited_terms", "prohibited_claims")
            for v in blocked.get(k, [])
        ):
            continue
        accepted[text] = dict(method="llm", pattern=candidate.pattern_id, category=category)
    return accepted


async def process(worker, claim, run):
    if not enabled(worker.settings):
        raise DomainError("HOOK_INFERENCE_DISABLED", "Use local hooks", 422)
    payload = run.inputs["hook_context"]
    result = await worker.call(claim, worker.bind(run), "HOOKS", payload, {})
    accepted = evaluate(payload, result)
    with worker.factory.begin() as db:
        current = worker.owned(db, claim)
        current.diagnostics = dict(current.diagnostics, adapted_hooks=accepted)
        worker.finish(current, "READY" if accepted else "NO_CREATIVE_FIT")


def status(db, run):
    check("hook_selection" in run.inputs, "Hook batch unavailable")
    if run.status != "FINISHED":
        return dict(status="pending", id=run.id)
    if accepted := run.diagnostics.get("adapted_hooks"):
        for asset in run.catalogue.values():
            check_live(db, run, asset)
        return dict(status="ready", hooks=list(accepted), id=run.id)
    return dict(
        status="fallback",
        hooks=run.inputs["hook_fallback"],
        reason=(run.error or {}).get("code", "HOOK_QUALITY"),
        id=run.id,
    )


def verified_hooks(db, run, draft):
    source = require(db, CreativeRun, draft.hook_run)
    check(
        source.status == "FINISHED"
        and source.outcome == "READY"
        and source.brand_id == run.brand_id
        and source.campaign_id == run.campaign_id
        and source.inputs.get("workspace_id") == run.inputs.get("workspace_id")
        and source.brand_revision == run.brand_revision
        and source.brief_revision == run.brief_revision
        and source.inputs.get("hook_selection") == signature(draft),
        "Hook selection changed",
    )
    return {
        text: dict(meta, run_id=str(source.id), model=source.inputs["model"])
        for text, meta in source.diagnostics.get("adapted_hooks", {}).items()
    }
