"""Operator annotations augment the original acquisition. Never infer rights from a URL."""

from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field, StrictBool
from sqlalchemy import select

from app.creative.engine.retrieval import describe_file, permitted_modes
from app.media_library.intake import Intake, digest_json, library_for
from app.media_library.schemas import Permissions, Record
from app.models import now
from app.video.models import MediaAsset

from .evidence import analysis, index
from .models import Creator, Generation
from .providers import Request, locked


class Moment(Record):
    activity: str = Field(min_length=2, max_length=80)
    expression: str = ""
    emotion: str = ""
    transition: str = ""
    movement: str = ""
    camera: str = ""
    environment: str = ""
    framing: str = ""
    lighting: str = ""
    styling: str = ""
    gaze: str = ""
    gestures: str = ""
    sequence: list[str] = []
    props: list[str] = []
    quality: str = ""
    patterns: list[str] = []
    contexts: list[str] = []
    start_ms: int = Field(default=0, ge=0)
    end_ms: int | None = Field(None, gt=0)
    caption_y: float = Field(default=0.22, ge=0.18, le=0.65)
    feature: str = ""
    problem: str = ""
    benefit: str = ""
    angles: list[str] = []


class CreatorProfile(Record):
    name: str = Field(min_length=1)
    description: str
    appearance: dict = {}
    personality: str = ""
    presentation: str = ""
    contexts: list[str] = []


class Identity(CreatorProfile):
    portraits: list[UUID] = Field(min_length=1)


class Asset(Record):
    path: Path
    kind: Literal["portrait", "reference", "footage", "music", "demo"]
    source: str = Field(min_length=1)
    rights: Permissions
    fal_authorized: StrictBool = False
    generation_authorized: StrictBool = False
    replacement_authorized: StrictBool = False
    moment: Moment | None = None
    job: str | None = None
    actual_cents: int | None = Field(None, ge=0)


def ensure(ok, message):
    if not ok:
        raise ValueError(message)


def ingest(db, config, item, brand_id=None, *, live=False, expected_hash=None):
    kind = item.kind
    ensure(
        (kind == "demo" or live and kind == "footage") == bool(brand_id),
        "Demos require a brand and a private library",
    )
    ensure(item.rights.license_reference, "Record a license or ownership reference")
    if kind in ("portrait", "reference"):
        ensure(item.generation_authorized, "Explicit permission for generation required")
        ensure(
            not item.rights.private_draft and not item.rights.commercial_picture,
            "Inputs cannot be rendered directly",
        )
    if kind in ("footage", "reference", "demo"):
        ensure(item.rights.analyze_visual, "Local frame sampling requires visual permission")
        ensure(item.moment, "Supply a reviewed activity and usable range")
    if kind == "footage":
        ensure(item.job, "Link the generation request")
        job = db.get(Generation, item.job)
        ensure(
            job and job.data["provider"] == ("fal" if live else "manual"),
            "Expected manual generation request",
        )
        authorize(db, Request.model_validate(job.data["request"]))
    metadata = item.model_dump(mode="json", exclude={"path", "rights"})
    # Preserve acquisition fingerprints for pre-provider manual imports.
    if not metadata["fal_authorized"]:
        metadata.pop("fal_authorized")
    if metadata["moment"]:
        for field in ("gaze", "gestures", "sequence"):
            if not metadata["moment"][field]:
                metadata["moment"].pop(field)
    scope = str(config.creative_workspace_id or "")
    if brand_id:
        metadata["workspace"] = scope
    origin = dict(
        source_type="GENERATED" if kind == "footage" else "UPLOAD",
        source_identity=digest_json([metadata, item.rights.model_dump(mode="json")]),
        expected_media_type="IMAGE" if kind == "portrait" else "VIDEO",
        ugc=metadata,
    )
    row = Intake(db, config).ingest(
        library_for(db, brand_id),
        item.path,
        "UGC_" + kind.upper(),
        origin,
        item.moment.activity if item.moment else kind,
        [],
        item.rights.model_dump(mode="json"),
        {"source": item.source},
        expected_hash=expected_hash,
        defer_commit=expected_hash is not None,
    )
    if kind in ("demo", "reference", "footage"):
        duration = int(row.details["duration_seconds"] * 1000)
        ensure(
            item.moment.start_ms < (item.moment.end_ms or duration) <= duration,
            "Invalid usable range",
        )
        index(db, config, row, item.moment, duration, local=item.path if expected_hash else None)
    if kind == "footage":
        job = locked(db, item.job)
        ensure(
            job.status == "AWAITING_IMPORT" or job.data.get("asset") == str(row.id),
            "Result already imported",
        )
        if job.status == "AWAITING_IMPORT":
            attempts = job.data["attempts"]
            job.data = dict(
                job.data,
                attempts=[
                    *attempts[:-1],
                    dict(attempts[-1], end=now().isoformat(), status="IMPORTED"),
                ],
                asset=str(row.id),
                actual_cents=item.actual_cents,
                completed=now().isoformat(),
            )
            job.status = "IMPORTED"
    return row


def identity(db, key, data, state):
    for uid in data.portraits:
        row = db.get(MediaAsset, uid)
        ensure(row and row.purpose == "UGC_PORTRAIT", "Creator requires portrait assets")
    previous = db.get(Creator, key, with_for_update=True)
    payload = data.model_dump(mode="json")
    version = 1 if not previous else previous.version + int(previous.data != payload)
    db.merge(Creator(key=key, state=state, data=payload, version=version))


