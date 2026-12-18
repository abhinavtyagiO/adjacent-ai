"""Pick a relevant, authorized visual for an already approved video concept."""

import re
import tempfile
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from app.errors import DomainError
from app.video.models import MediaAsset
from app.video.pixabay import LICENSE, PixabayMediaProvider, allowed_url, existing_stock
from app.video.service import VideoService

STOP_WORDS = set(
    """
    about actual after against appears are asset avoid before behind brand broll call calls can
    caption characters clip close closeup complete concept create cut display during each edit
    every footage frame from have how into keep length license like look made moment neutral
    only over overlaid overlay pace person product real reveals scene second seconds select
    shot show showing simple stock text then their them there they through use used uses
    using vertical video visible visual want while will work workday would your
    """.split()
)
VISUAL_WORDS = set(
    """
    airport bag beach book bottle cafe camera car city classroom coffee computer cup dashboard
    daylight desk door field forest garden gym hand headphones home kitchen laptop library
    meadow monitor mug notebook office outdoor package packaging paper park pen phone
    photo playground road room school screen screenshot sky street studio table tablet
    train tree walking wallet window
    """.split()
)
ALIASES = {
    "cellphone": "phone",
    "cellphones": "phone",
    "iphones": "phone",
    "iphone": "phone",
    "mobile": "phone",
    "smartphones": "phone",
    "smartphone": "phone",
    "notebooks": "notebook",
    "notepads": "notebook",
    "notepad": "notebook",
    "journal": "notebook",
    "journals": "notebook",
    "desks": "desk",
    "workspace": "desk",
    "workplace": "desk",
    "tables": "table",
    "books": "book",
    "laptops": "laptop",
    "charts": "chart",
    "apps": "app",
    "predictions": "prediction",
    "interfaces": "interface",
}
CONTEXT_FALLBACKS = {
    "notebook": ("desk", "table"),
    "laptop": ("desk", "table"),
    "desk": ("table", "office"),
    "table": ("desk",),
    "book": ("reading", "library"),
    "mug": ("coffee", "cup"),
    "coffee": ("mug", "cafe"),
}
NEGATIVE = re.compile(
    r"\b(?:no|without|avoid|excluding|never|(?:do not|don['’]t) (?:show|use|include))\b",
    re.IGNORECASE,
)
PRODUCT_VISUAL = re.compile(
    r"\b(?:product (?:photo|image|packaging|label|close-up)|"
    r"(?:actual|real|branded) (?:product|packaging)|app screenshot)\b",
    re.IGNORECASE,
)
MIN_CROP_WIDTH = 240
LIBRARY_LIMIT = 120
NOTEBOOK_COMPUTER_TERMS = {"laptop", "ultrabook", "macbook", "chromebook", "computer"}
PAPER_NOTEBOOK_TERMS = {"paper", "pen", "pencil", "book", "stationery", "notepad", "journal"}


@dataclass(frozen=True)
class MediaPlan:
    template: str
    queries: tuple[str, ...]
    visual_terms: tuple[str, ...]
    product_need: str | None
    duration_seconds: int
    context_terms: tuple[str, ...] = ()
    excluded_terms: tuple[str, ...] = ()
    screenshot_required: bool = False

    def as_diagnostics(self) -> dict:
        return {
            "template": self.template,
            "queries": list(self.queries),
            "visual_terms": list(self.visual_terms),
            "context_terms": list(self.context_terms),
            "excluded_terms": list(self.excluded_terms),
            "product_need": self.product_need,
            "screenshot_required": self.screenshot_required,
            "duration_seconds": self.duration_seconds,
        }


@dataclass(frozen=True)
class SelectedMedia:
    background_asset_id: UUID | None = None
    product_asset_ids: tuple[UUID, ...] = ()


def words(value: str) -> list[str]:
    """Match complete words and common stock-library synonyms."""
    return [ALIASES.get(word, word) for word in re.findall(r"[^\W\d_]{3,}", value.casefold())]


def affirmative(value: str) -> str:
    return NEGATIVE.split(value, maxsplit=1)[0]


