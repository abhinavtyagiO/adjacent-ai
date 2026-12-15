"""Exercise Meta Ads request shaping and paused checkpoints with offline responses."""

import json
from datetime import timedelta
from urllib.parse import parse_qs
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select

from app.ads.configuration import AdConfiguration
from app.ads.meta import Marketing
from app.ads.models import Advertisement
from app.ads.worker import AdWorker
from app.config import get_settings
from app.errors import DomainError
from app.models import now
from app.social.reels import PUBLISH_SCOPE
from tests.social_fixture import TEST_TOKEN, GraphFixture
from tests.test_social import Workspace


def payload(objective="AWARENESS"):
    return {
        "render_id": str(uuid4()),
        "connection_id": str(uuid4()),
        "ad_account_id": "act_600",
        "page_id": "601",
        "instagram_id": "501",
        "objective": objective,
        "countries": ["US"],
        "placements": ["INSTAGRAM_REELS"],
        "budget_minor": 5000,
        "currency": "USD",
        "start_at": (now() + timedelta(hours=3)).isoformat(),
        "end_at": (now() + timedelta(days=3)).isoformat(),
        "primary_text": "Focus on your work.",
        **(
            {"destination": "https://example.com", "headline": "Focus", "cta": "LEARN_MORE"}
            if objective == "WEBSITE_TRAFFIC"
            else {}
        ),
    }


@pytest.mark.parametrize(
    ("objective", "goal"),
    [
        ("AWARENESS", "REACH"),
        ("ENGAGEMENT", "THRUPLAY"),
        ("WEBSITE_TRAFFIC", "LINK_CLICKS"),
    ],
)
def test_objective_payload_has_isolated_budget_and_paused_delivery(objective, goal):
    ad = AdConfiguration.model_validate(payload(objective))
    campaign = ad.campaign_fields("Example")
    adset = ad.adset_fields("Example", "12")
    assert campaign["status"] == adset["status"] == "PAUSED"
    assert "lifetime_budget" not in campaign
    assert adset["lifetime_budget"] == 5000
    assert adset["optimization_goal"] == goal
    assert adset["targeting"]["instagram_positions"] == ["reels"]
    assert (
        "call_to_action"
        in ad.creative_fields("Example", "32", "hash")["object_story_spec"]["video_data"]
        if objective == "WEBSITE_TRAFFIC"
        else True
    )


@pytest.mark.parametrize(
    "change",
    [
        {"budget_minor": 2.5},
        {"age_min": 54, "age_max": 30},
        {"placements": ["FACEBOOK_REELS"]},
        {"objective": "WEBSITE_TRAFFIC"},
        {"countries": ["United States"]},
    ],
)
def test_invalid_configuration(change):
    with pytest.raises(ValueError):
        AdConfiguration.model_validate({**payload(), **change})


class AdGraph(GraphFixture):
    def __init__(self):
        super().__init__()
        self.scopes += ["ads_management", "pages_show_list"]
        self.writes = []
        self.timeout = False
        self.activation_timeout = False
        self.objects = {}

    def __call__(self, request):
        path = request.url.path.removeprefix("/v27.0/")
        if request.method == "POST":
            self.writes.append(path)
            if self.timeout:
                raise httpx.ReadTimeout("Response lost")
            if path.endswith("/advideos"):
                assert b'name="source"' in request.read()
                return httpx.Response(200, json={"id": "701"})
            if path.endswith("/adimages"):
                assert b'name="filename"' in request.read()
                return httpx.Response(200, json={"images": {"cover.jpg": {"hash": "deadbeef"}}})
            body = parse_qs(request.content.decode())
            if path in self.objects:
                self.objects[path]["configured_status"] = body["status"][0]
                if path == "704" and self.activation_timeout:
                    raise httpx.ReadTimeout("Campaign activation response lost")
                return httpx.Response(200, json={"success": True})
            if not path.endswith("adcreatives"):
                assert body["status"] == ["PAUSED"]
            if path.endswith("adsets"):
                assert body["lifetime_budget"] == ["5000"]
                assert json.loads(body["targeting"][0])["publisher_platforms"] == ["instagram"]
            remote_id = str(701 + len(self.writes))
            values = {k: v[0] for k, v in body.items() if k != "appsecret_proof"}
            for key in (
                "special_ad_categories",
                "is_adset_budget_sharing_enabled",
                "targeting",
                "creative",
                "object_story_spec",
            ):
                if key in values:
                    values[key] = json.loads(values[key])
            values["id"] = remote_id
            values["account_id"] = "600"
            values["configured_status"] = values.get("status")
            if "creative" in values:
                values["creative"] = {"id": values["creative"]["creative_id"]}
            self.objects[remote_id] = values
            return httpx.Response(200, json={"id": remote_id})
        if path == "me/adaccounts":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "act_600",
                            "name": "Example Ads",
                            "currency": "USD",
                            "account_status": 1,
                            "timezone_name": "America/New_York",
                        }
                    ]
                },
            )
        if path == "me/accounts":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "601",
                            "name": "Example Page",
                            "tasks": ["ADVERTISE"],
                            "instagram_business_account": {"id": "501", "username": "sample"},
                        }
                    ]
                },
            )
        if path == "701":
            return httpx.Response(200, json={"status": {"video_status": "ready"}})
        if path in self.objects:
            return httpx.Response(200, json=self.objects[path])
        if path == "707/insights":
            return httpx.Response(
                200, json={"data": [{"spend": "0.00", "account_currency": "USD"}]}
            )
        if path in {"704/adsets", "705/ads"}:
            return httpx.Response(
                200, json={"data": [{"id": "705" if path == "704/adsets" else "707"}]}
            )
        return super().__call__(request)


