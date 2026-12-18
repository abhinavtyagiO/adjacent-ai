"""Brand-private openings in the existing operator generation ledger."""

import time
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from sqlalchemy import select

from app.media_library.intake import digest_json
from app.media_library.schemas import Permissions
from app.models import Brand, now
from app.video.models import MediaAsset
from app.video.process import MediaProcessor

from .fal import MODEL, TIERS, Failure, Fal, prompt, ticket_id
from .library import Asset, Moment, authorize, ensure, ingest, valid_grant
from .models import Creator, Generation
from .providers import Request, locked

ACTIVE = (
    "RESERVED",
    "SUBMITTING",
    "IN_QUEUE",
    "IN_PROGRESS",
    "DOWNLOADING",
    "AWAITING_IMPORT",
    "CANCELLING",
)


def enabled(c):
    return bool(
        c.ugc_live_generation_enabled
        and c.ugc_video_provider == "fal"
        and c.ugc_video_model == MODEL
        and c.creative_workspace_id
        and c.fal_key
        and c.fal_key.get_secret_value().strip()
        and min(
            c.ugc_max_cents,
            c.ugc_workspace_max_cents,
            c.ugc_output_cents_per_second,
            c.ugc_input_cents_per_second,
        )
        > 0
    )


def scope(c):
    return dict(workspace_id=str(c.creative_workspace_id), channel="Instagram")


def jobs(db, c):
    return select(Generation).where(
        Generation.data["workspace"].astext == str(c.creative_workspace_id),
        Generation.data["provider"].astext == "fal",
    )


def allowed(asset, c):
    return (
        asset
        and asset.purpose in ("UGC_PORTRAIT", "UGC_REFERENCE")
        and asset.brand_id is None
        and valid_grant(asset, scope(c))
        and asset.permissions.get("customer_preview")
        and asset.permissions.get("transfer_frames")
        and all(asset.details["ugc"].get(k) for k in ("fal_authorized", "generation_authorized"))
    )


def direction(db, c, creator, ref, seconds):
    ensure(enabled(c), "Live openings are unavailable")
    person = db.get(Creator, creator)
    ensure(person and person.state == "active", "Select an active creator")
    photo = db.get(MediaAsset, UUID(person.data["portraits"][0]))
    video = db.get(MediaAsset, ref)
    ensure(allowed(photo, c) and allowed(video, c), "Select cleared inputs")
    card = video.details["ugc"]
    ensure(
        card["kind"] == "reference" and card.get("replacement_authorized"),
        "Select a cleared performance",
    )
    m = card["moment"]
    start = m.get("start_ms", 0)
    end = m.get("end_ms") or int(video.details["duration_seconds"] * 1000)
    ensure(type(seconds) is int and 2 <= seconds <= 45, "Choose 2–45 seconds")
    length = max(seconds, c.ugc_generation_seconds)
    req = Request(
        creator=creator,
        version=person.version,
        images=[photo.id],
        reference=ref,
        mode="identity_replacement",
        model=c.ugc_video_model,
        aspect=c.ugc_video_aspect_ratio,
        resolution=c.ugc_video_resolution,
        seconds=length,
        audio="generate" if c.ugc_video_audio_enabled else "off",
        prompt=prompt(
            person.data.get("appearance", {}),
            m,
            length,
            c.ugc_video_aspect_ratio,
            version=c.ugc_prompt_version,
            source_ms=end - start,
        ),
        settings=dict(
            fal_transfer=True,
            version=c.ugc_prompt_version,
            start_ms=start,
            end_ms=end,
            reference_hash=video.content_hash,
            portrait_hash=photo.content_hash,
        ),
    )
    authorize(db, req, scope(c))
    return req, Fal(c).estimate(req)


def quote_for(db, c, brand, req, price, benchmark=None):
    fp = digest_json(
        [str(c.creative_workspace_id), str(brand), "fal", req.model_dump(mode="json"), benchmark]
    )
    released = sorted(
        db.scalars(
            jobs(db, c)
            .with_only_columns(Generation.key)
            .where(Generation.fingerprint == fp, Generation.status == "RELEASED")
        )
    )
    return digest_json([fp, price, released])


