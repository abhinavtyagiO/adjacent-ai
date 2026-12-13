"""Instagram Graph adapter. Never follow provider URLs or expose raw Graph errors."""

import hmac
import re
from datetime import UTC, datetime, timedelta
from typing import Protocol
from urllib.parse import urlencode

import httpx

from app.config import Settings, get_settings
from app.errors import DomainError
from app.models import now


class AccountProvider(Protocol):
    def login_url(self, state: str) -> str: ...
    def exchange(self, code: str) -> dict: ...
    def accounts(self, grant: dict) -> list[dict]: ...
    def snapshot(self, grant: dict, account_id: str) -> dict: ...


def denied():
    return DomainError(
        "RECONNECT_REQUIRED", "Instagram access changed. Reconnect the account.", 403
    )


def upstream():
    return DomainError("META_UNAVAILABLE", "Meta could not complete this request. Try again.", 502)


def safe_text(value, limit=120):
    return value[:limit].replace("\x00", "") if isinstance(value, str) else ""


def valid_id(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9]{1,40}", value))


def expiry(grant):
    value = grant.get("expires_at")
    return datetime.fromtimestamp(value, UTC) if value else None


def recent_post(item):
    url = safe_text(item.get("permalink"), 512)
    if not re.fullmatch(r"https://(?:www\.)?instagram\.com/(?:p|reel|tv)/[\w-]+/?", url):
        url = ""
    return {
        "id": item["id"],
        "kind": safe_text(item.get("media_product_type") or item.get("media_type"), 30),
        "caption": safe_text(item.get("caption"), 280),
        "timestamp": safe_text(item.get("timestamp"), 40),
        "permalink": url,
    }


