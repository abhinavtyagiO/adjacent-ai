"""Check model aliases, brand evidence and executable timelines before review."""

import re

from app.creative.engine.schemas import QualityAssessment
from app.creative.research import is_grounded_positioning
from app.creative.validation import AUDIENCE_SAFETY, SAFETY_ASSURANCE, normalized
from app.errors import DomainError
from app.video.captions import minimum_frames

FPS = 30
FORMAT_BY_ROLES = {
    frozenset({"PICTURE"}): "FULL_FRAME_REACTION",
    frozenset({"BACKGROUND", "PICTURE"}): "FULL_FRAME_REACTION",
    frozenset({"BACKGROUND", "FOREGROUND"}): "KEYED_REACTION",
    frozenset({"BACKGROUND"}): "TEXT_OVER_BACKGROUND",
}


def start_frame(ms):
    return ms * FPS // 1000


def end_frame(ms):
    return (ms * FPS + 999) // 1000


def duration_bounds(research):
    """Retain exact timing for saved plans created before duration policies."""
    policy = research.get("duration_policy")
    if policy:
        return policy["min_ms"], policy["max_ms"]
    duration = research["brief"]["duration_seconds"] * 1000
    return duration, duration


def layer_format(plan):
    if plan.format == "SILENT_UGC":
        return plan.format
    roles = {slot.role for slot in plan.slots}
    if len(roles) == len(plan.slots):
        return FORMAT_BY_ROLES.get(frozenset(roles - {"MUSIC"}))
    return None


def proof_scope(item):
    """Label facts usable as proof and keep audience context separate."""
    if item.get("confirmed_positioning"):
        return "POSITIONING"
    if item["kind"] not in {
        "VERIFIED_SOURCE_OBSERVATION",
        "USER_ASSERTION",
        "EXTRACTED_PROVISIONAL",
    }:
        return "CONTEXT"
    if item.get("offering_key"):
        return "OFFERING" if item["capability"] else "CONTEXT"
    if item["path"].startswith("/offerings/"):
        return "CONTEXT"
    return "BRAND" if item["capability"] or is_grounded_positioning(item) else "CONTEXT"


def has_static_padding(plan, catalogue):
    """Allow reading time and a small pause during each uninterrupted still."""
    captions = [beat for beat in plan.beats if beat.caption and beat.caption_time]
    movement = sorted(
        (slot.output.start_ms, slot.output.end_ms)
        for slot in plan.slots
        if slot.role != "MUSIC" and catalogue.get(slot.ref, {}).get("media_type") == "VIDEO"
    )
    end = 0
    for next_start, next_end in [*movement, (plan.duration_ms, plan.duration_ms)]:
        if next_start > end:
            reading_time = sum(
                min(
                    max(
                        0,
                        min(next_start, beat.caption_time.end_ms)
                        - max(end, beat.caption_time.start_ms),
                    ),
                    (1000 * minimum_frames(beat.caption) + FPS - 1) // FPS + 250,
                )
                for beat in captions
            )
            if next_start - end > reading_time + 1000:
                return True
        end = max(end, next_end)
    return False


def caption_deficits(plan):
    """Give the planner concrete timing feedback for the captions that fail."""
    return [
        {"beat": i, "available_frames": available, "required_frames": required}
        for i, beat in enumerate(plan.beats)
        if beat.caption
        and beat.caption_time
        and (
            available := end_frame(beat.caption_time.end_ms)
            - start_frame(beat.caption_time.start_ms)
        )
        < (required := minimum_frames(beat.caption))
    ]


def normalize_format(plan):
    """Correct a label only when the unchanged roles unambiguously identify the format."""
    inferred = layer_format(plan)
    if inferred and inferred != plan.format:
        return plan.model_copy(update={"format": inferred}), [
            {"code": "FORMAT_LABEL_NORMALIZED", "from": plan.format, "to": inferred}
        ]
    return plan, []


