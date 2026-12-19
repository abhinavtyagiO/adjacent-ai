"""Build a reviewed, zero-inference candidate in the normal creative run transaction."""

import math
from collections import Counter
from uuid import UUID

from pydantic import Field, StrictBool
from sqlalchemy import select

from app.creative.engine.models import CreativePlanMedia, CreativePlanRevision, CreativeRun
from app.creative.engine.schemas import Copy, Plan, RequestKey, RunRequest
from app.creative.engine.service import RunService, approval, save_media
from app.creative.engine.validation import proof_scope, validate_plan
from app.creative.models import Campaign
from app.creative.service import require
from app.errors import DomainError
from app.media_library.intake import digest_json
from app.media_library.schemas import Record
from app.models import Brand, Profile, now
from app.video.captions import minimum_frames
from app.video.layered import HookStyle, enqueue_v2

from .hooks import observed_categories, structures, suggestions, terms
from .library import catalogue
from .matching import assess, context_for, domains, opening_ms
from .ranking import priors


class HookChoice(Record):
    presented: list[Copy] = Field(max_length=12)
    selected: Copy | None = None
    edited: StrictBool = False


class Draft(Record):
    choice: HookChoice | None = None
    caption_y: float | None = Field(None, gt=0, lt=1)
    style: HookStyle | None = None
    manual_demo: StrictBool = False
    key: RequestKey
    revision: int = Field(ge=1)
    campaign: UUID | None = None
    parent: UUID | None = None
    supporting: Copy | None = None
    opening: int | None = Field(None, ge=2, le=60)
    clip_offset: int = Field(0, ge=0)
    demo_offset: int = Field(0, ge=0)
    hook_run: UUID | None = None
    footage: UUID
    demo: UUID | None = None
    music: UUID | None = None
    hook: Copy
    seconds: int = Field(ge=3, le=60)
    variations: int = Field(ge=1, le=5, default=1)
    rotate: StrictBool = False
    approved: StrictBool
    commercial: StrictBool = False


def check(ok, message):
    if not ok:
        raise DomainError("UGC_SELECTION", message, 422)


