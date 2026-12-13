"""Offline Graph responses shared by the route and browser suites."""

import httpx

from app.config import get_settings
from app.social.meta import Meta

TEST_TOKEN = "offline-meta-credential-only"
GATEWAY_KEY = "fixture-gateway-proof-key-at-least-32-characters"


class GraphFixture:
    def __init__(self):
        self.calls = []
        self.accounts = [
            {"id": "501", "username": "orbit_demo"},
            {"id": "502", "username": "another"},
        ]
        self.scopes = ["instagram_basic"]
        self.errors = {}
        self.ads = []
        self.posts = [
            {
                "id": "987",
                "caption": "New weekly planner",
                "media_product_type": "REELS",
                "timestamp": "2026-12-11T04:00:00Z",
                "permalink": "https://www.instagram.com/reel/abc/",
                "media_url": "https://example.org/private-source",
            }
        ]

    def __call__(self, request):
        assert request.method == "GET"
        assert request.url.host == "graph.facebook.com"
        path = request.url.path.removeprefix("/v27.0/")
        self.calls.append(path)
        if path in self.errors:
            return httpx.Response(
                400, json={"error": {"code": self.errors[path], "message": TEST_TOKEN}}
            )
        if path == "oauth/access_token":
            assert request.url.params["code"] == "fixture-code"
            assert request.url.params["redirect_uri"] == get_settings().meta_redirect_uri
            return httpx.Response(200, json={"access_token": TEST_TOKEN, "expires_in": 3600})
        if path == "debug_token":
            assert request.url.params["input_token"] == TEST_TOKEN
            return httpx.Response(
                200, json={"data": {"is_valid": True, "app_id": "123", "scopes": self.scopes}}
            )
        assert request.headers["Authorization"] == "Bearer " + TEST_TOKEN
        assert "appsecret_proof" in request.url.params
        data = {
            "me/assigned_instagram_accounts": {"data": self.accounts},
            "me": {"client_business_id": "444", "id": "445"},
            "me/adaccounts": {"data": self.ads},
            "501": {"id": "501", "username": "orbit_demo", "name": "Orbit Stationery"},
            "501/media": {"data": self.posts},
        }
        return httpx.Response(200, json=data[path])

    def provider(self):
        with httpx.Client(transport=httpx.MockTransport(self)) as client:
            yield Meta(get_settings(), client)
