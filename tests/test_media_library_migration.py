"""Migrate saved Slice 2 records with their exact local keys and review revisions."""

import hashlib
import json
from io import BytesIO
from uuid import uuid4

import pytest
from alembic.config import Config
from sqlalchemy import func, select, text

from alembic import command
from app.config import get_settings
from app.media_library.models import MediaFile, MediaObject
from app.media_understanding.models import VisualEvidence
from app.media_understanding.schemas import Moment
from app.models import Brand
from app.transcription.models import MachineTranscript
from app.transcription.schemas import TranscriptionConfig
from app.transcription.service import PRIVATE_GRANTS
from app.video.models import MediaAsset
from app.video.storage import LocalStorage
from tests.test_transcription import AUTH


@pytest.mark.integration
def test_library_migration_preserves_brand_ids_keys_and_revisions(transcription_client, factory):
    client = transcription_client
    config = Config("alembic.ini")
    brand_id, asset_id, alternate, machine_id, transcript_id, visual_id, vision_id = (
        uuid4() for _ in range(7)
    )
    original_key = f"media/{brand_id}/{asset_id}/original.mp4"
    thumb_key = f"media/{brand_id}/{asset_id}/thumbnail.jpg"
    frame = b"saved evidence bytes"
    original = b"existing uploaded bytes"
    digest = hashlib.sha256(original).hexdigest()
    params = {
        "brand": brand_id,
        "asset": asset_id,
        "alternate": alternate,
        "machine": machine_id,
        "transcript": transcript_id,
        "visual": visual_id,
        "vision": vision_id,
        "source": digest,
        "original": original_key,
        "thumb": thumb_key,
        "thumbnail_alternate": f"media/{brand_id}/{alternate}/thumbnail.jpg",
        "original_alternate": f"media/{brand_id}/{alternate}/original.mp4",
        "frames": json.dumps(
            [{"id": "f001", "at_ms": 0, "sha256": hashlib.sha256(frame).hexdigest()}]
        ),
        "permissions": json.dumps(PRIVATE_GRANTS),
        "config": TranscriptionConfig(
            model_name="small",
            model_revision="fixture",
            device="cpu",
            compute_type="int8",
            beam_size=5,
            vad_filter=True,
            word_timestamps=True,
            language_hint=None,
        ).model_dump_json(),
    }
    moment = Moment(
        key="m1",
        start_ms=0,
        end_ms=1000,
        title="Saved reaction",
        action="A face turns",
        expression=None,
        frame_ids=["f001"],
        dialogue=[],
        interpretations=["Pause"],
        creative_uses=["A reveal"],
        storytelling_mechanisms=["Contrast"],
        unsuitable_contexts=["Claims"],
        audio_dependence="NOT_NEEDED",
        audio_reason="Muted works",
        composition="Centered",
        uncertainty=[],
    )
    command.downgrade(config, "0010")
    try:
        with factory.begin() as session:
            session.add(Brand(id=brand_id, name="Legacy", website_url="https://legacy.example/"))
            session.flush()

            def insert(sql, **extra):
                session.execute(text(sql), params | extra)

            insert("""
                INSERT INTO media_assets (id, brand_id, media_type, source_type, source_identity,
                    purpose, content_hash, original_key, thumbnail_key, details, status, created_at)
                VALUES
                (:asset, :brand, 'VIDEO', 'UPLOAD', 'private-reference', 'BACKGROUND', :source,
                 :original, :thumb,
                 '{"usage_permission":"PRIVATE_REFERENCE","duration_seconds": 1}',
                 'READY', now()),
                (:alternate, :brand, 'VIDEO', 'UPLOAD', '', 'BACKGROUND', :source,
                 :original_alternate, :thumbnail_alternate,
                 '{"usage_permission":"CAMPAIGN_RENDER","duration_seconds": 1}', 'READY', now())
            """)
            insert("""
                INSERT INTO machine_transcripts(id, brand_id, cache_key, payload, created_at)
                VALUES (:machine, :brand, :source, '{"outcome":"NO_AUDIO","audio": null}', now())
            """)
            insert("""
                INSERT INTO media_analyses (id, asset_id, source_hash, config, permissions, status,
                    machine_id, transcript_revision, cache_hit, diagnostics,
                    created_at, finished_at)
                VALUES (:transcript, :asset, :source, CAST(:config AS jsonb),
                        CAST(:permissions AS jsonb),
                        'SUCCEEDED', :machine, 2, false, '{"outcome":"NO_AUDIO"}', now(), now())
            """)
            insert("""
                INSERT INTO transcript_edits (analysis_id, revision, changes, created_at)
                VALUES (:transcript, 2, '{}', now())
            """)
            insert("""
                INSERT INTO media_visual_evidence
                    (id, brand_id, cache_key, source_hash, frames, observations)
                VALUES (:visual, :brand, :source, :source, CAST(:frames AS jsonb), '[]')
            """)
            insert("""
                INSERT INTO media_understandings (id, asset_id, source_hash, transcript_analysis_id,
                    transcript_revision, visual_id, model, consent, status, audio_state,
                    moment_revision,
                    diagnostics, usage, created_at, finished_at)
                VALUES (:vision, :asset, :source, :transcript, 2, :visual, 'gpt-6.1-terra',
                        '{}', 'SUCCEEDED', 'NO_AUDIO', 2, '{"visual_ready": true}',
                        '[]', now(), now())
            """)
            insert(
                """
                INSERT INTO media_moment_versions
                    (analysis_id, revision, key, origin, payload, dialogue_evidence, search_text)
                VALUES (:vision, 1, 'm1', 'MODEL', CAST(:payload AS jsonb), '[]', 'saved reaction'),
                       (:vision, 2, 'm1', 'USER_CORRECTED', CAST(:payload AS jsonb),
                        '[]', 'saved reaction')
            """,
                payload=moment.model_dump_json(),
            )
        local = LocalStorage(get_settings().media_storage_path)
        local.write(original_key, BytesIO(original))
        frame_key = f"visual/{brand_id}/{visual_id}/f001.jpg"
        local.write(frame_key, BytesIO(frame))
    finally:
        command.upgrade(config, "head")

    with factory() as session:
        asset = session.get(MediaAsset, asset_id)
        assert asset.brand_id == brand_id and asset.original_key == original_key
        assert session.get(MediaAsset, alternate).original_key == params["original_alternate"]
        assert session.scalar(select(func.count()).select_from(MediaFile)) == 1
        assert session.get(VisualEvidence, visual_id).library_id == asset.library_id
        assert session.get(MachineTranscript, machine_id).library_id == asset.library_id
        obj = session.get(MediaObject, frame_key)
        assert obj.backend == "local" and obj.sha256 == hashlib.sha256(frame).hexdigest()
    base = f"/v1/brands/{brand_id}/media/{asset_id}"
    current = client.get(base + f"/analyses/{transcript_id}/transcript", headers=AUTH)
    assert current.status_code == 200 and current.json()["revision"] == 2
    job = base + f"/understandings/{vision_id}"
    assert client.get(job + "/frames/f001", headers=AUTH).content == frame
    cards = client.get(job + "/moments", headers=AUTH).json()
    assert cards[0]["revision"] == 2 and cards[0]["origin"] == "USER_CORRECTED"
    previous = client.get(job + "/moments?revision=1", headers=AUTH).json()
    assert previous[0]["origin"] == "MODEL"
    matches = client.get(f"/v1/brands/{brand_id}/media/moments/search?q=reaction", headers=AUTH)
    assert matches.json()["items"] == cards
