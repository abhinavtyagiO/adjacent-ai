"""Exercise the actual login routes, encryption and persistence without contacting Meta."""

import base64
import hmac
import json
import os
import time
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import get_settings
from app.main import create_app
from app.models import Brand, now
from app.social.meta import provider
from app.social.models import LoginAttempt, SocialConnection
from app.social.security import CALLBACK, digest
from tests.social_fixture import GATEWAY_KEY, TEST_TOKEN, GraphFixture

pytestmark = pytest.mark.integration


class Workspace:
    def __init__(self, factory, client, monkeypatch):
        self.client = client
        self.factory = factory
        self.graph = GraphFixture()
        self.brand, self.other, self.blocked = uuid4(), uuid4(), uuid4()
        self.workspace = uuid4()
        with factory.begin() as db:
            for idx, brand in enumerate([self.brand, self.other, self.blocked]):
                db.add(Brand(id=brand, website_url=f"https://brand{idx}.example/"))
        for k, v in {
            "SOCIAL_WORKSPACE_ID": str(self.workspace),
            "SOCIAL_BRAND_IDS": json.dumps([str(self.brand), str(self.other)]),
            "API_ACCESS_TOKEN": "offline-workspace",
            "META_APP_ID": "123",
            "META_LOGIN_CONFIG_ID": "456",
            "META_APP_SECRET": "offline-secret",
            "META_REDIRECT_URI": "https://test.example" + CALLBACK,
            "SOCIAL_GATEWAY_SECRET": GATEWAY_KEY,
            "SOCIAL_ENCRYPTION_KEY": base64.b64encode(os.urandom(32)).decode(),
        }.items():
            monkeypatch.setenv(k, v)
        get_settings.cache_clear()
        client.app.dependency_overrides[provider] = self.graph.provider

    def call(self, action="connections", body=None, brand=None, session="operator", stamp=None):
        method = "POST" if body is not None else "GET"
        path = f"/v1/brands/{brand or self.brand}/social/{action}"
        stamp = stamp or int(time.time())
        hashed = digest(session)
        msg = f"{method}\n{urlsplit(path).path}\n{stamp}\n{hashed}"
        signature = hmac.new(GATEWAY_KEY.encode(), msg.encode(), "sha256").hexdigest()
        resp = self.client.request(
            method,
            path,
            json=body,
            headers={
                "Authorization": "Bearer offline-workspace",
                "X-Workspace-Proof": f"{stamp}.{hashed}.{signature}",
            },
        )
        assert TEST_TOKEN not in resp.text and "offline-secret" not in resp.text
        return resp

    def start(self, reconnect=None):
        data = self.call("connections/start", {"reconnect_id": reconnect}).json()
        url = urlsplit(data["url"])
        assert url.hostname == "www.facebook.com"
        query = parse_qs(url.query)
        assert query["config_id"] == ["456"] and query["response_type"] == ["code"]
        assert "scope" not in query
        return query["state"][0]

    def callback(self, state, error=False):
        params = {"state": state}
        params.update({"error": "access_denied"} if error else {"code": "fixture-code"})
        return self.client.get(CALLBACK, params=params, follow_redirects=False)

    def ticket(self, state, error=False):
        response = self.callback(state, error)
        assert response.status_code == 303
        location = response.headers["location"]
        assert location.startswith(f"http://127.0.0.1:3000/meta-return#{self.brand}/")
        assert "fixture-code" not in location and state not in location
        return {"ticket": location.split("/")[-1]}

    def discover(self, reconnect=None):
        return self.call("connections/finish", self.ticket(self.start(reconnect)))

    def link(self, reconnect=None):
        choices = self.discover(reconnect).json()
        result = self.call(
            "bindings",
            {"attempt_id": choices["attempt_id"], "choice": choices["choices"][0]["key"]},
        )
        assert result.status_code == 200, result.text
        return result.json()["connections"][0]


@pytest.fixture
def workspace(factory, client, monkeypatch):
    return Workspace(factory, client, monkeypatch)


def test_link_no_page_storage_restart_and_isolation(workspace):
    w = workspace
    account = w.link()
    assert account["status"] == "CONNECTED" and account["name"] == "Orbit Stationery"
    assert account["ad_status"] == "NOT_GRANTED" and account["ad_accounts"] == []
    assert account["posts"][0]["caption"] == "New weekly planner"
    assert "media_url" not in account["posts"][0]
    assert "me/adaccounts" not in w.graph.calls and "me/accounts" not in w.graph.calls
    with w.factory() as db:
        row = db.scalar(select(SocialConnection))
        assert TEST_TOKEN.encode() not in row.credential
        assert TEST_TOKEN not in str(row.snapshot)
        assert db.scalar(select(LoginAttempt)) is None
    connection = account["id"]
    assert w.call(brand=w.other).json()["connections"] == []
    assert w.call(brand=w.blocked).status_code == 404
    for command in ("refresh", "disconnect"):
        assert w.call(f"connections/{connection}/{command}", {}, brand=w.other).status_code == 404
    assert (
        w.call("connections/start", {"reconnect_id": connection}, brand=w.other).status_code == 404
    )
    get_settings.cache_clear()
    app = create_app()
    app.dependency_overrides[provider] = w.graph.provider
    with TestClient(app) as restarted:
        w.client = restarted
        assert w.call().json()["connections"] == [account]
        w.graph.posts = []
        assert (
            w.call(f"connections/{connection}/refresh", {}).json()["connections"][0]["posts"] == []
        )
        assert w.call(f"connections/{connection}/disconnect", {}).json()["connections"] == []
    with w.factory() as db:
        assert db.scalar(select(SocialConnection)) is None