def valid_grant(asset, inputs=None):
    grants = asset.permissions
    today = now().date().isoformat()
    if grants.get("revoked") or not grants.get("license_reference") or asset.status != "READY":
        return False
    if today < (grants.get("valid_from") or today) or today > (grants.get("valid_until") or today):
        return False
    if inputs is not None:
        for field, key in (
            ("workspace_ids", "workspace_id"),
            ("channels", "channel"),
            ("territories", "region"),
        ):
            if grants.get(field) and str(inputs.get(key) or "").casefold() not in {
                s.casefold() for s in grants[field]
            }:
                return False
    return True


def authorize(db, request, inputs=None):
    creator = db.get(Creator, request.creator)
    ensure(
        creator and creator.state == "active" and creator.version == request.version,
        "Inactive or superseded creator",
    )
    ensure(all(str(uid) in creator.data["portraits"] for uid in request.images), "Wrong portrait")
    for uid in [*request.images, request.reference]:
        if uid is None:
            continue
        asset = db.get(MediaAsset, uid)
        ensure(asset and valid_grant(asset, inputs), "Input unavailable")
        card = asset.details.get("ugc", {})
        ensure(card.get("generation_authorized"), "Generation grant missing")
        if request.settings.get("fal_transfer"):
            ensure(
                card.get("fal_authorized") and asset.permissions.get("transfer_frames"),
                "Provider transfer unavailable",
            )
        if uid == request.reference:
            ensure(card["kind"] == "reference", "Select an authorized reference")
            if request.mode == "identity_replacement":
                ensure(card["replacement_authorized"], "Identity replacement grant missing")
    return creator


def review(db, key, reviewer, approve):
    job = locked(db, key)
    ensure(
        job and job.status in ("IMPORTED", "APPROVED", "REJECTED") and reviewer.strip(),
        "Import footage and identify reviewer",
    )
    authorize(db, Request.model_validate(job.data["request"]))
    ensure(job.data["provider"] != "fal", "Private footage cannot enter shared review")
    job.status = "APPROVED" if approve else "REJECTED"
    job.data = dict(
        job.data,
        reviews=[
            *job.data.get("reviews", []),
            dict(by=reviewer, at=now().isoformat(), status=job.status),
        ],
    )


def eligible(db, row, brand, inputs):
    card = row.details["ugc"]
    kind = card["kind"]
    if (kind == "demo" or row.brand_id is not None) and (
        row.brand_id != brand or card["workspace"] != (inputs.get("workspace_id") or "")
    ):
        return False
    if kind == "footage":
        job = db.get(Generation, card["job"], populate_existing=True)
        if not job or job.data.get("asset") != str(row.id):
            return False
        if job.data["provider"] == "fal":
            if (
                job.status != "ACCEPTED"
                or row.brand_id != brand
                or job.data["workspace"] != inputs.get("workspace_id")
            ):
                return False
        elif job.status != "APPROVED":
            return False
        try:
            authorize(db, Request.model_validate(job.data["request"]), inputs)
        except ValueError:
            return False
    return kind in ("demo", "footage", "music") and (
        "MUSIC" if kind == "music" else "MUTE"
    ) in permitted_modes(row, brand, inputs)


def catalogue(db, brand, inputs):
    for row in db.scalars(
        select(MediaAsset)
        .where(
            MediaAsset.purpose.in_(["UGC_FOOTAGE", "UGC_DEMO", "UGC_MUSIC"]),
            (MediaAsset.brand_id == brand) | MediaAsset.brand_id.is_(None),
        )
        .order_by(MediaAsset.created_at.desc())
    ):
        if not eligible(db, row, brand, inputs):
            continue
        card = row.details["ugc"]
        moment = card["moment"] or {}
        duration = int(row.details["duration_seconds"] * 1000)
        start = moment.get("start_ms", 0)
        end = moment.get("end_ms") or duration
        file = describe_file(db, row)
        if not file or not start < end <= duration:
            continue
        item = dict(
            asset_id=str(row.id),
            file=file,
            grant_digest=digest_json(row.permissions),
            media_type="VIDEO",
            keyable=False,
            duration_ms=duration,
            modes=["MUSIC" if card["kind"] == "music" else "MUTE"],
            kind=card["kind"],
            moment=moment,
            start=start,
            available=end - start,
            preview=row.permissions.get("customer_preview", False),
        )
        if card["kind"] != "music":
            evidence = analysis(db, row)
            if not evidence:
                continue
            from app.media_understanding.models import MomentVersion

            saved = db.get(MomentVersion, (evidence.id, evidence.moment_revision, "m1"))
            if not saved:
                continue
            item["card"] = {
                k: saved.payload.get(k)
                for k in (
                    "action",
                    "expression",
                    "interpretations",
                    "creative_uses",
                    "storytelling_mechanisms",
                    "composition",
                )
            }
            item.update(
                analysis_id=str(evidence.id),
                moment_key="m1",
                moment_revision=evidence.moment_revision,
                range=[start, end],
            )
        if card["kind"] == "music" and not row.details.get("audio_streams"):
            continue
        if card["kind"] == "footage":
            job = db.get(Generation, card["job"])
            creator = db.get(Creator, job.data["request"]["creator"])
            portrait = db.get(MediaAsset, UUID(creator.data["portraits"][0]))
            item.update(
                creator=creator.key,
                version=creator.version,
                name=creator.data["name"],
                portrait=str(portrait.id)
                if portrait
                and valid_grant(portrait, inputs)
                and portrait.permissions.get("customer_preview")
                else None,
                job=job.key,
                model=job.data["request"]["model"],
                provider=job.data["provider"],
                actual_cents=job.data["actual_cents"],
                generated=job.data["completed"],
            )
        yield item
