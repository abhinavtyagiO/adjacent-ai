"""Illustrations are original writing prompts. Only observations carry metrics."""

import re
from datetime import date

from pydantic import Field, HttpUrl, model_validator
from sqlalchemy import DateTime, cast, select

from app.creative.engine.models import CreativePlanRevision, CreativeRun
from app.media_library.intake import digest_json
from app.media_library.schemas import Record

from .models import Hook, Observation
from .patterns import resolve, variables
from .ranking import rank as rank_candidates

PATTERNS = {
    "discovery": "Reveal the overlooked choice at the moment it matters.",
    "regret": "Look back at the moment a small decision became costly.",
    "curiosity": "Open on a surprising detail. Let the next shot explain it.",
    "relatability": "Show a familiar habit before the viewer can deny it.",
    "humor": "Contrast the plan with the very predictable detour.",
    "contrarian": "More willpower? I’d start with {feature}.",
    "frustration": "{problem} again? Time for {feature}.",
    "insider": "The {brand} setting to look for: {feature}.",
    "problem": "How often does {problem} interrupt you?",
    "identity": "{audience}, have you tried {feature}?",
    "before-after": "From {problem} to {feature} in {brand}.",
    "comparison": "{problem} vs. {feature}. Which wins?",
    "social-proof": "Who else uses {feature} in {brand}?",
    "aspiration": "Imagine a day without {problem}.",
    "confession": "POV: You said you were done with {problem}.",
    "objection": "Too busy for another app? Look at {feature}.",
    "myth": "Does {problem} really need more willpower?",
}


class Example(Record):
    category: str = Field(min_length=1, max_length=50)
    structure: str = Field(min_length=4, max_length=180)
    source: HttpUrl | None = None
    original: str | None = None
    permission: str | None = None
    provenance: str = Field(min_length=1)
    platform: str = ""
    industry: str = ""
    audience: str = ""
    format: str = ""
    published: date | None = None
    observed: date | None = None
    metrics: dict[str, float] = {}
    relative: float | None = None
    expressions: list[str] = []
    activities: list[str] = []

    @model_validator(mode="after")
    def evidence(self):
        if self.original and self.original.casefold() == self.structure.casefold():
            raise ValueError("Extract a structure separate from the original copy")
        if self.original and not self.permission:
            raise ValueError("Original text needs permission")
        if self.source and not self.observed:
            raise ValueError("Observation date required")
        if not self.source and (self.metrics or self.relative is not None or self.original):
            raise ValueError("No observed data on illustrations")
        return self


def upsert(db, item):
    key = digest_json([str(item.source or ""), item.structure.casefold()])
    row = db.get(Hook, key)
    data = item.model_dump(mode="json")
    if row and (row.data.get("observed") or "") > (data["observed"] or ""):
        raise ValueError("Stale observation")
    db.merge(Hook(key=key, data=data))
    return key


def terms(value):
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, (list, tuple)):
        return set().union(*(terms(v) for v in value if v))
    if not value:
        return set()
    return set(re.findall(r"[a-z0-9]{3,}", str(value).lower())) - {
        "the",
        "and",
        "with",
        "app",
        "for",
        "your",
        "you",
        "are",
        "that",
        "from",
        "this",
        "has",
        "into",
        "what",
        "can",
        "use",
    }


def completion_signal(samples):
    """One latest cumulative snapshot per publication. Cap both reach and influence."""
    totals = {}
    seen = set()
    for category, publication, metrics in samples:
        rate = metrics.get("completion_rate")
        size = metrics.get("views")
        if publication in seen or type(rate) not in (int, float) or not 0 <= rate <= 1:
            continue
        if size is not None and (type(size) not in (int, float) or size <= 0):
            continue
        seen.add(publication)
        weight = min(size or 1, 100)
        count, exposure, delta = totals.get(category, (0, 0, 0))
        totals[category] = (count + 1, exposure + weight, delta + weight * (rate - 0.5))
    return {
        key: round(delta / (exposure + 100) * min(1, count / 4), 5)
        for key, (count, exposure, delta) in totals.items()
    }