def test_partial_permissions_are_read_only(settings):
    graph = AdGraph()
    graph.scopes.remove("ads_management")
    meta = Marketing(
        settings.model_copy(update={"meta_app_id": "123"}),
        httpx.Client(transport=httpx.MockTransport(graph)),
    )
    assets = meta.assets({"token": TEST_TOKEN, "app_id": "123"})
    assert not assets["can_manage"]
    assert not graph.writes


@pytest.fixture
def ads(factory, client, monkeypatch, tmp_path):
    workspace = Workspace(factory, client, monkeypatch)
    workspace.graph = AdGraph()
    workspace.graph.scopes.append(PUBLISH_SCOPE)
    from app.social.meta import provider

    client.app.dependency_overrides[provider] = workspace.graph.provider
    monkeypatch.setenv("META_ADS_ENABLED", "true")
    monkeypatch.setenv("META_ADS_OBJECTIVES", '["AWARENESS"]')
    get_settings.cache_clear()
    account = workspace.link()
    body = {
        **payload(),
        "connection_id": account["id"],
        "approved": True,
        "standard_category_confirmed": True,
        "request_id": str(uuid4()),
    }

    def release(db, brand, render, *, paid, **kwargs):
        assert paid
        assert brand == workspace.brand and render == UUID(body["render_id"])
        return {"sha256": "a" * 64, "output_key": "artifact.mp4"}, ""

    monkeypatch.setattr("app.ads.routes.resolve_release", release)
    monkeypatch.setattr("app.ads.worker.resolve_release", release)
    monkeypatch.setattr(
        "app.ads.worker.stage_file", lambda _, path, settings: path.write_bytes(b"video")
    )
    monkeypatch.setattr(
        "app.ads.worker.subprocess.run",
        lambda argv, **kwargs: __import__("pathlib").Path(argv[-1]).write_bytes(b"cover"),
    )
    yield workspace, body
    get_settings.cache_clear()


def worker(workspace):
    settings = get_settings()
    adapter = Marketing(settings, httpx.Client(transport=httpx.MockTransport(workspace.graph)))
    return AdWorker(workspace.factory, adapter, settings)


def test_paused_graph_creation_survives_restart_and_is_brand_scoped(ads):
    workspace, body = ads
    prepared = workspace.call("ads", body)
    assert prepared.status_code == 202, prepared.text
    assert workspace.call("ads", body).json()["id"] == prepared.json()["id"]
    assert workspace.call("ads", {**body, "request_id": str(uuid4())}).status_code == 409
    assert workspace.call("ads", brand=workspace.other).json() == []
    assert not workspace.graph.writes
    for _ in range(7):
        assert worker(workspace).run_once()
    result = workspace.call("ads").json()[0]
    assert result["status"] == "PAUSED"
    assert set(result["remote"]) == {"video", "image", "campaign", "adset", "creative", "ad"}
    assert len(workspace.graph.writes) == 6
    assert not worker(workspace).run_once()
    assert (
        workspace.call(
            "ads/" + result["id"] + "/activate",
            {
                "request_id": str(uuid4()),
                "activation_hash": result["activation_hash"],
                "approved": True,
            },
        ).status_code
        == 403
    )


