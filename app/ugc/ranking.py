"""Post-level evidence is only a small, optional prior. No text enters the prompt."""

from datetime import date

from sqlalchemy import select

from app.creative.engine.models import CreativePlanRevision, CreativeRun

from .models import HookMetric, HookReference, ResearchPattern
from .patterns import APPROVED, resolve, variables

WEIGHTS = dict(product=25, audience=20, reaction=20, demo=15, objective=10, external=5, novelty=5)


def priors(db, context, brand, workspace):
    from .hooks import terms

    recent = db.scalars(
        select(CreativePlanRevision.payload["hook_pattern"].astext)
        .join(CreativeRun)
        .where(
            CreativeRun.brand_id == brand, CreativeRun.inputs["workspace_id"].astext == workspace
        )
        .order_by(CreativeRun.created_at.desc())
        .limit(20)
    )
    used = set(recent)
    p = ResearchPattern.data
    r = HookReference.data
    stmt = (
        select(
            p["name"].astext,
            r["industry"].astext,
            r["creator"].astext,
            r["brand"].astext,
            HookMetric.observed,
            HookMetric.data,
        )
        .join_from(ResearchPattern, HookReference)
        .join(
            HookMetric,
            (HookMetric.reference == HookReference.key)
            & (HookMetric.observed == HookReference.latest),
        )
        .where(
            r["platform"].astext.ilike(context["platform"]),
            r["source"].astext == "ugcformats",
            p["name"].astext.in_([x.name for x in APPROVED]),
        )
        .order_by(HookMetric.observed.desc(), HookReference.key)
        .limit(2000)
    )
    values = {}
    seen = set()
    topic = terms([context.get("industry"), context["description"], context["areas"]])
    for name, industry, creator, label, at, metrics in db.execute(stmt):
        age = (date.today() - at).days
        if not creator or not label or not 0 <= age <= 730 or not terms(industry) & topic:
            continue
        if (name, creator) in seen or (name, label) in seen:
            continue
        rates = [
            min(1, metrics[k] / cap)
            for k, cap in (("saveRatePct", 5), ("engagementRatePct", 15))
            if metrics.get(k) is not None
        ]
        if rates and (metrics.get("views") or 0) >= 100:
            seen.update([(name, creator), (name, label)])
            values.setdefault(name, []).append(sum(rates) / len(rates) / (1 + age / 180))
    return used, {k: sum(v) / (len(v) + 5) for k, v in values.items()}


def score(signals, weights=WEIGHTS):
    available = {k: v for k, v in signals.items() if v is not None}
    return sum(weights[k] * v for k, v in available.items()) / max(
        1, sum(weights[k] for k in available)
    )


def rank(hooks, context, match, moment, demo, history, prior):
    from .hooks import acceptable, terms

    used, external = prior
    values = variables(context, demo)
    rules = {}
    for rule in APPROVED:
        if (
            rule.status != "approved"
            or context["format"] not in rule.formats
            or (rule.demo and not demo)
        ):
            continue
        if rule.expressions and match["mood"] not in rule.expressions:
            continue
        line = resolve(rule.template, values)
        if not line or not acceptable(line, match["window_ms"], hooks):
            continue
        rules[rule.key] = rule
        hooks[line] = dict(
            pattern=rule.key, category=rule.angle, method="deterministic", version=rule.version
        )
    brand = terms(
        [context["capabilities"], context["description"], context["brand"], demo.get("feature")]
    )
    needs = terms([context["audience"], context["problems"], demo.get("problem")])
    visuals = terms(
        [moment.get(k) for k in ("activity", "environment", "camera", "props", "contexts")]
    )

    def priority(line):
        meta = hooks[line]
        key, angle = meta["pattern"], meta["category"]
        rule = rules.get(key)
        words = terms(line)
        reaction = float(angle in match["cues"] or bool(rule and rule.expressions))
        fit = bool(words & visuals or rule and set(rule.activities) & visuals)
        signals = dict(
            product=min(1, len(words & brand) / 2),
            audience=min(1, len(words & needs) / 2),
            reaction=0.8 * reaction + 0.2 * fit if match["mood"] or visuals else None,
            demo=float(bool(words & terms([demo.get("feature"), demo.get("activity")])))
            if demo
            else None,
            objective=float(bool(terms(context["objective"]) & set(rule.objectives)))
            if rule
            else None,
            external=external.get(rule.name) if rule else None,
            novelty=float(key not in used),
        )
        return score(signals) + 0.05 * (history or {}).get(angle, 0)

    ordered = sorted(hooks, key=priority, reverse=True)
    first = {}
    for line in ordered:
        first.setdefault(hooks[line]["category"], line)
    return {line: hooks[line] for line in [*first.values(), *ordered]}, [
        dict(id=k, category=v.angle, structure=v.template) for k, v in rules.items()
    ]