def observed_categories(db, brand, workspace, context):
    query = (
        select(Observation, CreativePlanRevision, CreativeRun)
        .join_from(
            Observation,
            CreativePlanRevision,
            (Observation.plan_id == CreativePlanRevision.plan_id)
            & (Observation.revision == CreativePlanRevision.revision),
        )
        .join_from(CreativePlanRevision, CreativeRun, CreativeRun.id == CreativePlanRevision.run_id)
        .where(
            CreativeRun.brand_id == brand,
            CreativeRun.inputs["workspace_id"].astext == workspace,
            Observation.data["kind"].astext == "observed",
        )
        .order_by(
            cast(Observation.data["at"].astext, DateTime(timezone=True)).desc(),
            Observation.updated.desc(),
        )
        .limit(500)
    )
    samples = []
    for sample, row, run in db.execute(query):
        plan = row.payload["plan"]
        channel = run.inputs.get("channel") or "Instagram"
        if (
            plan["format"] != "SILENT_UGC"
            or plan["objective"].casefold() != context["objective"].casefold()
            or channel.casefold() != context["platform"].casefold()
        ):
            continue
        category = row.payload.get("hook_category", plan["mechanism"])
        if category == "custom":
            continue
        publication = sample.data.get("published_id") or (row.plan_id, row.revision)
        samples.append((category, publication, sample.data.get("metrics", {})))
    return completion_signal(samples)


def structures(db):
    return [dict(id="seed." + k, category=k, structure=v) for k, v in PATTERNS.items()] + [
        dict(row.data, id=row.key)
        for row in db.scalars(select(Hook).order_by(Hook.updated.desc()).limit(500))
    ]


# These need explicit proof that our current brief does not establish.
PROOF_REQUIRED = {"comparison", "before-after", "testimonial", "social-proof"}


def retrieve(db, context, history=None, rows=None):
    words = terms(context)

    def rank(row):
        match = len(
            words
            & terms(
                [
                    row.get(k)
                    for k in (
                        "category",
                        "platform",
                        "industry",
                        "audience",
                        "format",
                        "expressions",
                        "activities",
                    )
                ]
            )
        )
        return (
            match + (history or {}).get(row["category"], 0),
            row.get("observed") or "",
            row.get("relative") or 0,
        )

    return [
        {k: r[k] for k in ("id", "category", "structure")}
        for r in sorted(rows if rows is not None else structures(db), key=rank, reverse=True)
        if r["category"].casefold().replace("_", "-") not in PROOF_REQUIRED
    ]


# Editorial starting points describe situations, never product results or testimonials.
SCENES = {
    "focus": {
        "discovery": "What if the feed stayed closed until the essay was done?",
        "curiosity": "Why does homework suddenly make every notification interesting?",
        "relatability": "POV: The reading gets hard. Your thumb opens Instagram.",
        "humor": "One paragraph in. Somehow you’re watching a stranger make pasta.",
        "frustration": "Unlock phone. Check time. Forget to check time.",
        "regret": "That quick scroll just ate the whole study break.",
        "aspiration": "Imagine finishing the chapter before checking your phone.",
        "problem": "Another tab. Same unfinished essay.",
    },
    "exercise": {
        "discovery": "Progress can be one more rep with the same weight.",
        "curiosity": "Same weights. Same workout. So what changed?",
        "relatability": "POV: It’s leg day. What did you lift last time?",
        "humor": "Apparently the hardest lift is remembering last week’s weights.",
        "frustration": "Three workouts in. Still guessing what comes next?",
        "regret": "That set you forgot to log? Today’s starting point.",
        "aspiration": "Picture next week’s workout already mapped out.",
        "problem": "Leg day again?",
    },
    "money": {
        "discovery": "The tiny purchases have a group chat. It’s your statement.",
        "curiosity": "Which spending category would you rather not open?",
        "relatability": "POV: You open the budget after a weekend of little treats.",
        "humor": "Just a coffee. Every day. All month.",
        "frustration": "Payday was yesterday. Where did the money go?",
        "regret": "Those late-night orders look different in the monthly total.",
        "aspiration": "Imagine knowing where every paycheck went.",
        "problem": "Another mystery charge?",
    },
    "flights": {
        "discovery": "What if Tuesday is the day to fly?",
        "curiosity": "Same airport. Same trip. What changes a day later?",
        "relatability": "POV: The group chat finally agrees on flight dates.",
        "humor": "One flight search and the group chat turns into a travel agency.",
        "frustration": "Too many tabs open. Still comparing the same two flights?",
        "regret": "That fare you meant to check again yesterday…",
        "aspiration": "What if the next long weekend started at the airport?",
        "problem": "Still comparing fares?",
    },
}