class Meta:
    def __init__(self, settings: Settings, client: httpx.Client):
        self.s = settings
        self.client = client
        self.secret = settings.meta_app_secret.get_secret_value()

    def login_url(self, state):
        return "https://www.facebook.com/dialog/oauth?" + urlencode(
            dict(
                client_id=self.s.meta_app_id,
                config_id=self.s.meta_login_config_id,
                redirect_uri=self.s.meta_redirect_uri,
                response_type="code",
                prompt="login",
                state=state,
            )
        )

    def read(self, path, token=None, **params):
        headers = {}
        if token:
            headers["Authorization"] = "Bearer " + token
            params["appsecret_proof"] = hmac.new(
                self.secret.encode(), token.encode(), "sha256"
            ).hexdigest()
        try:
            response = self.client.get(
                f"https://graph.facebook.com/{self.s.meta_graph_version}/{path}",
                params=params,
                headers=headers,
                follow_redirects=False,
            )
            data = response.json()
        except (httpx.HTTPError, ValueError, UnicodeError):
            raise upstream() from None
        if not isinstance(data, dict):
            raise upstream()
        error = data.get("error")
        if isinstance(error, dict) and error.get("code") in (102, 190, 10, 200):
            raise denied()
        if not response.is_success or error:
            raise upstream()
        return data

    def write(self, path, token, **fields):
        """Do not retry POSTs here. A missing response can represent a successful write."""
        proof = hmac.new(self.secret.encode(), token.encode(), "sha256").hexdigest()
        try:
            response = self.client.post(
                f"https://graph.facebook.com/{self.s.meta_graph_version}/{path}",
                headers={"Authorization": "Bearer " + token},
                data={**fields, "appsecret_proof": proof},
                follow_redirects=False,
            )
            data = response.json()
        except (httpx.HTTPError, ValueError, UnicodeError):
            raise upstream() from None
        if not isinstance(data, dict) or not response.is_success or data.get("error"):
            raise upstream()
        media_id = data.get("id")
        if not valid_id(media_id):
            raise upstream()
        return media_id

    def publishing_quota(self, account, token):
        data = self.read(
            f"{account}/content_publishing_limit", token, fields="quota_usage,config"
        ).get("data")
        if not isinstance(data, list) or not data or not isinstance(data[0], dict):
            raise upstream()
        usage, config = data[0].get("quota_usage"), data[0].get("config")
        if not isinstance(usage, int) or not isinstance(config, dict):
            raise upstream()
        limit = config.get("quota_total")
        if not isinstance(limit, int) or limit <= 0:
            raise upstream()
        return usage < limit

    def create_reel(self, account, token, url, caption, ai_generated):
        fields = {"is_ai_generated": "true"} if ai_generated else {}
        return self.write(
            f"{account}/media", token, media_type="REELS", video_url=url, caption=caption, **fields
        )

    def container_status(self, container, token):
        return self.read(container, token, fields="status_code").get("status_code")

    def publish_reel(self, account, token, container):
        return self.write(f"{account}/media_publish", token, creation_id=container)

    def reel_details(self, media_id, token):
        data = self.read(media_id, token, fields="permalink,timestamp")
        permalink = recent_post({"id": media_id, "permalink": data.get("permalink")})["permalink"]
        timestamp = data.get("timestamp")
        try:
            published = datetime.fromisoformat(timestamp) if isinstance(timestamp, str) else None
            if published and published.utcoffset() is None:
                published = None
        except ValueError:
            published = None
        return permalink, published

    def exchange(self, code):
        result = self.read(
            "oauth/access_token",
            client_id=self.s.meta_app_id,
            client_secret=self.secret,
            code=code,
            redirect_uri=self.s.meta_redirect_uri,
        )
        token = result.get("access_token")
        if (
            not isinstance(token, str)
            or not token
            or not token.isascii()
            or not token.isprintable()
        ):
            raise denied()
        grant = {
            "token": token,
            "app_id": self.s.meta_app_id,
            "config_id": self.s.meta_login_config_id,
        }
        seconds = result.get("expires_in")
        if isinstance(seconds, int) and 0 < seconds < 10**10:
            grant["expires_at"] = int((now() + timedelta(seconds=seconds)).timestamp())
        return grant

    def accounts(self, grant):
        if grant["app_id"] != self.s.meta_app_id:
            raise denied()
        found = {}
        after = None
        for _ in range(5):
            data = self.read(
                "me/assigned_instagram_accounts",
                grant["token"],
                fields="id,username",
                limit=50,
                **({"after": after} if after else {}),
            )
            if not isinstance(data.get("data"), list):
                raise upstream()
            for row in data["data"]:
                if (
                    isinstance(row, dict)
                    and valid_id(row.get("id"))
                    and safe_text(row.get("username"))
                ):
                    found[row["id"]] = {"id": row["id"], "username": safe_text(row["username"])}
            paging = data.get("paging")
            if not isinstance(paging, dict) or not paging.get("next"):
                break
            cursor = paging.get("cursors")
            after = cursor.get("after") if isinstance(cursor, dict) else None
            if not isinstance(after, str) or not after:
                break
        if not found:
            raise DomainError(
                "NO_INSTAGRAM_ACCOUNT",
                "Share a professional Instagram account and allow profile access.",
                403,
            )
        return list(found.values())

    def scopes(self, grant):
        # Introspection may be unavailable for a token type. Unknown is never write access.
        try:
            info = self.read(
                "debug_token", self.s.meta_app_id + "|" + self.secret, input_token=grant["token"]
            ).get("data")
        except DomainError:
            return None
        if not isinstance(info, dict) or not info:
            return None
        if info.get("is_valid") is False or str(info.get("app_id")) != self.s.meta_app_id:
            raise denied()
        for key in ("expires_at", "data_access_expires_at"):
            ts = info.get(key)
            if isinstance(ts, int) and 0 < ts < 253402300800:
                grant["expires_at"] = min(ts, grant.get("expires_at", ts))
        if expiry(grant) and expiry(grant) <= now():
            raise denied()
        scopes = info.get("scopes")
        return (
            sorted({s for s in scopes if isinstance(s, str)}) if isinstance(scopes, list) else None
        )

    def snapshot(self, grant, account_id):
        token = grant["token"]
        if not valid_id(account_id) or grant["app_id"] != self.s.meta_app_id:
            raise denied()
        profile = self.read(account_id, token, fields="id,username,name")
        if profile.get("id") != account_id or not safe_text(profile.get("username")):
            raise denied()
        scopes = self.scopes(grant)
        try:
            owner = self.read("me", token, fields="client_business_id")
            grant["business_id"] = safe_text(owner.get("client_business_id"))
            grant["subject"] = safe_text(owner.get("id"))
        except DomainError:
            pass
        try:
            rows = self.read(
                f"{account_id}/media",
                token,
                limit=6,
                fields="id,media_type,media_product_type,caption,timestamp,permalink",
            ).get("data")
            if not isinstance(rows, list):
                raise upstream()
            posts = [
                recent_post(r) for r in rows[:6] if isinstance(r, dict) and valid_id(r.get("id"))
            ]
        except DomainError:
            posts = None
        ads = []
        ad_status = "NOT_GRANTED"
        if scopes is None or {"ads_read", "ads_management"}.intersection(scopes):
            try:
                items = self.read(
                    "me/adaccounts", token, fields="id,name,account_status,currency", limit=25
                ).get("data")
                if not isinstance(items, list):
                    raise upstream()
                ads = [
                    {
                        "id": a["id"],
                        "name": safe_text(a.get("name")),
                        "currency": safe_text(a.get("currency"), 5),
                        "active": a.get("account_status") == 1,
                    }
                    for a in items[:25]
                    if isinstance(a, dict) and re.fullmatch(r"act_[0-9]+", safe_text(a.get("id")))
                ]
                ad_status = "DISCOVERED" if ads else "NOT_SHARED"
            except DomainError:
                ad_status = "UNAVAILABLE"
        # Discovered assets and token-level scopes alone never authorize publishing or spend.
        return {
            "username": safe_text(profile["username"]),
            "name": safe_text(profile.get("name")),
            "posts": posts,
            "scopes": scopes,
            "ad_accounts": ads,
            "ad_status": ad_status,
        }


def provider():
    with httpx.Client(timeout=httpx.Timeout(4, connect=3), trust_env=False) as client:
        yield Meta(get_settings(), client)