def plan_media(handoff: dict) -> MediaPlan:
    """Derive short visual searches from the scene, leaving approved copy untouched."""
    concept = handoff["concept"]
    brief = handoff["brief"]
    duration = brief["duration_seconds"]
    story = concept.get("story", {})
    directives = [
        *(
            item["description"]
            for item in concept.get("asset_requirements", [])
            if item["kind"] == "STOCK_BROLL"
        ),
        *concept.get("b_roll", []),
        story.get("opening", ""),
    ]
    requirements = [
        item
        for item in concept.get("asset_requirements", [])
        if item["kind"] in {"APP_SCREENSHOT", "PRODUCT_DEMO"}
    ]
    product_need = next(
        (item["description"] for item in requirements),
        next((value for value in directives if PRODUCT_VISUAL.search(affirmative(value))), None),
    )
    if product_need:
        screenshot = any(item["kind"] == "APP_SCREENSHOT" for item in requirements)
        return MediaPlan(
            "PRODUCT_REVEAL",
            (),
            (),
            product_need,
            duration,
            screenshot_required=screenshot or "screenshot" in product_need.casefold(),
        )

    brand_terms = set(words(handoff.get("review", {}).get("approved_brand_label") or ""))
    preferred = Counter()
    nearby = Counter()
    excluded = set()
    for index, direction in enumerate(directives):
        terms = {term: None for term in words(affirmative(direction))}
        for term in terms.keys() - STOP_WORDS - brand_terms:
            nearby[term] += 1
        for term in terms:
            if term in VISUAL_WORDS and term not in brand_terms:
                preferred[term] += 3 if index < len(directives) - 1 else 2
        negative = NEGATIVE.split(direction, maxsplit=1)[1:]
        if negative:
            excluded.update(words(negative[0]))

    # Context can fill in a missing scene noun. Explicit visual direction takes priority.
    for value in (
        story.get("development", ""),
        story.get("product_connection", ""),
        concept.get("audience_situation", ""),
        concept.get("audience", ""),
    ):
        for term in dict.fromkeys(words(affirmative(value))):
            if term in VISUAL_WORDS and term not in brand_terms:
                preferred[term] += 1
    banned = excluded - set(preferred) - STOP_WORDS
    if preferred:
        visual = tuple(term for term, _ in preferred.most_common(3))
    else:
        visual = tuple(sorted(nearby, key=lambda term: (-nearby[term], term))[:2])
    if not visual:
        return MediaPlan("TEXT_OVER_BROLL", (), (), None, duration)

    context = CONTEXT_FALLBACKS.get(visual[1], ()) if len(visual) > 1 else ()
    first = " ".join(visual)
    simpler = (
        " ".join(visual[:2])
        if len(visual) > 2
        else (f"{visual[0]} {context[0]}" if context else first)
    )
    queries = tuple(dict.fromkeys((first, simpler, visual[0])))
    return MediaPlan(
        "TEXT_OVER_BROLL", queries, visual, None, duration, context, tuple(sorted(banned))
    )


def acquire_stock(session, settings, brand_id, candidate: dict, provider: PixabayMediaProvider):
    """Import one chosen candidate through the same cache-aware private media path."""
    media_type = candidate["media_type"]
    provider_id = candidate["provider_asset_id"]
    if existing := existing_stock(session, brand_id, media_type, provider_id):
        return existing
    session.rollback()
    with tempfile.TemporaryDirectory(prefix="adjacent-stock-") as folder:
        path = Path(folder) / "download"
        provider.download(candidate, path)
        return VideoService(session, settings).ingest(
            brand_id,
            path,
            "BACKGROUND",
            ", ".join(candidate["tags"])[:500],
            candidate["tags"],
            source={
                "source_type": "PIXABAY",
                "provider": "PIXABAY",
                "source_identity": f"{media_type}:{provider_id}",
                "provider_asset_id": provider_id,
                "expected_media_type": media_type,
                "source_url": candidate["source_url"],
                "creator": candidate["creator"],
                "license_name": candidate["license_name"],
                "license_url": candidate["license_url"],
            },
        )


