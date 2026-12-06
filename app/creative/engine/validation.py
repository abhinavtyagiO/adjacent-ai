"""Check model aliases, brand evidence and executable timelines before review."""

import re

from app.creative.research import is_grounded_positioning
from app.creative.validation import AUDIENCE_SAFETY, SAFETY_ASSURANCE, normalized
from app.errors import DomainError
from app.video.captions import minimum_frames

FPS = 30


def start_frame(ms):
    return ms * FPS // 1000


def end_frame(ms):
    return (ms * FPS + 999) // 1000


def validate_plan(plan, research, catalogue):
    """Return blocking and review codes without trusting model-provided approvals."""
    flags = {}

    def block(code):
        flags[code] = "BLOCK"

    def review(code):
        flags.setdefault(code, "REVIEW")

    brief = research["brief"]
    items = {i["id"]: i for i in research["items"]}
    evidence = [items[ref] for ref in plan.evidence_ids if ref in items]
    if len(evidence) != len(plan.evidence_ids):
        block("UNKNOWN_EVIDENCE")
    if any(i["kind"] == "CUSTOMER_OPINION" for i in evidence):
        review("CUSTOMER_OPINION_NOT_AD_APPROVED")
    if brief.get("objective") and normalized(plan.objective) != normalized(brief["objective"]):
        block("OBJECTIVE_MISMATCH")
    if brief.get("audience") and normalized(plan.audience) != normalized(brief["audience"]):
        block("AUDIENCE_MISMATCH")
    if bool(brief.get("audience")) != (plan.audience_origin == "BRIEF"):
        block("AUDIENCE_ORIGIN_INVALID")
    if plan.audience_origin == "BIP" and not any(
        item["path"].startswith("/customer_personas_and_audience_segments/")
        and normalized(plan.audience) in normalized(item["text"])
        for item in evidence
    ):
        block("AUDIENCE_EVIDENCE_MISSING")
    if brief.get("offering_key") and plan.offering_key != brief["offering_key"]:
        block("OFFERING_MISMATCH")
    if brief.get("cta") and normalized(plan.cta or "") != normalized(brief["cta"]):
        block("CTA_MISMATCH")
    if plan.duration_ms != brief["duration_seconds"] * 1000:
        block("DURATION_MISMATCH")

    def supports(item):
        if plan.offering_key:
            return item["capability"] and (
                item.get("offering_key") == plan.offering_key
                or brief["promotion_scope"] == "FAMILY"
                and item.get("family_key") == plan.offering_key
            )
        return item["capability"] or is_grounded_positioning(item)

    support = [item for item in evidence if supports(item)]
    if not support:
        block("UNGROUNDED_PAYOFF")
    if any(i["kind"] != "VERIFIED_SOURCE_OBSERVATION" for i in support):
        review("PROVISIONAL_BRAND_SUPPORT")
    for claim in plan.claims:
        proofs = [items[i] for i in claim.evidence_ids if i in items]
        if len(proofs) != len(claim.evidence_ids) or any(not supports(i) for i in proofs):
            block("CLAIM_EVIDENCE_INVALID")

    captions = [beat.caption for beat in plan.beats if beat.caption]
    if not captions or normalized(plan.hook) != normalized(captions[0]):
        block("HOOK_NOT_VISIBLE")
    if plan.cta and normalized(plan.cta) not in {normalized(caption) for caption in captions}:
        block("CTA_NOT_VISIBLE")
    copy = " ".join([plan.hook, plan.payoff, *plan.alternative_hooks, *captions])
    copy_norm = normalized(copy)
    restrictions = research["restrictions"]
    for terms, code in (
        (brief["creative_exclusions"], "CREATIVE_EXCLUSION"),
        (restrictions.get("prohibited_claims", []), "PROHIBITED_CLAIM"),
        (restrictions.get("prohibited_terms", []), "PROHIBITED_TERM"),
    ):
        if any(normalized(v) and f" {normalized(v)} " in f" {copy_norm} " for v in terms):
            block(code)
    if (
        AUDIENCE_SAFETY.search(copy)
        and SAFETY_ASSURANCE.search(copy)
        or re.search(
            r"\b(?:cures?|guaranteed results|safe for everyone|no side effects)\b", copy, re.I
        )
    ):
        block("UNSUPPORTED_HEALTH_OR_SAFETY_ASSURANCE")
    if re.search(r"\d|clinical|dermatolog|certif|guarantee|\bSPF\b", copy, re.I):
        review("SENSITIVE_OR_QUANTIFIED_COPY")
    if restrictions.get("approval_requirements") or restrictions.get("brand_safety_rules"):
        review("BRAND_RULES_REVIEW")
    if any(
        normalized(v) and normalized(v) in copy_norm
        for v in restrictions.get("sensitive_topics", [])
    ):
        review("SENSITIVE_TOPIC_REVIEW")
    for item in items.values():
        if item["kind"] == "CUSTOMER_OPINION" and len(item["text"]) > 20:
            if normalized(item["text"]) in copy_norm:
                block("TESTIMONIAL_USAGE_REQUIRES_PERMISSION")

    slots = {slot.role: slot for slot in plan.slots}
    roles = set(slots) - {"MUSIC"}
    expected = {
        "FULL_FRAME_REACTION": [{"PICTURE"}, {"BACKGROUND", "PICTURE"}],
        "KEYED_REACTION": [{"BACKGROUND", "FOREGROUND"}],
        "TEXT_OVER_BACKGROUND": [{"BACKGROUND"}],
    }
    if len(slots) != len(plan.slots) or roles not in expected[plan.format]:
        block("FORMAT_ROLES")
    if len({slot.ref for slot in plan.slots}) != len(plan.slots):
        block("DUPLICATE_MEDIA")
    ids = []
    for slot in plan.slots:
        item = catalogue.get(slot.ref)
        if item is None:
            block("UNKNOWN_MEDIA")
            continue
        ids.append(item["file"]["sha256"])
        mode = "MUSIC" if slot.role == "MUSIC" else slot.audio
        if mode not in item["modes"] or (slot.role == "MUSIC" and not slot.ref.startswith("a")):
            block("MEDIA_MODE_UNAVAILABLE")
        if slot.role in {"PICTURE", "FOREGROUND"} and not item.get("analysis_id"):
            block("REACTION_REQUIRES_MOMENT")
        if (slot.role == "FOREGROUND") != item["keyable"]:
            block("KEYED_FOREGROUND_REQUIRED")
        if slot.output.end_ms > plan.duration_ms:
            block("OUTPUT_RANGE_INVALID")
        if slot.role == "BACKGROUND" or slot.role == "PICTURE" and "BACKGROUND" not in slots:
            if slot.output.start_ms or slot.output.end_ms != plan.duration_ms:
                block("CANVAS_COVERAGE")
        if item["media_type"] == "VIDEO":
            if (
                not slot.source
                or slot.source.end_ms > item["duration_ms"]
                or slot.source.duration != slot.output.duration
            ):
                block("SOURCE_RANGE_INVALID")
        elif slot.source or slot.audio != "MUTE":
            block("STILL_MEDIA_RANGE")
        if slot.audio in {"DIALOGUE", "SUBTITLES"}:
            speech = {line["id"]: line for line in item.get("speech", [])}
            if (
                not slot.source
                or not slot.segment_ids
                or any(
                    key not in speech
                    or speech[key]["start_ms"] < slot.source.start_ms
                    or speech[key]["end_ms"] > slot.source.end_ms
                    for key in slot.segment_ids
                )
            ):
                block("DIALOGUE_EVIDENCE_INVALID")
            elif any(
                minimum_frames(speech[key]["text"])
                > end_frame(speech[key]["end_ms"]) - start_frame(speech[key]["start_ms"])
                for key in slot.segment_ids
            ):
                review("DIALOGUE_READABILITY_REVIEW")
        elif slot.segment_ids:
            block("DIALOGUE_MODE_REQUIRED")
        if (
            slot.source
            and slot.audio in {"ORIGINAL", "DIALOGUE"}
            and any(
                line["start_ms"] < slot.source.end_ms
                and line["end_ms"] > slot.source.start_ms
                and (line["start_ms"] < slot.source.start_ms or line["end_ms"] > slot.source.end_ms)
                for line in item.get("speech", [])
            )
        ):
            block("DIALOGUE_CUT")
        if (
            item.get("frames")
            and slot.role == "BACKGROUND"
            and (
                not slot.source
                or not any(
                    slot.source.start_ms <= at < slot.source.end_ms
                    for at in item["frames"].values()
                )
            )
        ):
            block("BACKGROUND_EVIDENCE_OUTSIDE_TRIM")
        if item.get("dependence") == "ESSENTIAL" and slot.audio != "DIALOGUE":
            block("ESSENTIAL_AUDIO_MISSING")
    if len(ids) != len(set(ids)):
        block("DUPLICATE_MEDIA")

    previous_beat, previous_caption, anchored = 0, 0, set()
    for beat in plan.beats:
        if beat.output.start_ms < previous_beat or beat.output.end_ms > plan.duration_ms:
            block("BEAT_RANGE_INVALID")
        previous_beat = beat.output.end_ms
        if bool(beat.caption) != bool(beat.caption_time):
            block("CAPTION_TIME_REQUIRED")
        if beat.caption_time:
            timing = beat.caption_time
            if timing.start_ms < previous_caption or not (
                beat.output.start_ms <= timing.start_ms < timing.end_ms <= plan.duration_ms
            ):
                block("CAPTION_RANGE_INVALID")
            previous_caption = timing.end_ms
            if beat.caption and end_frame(timing.end_ms) - start_frame(
                timing.start_ms
            ) < minimum_frames(beat.caption):
                block("CAPTION_TOO_FAST")
        if any(
            x is not None for x in (beat.anchor_ref, beat.anchor_frame_id, beat.anchor_output_ms)
        ):
            slot = next((row for row in plan.slots if row.ref == beat.anchor_ref), None)
            item = catalogue.get(beat.anchor_ref, {})
            at = item.get("frames", {}).get(beat.anchor_frame_id)
            if (
                slot is None
                or slot.source is None
                or at is None
                or beat.anchor_output_ms is None
                or not slot.source.start_ms <= at < slot.source.end_ms
                or beat.anchor_output_ms != slot.output.start_ms + at - slot.source.start_ms
                or not beat.output.start_ms <= beat.anchor_output_ms < beat.output.end_ms
            ):
                block("REACTION_ANCHOR_INVALID")
            else:
                anchored.add(slot.role)
    if roles.intersection({"FOREGROUND", "PICTURE"}) - anchored:
        block("REACTION_ANCHOR_REQUIRED")
    if not any(beat.role == "PAYOFF" for beat in plan.beats):
        block("PAYOFF_BEAT_REQUIRED")
    return [{"code": code, "severity": severity} for code, severity in sorted(flags.items())]