def native_copy(area, demo, context):
    copy = SCENES.get(area, {}).copy()
    feature = demo.get("feature", "")
    if area == "exercise" and "timer" in feature.lower():
        copy.update(
            discovery="Rest between sets or scroll until the gym closes?",
            curiosity="How long was that rest between sets, really?",
            humor="One rest break. An entire playlist later.",
            relatability="POV: You forgot when your rest break started.",
            frustration="Was that a rest break or a nap?",
            regret="That quick scroll between sets got out of hand.",
            aspiration="Imagine starting the next set right on cue.",
            problem="Still resting?",
        )
    if area == "focus" and not re.search(
        "study|student|exam|college|homework",
        str([context["audience"], demo] if context["audience"] else context),
        re.I,
    ):
        copy.update(
            discovery="What if the notifications could wait until you’re done?",
            relatability="POV: You check the time and open the feed instead.",
            curiosity="Why do notifications get interesting right before a deadline?",
            humor="One email to send. Somehow you’re watching a stranger make pasta.",
            regret="That quick scroll just ate the whole lunch break.",
            aspiration="Imagine finishing the task before checking your phone.",
            problem="Another tab. Same unfinished task.",
        )
    return copy


def acceptable(text, window_ms, existing):
    from app.video.captions import minimum_frames

    if not 8 <= len(text) <= 95 or minimum_frames(text) > window_ms * 30 // 1000:
        return False
    if re.search(
        (
            r"\b(i|we|my|our|i’ve|guarantee\w*|proven|cures?|best|instantly|everyone|"
            r"secret|testimonial|revolutionary|game.changer|unlock your|"
            r"changed my life|never again|doubled|saved me|users say|rated|"
            r"this app|the app|testimonials?|results?|boosts?|triples?|percent|"
            r"life.changing|revolutionize|effortless|customers? say|saves? you)\b|"
            r"\b(guaranteed|diagnos\w*|profits?|risk.free|miracle|heals?|treats?|"
            r"eliminates?|clinically|customers? say|doctors? recommend)\b|"
            r"[0-9%$€£{}\[\]<>]|https?://"
        ),
        text,
        re.I,
    ):
        return False
    for prev in existing:
        if (
            text.lower().split()[:3] == prev.lower().split()[:3]
            or len(terms(text) & terms(prev)) / max(1, len(terms(text) | terms(prev))) > 0.65
        ):
            return False
    return True


def suggestions(db, context, match, moment, demo, history, pool, prior):
    cues = match["cues"]
    patterns = retrieve(
        db,
        [
            context["audience"],
            context["objective"],
            context.get("concern"),
            context["format"],
            context["description"],
            context["capabilities"],
            context["problems"],
            context["platform"],
            moment,
            demo,
            cues,
        ],
        history,
        pool,
    )
    # Emotion is a preference. Older annotation lists do not exclude new categories.
    examples = native_copy(match["area"], demo, context)
    hooks = {}
    for row in patterns:
        category = row["category"]
        if category in {v["category"] for v in hooks.values()}:
            continue
        text = examples.get(category) if row["id"].startswith("seed.") else row["structure"]
        if not text:
            continue
        if not row["id"].startswith("seed."):
            if "{" not in text:
                continue
            text = resolve(text, variables(context, demo))
            if not text:
                continue
        if acceptable(text, match["window_ms"], hooks):
            hooks[text] = dict(pattern=row["id"], category=category, method="deterministic")
    if not hooks:
        # Short or unfamiliar subjects can still open on a concrete user problem.
        problem = demo.get("problem") or next(iter(context.get("problems", [])), "")
        if problem and acceptable(
            line := f"POV: {problem.rstrip('.')}… again.", match["window_ms"], hooks
        ):
            hooks[line] = dict(
                pattern="seed.relatability", category="relatability", method="deterministic"
            )
        topic = demo.get("feature") or next(iter(context.get("capabilities", [])), context["brand"])
        for line in [
            f"POV: You finally make time for {topic}.",
            f"What’s the tricky part about {topic}?",
            f"Still figuring out {topic}?",
        ]:
            if acceptable(line, match["window_ms"], hooks):
                hooks[line] = dict(
                    pattern="seed.curiosity", category="curiosity", method="deterministic"
                )
    hooks, editorial = rank_candidates(hooks, context, match, moment, demo, history, prior)
    return hooks, (editorial + patterns)[:12]
