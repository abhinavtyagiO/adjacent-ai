"""Illustrations are original writing prompts. Only observations carry metrics."""

import re
from datetime import date

from pydantic import Field, HttpUrl, model_validator
from sqlalchemy import select

from app.creative.engine.models import CreativePlanRevision, CreativeRun
from app.media_library.intake import digest_json
from app.media_library.schemas import Record

from .models import Hook, Observation

PATTERNS = {
    "discovery": "Wait, {brand} has {feature}?",
    "regret": "Where was {feature} during {problem}?",
    "curiosity": "What happens if I turn on {feature}?",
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


def observed_categories(db, brand, workspace):
    """Only compare measured completion rates from this workspace and brand."""
    query = (
        select(Observation, CreativePlanRevision)
        .join(
            CreativePlanRevision,
            (Observation.plan_id == CreativePlanRevision.plan_id)
            & (Observation.revision == CreativePlanRevision.revision),
        )
        .join(CreativeRun, CreativeRun.id == CreativePlanRevision.run_id)
        .where(
            CreativeRun.brand_id == brand,
            CreativeRun.inputs["workspace_id"].astext == workspace,
            Observation.data["kind"].astext == "observed",
        )
        .order_by(Observation.data["at"].astext.desc())
        .limit(500)
    )
    latest = {}
    for sample, plan in db.execute(query):
        rate = sample.data.get("metrics", {}).get("completion_rate")
        if isinstance(rate, (float, int)) and 0 <= rate <= 1:
            latest.setdefault(plan.payload["plan"]["mechanism"], rate)
    return latest


def structures(db):
    rows = [dict(category=k, structure=v) for k, v in PATTERNS.items()]
    rows.extend(
        row.data for row in db.scalars(select(Hook).order_by(Hook.updated.desc()).limit(500))
    )

    return rows


def retrieve(db, context, history=None, rows=None):
    words = terms(context)
    if rows is None:
        rows = structures(db)

    def rank(row):
        match = len(
            words
            & terms(
                [
                    row.get(k)
                    for k in (
                        "category",
                        "industry",
                        "audience",
                        "format",
                        "expressions",
                        "activities",
                        "structure",
                    )
                ]
            )
        )
        return (
            match,
            (history or {}).get(row["category"], -1),
            row.get("observed") or "",
            row.get("relative") or 0,
        )

    return [
        dict(category=r["category"], structure=r["structure"])
        for r in sorted(rows, key=rank, reverse=True)
    ]


def suggestions(db, brand, feature, problem, audience, moment, context, history, rows):
    # An explicit operator compatibility list takes priority over weak emotion cues.
    emotion = terms([moment.get("expression"), moment.get("emotion")])
    cues = []
    if emotion & {"surprised", "shock", "curious", "amazed"}:
        cues = ["discovery", "curiosity", "insider"]
    elif emotion & {"frustrated", "annoyed", "tired"}:
        cues = ["frustration", "problem", "regret"]
    elif emotion & {"happy", "relieved", "smiling"}:
        cues = ["aspiration", "before-after"]
    objective = terms(context.get("objective"))
    if "awareness" in objective:
        cues.extend(["discovery", "problem"])
    if objective & {"installs", "conversion", "conversions"}:
        cues.extend(["objection", "insider"])
    patterns = retrieve(
        db, [context, feature, problem, audience, moment, cues, "SILENT_UGC"], history, rows
    )
    allowed = moment.get("patterns", [])
    hooks = {}
    for row in patterns:
        if allowed and row["category"] not in allowed:
            continue
        text = row["structure"]
        if not any(x in text for x in ("{problem}", "{feature}")):
            continue
        for name, value in dict(
            brand=brand, feature=feature, problem=problem, audience=audience
        ).items():
            if value:
                text = text.replace("{" + name + "}", value)
        if "{" in text or len(text) > 95 or not terms(text) & terms([brand, feature, problem]):
            continue
        if not re.search(r"\b(guarantee|cure|best|everyone|proven)\b|\d+%", text, re.I):
            hooks.setdefault(text, row["category"])
    return hooks
