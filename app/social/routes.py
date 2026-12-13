"""One login attempt per brand. Only confirmed selections become durable connections."""

import secrets
from datetime import datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import PlainTextResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError

from app.api.routes import DB, authorize
from app.config import get_settings
from app.errors import DomainError
from app.models import Brand, now
from app.social.meta import AccountProvider, denied, expiry, provider
from app.social.models import LoginAttempt, SocialConnection
from app.social.security import (
    CALLBACK,
    Access,
    configured,
    digest,
    require_access,
    seal,
    unavailable,
    unseal,
)


def private_response(response: Response):
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(
    prefix="/v1/brands/{brand_id}/social",
    tags=["workspace-workflow"],
    dependencies=[Depends(authorize), Depends(private_response)],
)
callback_router = APIRouter()
Owner = Annotated[Access, Depends(require_access)]
Provider = Annotated[AccountProvider, Depends(provider)]


class Choice(BaseModel):
    key: UUID
    username: str


class RecentPost(BaseModel):
    id: str
    kind: str
    caption: str
    timestamp: str
    permalink: str


class AdAsset(BaseModel):
    id: str
    name: str
    currency: str
    active: bool


class AccountCapabilities(BaseModel):
    profile: bool
    recent_posts: bool
    discover_ads: bool
    publish: Literal[False] = False
    activate_ads: Literal[False] = False


class AccountView(BaseModel):
    capabilities: AccountCapabilities
    id: UUID
    username: str
    name: str
    status: Literal["CONNECTED", "RECONNECT_REQUIRED"]
    expires_at: datetime | None
    synced_at: datetime
    posts: list[RecentPost] | None
    scopes: list[str] | None
    ad_status: Literal["NOT_GRANTED", "NOT_SHARED", "DISCOVERED", "UNAVAILABLE"]
    ad_accounts: list[AdAsset]


class SocialState(BaseModel):
    ready: bool
    connections: list[AccountView]
    choices: list[Choice]
    attempt_id: UUID | None