def test_uncertain_creation_does_not_repeat_write(ads):
    workspace, body = ads
    assert workspace.call("ads", body).status_code == 202
    workspace.graph.timeout = True
    assert worker(workspace).run_once()
    assert not worker(workspace).run_once()
    assert workspace.call("ads").json()[0]["status"] == "REVIEW_REQUIRED"
    assert len(workspace.graph.writes) == 1


def test_restarted_worker_holds_interrupted_write_for_review(ads):
    workspace, body = ads
    assert workspace.call("ads", body).status_code == 202
    with workspace.factory.begin() as session:
        row = session.scalar(select(Advertisement))
        row.status, row.pending = "PREPARING", "campaign"
    assert worker(workspace).run_once()
    assert workspace.call("ads").json()[0]["error_code"] == "AD_WRITE_UNCERTAIN"
    assert not workspace.graph.writes


def test_reconnect_cannot_drop_existing_reel_access(ads):
    workspace, body = ads
    workspace.graph.scopes.remove(PUBLISH_SCOPE)
    choices = workspace.discover(body["connection_id"]).json()
    denied = workspace.call(
        "bindings",
        {
            "attempt_id": choices["attempt_id"],
            "choice": choices["choices"][0]["key"],
        },
    )
    assert denied.status_code == 409
    assert PUBLISH_SCOPE in workspace.call().json()["connections"][0]["scopes"]


@pytest.mark.parametrize("timeout", [False, True])
def test_activation_requires_distinct_approval_and_never_retries(ads, monkeypatch, timeout):
    workspace, body = ads
    assert workspace.call("ads", body).status_code == 202
    for _ in range(7):
        assert worker(workspace).run_once()
    result = workspace.call("ads").json()[0]
    endpoint = f"ads/{result['id']}/activate"
    authorization = {
        "request_id": str(uuid4()),
        "activation_hash": result["activation_hash"],
        "approved": True,
    }
    monkeypatch.setenv("META_ADS_DELIVERY_ENABLED", "true")
    get_settings.cache_clear()
    assert workspace.call(endpoint, {**authorization, "approved": False}).status_code == 422
    assert (
        workspace.call(endpoint, {**authorization, "activation_hash": "0" * 64}).status_code == 409
    )
    assert workspace.call(endpoint, authorization, brand=workspace.other).status_code == 404
    assert workspace.call(endpoint, authorization).status_code == 202
    assert workspace.call(endpoint, authorization).status_code == 202
    assert workspace.graph.writes[-1] == "act_600/ads"
    workspace.graph.activation_timeout = timeout
    assert worker(workspace).run_once()
    assert workspace.graph.writes[-3:] == ["705", "707", "704"]
    assert not worker(workspace).run_once()
    info = workspace.call("ads").json()[0]
    assert info["status"] == ("DELIVERY_REVIEW_REQUIRED" if timeout else "ACTIVE")
    if timeout:
        assert info["error_code"] == "AD_ACTIVATION_UNCERTAIN"
        assert (
            workspace.call(endpoint, {**authorization, "request_id": str(uuid4())}).status_code
            == 409
        )


def test_meta_budget_drift_blocks_activation_before_any_write(ads, monkeypatch):
    workspace, body = ads
    assert workspace.call("ads", body).status_code == 202
    for _ in range(7):
        assert worker(workspace).run_once()
    result = workspace.call("ads").json()[0]
    monkeypatch.setenv("META_ADS_DELIVERY_ENABLED", "true")
    get_settings.cache_clear()
    workspace.graph.objects["705"]["lifetime_budget"] = "9000"
    authorization = {
        "request_id": str(uuid4()),
        "activation_hash": result["activation_hash"],
        "approved": True,
    }
    assert workspace.call(f"ads/{result['id']}/activate", authorization).status_code == 202
    assert worker(workspace).run_once()
    assert workspace.call("ads").json()[0]["error_code"] == "AD_DELIVERY_CHANGED"
    assert len(workspace.graph.writes) == 6


