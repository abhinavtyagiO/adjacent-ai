"""Local generation providers and common request contract."""

from datetime import timedelta
from typing import Literal, Protocol
from uuid import UUID

from pydantic import Field, model_validator
from sqlalchemy import select, text

from app.media_library.intake import digest_json
from app.media_library.schemas import Record
from app.models import now

from .models import Generation

Mode = Literal[
    "animation",
    "motion_transfer",
    "reference_guided",
    "identity_conditioned",
    "identity_replacement",
]


class Request(Record):
    creator: str
    version: int = Field(ge=1)
    images: list[UUID] = Field(min_length=1, max_length=8)
    reference: UUID | None = None
    mode: Mode
    prompt: str = Field(max_length=2000)
    model: str
    aspect: str = "9:16"
    seconds: int = Field(ge=1, le=180)
    resolution: str = "1080x1920"
    audio: Literal["off", "generate"] = "off"
    settings: dict = {}

    @model_validator(mode="after")
    def supported(self):
        if bool(self.reference) != (
            self.mode in ("reference_guided", "motion_transfer", "identity_replacement")
        ):
            raise ValueError("Choose an exact mode matching the reference inputs")
        return self


class Provider(Protocol):
    modes: set[str]
    cancellable: bool

    def estimate(self, request: Request) -> int: ...
    def submit(self, key: str, request: Request) -> str: ...
    def status(self, ticket: str) -> str: ...
    def result(self, ticket: str) -> str: ...
    def cancel(self, ticket: str) -> None: ...


class Mock:
    modes = {
        "animation",
        "motion_transfer",
        "reference_guided",
        "identity_conditioned",
        "identity_replacement",
    }
    cancellable = True

    def estimate(self, request):
        return 0

    def submit(self, key, request):
        return "fixture-" + digest_json([key, request.model_dump(mode="json")])

    def status(self, ticket):
        return "SUCCEEDED"

    def result(self, ticket):
        return "mock://" + ticket

    def cancel(self, ticket):
        pass


class Manual(Mock):
    def submit(self, key, request):
        return "manual-" + digest_json([key, request.model_dump(mode="json")])

    cancellable = False

    def status(self, ticket):
        return "AWAITING_IMPORT"

    def result(self, ticket):
        raise ValueError("Import the reviewed file separately")

    def cancel(self, ticket):
        raise ValueError("Manual work cannot be cancelled here")


def locked(session, key):
    session.execute(
        text("select pg_advisory_xact_lock(hashtextextended(:key,0))"), {"key": "ugc/" + key}
    )
    return session.scalar(
        select(Generation)
        .filter_by(key=key)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def transition(session, config, key, action, provider="manual", request=None):
    if not key or not isinstance(key, str) or len(key) > 120:
        raise ValueError("Supply a stable generation key")
    job = locked(session, key)
    if action == "submit":
        payload = request.model_dump(mode="json")
        fingerprint = digest_json([provider, payload])
        if job:
            if job.fingerprint != fingerprint:
                raise ValueError("Key already bound to another request")
            return job
        if provider == "mock" and not config.ugc_mock_enabled:
            raise ValueError("Mock disabled")
        if provider not in {"mock", "manual"}:
            raise ValueError("Provider unavailable")
        adapter = {"mock": Mock, "manual": Manual}[provider]()
        if request.mode not in adapter.modes:
            raise ValueError("Unsupported generation capability")
        estimate = adapter.estimate(request)
        if estimate > config.ugc_max_cents or estimate != 0:
            raise ValueError("Paid dispatch disabled")
        job = Generation(
            key=key,
            status="QUEUED",
            fingerprint=fingerprint,
            data=dict(
                request=payload,
                provider=provider,
                estimated_cents=estimate,
                actual_cents=0 if provider == "mock" else None,
                attempts=[],
            ),
        )
        session.add(job)
        session.flush()
    if not job:
        raise ValueError("Unknown generation key")
    data = job.data.copy()
    if data["provider"] == "fal":
        raise ValueError("Use the live opening workflow")
    adapter = {"mock": Mock, "manual": Manual}[data["provider"]]()
    attempts = data["attempts"]
    if action == "cancel" and not adapter.cancellable:
        raise ValueError("Cancellation unsupported")
    if action == "cancel" and job.status == "RUNNING":
        adapter.cancel(data["ticket"])
        job.status = "CANCELLED"
    elif job.status == "QUEUED" or (action == "retry" and job.status == "FAILED"):
        if len(attempts) >= 3:
            raise ValueError("Attempt limit reached")
        req = Request.model_validate(data["request"])
        data["ticket"] = adapter.submit(key, req)
        data["deadline"] = (now() + timedelta(minutes=10)).isoformat()
        data["attempts"] = [*attempts, dict(start=now().isoformat())]
        job.status = "RUNNING" if data["provider"] == "mock" else "AWAITING_IMPORT"
    elif action == "poll" and job.status == "RUNNING":
        if now().isoformat() > data["deadline"]:
            job.status = "FAILED"
            data["error"] = "MOCK_TIMEOUT"
        elif data["request"]["settings"].get("fail_first") and len(attempts) == 1:
            job.status = "FAILED"
            data["error"] = "MOCK_FAILURE"
        else:
            job.status = adapter.status(data["ticket"])
            data["result"] = adapter.result(data["ticket"])
    if job.status in ("FAILED", "SUCCEEDED", "CANCELLED") and "end" not in attempts[-1]:
        data["attempts"] = [
            *attempts[:-1],
            dict(
                attempts[-1],
                end=now().isoformat(),
                status=job.status,
                error=data.pop("error", None),
            ),
        ]
    job.data = data
    return job
