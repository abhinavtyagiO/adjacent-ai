"""Run one JSON operator command per transaction."""

import json
import sys
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, FiniteFloat
from sqlalchemy import select

from app.config import get_settings
from app.creative.engine.models import CreativePlanRevision
from app.db import get_factory
from app.media_library.intake import digest_json
from app.media_library.schemas import Record

from .hooks import Example, upsert
from .library import Asset, Identity, authorize, ensure, identity, ingest, review
from .models import Creator, Generation, Hook, Observation
from .providers import Manual, Mock, Request, transition


class Outcome(Record):
    action: Literal["observe"]
    plan_id: UUID
    revision: int = Field(ge=1)
    kind: Literal["observed", "attributed"]
    source: str = Field(min_length=1)
    at: datetime
    metrics: dict[str, FiniteFloat] = Field(min_length=1)
    published_id: str | None = None
    attribution_method: str | None = None


def execute(db, config, cmd):
    action = cmd["action"]
    key = cmd.get("key")
    if action in ("reconcile", "settle", "benchmark"):
        from .live import operator

        return operator(db, config, cmd)
    if action == "capabilities":
        from .live import MODEL, Fal, enabled

        return {
            "fal": dict(
                modes=sorted(Fal.modes),
                cancel=True,
                enabled=enabled(config),
                paid=True,
                model=MODEL,
            )
        } | {
            k: dict(
                modes=sorted(adapter.modes),
                cancel=adapter.cancellable,
                enabled=k == "manual" or config.ugc_mock_enabled,
                paid=False,
            )
            for k, adapter in [("manual", Manual), ("mock", Mock)]
        }
    if action == "get":
        model = {"creator": Creator, "hook": Hook, "job": Generation}[cmd["kind"]]
        row = db.get(model, key)
        ensure(row, "Unknown key")
        return dict(
            key=row.key,
            data=row.data,
            version=getattr(row, "version", None),
            state=getattr(row, "state", None),
            status=getattr(row, "status", None),
        )
    if action == "list":
        model = {"creator": Creator, "hook": Hook, "job": Generation}[cmd["kind"]]
        return [r.key for r in db.scalars(select(model).order_by(model.updated.desc()))]
    if action == "asset":
        asset = Asset.model_validate(cmd["data"])
        ensure(asset.kind != "demo", "Use the private upload endpoint")
        return str(ingest(db, config, asset).id)
    if action == "creator":
        ensure(key and cmd["state"] in ("active", "draft", "archived"), "Check key and state")
        identity(db, key, Identity.model_validate(cmd["data"]), cmd["state"])
    elif action == "hook":
        return upsert(db, Example.model_validate(cmd["data"]))
    elif action == "observe":
        outcome = Outcome.model_validate(cmd)
        ensure(
            outcome.kind != "attributed" or outcome.attribution_method, "Supply attribution method"
        )
        cmd = outcome.model_dump(mode="json")
        plan = db.get(CreativePlanRevision, (UUID(cmd["plan_id"]), cmd["revision"]))
        ensure(
            plan and cmd["kind"] in ("observed", "attributed") and cmd["source"] and cmd["at"],
            "Identify the exact published revision and source",
        )
        db.merge(
            Observation(
                key=digest_json(
                    [cmd["source"], cmd["plan_id"], cmd["revision"], cmd["kind"], cmd["at"]]
                    + ([cmd["published_id"]] if cmd.get("published_id") else [])
                ),
                plan_id=plan.plan_id,
                revision=plan.revision,
                data=cmd,
            )
        )
    elif action == "review":
        ensure(type(cmd["approve"]) is bool, "Approval must be a boolean")
        review(db, key, cmd["by"], cmd["approve"] is True)
    elif action in ("submit", "retry", "poll", "cancel"):
        req = Request.model_validate(cmd["data"]) if action == "submit" else None
        if req:
            authorize(db, req)
        job = transition(db, config, key, action, cmd.get("provider", "manual"), req)
        return dict(status=job.status, **job.data)
    else:
        raise ValueError("Unknown action")
    return key


if __name__ == "__main__":
    config = get_settings()
    with get_factory(config.database_url)() as db:
        result = execute(db, config, json.load(sys.stdin))
        db.commit()
    print(json.dumps(result))