def test_denial_session_replay_and_forged_choice(workspace):
    w = workspace
    path = f"/v1/brands/{w.brand}/social/connections"
    assert w.client.get(path).status_code == 401
    assert (
        w.client.get(path, headers={"Authorization": "Bearer offline-workspace"}).status_code == 401
    )
    assert w.call(stamp=1_700_000_000).status_code == 401
    state = w.start()
    assert w.callback("X" * 43).status_code == 400
    cancelled = w.ticket(state, True)
    assert w.callback(state).status_code == 400
    assert w.call("connections/finish", cancelled).json()["error"]["code"] == "LOGIN_DECLINED"
    assert w.graph.calls == []
    state = w.start()
    ticket = w.ticket(state)
    with w.factory() as db:
        row = db.scalar(select(LoginAttempt))
        assert b"fixture-code" not in row.payload and row.state_hash is None
    assert w.call("connections/finish", ticket, session="other").status_code == 409
    assert w.call("connections/finish", ticket, brand=w.other).status_code == 409
    data = w.call("connections/finish", ticket).json()
    assert w.call("connections/finish", ticket).status_code == 409
    assert w.graph.calls.count("oauth/access_token") == 1
    assert len(data["choices"]) == 2
    assert w.call(session="other").json()["choices"] == []
    body = {"attempt_id": data["attempt_id"], "choice": str(uuid4())}
    assert w.call("bindings", body).status_code == 409
    body["choice"] = None
    assert w.call("bindings", body).json()["choices"] == []
    assert w.call("bindings", body).status_code == 409


def test_expiry_wrong_key_and_reconnect(workspace, monkeypatch):
    w = workspace
    state = w.start()
    with w.factory.begin() as db:
        db.scalar(select(LoginAttempt)).expires_at = now() - timedelta(seconds=1)
    assert w.callback(state).status_code == 400
    original = w.link()
    cid = original["id"]
    w.graph.accounts = w.graph.accounts[1:]
    assert w.discover(cid).json()["error"]["code"] == "ACCOUNT_MISMATCH"
    assert w.call().json()["connections"] == [original]
    path = f"connections/{cid}/refresh"
    assert w.call(path, {}).json()["connections"][0]["status"] == "RECONNECT_REQUIRED"
    w.graph.accounts = GraphFixture().accounts
    linked = w.link(cid)
    assert linked["id"] == cid and linked["status"] == "CONNECTED"
    monkeypatch.setenv("SOCIAL_ENCRYPTION_KEY", base64.b64encode(os.urandom(32)).decode())
    get_settings.cache_clear()
    assert w.call(path, {}).json()["error"]["code"] == "CREDENTIAL_UNAVAILABLE"


def test_optional_ads_partial_permissions_and_revocation(workspace):
    w = workspace
    w.graph.scopes.append("ads_read")
    w.graph.errors = {"me/adaccounts": 200, "501/media": 10}
    account = w.link()
    assert account["posts"] is None and account["ad_status"] == "UNAVAILABLE"
    assert account["status"] == "CONNECTED"
    path = f"connections/{account['id']}/refresh"
    w.graph.errors = {}
    assert w.call(path, {}).json()["connections"][0]["ad_status"] == "NOT_SHARED"
    w.graph.ads = [{"id": "act_9", "name": "Test account", "account_status": 1, "currency": "INR"}]
    refreshed = w.call(path, {}).json()["connections"][0]
    assert refreshed["ad_accounts"][0]["name"] == "Test account"
    w.graph.errors = {"me/assigned_instagram_accounts": 190}
    assert w.call(path, {}).json()["connections"][0]["status"] == "RECONNECT_REQUIRED"


def test_no_account_and_graph_failure_are_safe(workspace):
    w = workspace
    w.graph.accounts = []
    assert w.discover().json()["error"]["code"] == "NO_INSTAGRAM_ACCOUNT"
    w.graph.errors = {"oauth/access_token": 1}
    assert w.discover().status_code == 502
    assert w.call().json()["connections"] == []


def test_expired_grant_hides_cached_access_without_sending_it(workspace):
    w = workspace
    account = w.link()
    with w.factory.begin() as db:
        db.scalar(select(SocialConnection)).expires_at = now() - timedelta(seconds=5)
    w.graph.calls.clear()
    expired = w.call().json()["connections"][0]
    assert expired["status"] == "RECONNECT_REQUIRED"
    assert not any(expired["capabilities"].values())
    assert expired["posts"] is None and expired["scopes"] is None
    assert w.call(f"connections/{account['id']}/refresh", {}).status_code == 200
    assert not w.graph.calls


def test_missing_introspection_and_ad_permissions_preserve_ig(workspace):
    w = workspace
    w.graph.errors = {"debug_token": 10, "me/adaccounts": 200, "me": 10}
    account = w.link()
    assert account["scopes"] is None and account["status"] == "CONNECTED"
    assert account["capabilities"] == {
        "profile": True,
        "recent_posts": True,
        "discover_ads": False,
        "publish": False,
        "activate_ads": False,
    }
    assert account["posts"][0]["caption"] == "New weekly planner"


def test_workspace_and_record_bound_encryption(workspace, monkeypatch):
    w = workspace
    account = w.link()
    monkeypatch.setenv("SOCIAL_WORKSPACE_ID", str(uuid4()))
    get_settings.cache_clear()
    assert w.call().json()["connections"] == []
    monkeypatch.setenv("SOCIAL_WORKSPACE_ID", str(w.workspace))
    get_settings.cache_clear()
    with w.factory.begin() as db:
        db.scalar(select(SocialConnection)).account_id = "502"
    w.graph.calls.clear()
    result = w.call(f"connections/{account['id']}/refresh", {})
    assert result.json()["error"]["code"] == "CREDENTIAL_UNAVAILABLE"
    assert not w.graph.calls