def test_paused_campaign_can_resume_with_a_new_authorization(ads, monkeypatch):
    workspace, body = ads
    assert workspace.call("ads", body).status_code == 202
    for _ in range(7):
        assert worker(workspace).run_once()
    result = workspace.call("ads").json()[0]
    path = f"ads/{result['id']}"
    monkeypatch.setenv("META_ADS_DELIVERY_ENABLED", "true")
    get_settings.cache_clear()
    monkeypatch.setattr("app.ads.routes.Marketing", lambda *_: worker(workspace).meta)
    authorization = {
        "request_id": str(uuid4()),
        "activation_hash": result["activation_hash"],
        "approved": True,
    }
    assert workspace.call(path + "/activate", authorization).status_code == 202
    assert worker(workspace).run_once()
    assert workspace.call(path + "/pause", {}).status_code == 200
    assert workspace.graph.objects["707"]["configured_status"] == "PAUSED"
    assert workspace.graph.objects["704"]["configured_status"] == "PAUSED"
    assert workspace.call(path + "/activate", authorization).json()["status"] == "PAUSED"
    assert not worker(workspace).run_once()
    assert (
        workspace.call(
            path + "/activate",
            {
                **authorization,
                "request_id": str(uuid4()),
            },
        ).status_code
        == 202
    )
    assert worker(workspace).run_once()
    assert workspace.call("ads").json()[0]["status"] == "ACTIVE"


def test_expired_activation_does_not_write_to_meta(ads, monkeypatch):
    workspace, body = ads
    assert workspace.call("ads", body).status_code == 202
    for _ in range(7):
        assert worker(workspace).run_once()
    result = workspace.call("ads").json()[0]
    monkeypatch.setenv("META_ADS_DELIVERY_ENABLED", "true")
    get_settings.cache_clear()
    assert (
        workspace.call(
            f"ads/{result['id']}/activate",
            {
                "request_id": str(uuid4()),
                "activation_hash": result["activation_hash"],
                "approved": True,
            },
        ).status_code
        == 202
    )
    with workspace.factory.begin() as db:
        row = db.scalar(select(Advertisement))
        authorization = {
            **row.approval["delivery"][0],
            "approved_at": (now() - timedelta(minutes=6)).isoformat(),
        }
        row.approval = {**row.approval, "delivery": [authorization]}
    assert worker(workspace).run_once()
    assert workspace.call("ads").json()[0]["error_code"] == "AD_APPROVAL_EXPIRED"
    assert len(workspace.graph.writes) == 6


def test_status_reports_all_delivery_levels_and_meta_spend(ads, monkeypatch):
    workspace, body = ads
    assert workspace.call("ads", body).status_code == 202
    for _ in range(7):
        assert worker(workspace).run_once()
    result = workspace.call("ads").json()[0]
    monkeypatch.setattr("app.ads.routes.Marketing", lambda *_: worker(workspace).meta)
    status = workspace.call(f"ads/{result['id']}/delivery").json()
    assert status["spend"] == "0.00"
    assert status["currency"] == "USD"
    assert {item["configured_status"] for item in status["levels"].values()} == {"PAUSED"}
    assert len(workspace.graph.writes) == 6


@pytest.mark.parametrize("failed_readback", [None, "704", "707"])
def test_pause_and_status_remain_available_with_flags_disabled(ads, monkeypatch, failed_readback):
    workspace, body = ads
    assert workspace.call("ads", body).status_code == 202
    for _ in range(7):
        assert worker(workspace).run_once()
    path = f"ads/{workspace.call('ads').json()[0]['id']}"
    monkeypatch.setenv("META_ADS_ENABLED", "false")
    monkeypatch.setenv("META_ADS_DELIVERY_ENABLED", "false")
    get_settings.cache_clear()
    meta = worker(workspace).meta
    read = meta.read

    def unavailable_readback(object_id, *args, **kwargs):
        if object_id == failed_readback:
            raise DomainError("META_AD_UNAVAILABLE", "Readback unavailable.", 502)
        return read(object_id, *args, **kwargs)

    monkeypatch.setattr(meta, "read", unavailable_readback)
    monkeypatch.setattr("app.ads.routes.Marketing", lambda *_: meta)
    assert workspace.call("ads", body).status_code == 503
    assert workspace.call("ads/delivery-access").json() == {
        "enabled": False,
        "preparation_enabled": False,
    }
    assert workspace.call(path + "/pause", {}).status_code == 200
    assert workspace.graph.writes[-2:] == ["707", "704"]
    result = workspace.call("ads").json()[0]
    observation = workspace.call(path + "/delivery").json()["pause"]
    assert observation["ad"] == ("UNKNOWN" if failed_readback == "707" else "PAUSED")
    assert observation["campaign"] == ("UNKNOWN" if failed_readback == "704" else "PAUSED")
    assert result["error_code"] == ("AD_PAUSE_UNCONFIRMED" if failed_readback else None)
    assert workspace.call(path + "/pause", {}, brand=workspace.other).status_code == 404