def stock_license(details: dict) -> bool:
    return details.get("license_url") == LICENSE and allowed_url(details.get("source_url"))


def candidate_terms(details: dict) -> set[str]:
    return set(words(" ".join([details.get("description") or "", *details.get("tags", [])])))


def background_result(details: dict, plan: MediaPlan) -> dict:
    """Score subject match first, then vertical fit and actual playback suitability."""
    technical = details.get("normalized") or details
    width, height = technical.get("width", 0), technical.get("height", 0)
    duration = technical.get("duration_seconds") or 0
    crop_width = min(width, height * 9 / 16)
    terms = candidate_terms(details)
    if "notebook" in terms and terms.intersection(NOTEBOOK_COMPUTER_TERMS):
        raw_tags = " ".join([details.get("description") or "", *details.get("tags", [])])
        if not PAPER_NOTEBOOK_TERMS.intersection(re.findall(r"[a-z]+", raw_tags.casefold())):
            # A notebook-computer tag is insufficient evidence of a paper prop.
            terms.remove("notebook")
    matched = [term for term in plan.visual_terms if term in terms]
    context = [term for term in plan.context_terms if term in terms]
    reasons = []
    if duration + 0.0001 < plan.duration_seconds:
        reasons.append("INSUFFICIENT_DURATION")
    if crop_width < MIN_CROP_WIDTH:
        reasons.append("INSUFFICIENT_VERTICAL_RESOLUTION")
    if terms.intersection(plan.excluded_terms):
        reasons.append("EXCLUDED_VISUAL")
    if plan.visual_terms[0] not in terms or (
        len(plan.visual_terms) > 1 and len(matched) < 2 and not context
    ):
        reasons.append("LOW_VISUAL_RELEVANCE")
    orientation = "PORTRAIT" if height > width else "SQUARE" if height == width else "LANDSCAPE"
    score = (
        None
        if reasons
        else round(
            30 * len(matched)
            + 8 * len(context)
            + {"PORTRAIT": 15, "SQUARE": 6, "LANDSCAPE": 0}[orientation]
            + min(crop_width / 120, 8)
            + max(0, 4 - (duration - plan.duration_seconds) / 5),
            2,
        )
    )
    return {
        "score": score,
        "rejection_reasons": reasons,
        "matched_terms": matched,
        "context_matches": context,
        "orientation": orientation,
        "width": width,
        "height": height,
        "duration_seconds": duration,
        "vertical_crop_width": round(crop_width, 1),
    }


def internal_candidates(session, brand_id, media_type, purpose):
    return list(
        session.scalars(
            select(MediaAsset)
            .where(
                MediaAsset.purpose != "UGC_DEMO",
                MediaAsset.brand_id == brand_id,
                MediaAsset.media_type == media_type,
                MediaAsset.purpose == purpose,
            )
            .order_by(MediaAsset.created_at.desc(), MediaAsset.id)
            .limit(LIBRARY_LIMIT)
        )
    )


def describe_asset(row: MediaAsset, reused: bool) -> dict:
    return {
        "asset_id": str(row.id),
        "source": row.source_type,
        "provider_asset_id": row.details.get("provider_asset_id"),
        "source_url": row.details.get("source_url"),
        "license_name": row.details.get("license_name"),
        "license_url": row.details.get("license_url"),
        "permission": row.details.get("usage_permission"),
        "reused": reused,
    }


def authorized(row):
    return (
        row.status == "READY"
        and row.details.get("usage_permission") == "CAMPAIGN_RENDER"
        and (
            row.source_type == "UPLOAD"
            or (row.source_type == "PIXABAY" and stock_license(row.details))
        )
    )


def rank(entries):
    """Present every checked candidate with deterministic eligibility and order."""
    return sorted(
        entries,
        key=lambda entry: (entry["score"] is None, -(entry["score"] or 0), entry["candidate_id"]),
    )