def original_trim_error(slot, item):
    """Reject partial speech and unverifiable trims of an authorized original track."""
    if slot.source is None:
        return "SOURCE_RANGE_INVALID"
    start, end = slot.source.start_ms, slot.source.end_ms
    if item.get("original_requires_full_clip") and (start != 0 or end != item["duration_ms"]):
        return "DIALOGUE_TIMING_UNAVAILABLE"
    if any(
        line["start_ms"] < end
        and line["end_ms"] > start
        and (line["start_ms"] < start or line["end_ms"] > end)
        for line in (item.get("speech_boundaries") or item.get("speech", []))
    ):
        return "DIALOGUE_CUT"
    return None


def default_foreground_audio(plan, catalogue):
    """Keep original sound on newly planned foreground and full-frame reaction clips."""
    slots, corrections = [], []
    for slot in plan.slots:
        item = catalogue.get(slot.ref, {})
        if (
            slot.role in {"FOREGROUND", "PICTURE"}
            and slot.audio in {"MUTE", "SUBTITLES"}
            and "ORIGINAL" in item.get("modes", [])
            and original_trim_error(slot, item) is None
        ):
            preferred = (
                "DIALOGUE"
                if slot.audio == "SUBTITLES" and "DIALOGUE" in item["modes"]
                else "ORIGINAL"
            )
            corrections.append(
                {
                    "code": "FOREGROUND_AUDIO_DEFAULTED",
                    "ref": slot.ref,
                    "from": slot.audio,
                    "to": preferred,
                }
            )
            slot = slot.model_copy(
                update={
                    "audio": preferred,
                    "segment_ids": slot.segment_ids if preferred == "DIALOGUE" else [],
                }
            )
        slots.append(slot)
    return plan.model_copy(update={"slots": slots}) if corrections else plan, corrections