@pytest.mark.parametrize(
    "field, value",
    [
        ("lifetime_budget", "9000"),
        ("targeting", {"publisher_platforms": ["facebook"]}),
        ("end_time", "2099-01-01T00:00:00Z"),
    ],
)
def test_paused_acceptance_rejects_provider_configuration_drift(ads, field, value):
    workspace, body = ads
    assert workspace.call("ads", body).status_code == 202
    for _ in range(6):
        assert worker(workspace).run_once()
    workspace.graph.objects["705"][field] = value
    assert worker(workspace).run_once()
    result = workspace.call("ads").json()[0]
    assert result["status"] == "REVIEW_REQUIRED"
    assert result["error_code"] == "AD_DELIVERY_CHANGED"


@pytest.mark.parametrize("guard", ["expiry", "window", "rights"])
def test_campaign_activation_rechecks_guard_after_child_writes(ads, monkeypatch, guard):
    workspace, body = ads
    assert workspace.call("ads", body).status_code == 202
    for _ in range(7):
        assert worker(workspace).run_once()
    result = workspace.call("ads").json()[0]
    monkeypatch.setenv("META_ADS_DELIVERY_ENABLED", "true")
    get_settings.cache_clear()
    assert (
        workspace.call(
            f"ads/{result['id']}/activate",
            {
                "request_id": str(uuid4()),
                "activation_hash": result["activation_hash"],
                "approved": True,
            },
        ).status_code
        == 202
    )
    from app.ads import worker as module

    if guard == "rights":
        resolve = module.resolve_release

        def revoke_after_children(*args, **kwargs):
            if len(workspace.graph.writes) > 6:
                raise DomainError("REEL_INELIGIBLE", "Rights were revoked.", 422)
            return resolve(*args, **kwargs)

        monkeypatch.setattr(module, "resolve_release", revoke_after_children)
    elif guard == "window":
        check = AdConfiguration.require_delivery_window

        def close_after_children(ad, **kwargs):
            if len(workspace.graph.writes) > 6:
                raise DomainError("AD_FLIGHT_ENDED", "The approved ad flight has ended.", 422)
            return check(ad, **kwargs)

        monkeypatch.setattr(AdConfiguration, "require_delivery_window", close_after_children)
    else:
        monkeypatch.setattr(
            module,
            "now",
            lambda: (
                now() + (timedelta(minutes=6) if len(workspace.graph.writes) > 6 else timedelta())
            ),
        )
    assert worker(workspace).run_once()
    assert workspace.graph.writes[-2:] == ["705", "707"]
    assert workspace.graph.objects["704"]["configured_status"] == "PAUSED"
    assert workspace.call("ads").json()[0]["status"] == "DELIVERY_REVIEW_REQUIRED"


def test_emergency_pause_leaves_a_shared_campaign_untouched(ads, monkeypatch):
    workspace, body = ads
    assert workspace.call("ads", body).status_code == 202
    for _ in range(7):
        assert worker(workspace).run_once()
    path = f"ads/{workspace.call('ads').json()[0]['id']}"
    meta = worker(workspace).meta
    edge = meta.edge

    def extra_ad_set(url, *args, **kwargs):
        return [{"id": "705"}, {"id": "900"}] if url == "704/adsets" else edge(url, *args, **kwargs)

    monkeypatch.setattr(meta, "edge", extra_ad_set)
    monkeypatch.setattr("app.ads.routes.Marketing", lambda *_: meta)
    workspace.graph.objects["704"]["configured_status"] = "ACTIVE"
    workspace.graph.objects["707"]["configured_status"] = "ACTIVE"
    assert workspace.call(path + "/pause", {}).status_code == 200
    assert workspace.graph.writes[6:] == ["707"]
    assert workspace.call("ads").json()[0]["error_code"] == "AD_CAMPAIGN_NOT_ISOLATED"