def select_product(session, handoff, plan, excluded, diagnostics, publish):
    assets = internal_candidates(session, handoff["brand_id"], "IMAGE", "PRODUCT")
    required = set(words(handoff["brief"].get("offering_key") or ""))
    requested = set(words(plan.product_need or "")) & VISUAL_WORDS
    requested -= {"photo", "package", "packaging", "screen", "screenshot"}
    options = []
    choices = []
    for asset in assets:
        terms = candidate_terms(asset.details)
        reasons = []
        if asset.id in excluded:
            reasons.append("ALREADY_USED")
        if not authorized(asset) or asset.source_type != "UPLOAD":
            reasons.append("PERMISSION_REQUIRED")
        if min(asset.details.get("width", 0), asset.details.get("height", 0)) < 240:
            reasons.append("INSUFFICIENT_RESOLUTION")
        if required - terms:
            reasons.append("OFFERING_SCOPE_MISMATCH")
        if plan.screenshot_required and not terms.intersection(
            {"screenshot", "interface", "dashboard"}
        ):
            reasons.append("SPECIFIC_SCREENSHOT_REQUIRED")
        relevance = len(requested & terms)
        if requested and not relevance:
            reasons.append("SPECIFIC_PRODUCT_VISUAL_REQUIRED")
        score = relevance * 30 + len(required) * 30 if not reasons else None
        options.append(
            {
                "candidate_id": str(asset.id),
                "score": score,
                "rejection_reasons": reasons,
                "matched_terms": sorted((requested | required) & terms),
            }
        )
        if score is not None:
            choices.append((score, str(asset.id), asset))
    diagnostics["media_searches"].append(
        {
            "source": "INTERNAL",
            "result_count": len(assets),
            "eligible_count": len(choices),
            "candidates": rank(options),
        }
    )
    publish("MEDIA_DISCOVERY")
    choices.sort(key=lambda item: (-item[0], item[1]))
    if not choices or (len(choices) > 1 and not (choices[0][0] > choices[1][0])):
        raise DomainError(
            "PRODUCT_MEDIA_REQUIRED",
            "Upload the specific authorized product image in Media library.",
            422,
            details={
                "required_asset": plan.product_need,
                "offering_key": handoff["brief"].get("offering_key"),
            },
        )
    asset = choices[0][2]
    diagnostics["selected_media"] = describe_asset(asset, reused=True) | {
        "rationale": "Authorized product upload matched to the required visual.",
    }
    diagnostics["acquisition_seconds"] = 0
    publish("MEDIA_ACQUISITION")
    return SelectedMedia(product_asset_ids=(asset.id,))