def reserve(db, c, brand, req, price, quote, benchmark=None):
    workspace = str(c.creative_workspace_id)
    payload = req.model_dump(mode="json")
    fp = digest_json([workspace, str(brand), "fal", payload, benchmark])
    locked(db, "budget." + workspace)
    ensure(quote == quote_for(db, c, brand, req, price, benchmark), "Review the updated estimate")
    rows = list(db.scalars(jobs(db, c)))
    for row in rows:
        if row.fingerprint == fp and (benchmark or row.status != "RELEASED"):
            return row
    spent = sum(
        row.data.get("reserved_cents", 0) + (row.data.get("actual_cents") or 0) for row in rows
    )
    ensure(
        enabled(c) and 0 < price <= c.ugc_max_cents and spent + price <= c.ugc_workspace_max_cents,
        "Opening budget unavailable",
    )
    key = "fal." + digest_json([fp, len(rows)])
    row = Generation(
        key=key,
        fingerprint=fp,
        status="RESERVED",
        data=dict(
            provider="fal",
            workspace=workspace,
            brand=str(brand),
            request=payload,
            estimated_cents=price,
            reserved_cents=price,
            actual_cents=None,
            created=time.time(),
            due=0,
            attempts=[],
        ),
    )
    db.add(row)
    db.flush()
    return row


def update(row, state, **values):
    row.status = state
    row.data = dict(row.data, **values)


def operator(db, c, cmd):
    """Trusted CLI only. A zero settlement requires verified non-billing."""
    if cmd["action"] == "benchmark":
        ensure(db.get(Brand, UUID(cmd["brand"])), "Unknown brand")
        req, price = direction(db, c, cmd["creator"], UUID(cmd["reference"]), cmd["seconds"])
        ensure(
            cmd.get("key") and cmd.get("confirmed_cents") == price, "Confirm exact benchmark price"
        )
        return reserve(
            db,
            c,
            UUID(cmd["brand"]),
            req,
            price,
            quote_for(db, c, UUID(cmd["brand"]), req, price, cmd["key"]),
            cmd["key"],
        ).key
    locked(db, "budget." + str(c.creative_workspace_id))
    row = locked(db, cmd["key"])
    ensure(row and row.data.get("workspace") == str(c.creative_workspace_id), "Unknown job")
    if cmd["action"] == "settle":
        cost = cmd["actual_cents"]
        ensure(
            type(cost) is int
            and cost >= 0
            and row.status not in ACTIVE
            and row.data["actual_cents"] is None
            and cmd.get("evidence"),
            "Verify final billing first",
        )
        state = (
            "RELEASED"
            if row.status in ("UNKNOWN", "FAILED", "TIMEOUT", "CANCELLED") and not cost
            else row.status
        )
        update(row, state, reserved_cents=0, actual_cents=cost, billing_reference=cmd["evidence"])
    else:
        ensure(row.status in ("UNKNOWN", "FAILED", "TIMEOUT", "CANCELLED"), "Cannot reconcile")
        ticket = ticket_id(cmd["ticket"])
        ensure(
            not db.scalar(
                select(Generation.key).where(
                    Generation.key != row.key, Generation.data["ticket"].astext == ticket
                )
            ),
            "Receipt already linked",
        )
        ensure(
            row.data.get("ticket", ticket) == ticket and row.data["reserved_cents"],
            "Check the original receipt",
        )
        update(row, "IN_QUEUE", ticket=ticket, due=0, started=time.time(), errors=0)
    return row.status


def receive(db, c, adapter, row, req):
    start = time.time()
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "opening.mp4"
        adapter.download(adapter.result(row.data["ticket"]), path)
        processor = MediaProcessor(30)
        raw = processor.probe(path)
        details = processor.describe(raw, path.stat().st_size)
        w, h = map(int, req.aspect.split(":"))
        ensure(
            details["extension"] == "mp4"
            and details["media_type"] == "VIDEO"
            and details["codec"] == "h264"
            and abs(details["duration_seconds"] - req.seconds) < 0.15
            and 20 <= details["frame_rate"] <= 60
            and abs(details["width"] / details["height"] - w / h) < 0.04
            and min(details["width"], details["height"]) >= TIERS[req.resolution] * 0.94
            and details["audio_streams"] <= int(req.audio == "generate"),
            "Unexpected output",
        )
        downloaded = time.time()
        ref = db.get(MediaAsset, req.reference)
        moment = Moment.model_validate(
            dict(
                ref.details["ugc"]["moment"],
                start_ms=0,
                end_ms=None,
                feature="",
                problem="",
                benefit="",
                angles=[],
            )
        )
        asset = Asset(
            path=path,
            source="Private generation " + row.key,
            kind="footage",
            job=row.key,
            moment=moment,
            rights=Permissions(
                analyze_visual=True,
                license_reference=row.key,
                customer_preview=True,
                private_draft=True,
                workspace_ids=[c.creative_workspace_id],
            ),
        )
        brand = UUID(row.data["brand"])
        result = ingest(db, c, asset, brand, live=True)
        current = locked(db, row.key)
        ensure(
            current.status == "IMPORTED" and result.brand_id == brand, "Private intake incomplete"
        )
        update(
            current,
            "REVIEW",
            technical=details,
            download_seconds=downloaded - start,
            ingestion_seconds=time.time() - downloaded,
        )


