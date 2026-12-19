"""Explainable fit for a silent opening and its payoff. Rights are checked upstream."""

import re

from app.creative.engine.retrieval import opportunity_terms
from app.creative.research import normalize
from app.video.captions import minimum_frames

from .hooks import terms

# Use whole words, including inflections, so "training" does not imply train travel.
DOMAINS = {
    "focus": (
        r"focus|concentrat\w*|distract\w*|interruptions?|app block\w*|"
        r"block\w* apps?|screen time|scroll\w*|notifications?|study\w*|homework|"
        r"instagram"
    ),
    "exercise": (
        r"fitness|exercis\w*|workouts?|running|runners?|reps?|squats?|weights?|"
        r"gym|training|weightlifting|athletes?|muscle\w*|recovery|postworkout"
    ),
    "money": (
        r"spend\w*|expenses?|budget\w*|purchases?|transactions?|payday|bank\w*|"
        r"money|finance|receipts?|subscriptions?"
    ),
    "flights": (
        r"flights?|fares?|airports?|airlines?|airfare|boarding|destinations?|"
        r"travel\w*|getaway|layovers?|fly\w*|airplane"
    ),
}
INTENTS = {
    "surprise": (
        {
            "surprise",
            "surprised",
            "shock",
            "shocked",
            "astonished",
            "curious",
            "amazed",
            "disbelief",
        },
        ("discovery", "curiosity", "humor"),
    ),
    "frustration": (
        {"annoyed", "angry", "frustrated", "irritated", "disappointed", "overwhelmed"},
        ("frustration", "regret", "relatability"),
    ),
    "relief": (
        {"happy", "smile", "smiling", "relieved", "excited", "proud", "delighted"},
        ("aspiration", "discovery", "humor"),
    ),
    "fatigue": (
        {"tired", "exhausted", "sweaty", "fatigued", "breathless"},
        ("relatability", "frustration", "regret"),
    ),
}


def domains(value):
    text = normalize(value).replace("-", " ")
    return {key for key, pattern in DOMAINS.items() if re.search(r"\b(?:" + pattern + r")\b", text)}