def evaluation_map(result, expected):
    """Require a decision for each candidate and at most one winner per overlap group."""
    mapping = {entry.key: entry for entry in result.assessments}
    if len(mapping) != len(result.assessments) or mapping.keys() != set(expected):
        raise DomainError(
            "ENGINE_EVALUATION_INVALID", "Evaluation did not cover the candidates", 422
        )
    for group in result.overlap_groups:
        if (
            len(group) < 2
            or len(set(group)) != len(group)
            or not set(group) <= mapping.keys()
            or sum(mapping[key].decision == "SELECT" for key in group) > 1
        ):
            raise DomainError(
                "ENGINE_EVALUATION_INVALID", "Evaluation overlap groups are inconsistent", 422
            )
    return mapping


def decide(plan, assessment, flags):
    """A positive assessment preserves the exact copy and asset combination it judged."""
    background = (
        assessment.background_fit == "SUPPORTED"
        if any(s.role == "BACKGROUND" for s in plan.slots)
        else assessment.background_fit == "NOT_APPLICABLE"
    )
    if (
        assessment.decision == "REJECT"
        or assessment.purpose_fit == "WEAK"
        or assessment.copy_grounding == "UNSUPPORTED"
        or assessment.media_fit == "WEAK"
        or assessment.timing == "WEAK"
        or not background
    ):
        return "REJECTED"
    if assessment.decision == "REVIEW" or assessment.copy_grounding == "REVIEW" or flags:
        return "NEEDS_REVIEW"
    return "SELECTED"
