"""Verify automatic video queue admission, revision fencing, and explicit retry."""

from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy import func, select

from app.config import get_settings
from app.creative.models import CreativeConcept
from app.errors import DomainError
from app.models import now
from app.video.models import ProductionJob, RenderJob
from app.video.production import ProductionWorker
from tests.test_video import approve_fixture, create_clip, upload
from tests.test_video import media_client as media_client_fixture
from tests.test_video import media_settings as media_settings_fixture

media_client = media_client_fixture
media_settings = media_settings_fixture


@pytest.mark.integration
async def test_production_consent_duplicates_and_stale_inputs(
    media_client, factory, tmp_path, monkeypatch
):
    brand, concept = await approve_fixture(factory, media_client, get_settings())
    path = f"/v1/concepts/{concept['id']}/productions"
    body = {"expected_concept_revision": concept["revision"], "confirm_media_use": True}
    denied = media_client.post(path, json={**body, "confirm_media_use": False})
    assert denied.status_code == 422
    assert denied.json()["error"]["code"] == "MEDIA_PERMISSION_REQUIRED"
    assert media_client.get(path).json()["items"] == []
    assert media_client.post(path, json={**body, "expected_concept_revision": 1}).status_code == 409
    first = media_client.post(path, json=body)
    assert first.status_code == 202, first.text
    first = first.json()
    assert first["stage"] == "QUEUED"
    assert media_client.post(path, json=body).json()["id"] == first["id"]
    assert media_client.get(path).json()["items"][0]["id"] == first["id"]

    with factory.begin() as session:
        session.get(CreativeConcept, UUID(concept["id"])).revision += 1
    monkeypatch.setattr(
        "app.video.automatic_media.select_media",
        lambda *_a, **_kw: pytest.fail("Stale revisions must fail before any search"),
    )
    assert ProductionWorker(factory, get_settings()).process_once()
    failed = media_client.get(first["poll_url"]).json()
    assert failed["status"] == "FAILED" and failed["error"]["code"] == "REVISION_CONFLICT"
    assert failed["render_job_id"] is None
    assert (
        media_client.post(first["poll_url"] + "/regenerate", json={"mode": "RETRY"}).status_code
        == 409
    )


@pytest.mark.integration
async def test_production_linked_render_and_explicit_retry(
    media_client, factory, tmp_path, monkeypatch
):
    brand, concept = await approve_fixture(factory, media_client, get_settings())
    clip = create_clip(tmp_path / "background.mp4", size="640x360")
    asset = upload(media_client, brand, clip).json()
    path = f"/v1/concepts/{concept['id']}/productions"
    body = {"expected_concept_revision": concept["revision"], "confirm_media_use": True}
    first = media_client.post(path, json=body).json()
    selection_count = 0

    def selected(_session, _settings, _handoff, _plan, *, report, **_kwargs):
        nonlocal selection_count
        selection_count += 1
        if selection_count == 1:
            raise DomainError("NO_RELEVANT_MEDIA", "Try again or upload relevant footage", 422)
        report("MEDIA_ACQUISITION", {"selected_media": {"asset_id": asset["id"]}})
        return SimpleNamespace(background_asset_id=UUID(asset["id"]), product_asset_ids=())

    monkeypatch.setattr("app.video.automatic_media.select_media", selected)
    worker = ProductionWorker(factory, get_settings())
    assert worker.process_once()
    assert media_client.get(first["poll_url"]).json()["error"]["code"] == "NO_RELEVANT_MEDIA"
    assert not worker.process_once()
    assert media_client.post(path, json=body).json()["id"] == first["id"]
    retry_path = first["poll_url"] + "/regenerate"
    retry = media_client.post(retry_path, json={"mode": "RETRY"})
    assert retry.status_code == 202, retry.text
    retry = retry.json()
    assert retry["parent_id"] == first["id"]
    assert media_client.post(retry_path, json={"mode": "RETRY"}).json()["id"] == retry["id"]
    assert worker.process_once()
    prepared = media_client.get(retry["poll_url"]).json()
    assert prepared["stage"] == "RENDER_QUEUED"
    assert prepared["video_spec_id"] and prepared["render_job_id"]
    render_id = UUID(prepared["render_job_id"])
    with factory.begin() as session:
        assert session.scalar(select(func.count()).select_from(RenderJob)) == 1
        render = session.get(RenderJob, render_id)
        assert render.inputs["captions"][0]["text"] == concept["content"]["on_screen_copy"]["text"]
        assert render.inputs["brand_label"] == "Opal"
        assert render.inputs["cta_overlay"] == concept["content"]["cta"]
        assert render.inputs["audio"] == "SILENT"
        assert render.inputs["fit"] == "contain"
        assert render.inputs["caption_layout"]["layers"][0]["style"]["preset"] == "SOCIAL_WHITE"
        render.status, render.finished_at = "FAILED", now()
        render.error = {"code": "RENDER_FAILED", "message": "Fixture render failed"}
        render.diagnostics = {"stage": "rendering", "failure_stage": "rendering"}
    assert not worker.process_once()
    failed = media_client.get(retry["poll_url"]).json()
    assert failed["status"] == "FAILED"
    assert failed["diagnostics"]["failure_stage"] == "RENDERING"
    render_retry = media_client.post(retry["poll_url"] + "/regenerate", json={"mode": "RETRY"})
    assert render_retry.status_code == 202, render_retry.text
    assert worker.process_once()
    assert selection_count == 2
    with factory() as session:
        latest = session.get(ProductionJob, UUID(render_retry.json()["id"]))
        assert latest.render_job_id != render_id
        assert latest.video_spec_id != UUID(prepared["video_spec_id"])