def options(db, config, brand_id, campaign_id=None, commercial=False, seconds=None):
    brand = require(db, Brand, brand_id)
    profile = db.get(Profile, brand_id)
    check(profile, "Save a brand profile")
    campaign = require(db, Campaign, campaign_id) if campaign_id else None
    check(not campaign or campaign.brand_id == brand_id, "Campaign unavailable")
    defaults = profile.sections.get("marketing_defaults") or {}
    brief = campaign.brief if campaign else {"cta": defaults.get("preferred_cta")}
    workspace = str(config.creative_workspace_id) if config.creative_workspace_id else None
    inputs = dict(
        workspace_id=workspace,
        intended_use="COMMERCIAL" if commercial else "PRIVATE_DRAFT",
        channel=brief.get("target_platform") or "Instagram",
        region=brief.get("region"),
    )
    items = list(catalogue(db, brand_id, inputs))
    uses = Counter(
        db.scalars(
            select(CreativePlanMedia.asset_id)
            .join(
                CreativePlanRevision,
                (CreativePlanRevision.plan_id == CreativePlanMedia.plan_id)
                & (CreativePlanRevision.revision == CreativePlanMedia.revision),
            )
            .join(CreativeRun)
            .where(
                CreativeRun.brand_id == brand_id,
                CreativeRun.inputs["workspace_id"].astext == workspace,
            )
        )
    )
    pool = structures(db)
    context = context_for(profile, brief, brand)
    prior = priors(db, context, brand_id, workspace)
    history = observed_categories(db, brand_id, workspace, context)
    for i in items:
        if i["kind"] != "footage":
            continue
        i.update(cta=brief.get("cta"), hooks={}, matches={}, recommended=bool(context["areas"]))
        for d in [None, *[x for x in items if x["kind"] == "demo" and x["preview"]]]:
            duration = (
                brief.get("duration_seconds")
                or seconds
                or min(8 if d else 6, (i["available"] + (d["available"] if d else 0)) // 1000)
            )
            match = assess(i, d, context, uses[UUID(i["asset_id"])], duration, brief.get("cta"))
            if not match:
                continue
            key = d["asset_id"] if d else ""
            hooks, patterns = suggestions(
                db, context, match, i["moment"], d["moment"] if d else {}, history, pool, prior
            )
            i["hooks"][key] = hooks
            i["matches"][key] = dict(match, patterns=patterns)
        i["context"] = context
    return sorted(
        items,
        key=lambda item: max((m["total"] for m in item.get("matches", {}).values()), default=-100),
        reverse=True,
    )


def selection(db, config, brand_id, draft):
    items = options(db, config, brand_id, draft.campaign, draft.commercial, draft.seconds)

    def get(uid, kind):
        item = next((i for i in items if i["asset_id"] == str(uid) and i["kind"] == kind), None)
        check(item, "Select available " + kind)
        return item

    clip = get(draft.footage, "footage")
    demo = get(draft.demo, "demo") if draft.demo else None
    key = str(draft.demo or "")
    check(clip["preview"] and (not demo or demo["preview"]), "Preview permission required")
    if isinstance(draft, Draft) and draft.manual_demo:
        check(
            demo
            and not draft.commercial
            and not draft.rotate
            and draft.variations == 1
            and not draft.hook_run,
            "Manual pairing requires one private version",
        )
        if key not in clip["matches"]:
            check(
                opening_ms(draft.seconds, clip, demo, clip.get("cta")) > 0,
                "Adjust the scene lengths to fit both recordings",
            )
            clip["matches"][key] = {"manual": True}
            clip["hooks"][key] = clip["hooks"].get("", {})
    check(key in clip["matches"], "Choose a compatible activity, recording and duration")
    music = get(draft.music, "music") if getattr(draft, "music", None) else None
    if isinstance(draft, Draft):
        for item, offset in [(clip, draft.clip_offset), (demo, draft.demo_offset)]:
            if not item:
                continue
            item["start"] += offset
            item["available"] -= offset
            check(item["available"] > 0, "Choose an earlier trim point")
    return items, clip, demo, music, key


def interval(start, end):
    return dict(start_ms=start, end_ms=end)


def build(run, clip, demo, music, hook, pattern, index):
    brief = run.research["brief"]
    total = brief["duration_seconds"] * 1000
    cta = brief.get("cta") or run.inputs.get("supporting")
    read = math.ceil(minimum_frames(hook) / 30) * 1000
    tail = math.ceil(minimum_frames(cta) / 30) * 1000 if cta else 1000
    full_hook = not demo and not cta
    split = (
        total - tail
        if full_hook
        else max(read, total - demo["available"] if demo else total - tail)
    )
    check(read <= total, "Shorten the hook or extend the opening")
    split = math.ceil(split / 1000) * 1000
    if demo and run.inputs.get("opening"):
        split = run.inputs["opening"] * 1000
        check(read <= split, "Shorten the hook or extend the opening")
    check(
        split + tail <= total and (split if demo else total) <= clip["available"],
        "Choose a shorter hook or longer footage for this duration",
    )
    slots = []
    selected = {}

    def add(role, ref, item, start, end):
        check(end - start <= item["available"], "Selected source is too short")
        selected[ref] = {k: v for k, v in item.items() if k not in ("matches", "hooks", "context")}
        slots.append(
            dict(
                role=role,
                ref=ref,
                source=interval(item["start"], item["start"] + end - start),
                output=interval(start, end),
                audio="MUTE",
                segment_ids=[],
            )
        )

    add("BACKGROUND", f"b{index + 1}", clip, 0, split if demo else total)
    if demo:
        add("PICTURE", "m1", demo, split, total)
    if music:
        add("MUSIC", "a1", music, 0, total)

    def beat(role, item, start, end, text):
        return dict(
            role=role,
            visual=item["moment"]["activity"],
            output=interval(start, end),
            caption=text,
            caption_time=interval(start, total if full_hook else end) if text else None,
            anchor_ref=None,
            anchor_frame_id=None,
            anchor_output_ms=None,
        )

    evidence = sorted(
        run.research["items"],
        key=lambda i: (
            proof_scope(i) in ("OFFERING", "BRAND", "POSITIONING")
            and (
                not brief["offering_key"]
                and proof_scope(i) != "OFFERING"
                or bool(brief["offering_key"])
                and brief["offering_key"] in (i.get("offering_key"), i.get("family_key"))
            ),
            len(terms(i["text"]) & terms(hook)),
        ),
        reverse=True,
    )
    moment = (demo or clip)["moment"]
    payoff = moment["activity"]
    audience = brief.get("audience")
    origin = "BRIEF" if audience else "HYPOTHESIS"
    proofs = evidence[:5]
    if not audience:
        segments = [
            i
            for i in evidence
            if i["path"].startswith("/customer_personas_and_audience_segments/")
            and i["path"].endswith("/name")
            and 0 < len(i["text"]) <= 180
        ]
        if segments:
            segment = max(
                segments,
                key=lambda i: len(terms(i["text"]) & terms([moment, clip["moment"], hook])),
            )
            audience = segment["text"]
            origin = "BIP"
            if segment not in proofs:
                proofs.append(segment)
    if not audience:
        audience = "People interested in " + (
            moment.get("feature") or clip["moment"].get("feature") or "this activity"
        )

    plan = Plan.model_validate(
        dict(
            key=f"silent-{index}",
            starting_point="MEDIA",
            purpose="Show " + payoff,
            objective=brief.get("objective") or "Awareness",
            audience=audience,
            audience_origin=origin,
            audience_response="Recognize the problem",
            offering_key=brief["offering_key"],
            evidence_ids=[i["id"] for i in proofs],
            format="SILENT_UGC",
            duration_ms=total,
            mechanism=pattern,
            driver="CURIOSITY",
            hook=hook,
            alternative_hooks=[],
            payoff=payoff,
            cta=cta,
            beats=[
                beat("HOOK", clip, 0, split, hook),
                beat("PAYOFF", demo or clip, split, total, cta),
            ],
            slots=slots,
            claims=[],
            fit_reason=clip["moment"]["activity"] + " → " + payoff,
        )
    )
    flags = validate_plan(plan, run.research, selected)
    check(
        not any(f["severity"] == "BLOCK" for f in flags),
        "Review the plan: " + ", ".join(f["code"] for f in flags),
    )
    return plan, selected, flags


def create(db, config, brand_id, draft):
    check(not draft.commercial or draft.variations == 1, "Approve commercial versions individually")
    check(draft.approved, "Review the copy and footage first")
    check(
        not draft.campaign or require(db, Campaign, draft.campaign).brand_id == brand_id,
        "Campaign unavailable",
    )
    if draft.parent:
        parent = require(db, CreativeRun, draft.parent)
        check(parent.brand_id == brand_id and parent.inputs.get("ugc"), "Select a Silent UGC draft")
    request = RunRequest(
        request_key="ugc." + digest_json([str(config.creative_workspace_id), draft.key]),
        expected_revision=draft.revision,
        parent_run_id=draft.parent,
        inference_requests=0,
        duration_seconds=None if draft.campaign else draft.seconds,
        channel=None if draft.campaign else "Instagram",
        intended_use="COMMERCIAL" if draft.commercial else "PRIVATE_DRAFT",
    )
    run = RunService(db, config).submit(request, {}, brand_id=brand_id, campaign_id=draft.campaign)
    fingerprint = digest_json(
        draft.model_dump(
            mode="json",
            exclude={
                k
                for k in (
                    "choice",
                    "supporting",
                    "opening",
                    "demo_offset",
                    "clip_offset",
                    "hook_run",
                    "manual_demo",
                    "caption_y",
                    "style",
                )
                if not getattr(draft, k)
            },
        )
    )
    if run.status == "FINISHED":
        check(
            run.inputs.get("ugc") == fingerprint,
            (run.error or {}).get("message", "Use a new request key"),
        )
        return run.id
    check(
        run.research["brief"]["duration_seconds"] == draft.seconds,
        "Use the saved campaign duration",
    )
    items, clip, demo, music, key = selection(db, config, brand_id, draft)
    check(
        not draft.supporting or not run.research["brief"].get("cta"),
        "Use the saved CTA or remove the extra caption",
    )
    hooks = clip["hooks"][key].copy()
    if draft.hook_run:
        from .adapt import verified_hooks

        hooks = {**verified_hooks(db, run, draft), **hooks}
    if draft.hook not in hooks:
        subject = domains(draft.hook)
        check(
            not subject
            or not clip["context"]["areas"]
            or subject.intersection(clip["context"]["areas"]),
            "Check the hook against the selected product",
        )
    run.inputs = dict(
        run.inputs,
        ugc=fingerprint,
        manual_demo=draft.manual_demo,
        supporting=draft.supporting,
        opening=draft.opening,
        clip_offset=draft.clip_offset,
        demo_offset=draft.demo_offset,
        planner="silent-v2",
        require_reaction_audio=False,
        provider=clip["provider"],
        model=clip["model"],
    )
    candidates = [clip] + (
        [i for i in items if i != clip and key in i.get("hooks", {})]
        if draft.rotate and not draft.clip_offset
        else []
    )
    used = set()
    count = 0
    for hook in dict.fromkeys([draft.hook, *hooks]):
        if count == draft.variations:
            break
        if any(
            len(terms(hook) & terms(prev)) / max(1, len(terms(hook) | terms(prev))) > 0.72
            for prev in used
        ):
            continue
        chosen = candidates[count % len(candidates)]
        if (
            hook not in chosen["hooks"][key]
            or not chosen["preview"]
            or hooks.get(hook, {}).get("method") == "llm"
        ):
            chosen = clip
        lineage = hooks.get(hook, dict(pattern=None, category="custom", method="user"))
        try:
            plan, selected, flags = build(
                run, chosen, demo, music, hook, lineage["category"], count
            )
        except DomainError:
            if not count:
                raise
            continue
        payload = dict(
            plan=plan.model_dump(mode="json"),
            caption_y=draft.caption_y or chosen["moment"]["caption_y"],
            style=draft.style.model_dump() if draft.style else None,
            payoff_y=(demo or chosen)["moment"]["caption_y"],
            variation_group=str(run.id),
            planner="silent-v2",
        )
        payload.update(
            hook_pattern=lineage["pattern"],
            hook_category=lineage["category"],
            hook_generation=lineage,
        )
        match = chosen["matches"][key]
        payload["compatibility"] = {k: v for k, v in match.items() if k != "patterns"}
        payload["angle"] = ((demo or chosen)["moment"].get("angles") or [plan.payoff])[0]
        if lineage["method"] != "user":
            payload["angle"] = lineage["category"]
        row = CreativePlanRevision(
            run_id=run.id,
            candidate_key=plan.key,
            payload=payload,
            decision=dict(state="SELECTED", flags=flags),
        )
        run.catalogue = {**(run.catalogue or {}), **selected}
        row.approval = approval(run, row, "WORKSPACE_OPERATOR")
        db.add(row)
        save_media(db, row, plan, selected)
        render = enqueue_v2(db, config, run, row, f"ugc.{run.id}.{count}")
        from .models import Observation

        # Editorial history is never counted as observed publication performance.
        choice = draft.choice if count == 0 else None
        shown = choice.presented if choice else []
        picked = choice.selected if choice else None
        db.add(
            Observation(
                key=digest_json(["draft", str(row.plan_id), row.revision]),
                plan_id=row.plan_id,
                revision=row.revision,
                data=dict(
                    kind="draft_requested",
                    at=now().isoformat(),
                    recommendation=str(run.id),
                    workspace=run.inputs.get("workspace_id"),
                    brand=str(brand_id),
                    campaign=str(draft.campaign) if draft.campaign else None,
                    presented=[dict(text=t, origin=hooks.get(t)) for t in shown],
                    selected=picked,
                    selected_origin=hooks.get(picked),
                    edited=bool(choice and choice.edited),
                    final=hook,
                    origin=lineage,
                    reaction=chosen["asset_id"],
                    creator=chosen.get("creator"),
                    demo=key or None,
                    render=str(render.id),
                ),
            )
        )

        used.add(hook)
        count += 1
    check(
        count == draft.variations, f"Only {count} distinct readable hooks fit. Reduce variations."
    )
    run.status, run.stage, run.outcome, run.finished_at = "FINISHED", "DONE", "READY", now()
    return run.id