def opening_ms(seconds, clip, demo, cta=None):
    """Whole-second cut points match the compiler, including CTA reading time."""
    total = seconds * 1000
    tail = ((minimum_frames(cta) + 29) // 30) * 1000 if cta else (1000 if demo else 0)
    if not demo and clip["available"] < total:
        return 0
    limit = min(total - tail, clip["available"]) // 1000 * 1000
    if demo and limit + demo["available"] < total:
        return 0
    return max(0, limit)


def context_for(profile, brief, brand):
    sections = profile.sections
    identity = sections.get("brand_identity") or {}
    positioning = sections.get("business_positioning") or {}
    segments = (sections.get("customer_personas_and_audience_segments") or {}).get("segments", [])
    primary = [
        identity.get("description"),
        positioning.get("category"),
        positioning.get("industry"),
    ]
    offering = brief.get("offering_key")
    products = [
        product
        for product in sections.get("offerings", [])
        if not offering or offering in (product.get("key"), product.get("parent_offering_key"))
    ]
    facts = [
        v
        for product in products
        for key in ("features", "benefits", "use_cases", "value_propositions")
        for v in product.get(key, [])
    ]
    if offering:
        segments = [
            s for product in products for s in product.get("audiences", {}).get("segments", [])
        ] or segments
    product_details = [facts, *[product.get("description") for product in products]]
    capabilities = [*primary, sections.get("value_propositions"), product_details]
    objective = brief.get("objective") or next(
        iter((sections.get("marketing_defaults") or {}).get("objectives") or []), "Awareness"
    )
    audience = brief.get("audience") or next((s["name"] for s in segments if s.get("name")), None)
    needs = [brief.get("concern"), *[n for s in segments for n in s.get("needs", [])]]
    needs[1:1] = [
        pain
        for source in [*products, sections]
        for pain in source.get("customer_psychology", {}).get("pain_points", [])
    ]
    areas = (
        (domains(product_details) if offering else set())
        or domains(primary)
        or domains(capabilities)
        or domains([needs, audience, objective])
    )
    target = domains([brief.get("concern"), objective])
    return dict(
        brand=brand.name,
        industry=positioning.get("industry") or positioning.get("category"),
        description=identity.get("description"),
        audience=audience,
        objective=objective,
        concern=brief.get("concern"),
        problems=[n[:240] for n in needs if n][:5],
        capabilities=[v[:200] for v in facts if v][:8],
        offering=offering,
        platform=brief.get("target_platform") or "Instagram",
        format="SILENT_UGC",
        areas=sorted((target & areas) or areas),
        vocabulary=sorted(
            terms(capabilities)
            - {
                "none",
                "mobile",
                "application",
                "software",
                "people",
                "time",
                "phone",
                "digital",
                "feature",
                "help",
                "helps",
            }
        ),
    )


def assess(item, demo, context, uses, seconds, cta=None):
    m = item["moment"]
    card = item.get("card", {})
    visible = [
        m.get(k)
        for k in ("activity", "movement", "props", "environment", "transition", "framing", "camera")
    ]
    visible.extend([card.get("action"), card.get("composition")])
    signals = opportunity_terms(
        dict(
            expression=card.get("expression") or m.get("expression"),
            end_action=m["activity"],
            framing=m.get("framing"),
            interpretations=[m.get("emotion", ""), *(card.get("interpretations") or [])],
            mechanisms=card.get("storytelling_mechanisms") or [],
        )
    )
    words = terms(visible)
    emotions = terms([m.get("emotion"), m.get("expression"), m.get("transition"), signals])
    if "eyebrows" in emotions and emotions & {"rise", "raise", "raised", "lift"}:
        emotions.add("surprised")
    mood = next((key for key, (names, _) in INTENTS.items() if emotions & names), None)
    cues = list(INTENTS[mood][1]) if mood else []
    areas = set(context["areas"])
    payoff = demo["moment"] if demo else {}
    feature = [payoff.get("feature"), payoff.get("activity")]
    goal = domains(feature)
    overlap = goal & areas
    # A generic device can support any app. It cannot ground a demo's product claim.
    specific = terms(feature) & set(context["vocabulary"])
    if demo and ((goal and areas and not overlap) or not (overlap or specific)):
        return None
    area = next(iter(sorted(overlap or areas)), None)
    action = domains([m["activity"], m.get("movement"), card.get("action")])
    device = bool(
        words
        & {
            "phone",
            "smartphone",
            "mobile",
            "screen",
            "tablet",
            "laptop",
            "device",
            "swiping",
            "tapping",
        }
    )
    mismatch = bool(action and areas and not action & areas)
    if mismatch and not device:
        return None
    if mood == "fatigue" and area == "exercise":
        cues = ["relatability", "aspiration", "frustration"]
    window = opening_ms(seconds, item, demo, cta)
    if window < 1400:
        return None
    audience = {w.removesuffix("s") for w in terms(context["audience"])}
    setting = domains(m.get("environment"))
    quality = m.get("quality", "").casefold()
    # The campaign or demo may request a more specific tone than a generic reveal.
    intent_words = terms([context.get("objective"), context.get("concern"), payoff.get("angles")])
    intent = next(
        (
            angle
            for angle, words in (
                ("frustration", {"frustration", "pain", "annoyance", "annoyed", "frustrated"}),
                ("discovery", {"reveal", "discovery", "unexpected", "surprise"}),
                ("aspiration", {"aspiration", "aspirational", "achievement", "milestone"}),
                ("humor", {"humor", "funny", "comedy"}),
                ("regret", {"regret", "mistake"}),
                ("curiosity", {"curiosity", "mystery"}),
                ("relatability", {"relatable", "relatability"}),
            )
            if words & intent_words
        ),
        None,
    )
    if intent:
        cues = [intent, *[c for c in cues if c != intent]] if not mood or intent in cues else cues
    score = dict(
        action=4 if action & areas else -3 if mismatch else 2 if device else 0,
        intent=(3 if mood and intent in INTENTS[mood][1] else -2 if mood else 0) if intent else 0,
        expression=3
        if mood == "surprise"
        else -3
        if mood == "fatigue" and area != "exercise"
        else 2
        if mood
        else 0,
        role=2 if device or "reaction" in words else 0,
        audience=min(
            2, len(audience & {w.removesuffix("s") for w in terms([visible, m.get("contexts")])})
        ),
        setting=2 if setting & areas else -1 if setting else 0,
        annotations=int(
            bool(domains([m.get("contexts"), m.get("feature"), m.get("problem")]) & areas)
        ),
        payoff=3 if overlap else 1 if specific else 0,
        timing=min(window // 1000, 4),
        quality={"poor": -4, "high": 2, "good": 1}.get(quality, 0),
        reuse=-min(uses, 4),
    )
    if not (
        device
        or action & areas
        or mood
        or score["annotations"]
        or score["audience"]
        or score["role"]
    ):
        return None
    return dict(
        area=area, mood=mood, cues=cues, window_ms=window, score=score, total=sum(score.values())
    )