def select_media(
    session,
    settings,
    handoff: dict,
    plan: MediaPlan,
    *,
    excluded_asset_ids=(),
    report: Callable[[str, dict], None] | None = None,
    provider: PixabayMediaProvider | None = None,
) -> SelectedMedia:
    """Reuse relevant library clips before bounded stock search, then acquire only the winner."""
    diagnostics = {"media_searches": []}

    def publish(stage):
        if report:
            report(stage, diagnostics)

    excluded = {UUID(str(asset_id)) for asset_id in excluded_asset_ids}
    if plan.product_need:
        return select_product(session, handoff, plan, excluded, diagnostics, publish)
    if not plan.queries:
        raise DomainError(
            "NO_VISUAL_DIRECTION", "The approved concept needs a specific background scene.", 422
        )

    brand_id = handoff["brand_id"]
    rows = internal_candidates(session, brand_id, "VIDEO", "BACKGROUND")
    library_results = []
    available = {}
    for row in rows:
        result = background_result(row.details, plan)
        reasons = result["rejection_reasons"]
        if not authorized(row):
            reasons.append("PERMISSION_REQUIRED")
        if row.id in excluded:
            reasons.append("ALREADY_USED")
        if reasons:
            result["score"] = None
        available[str(row.id)] = row
        library_results.append(result | {"candidate_id": str(row.id)})
    ordered = rank(library_results)
    diagnostics["media_searches"].append(
        {
            "source": "INTERNAL",
            "result_count": len(rows),
            "eligible_count": sum(entry["score"] is not None for entry in ordered),
            "candidates": ordered,
        }
    )
    publish("MEDIA_DISCOVERY")
    if ordered and ordered[0]["score"] is not None:
        top = ordered[0]
        asset = available[top["candidate_id"]]
        diagnostics["selected_media"] = describe_asset(asset, reused=True) | {
            "rationale": "Best relevant authorized library clip.",
            "ranking": top,
        }
        diagnostics["acquisition_seconds"] = 0
        publish("MEDIA_ACQUISITION")
        return SelectedMedia(background_asset_id=asset.id)

    excluded_stock = (
        {
            row.source_identity
            for row in session.scalars(
                select(MediaAsset).where(
                    MediaAsset.id.in_(excluded),
                    MediaAsset.purpose != "UGC_DEMO",
                    MediaAsset.brand_id == brand_id,
                    MediaAsset.source_type == "PIXABAY",
                )
            )
        }
        if excluded
        else set()
    )
    stock = provider or PixabayMediaProvider(settings)
    for query in plan.queries:
        try:
            search_id, stock_rows, cached = stock.search(session, query, "VIDEO")
        except DomainError as error:
            diagnostics["media_searches"].append(
                {
                    "source": "PIXABAY",
                    "query": query,
                    "error_code": error.code,
                }
            )
            publish("MEDIA_DISCOVERY")
            raise
        options, by_id = [], {}
        for candidate in stock_rows:
            provider_id = candidate["provider_asset_id"]
            if provider_id in by_id:
                continue
            result = background_result(candidate, plan)
            reasons = result["rejection_reasons"]
            if not stock_license(candidate) or not allowed_url(candidate.get("download_url")):
                reasons.append("LICENSE_OR_SOURCE_UNAVAILABLE")
            if f"VIDEO:{provider_id}" in excluded_stock:
                reasons.append("ALREADY_USED")
            if reasons:
                result["score"] = None
            by_id[provider_id] = candidate
            options.append(
                result
                | {
                    "candidate_id": provider_id,
                    "tags": candidate.get("tags", [])[:20],
                }
            )
        ordered = rank(options)
        diagnostics["media_searches"].append(
            {
                "source": "PIXABAY",
                "query": query,
                "search_id": search_id,
                "cache_hit": cached,
                "result_count": len(stock_rows),
                "eligible_count": sum(entry["score"] is not None for entry in ordered),
                "candidates": ordered,
            }
        )
        publish("MEDIA_DISCOVERY")
        if not ordered or ordered[0]["score"] is None:
            continue

        best = ordered[0]
        candidate = by_id[best["candidate_id"]]
        diagnostics["selected_media"] = {
            "source": "PIXABAY",
            "provider_asset_id": best["candidate_id"],
            "license_url": candidate["license_url"],
            "source_url": candidate["source_url"],
            "rationale": "Best relevant licensed clip returned for this query.",
            "ranking": best,
        }
        publish("MEDIA_ACQUISITION")
        started = time.perf_counter()
        try:
            reused = existing_stock(session, brand_id, "VIDEO", best["candidate_id"]) is not None
            asset = acquire_stock(session, settings, brand_id, candidate, stock)
            VideoService(session, settings).asset(brand_id, asset.id, "VIDEO", "BACKGROUND")
            actual = background_result(asset.details, plan)
            if not authorized(asset) or actual["score"] is None:
                raise DomainError(
                    "ACQUIRED_MEDIA_INCOMPATIBLE",
                    "The selected stock clip did not match its search details.",
                    422,
                    details={"rejection_reasons": actual["rejection_reasons"]},
                )
            diagnostics["selected_media"].update(describe_asset(asset, reused))
        finally:
            diagnostics["acquisition_seconds"] = round(time.perf_counter() - started, 3)
            publish("MEDIA_ACQUISITION")
        return SelectedMedia(background_asset_id=asset.id)

    raise DomainError(
        "NO_RELEVANT_MEDIA",
        "No authorized background matches the approved scene and video duration.",
        422,
        details={
            "duration_seconds": plan.duration_seconds,
            "visual_terms": list(plan.visual_terms),
        },
    )
