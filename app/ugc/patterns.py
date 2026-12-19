"""Reviewed editorial adaptations. Imported templates never enter this registry."""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Pattern:
    name: str
    angle: str
    template: str
    triggers: tuple[str, ...]
    expressions: tuple[str, ...]
    objectives: tuple[str, ...]
    direction: str
    demo: bool = False
    activities: tuple[str, ...] = ()
    industries: tuple[str, ...] = ()
    audiences: tuple[str, ...] = ()
    formats: tuple[str, ...] = ("SILENT_UGC", "REACTION")
    optional: tuple[str, ...] = ()
    seconds: int = 3
    sensitivity: str = "low"
    version: int = 1
    status: str = "approved"

    @property
    def key(self):
        return "editorial." + self.name.lower().replace(" ", "-") + ".v" + str(self.version)

    @property
    def required(self):
        return re.findall(r"\{([a-z_]+)\}", self.template)

    @property
    def evidence(self):
        return "visible action" if self.demo else "confirmed context"


APPROVED = (
    Pattern(
        "Hidden detail",
        "discovery",
        "Where would you look for {feature}?",
        ("discovery", "curiosity"),
        ("surprise", "relief"),
        ("awareness", "consideration"),
        "Follow the glance with a close view of the feature.",
        True,
        ("screen", "phone", "laptop"),
    ),
    Pattern(
        "Compounding friction",
        "frustration",
        "Still stuck on {problem}?",
        ("frustration", "recognition"),
        ("frustration", "fatigue"),
        ("awareness",),
        "Hold on the pause before the reaction.",
    ),
    Pattern(
        "Audience callout",
        "identity",
        "{audience}, does this look familiar? {problem}.",
        ("identity", "recognition"),
        (),
        ("engagement",),
        "Open on the audience's everyday setting.",
    ),
    Pattern(
        "Comic mismatch",
        "humor",
        "The plan was simple. Then came {problem}.",
        ("humor", "contrast"),
        ("surprise", "frustration"),
        ("engagement",),
        "Time the second sentence to the expression change.",
    ),
    Pattern(
        "Silent disbelief",
        "surprise",
        "Wait, is that {feature} in {tool}?",
        ("surprise", "disbelief"),
        ("surprise",),
        ("awareness", "engagement"),
        "Cut from the double take to the demonstrated feature.",
        True,
    ),
    Pattern(
        "Silent recognition",
        "relatability",
        "That look when it’s {problem} again.",
        ("recognition", "empathy"),
        ("frustration", "surprise", "fatigue"),
        ("engagement",),
        "Let the expression finish the thought.",
    ),
    Pattern(
        "Process walkthrough",
        "curiosity",
        "What does {feature} look like in practice?",
        ("curiosity", "discovery"),
        (),
        ("consideration", "conversion"),
        "Show the actual action immediately after the question.",
        True,
    ),
    Pattern(
        "Ritual reminder",
        "problem",
        "How often do you catch yourself {specific_behavior}?",
        ("reflection", "recognition"),
        (),
        ("awareness",),
        "Start on the habitual action.",
    ),
)
SLOTS = {
    "tool",
    "brand",
    "feature",
    "problem",
    "audience",
    "specific_behavior",
    "goal",
    "input",
    "task",
    "starting_point",
    "desired_result",
    "unexpected_first_step",
    "awkward_reality",
}


def resolve(template, values):
    """Only substitute literal slots once. No attribute access or format expressions."""
    if not isinstance(template, str):
        return None

    def replace(m):
        key = m[1]
        value = values.get(key)
        if key not in SLOTS or not isinstance(value, str) or not value.strip():
            return "{}"
        return value.strip().rstrip(".!?")

    result = re.sub(r"\{([a-z_]+)\}", replace, template).strip()
    if not re.search(r"[{}\[\]<>\n]", result):
        return result
    return None


def variables(context, demo):
    needs = [demo.get("problem"), context.get("concern"), *context.get("problems", [])]
    problem = next((p for p in needs if p and len(p.split()) <= 10), None)
    behavior = next((p for p in needs if p and re.match(r"^\w+ing\b", p, re.I)), None)
    feature = demo.get("feature")
    return dict(
        brand=context["brand"],
        tool=context["brand"],
        audience=context.get("audience"),
        problem=problem,
        feature=feature,
        specific_behavior=behavior and behavior[0].lower() + behavior[1:],
        task=demo.get("activity"),
        input=demo.get("activity"),
        goal=demo.get("benefit"),
        starting_point=problem,
        awkward_reality=problem,
        desired_result=demo.get("benefit"),
    )