def validate_plan(plan, research, catalogue, *, require_reaction_audio=False):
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
    shortest, longest = duration_bounds(research)
    if not shortest <= plan.duration_ms <= longest:
        block("DURATION_MISMATCH")

    def supports(item):
        scope = proof_scope(item)
        if plan.offering_key:
            return scope == "OFFERING" and (
                item.get("offering_key") == plan.offering_key
                or brief["promotion_scope"] == "FAMILY"
                and item.get("family_key") == plan.offering_key
            )
        return scope in {"BRAND", "POSITIONING"} or (
            scope == "OFFERING" and "duration_policy" not in research
        )

    support = [item for item in evidence if supports(item)]
    if not support:
        block("UNGROUNDED_PAYOFF")
    if any(i["kind"] != "VERIFIED_SOURCE_OBSERVATION" for i in support):
        review("PROVISIONAL_BRAND_SUPPORT")
    for claim in plan.claims:
        proofs = [items[i] for i in claim.evidence_ids if i in items]
        if len(proofs) != len(claim.evidence_ids) or any(
            not supports(i) or proof_scope(i) == "POSITIONING" for i in proofs
        ):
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
    if research.get("required_format") and plan.format != research["required_format"]:
        block("FORMAT_REQUEST_MISMATCH")
    silent = plan.format == "SILENT_UGC"
    if silent:
        if re.search(
            r"\b(guaranteed|proven|everyone|cures?|miracle|best ever)\b|\d+%", plan.hook, re.I
        ):
            block("UNSUPPORTED_HOOK_CLAIM")
        cursor = 0
        visuals = [slot for slot in plan.slots if slot.role != "MUSIC"]
        if [s.role for s in visuals] not in (["BACKGROUND"], ["BACKGROUND", "PICTURE"]) or len(
            slots
        ) != len(plan.slots):
            block("SILENT_SCENES")
        for index, scene in enumerate(visuals):
            item = catalogue.get(scene.ref, {})
            if (
                item.get("kind") != ("demo" if index else "footage")
                or scene.audio != "MUTE"
                or not scene.source
                or scene.output.start_ms != cursor
                or scene.source.start_ms < item.get("start", 0)
                or scene.source.end_ms > item.get("start", 0) + item.get("available", 0)
            ):
                block("SILENT_SOURCE")
            cursor = scene.output.end_ms
        if cursor != plan.duration_ms:
            block("SILENT_COVERAGE")
    if layer_format(plan) != plan.format:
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
        if not silent and slot.role in {"PICTURE", "FOREGROUND"}:
            if not item.get("analysis_id"):
                block("REACTION_REQUIRES_MOMENT")
            if require_reaction_audio and slot.audio not in {"ORIGINAL", "DIALOGUE"}:
                block("REACTION_AUDIO_REQUIRED")
        if (slot.role == "FOREGROUND") != item["keyable"]:
            block("KEYED_FOREGROUND_REQUIRED")
        if slot.output.end_ms > plan.duration_ms:
            block("OUTPUT_RANGE_INVALID")
        if slot.role == "BACKGROUND" or slot.role == "PICTURE" and "BACKGROUND" not in slots:
            if not silent and (slot.output.start_ms or slot.output.end_ms != plan.duration_ms):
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
            speech = {
                line["id"]: line for line in item.get("speech", []) if not line.get("uncertain")
            }
            offered = item.get("offered_segment_ids", speech)
            if (
                not slot.source
                or not slot.segment_ids
                or any(
                    key not in speech
                    or key not in offered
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
        if slot.source and slot.audio in {"ORIGINAL", "DIALOGUE"}:
            if audio_error := original_trim_error(slot, item):
                block(audio_error)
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
    if caption_deficits(plan):
        block("CAPTION_TOO_FAST")
    if not silent and roles.intersection({"FOREGROUND", "PICTURE"}) - anchored:
        block("REACTION_ANCHOR_REQUIRED")
    payoffs = [beat for beat in plan.beats if beat.role == "PAYOFF"]
    if not payoffs:
        block("PAYOFF_BEAT_REQUIRED")
    if "duration_policy" in research:
        opening = plan.beats[0]
        if (
            opening.role != "HOOK"
            or opening.output.start_ms != 0
            or not opening.caption_time
            or opening.caption_time.start_ms > 500
        ):
            block("OPENING_HOOK_LATE")
        if payoffs:
            last = payoffs[-1]
            payoff_end = (
                max(last.caption_time.end_ms, last.anchor_output_ms or 0)
                if last.caption_time
                else last.output.end_ms
            )
            if plan.duration_ms - payoff_end > 1000:
                block("DEAD_TIME_AFTER_PAYOFF")
        if has_static_padding(plan, catalogue):
            block("STATIC_PADDING")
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


def creative_weaknesses(plan, assessment):
    """Treat subjective concerns as review signals, counted once per creative dimension."""
    has_background = any(s.role == "BACKGROUND" for s in plan.slots)
    weak = set()
    if assessment.background_fit != ("SUPPORTED" if has_background else "NOT_APPLICABLE"):
        weak.add("synergy")
    for name, failed in (
        ("marketing_value", assessment.purpose_fit == "WEAK"),
        ("synergy", assessment.media_fit == "WEAK"),
        ("pacing", assessment.timing == "WEAK"),
    ):
        if failed:
            weak.add(name)
    if isinstance(assessment, QualityAssessment):
        for name, value in (
            ("opening", assessment.opening_second),
            ("synergy", assessment.hook_media_alignment),
            ("pacing", assessment.pacing),
            ("payoff", assessment.payoff_fit),
            ("story", assessment.storytelling),
        ):
            if value == "WEAK":
                weak.add(name)
        if assessment.scores:
            weak.update(name for name, score in assessment.scores.model_dump().items() if score < 3)
    return weak


def decide(plan, assessment, flags):
    """Preserve hard checks and separate borderline creative from poor fit."""
    if (
        any(flag["severity"] == "BLOCK" for flag in flags)
        or assessment.decision == "REJECT"
        or assessment.copy_grounding == "UNSUPPORTED"
    ):
        return "REJECTED"
    weak = creative_weaknesses(plan, assessment)
    scores = getattr(assessment, "scores", None)
    if len(weak) >= 3 or (scores and min(scores.model_dump().values()) == 1):
        return "REJECTED"
    if weak or assessment.decision == "REVIEW" or assessment.copy_grounding == "REVIEW" or flags:
        return "NEEDS_REVIEW"
    return "SELECTED"


def private_render_block(plan, assessment, flags, research):
    """Return the factual or technical reason this exact private draft cannot render."""
    if any(flag["severity"] == "BLOCK" for flag in flags):
        return "ENGINE_SPEC_INVALID"
    if assessment is None:
        return "ENGINE_COPY_NOT_EVALUATED"
    if assessment["copy_grounding"] == "UNSUPPORTED":
        return "ENGINE_UNSUPPORTED_COPY"
    items = {item["id"]: item for item in research["items"]}
    if plan.claims and (
        assessment["copy_grounding"] != "SUPPORTED"
        or any(
            not any(
                items.get(ref, {}).get("kind") == "VERIFIED_SOURCE_OBSERVATION"
                for ref in claim.evidence_ids
            )
            for claim in plan.claims
        )
    ):
        return "ENGINE_UNSUPPORTED_COPY"
    if not plan.claims:
        copy = " ".join([plan.hook, plan.payoff, *(beat.caption or "" for beat in plan.beats)])
        if any(flag["code"] == "SENSITIVE_OR_QUANTIFIED_COPY" for flag in flags):
            return "ENGINE_UNSUPPORTED_COPY"
        if assessment["copy_grounding"] == "REVIEW" and re.search(
            r"\b(?:blocks?|reduces?|prevents?|detects?|cures?|removes?|treats?)\b"
            r".{0,60}\b(?:automatically|instantly|guaranteed|per day|without fail)\b",
            copy,
            re.I,
        ):
            return "ENGINE_UNSUPPORTED_COPY"
    return None


def quality_rank(assessment):
    """Use the same rubric for picking a baseline and judging improvements."""
    scores = assessment.scores
    if scores is None:
        raise ValueError("All six quality scores are required for comparison")
    return sum(scores.model_dump().values()) + scores.opening + scores.synergy + scores.payoff


def refinement_gain(baseline, revised, initial, final):
    """Require a meaningful net gain and allow one-point creative tradeoffs."""
    if any(
        normalized(getattr(baseline, field) or "") != normalized(getattr(revised, field) or "")
        for field in ("purpose", "objective", "audience", "offering_key", "cta", "audience_origin")
    ):
        return False

    def visible(plan):
        return (
            tuple(
                (normalized(beat.caption or ""), beat.caption_time)
                for beat in plan.beats
                if beat.caption
            ),
            tuple(
                sorted(
                    (slot.role, slot.ref, slot.source, slot.output, slot.audio)
                    for slot in plan.slots
                )
            ),
        )

    if visible(baseline) == visible(revised):
        return False
    if initial.scores is None or final.scores is None:
        return False
    changes = {
        key: value - getattr(initial.scores, key)
        for key, value in final.scores.model_dump().items()
    }
    grounding = {"UNSUPPORTED": 0, "REVIEW": 1, "SUPPORTED": 2}
    return (
        grounding[final.copy_grounding] >= grounding[initial.copy_grounding]
        and min(changes.values()) >= -1
        and any(
            changes[key] > 0 for key in ("opening", "hook", "synergy", "payoff", "marketing_value")
        )
        and quality_rank(final) > quality_rank(initial)
        and not (creative_weaknesses(revised, final) - creative_weaknesses(baseline, initial))
    )