def tick(factory, c, adapter=None):
    if not enabled(c):
        return
    adapter = adapter or Fal(c)
    with factory() as db:
        locked(db, "dispatch." + str(c.creative_workspace_id))
        rows = list(
            db.scalars(
                jobs(db, c).where(Generation.status.in_(ACTIVE)).order_by(Generation.updated)
            )
        )
        busy = sum(r.status != "RESERVED" for r in rows)
        row = next(
            (
                r
                for r in rows
                if r.data["due"] <= time.time()
                and (r.status != "RESERVED" or busy < c.ugc_generation_max_concurrency)
            ),
            None,
        )
        if not row:
            return
        key = row.key
        row = locked(db, key)
        if row.status not in ACTIVE or row.data["due"] > time.time():
            return
        data = row.data
        stage = row.status
        req = Request.model_validate(data["request"])
        clock = time.time()
        interval = c.ugc_generation_poll_interval_seconds
        try:
            if stage == "SUBMITTING":
                update(row, "UNKNOWN", failure="LOST_RECEIPT")
            elif (
                stage == "CANCELLING"
                and clock - data["started"] <= c.ugc_generation_timeout_seconds
            ):
                adapter.cancel(data["ticket"])
                update(row, "CANCELLED")
            elif stage == "RESERVED":
                # A reduced cap or newly reconciled overage must stop pending dispatches too.
                spent = sum(
                    j.data["reserved_cents"] + (j.data.get("actual_cents") or 0)
                    for j in db.scalars(jobs(db, c))
                )
                ensure(spent <= c.ugc_workspace_max_cents, "Workspace budget changed")
                current, price = direction(db, c, req.creator, req.reference, req.seconds)
                ensure(
                    req == current
                    and price == data["estimated_cents"]
                    and price <= c.ugc_max_cents,
                    "Settings changed",
                )
                adapter.prepare(
                    db, db.get(MediaAsset, req.images[0]), db.get(MediaAsset, req.reference), req
                )
                db.expire_all()
                authorize(db, req, scope(c))
                update(
                    row,
                    "SUBMITTING",
                    started=clock,
                    due=time.time() + 120,
                    attempts=[dict(start=now().isoformat(), status="SUBMITTING")],
                )
                db.commit()
                stage = "SUBMITTING"
                ticket = ticket_id(adapter.submit(key, req))
                row = locked(db, key)
                update(
                    row,
                    "IN_QUEUE",
                    ticket=ticket,
                    due=time.time() + interval,
                    submitted=time.time(),
                    attempts=[dict(row.data["attempts"][0], status="IN_QUEUE", ticket=ticket)],
                )
            elif clock - data["started"] > c.ugc_generation_timeout_seconds:
                update(row, "TIMEOUT", failure=stage)
            else:
                authorize(db, req, scope(c))
                if stage in ("DOWNLOADING", "AWAITING_IMPORT"):
                    update(row, "AWAITING_IMPORT", due=clock + 300)
                    db.commit()
                    receive(db, c, adapter, row, req)
                else:
                    state = adapter.status(data["ticket"])
                    ensure(
                        state in ("IN_QUEUE", "IN_PROGRESS", "COMPLETED", "FAILED"),
                        "Unexpected status",
                    )
                    values = dict(due=clock + interval, errors=0)
                    if state != "IN_QUEUE" and "queue_seconds" not in data:
                        values["queue_seconds"] = (
                            clock - data["submitted"] if "submitted" in data else None
                        )
                    if state == "COMPLETED":
                        state = "DOWNLOADING"
                        values.update(due=0, generation_seconds=clock - data["started"])
                    update(row, state, **values)
            db.commit()
        except Exception as exc:
            db.rollback()
            row = locked(db, key)
            if row.status != stage and not (
                stage == "DOWNLOADING" and row.status == "AWAITING_IMPORT"
            ):
                return
            errors = data.get("errors", 0) + 1
            code = str(exc.status) if isinstance(exc, Failure) else type(exc).__name__
            values = dict(failure=stage + "_" + code, errors=errors)
            if stage == "RESERVED":
                update(row, "RELEASED", reserved_cents=0, actual_cents=0, **values)
            elif stage == "SUBMITTING":
                update(row, "UNKNOWN", **values)
            elif errors < c.ugc_generation_max_attempts or code == "429":
                update(
                    row,
                    row.status,
                    due=time.time()
                    + max(getattr(exc, "delay", 0), min(120, interval * 2 ** min(6, errors))),
                    **values,
                )
            else:
                update(row, "FAILED", **values)
            db.commit()