class StartLogin(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reconnect_id: UUID | None = None


class LoginLink(BaseModel):
    url: str


class FinishLogin(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ticket: str = Field(pattern=r"^[a-zA-Z0-9_-]{43}$")


class SelectAccount(BaseModel):
    model_config = ConfigDict(extra="forbid")
    attempt_id: UUID
    choice: UUID | None


def fingerprint():
    s = get_settings()
    return digest(
        "|".join(
            [
                s.meta_app_id,
                s.meta_login_config_id,
                s.meta_redirect_uri,
                s.social_workspace_origin,
                s.meta_graph_version,
            ]
        )
    )


def scope(owner):
    return select(SocialConnection).where(
        SocialConnection.workspace_id == owner.workspace,
        SocialConnection.brand_id == owner.brand,
        SocialConnection.provider == "instagram",
    )


def existing(db, owner, connection_id):
    result = db.scalar(scope(owner).where(SocialConnection.id == connection_id))
    if not result:
        raise DomainError("NOT_FOUND", "Account unavailable for this brand.", 404)
    return result


def context(row):
    base = f"{row.workspace_id}:{row.brand_id}:{row.id}"
    if isinstance(row, LoginAttempt):
        return f"login:{base}:{row.session_hash}:{row.config_hash}"
    return f"grant:{base}:{row.provider}:{row.account_id}"


def stale():
    return DomainError("LOGIN_EXPIRED", "This connection request expired. Start again.", 409)


def require_attempt(db, owner, attempt_id=None):
    row = db.get(
        LoginAttempt, (owner.workspace, owner.brand), with_for_update=True, populate_existing=True
    )
    if (
        not row
        or row.session_hash != owner.session
        or row.expires_at <= now()
        or row.config_hash != fingerprint()
        or (attempt_id and row.id != attempt_id)
    ):
        raise stale()
    return row


def save(db):
    try:
        db.commit()
    except (StaleDataError, IntegrityError):
        db.rollback()
        raise DomainError(
            "ACCOUNT_CHANGED", "The connection changed. Refresh Settings.", 409
        ) from None


def view(row):
    status = "RECONNECT_REQUIRED" if row.expires_at and row.expires_at <= now() else row.status
    active = status == "CONNECTED"
    snapshot = dict(row.snapshot)
    if not active:
        snapshot.update(posts=None, scopes=None, ad_accounts=[], ad_status="UNAVAILABLE")
    return AccountView(
        id=row.id,
        status=status,
        expires_at=row.expires_at,
        synced_at=row.synced_at,
        capabilities=AccountCapabilities(
            profile=active,
            recent_posts=active and snapshot["posts"] is not None,
            discover_ads=active and snapshot["ad_status"] in {"DISCOVERED", "NOT_SHARED"},
        ),
        **snapshot,
    )


@router.get("/connections")
def social_accounts(owner: Owner, db: DB) -> SocialState:
    ready = configured(get_settings())
    row = db.get(LoginAttempt, (owner.workspace, owner.brand))
    choices = []
    if (
        ready
        and row
        and row.session_hash == owner.session
        and row.expires_at > now()
        and row.config_hash == fingerprint()
        and row.payload
        and not row.ticket_hash
    ):
        choices = unseal(context(row), row.payload).get("choices", [])
    return SocialState(
        ready=ready,
        connections=[view(x) for x in db.scalars(scope(owner).order_by(SocialConnection.id))],
        choices=[Choice.model_validate(c) for c in choices],
        attempt_id=row.id if choices else None,
    )


@router.post("/connections/start")
def start_social_login(body: StartLogin, owner: Owner, db: DB, api: Provider) -> LoginLink:
    if not configured(get_settings()):
        raise unavailable()
    db.get(Brand, owner.brand, with_for_update=True)
    if body.reconnect_id:
        existing(db, owner, body.reconnect_id)
    db.execute(
        delete(LoginAttempt).where(
            LoginAttempt.workspace_id == owner.workspace, LoginAttempt.brand_id == owner.brand
        )
    )
    state = secrets.token_urlsafe(32)
    db.add(
        LoginAttempt(
            workspace_id=owner.workspace,
            brand_id=owner.brand,
            session_hash=owner.session,
            state_hash=digest(state),
            config_hash=fingerprint(),
            reconnect_id=body.reconnect_id,
            expires_at=now() + timedelta(minutes=10),
        )
    )
    save(db)
    return LoginLink(url=api.login_url(state))


@callback_router.get(CALLBACK, include_in_schema=False)
def meta_callback(request: Request, db: DB):
    """Expose only this HTTPS path. Return an opaque ticket to the loopback workspace."""
    headers = {
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
    }
    invalid = PlainTextResponse(
        "Invalid or expired login. Return to Settings.", 400, headers=headers
    )
    s = get_settings()
    q = request.query_params
    state = q.get("state", "")
    if not configured(s) or len(state) != 43 or len(q.getlist("state")) != 1:
        return invalid
    row = db.scalar(
        select(LoginAttempt).where(LoginAttempt.state_hash == digest(state)).with_for_update()
    )
    if (
        not row
        or row.expires_at <= now()
        or row.config_hash != fingerprint()
        or row.workspace_id != s.social_workspace_id
        or row.brand_id not in s.social_brand_ids
    ):
        return invalid
    ticket = secrets.token_urlsafe(32)
    code = q.get("code", "")
    accepted = len(q.getlist("code")) == 1 and 0 < len(code) <= 4096 and "error" not in q
    row.state_hash = None
    row.ticket_hash = digest(ticket)
    row.payload = seal(context(row), {"code": code if accepted else None})
    row.expires_at = now() + timedelta(minutes=2)
    db.commit()
    return RedirectResponse(
        f"{s.social_workspace_origin}/meta-return#{row.brand_id}/{ticket}",
        status_code=303,
        headers=headers,
    )


@router.post("/connections/finish")
def finish_social_login(body: FinishLogin, owner: Owner, db: DB, api: Provider) -> SocialState:
    row = require_attempt(db, owner)
    if not row.ticket_hash or not secrets.compare_digest(row.ticket_hash, digest(body.ticket)):
        raise stale()
    code = unseal(context(row), row.payload)["code"]
    attempt_id = row.id
    row.ticket_hash = None
    row.payload = None
    # Commit consumption before exchange. A timeout requires a new login.
    db.commit()
    if not code:
        raise DomainError(
            "LOGIN_DECLINED", "Instagram was not connected. Existing accounts are unchanged.", 400
        )
    grant = api.exchange(code)
    accounts = api.accounts(grant)
    row = require_attempt(db, owner, attempt_id)
    if row.reconnect_id:
        target = existing(db, owner, row.reconnect_id)
        accounts = [a for a in accounts if a["id"] == target.account_id]
        if not accounts:
            raise DomainError(
                "ACCOUNT_MISMATCH", "Select the original Instagram account to reconnect.", 409
            )
    choices = [dict(a, key=str(uuid4())) for a in accounts]
    row.payload = seal(context(row), {"grant": grant, "choices": choices})
    row.expires_at = now() + timedelta(minutes=5)
    db.commit()
    return social_accounts(owner, db)


def update_connection(row, grant, snapshot):
    row.snapshot = snapshot
    row.status = "CONNECTED"
    row.credential = seal(context(row), grant)
    row.expires_at = expiry(grant)
    row.synced_at = now()


@router.post("/bindings")
def select_social_account(body: SelectAccount, owner: Owner, db: DB, api: Provider) -> SocialState:
    row = require_attempt(db, owner, body.attempt_id)
    if not body.choice:
        db.delete(row)
        db.commit()
        return social_accounts(owner, db)
    if not row.payload or row.ticket_hash:
        raise stale()
    data = unseal(context(row), row.payload)
    selected = next((c for c in data["choices"] if c["key"] == str(body.choice)), None)
    if not selected:
        raise stale()
    grant = data["grant"]
    account_id = selected["id"]
    db.commit()
    snapshot = api.snapshot(grant, account_id)
    row = require_attempt(db, owner, body.attempt_id)
    if row.reconnect_id:
        connection = existing(db, owner, row.reconnect_id)
        if connection.account_id != account_id:
            raise stale()
        previous = set(connection.snapshot.get("scopes") or [])
        requested = set(snapshot.get("scopes") or [])
        organic = previous.intersection({"instagram_basic", "instagram_content_publish"})
        if get_settings().meta_ads_enabled and not organic.issubset(requested):
            raise DomainError(
                "ORGANIC_ACCESS_REQUIRED",
                "Keep existing Instagram profile and publishing permissions when reconnecting.",
                409,
            )
    else:
        if db.scalar(scope(owner).where(SocialConnection.account_id == account_id)):
            raise DomainError("ALREADY_CONNECTED", "Use Reconnect for this account.", 409)
        connection = SocialConnection(
            id=uuid4(),
            brand_id=owner.brand,
            workspace_id=owner.workspace,
            provider="instagram",
            account_id=account_id,
        )
        db.add(connection)
    update_connection(connection, grant, snapshot)
    db.delete(row)
    save(db)
    return social_accounts(owner, db)


@router.post("/connections/{connection_id}/refresh")
def refresh_social_account(connection_id: UUID, owner: Owner, db: DB, api: Provider) -> SocialState:
    row = existing(db, owner, connection_id)
    if not configured(get_settings()):
        raise unavailable()
    grant = unseal(context(row), row.credential)
    db.commit()
    try:
        if row.expires_at and row.expires_at <= now():
            raise denied()
        if not any(a["id"] == row.account_id for a in api.accounts(grant)):
            raise denied()
        snapshot = api.snapshot(grant, row.account_id)
    except DomainError as error:
        if error.code not in {"RECONNECT_REQUIRED", "NO_INSTAGRAM_ACCOUNT"}:
            raise
        row.status = "RECONNECT_REQUIRED"
    else:
        update_connection(row, grant, snapshot)
    save(db)
    return social_accounts(owner, db)


@router.post("/connections/{connection_id}/disconnect")
def disconnect_social_account(connection_id: UUID, owner: Owner, db: DB) -> SocialState:
    """Erase just this local binding. Other brands may share the provider integration."""
    db.get(Brand, owner.brand, with_for_update=True)
    db.execute(
        delete(LoginAttempt).where(
            LoginAttempt.workspace_id == owner.workspace, LoginAttempt.brand_id == owner.brand
        )
    )
    db.delete(existing(db, owner, connection_id))
    save(db)
    return social_accounts(owner, db)
