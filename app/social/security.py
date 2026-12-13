"""Authorize the local operator and bind encrypted data to its exact resource."""

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import Request

from app.api.routes import DB
from app.config import Settings, get_settings
from app.errors import DomainError
from app.models import Brand

CALLBACK = "/v1/integrations/meta/oauth/callback"


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def unavailable():
    return DomainError(
        "SOCIAL_SETUP_REQUIRED", "Configure Instagram access for this workspace.", 503
    )


def cipher(settings: Settings) -> AESGCM:
    try:
        key = base64.b64decode(settings.social_encryption_key.get_secret_value(), validate=True)
        if len(key) == 32:
            return AESGCM(key)
    except ValueError:
        pass
    raise unavailable()


def configured(s: Settings) -> bool:
    try:
        target = urlsplit(s.meta_redirect_uri)
        origin = urlsplit(s.social_workspace_origin)
        cipher(s)
        return bool(
            s.meta_app_id.isdigit()
            and s.meta_login_config_id.isdigit()
            and s.meta_app_secret.get_secret_value()
            and target.scheme == "https"
            and target.hostname
            and not target.username
            and not target.password
            and target.path == CALLBACK
            and not target.query
            and not target.fragment
            and origin.hostname in {"localhost", "127.0.0.1", "::1"}
            and origin.scheme in {"http", "https"}
            and not origin.username
            and not origin.password
            and s.social_workspace_origin == f"{origin.scheme}://{origin.netloc}"
            and origin.port != 0
            and target.port != 0
        )
    except (ValueError, DomainError):
        return False


def seal(context: str, data: dict) -> bytes:
    nonce = secrets.token_bytes(12)
    return nonce + cipher(get_settings()).encrypt(
        nonce, json.dumps(data).encode(), context.encode()
    )


def unseal(context: str, value: bytes) -> dict:
    try:
        return json.loads(cipher(get_settings()).decrypt(value[:12], value[12:], context.encode()))
    except (ValueError, InvalidTag):
        raise DomainError(
            "CREDENTIAL_UNAVAILABLE", "Check the workspace encryption key.", 503
        ) from None


@dataclass(frozen=True)
class Access:
    workspace: UUID
    brand: UUID
    session: str


def require_access(request: Request, brand_id: UUID, db: DB) -> Access:
    """Require both backend bearer auth and a short-lived server-signed session assertion."""
    s = get_settings()
    key = s.social_gateway_secret.get_secret_value()
    if (
        not s.api_access_token
        or not s.api_access_token.get_secret_value()
        or not s.social_workspace_id
        or len(key) < 32
        or key == s.api_access_token.get_secret_value()
    ):
        raise unavailable()
    header = request.headers.get("x-workspace-proof", "")
    signed = re.fullmatch(r"(\d{10})\.([a-f0-9]{64})\.([a-f0-9]{64})", header)
    if not signed:
        raise DomainError("SESSION_REQUIRED", "Sign in to your workspace.", 401)
    stamp, session, signature = signed.groups()
    message = f"{request.method}\n{request.url.path}\n{stamp}\n{session}"
    expected = hmac.new(key.encode(), message.encode(), "sha256").hexdigest()
    if abs(time.time() - int(stamp)) > 60 or not secrets.compare_digest(signature, expected):
        raise DomainError("SESSION_REQUIRED", "Sign in to your workspace.", 401)
    if brand_id not in s.social_brand_ids or not db.get(Brand, brand_id):
        raise DomainError(
            "BRAND_UNAVAILABLE", "Instagram access is not enabled for this brand.", 404
        )
    return Access(s.social_workspace_id, brand_id, session)
