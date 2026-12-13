"""Seed a commercial fixture and verify its render using the actual release resolver."""

import hashlib
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import urlopen
from uuid import UUID, uuid4

from sqlalchemy import select

from app.config import Settings, get_settings
from app.creative.engine.models import CreativePlanMedia, CreativePlanRevision, CreativeRun
from app.creative.engine.retrieval import describe_file
from app.creative.engine.service import approval
from app.db import get_factory
from app.media_library.intake import Intake, digest_json, library_for
from app.media_library.schemas import Permissions
from app.models import Brand
from app.social import releases
from app.video.layered import VideoPlanV2
from app.video.models import RenderJob, VideoArtifact, VideoSpec
from app.video.process import run_local

KEY = "compose-reel-verification"


def seed_commercial(factory, settings, *, key=KEY, brand_id=None):
    with TemporaryDirectory() as folder:
        source = Path(folder) / "original.mp4"
        run_local(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=s=360x640:r=30:d=4",
                "-threads",
                "2",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                str(source),
            ],
            25,
            "FIXTURE_SOURCE",
            "Could not create original test footage",
        )
        with factory() as db:
            brand = db.get(Brand, brand_id) if brand_id else None
            if brand is None:
                brand = Brand(website_url=f"https://{uuid4()}.example/", revision=1)
                db.add(brand)
                db.flush()
            library = library_for(db, brand.id)
            grant = Permissions(
                license_reference="Original integration fixture",
                customer_preview=True,
                commercial_picture=True,
                channels=["Instagram Reels"],
            ).model_dump(mode="json")
            asset = Intake(db, settings).ingest(
                library,
                source,
                "BACKGROUND",
                {"source_type": "GENERATED", "provider": None, "source_identity": key},
                "Original test pattern",
                [],
                grant,
                {"fixture": key},
                private_reference=False,
            )
            run = CreativeRun(
                brand_id=brand.id,
                entry_point="ONBOARDING",
                brand_revision=brand.revision,
                status="FINISHED",
                stage="DONE",
                request_key=key,
                request_hash=key,
                research={},
                inputs={
                    "intended_use": "COMMERCIAL",
                    "channel": "Instagram Reels",
                    "workspace_id": str(settings.creative_workspace_id)
                    if settings.creative_workspace_id
                    else None,
                },
            )
            db.add(run)
            db.flush()
            revision = CreativePlanRevision(
                run_id=run.id,
                candidate_key=key,
                revision=1,
                payload={"plan": {"hook": "Original workflow verification"}},
                decision={"state": "SELECTED"},
            )
            revision.approval = approval(run, revision, "WORKSPACE_OPERATOR")
            db.add(revision)
            db.flush()
            source_file = describe_file(db, asset)
            db.add(
                CreativePlanMedia(
                    plan_id=revision.plan_id,
                    revision=1,
                    slot="b1",
                    asset_id=asset.id,
                    source_hash=asset.content_hash,
                    selection={
                        "asset_id": str(asset.id),
                        "file": source_file,
                        "grant_digest": digest_json(asset.permissions),
                        "mode": "MUTE",
                    },
                )
            )
            plan = VideoPlanV2(
                brand_id=brand.id,
                campaign_id=None,
                plan_id=revision.plan_id,
                plan_revision=1,
                format="TEXT_OVER_BACKGROUND",
                duration_frames=120,
                subtitles=[],
                audio_layers=[],
                visual_layers=[
                    {
                        "role": "BACKGROUND",
                        "file": source_file,
                        "source": {"start_ms": 0, "end_ms": 4000},
                        "start_frame": 0,
                        "end_frame": 120,
                        "fit": "cover",
                        "keyed": False,
                    }
                ],
                captions=[
                    {
                        "text": "Original workflow verification",
                        "start_frame": 0,
                        "end_frame": 120,
                        "y": 0.3,
                    }
                ],
            ).model_dump(mode="json")
            spec = VideoSpec(
                schema_version=2, plan_id=revision.plan_id, plan_revision=1, payload=plan
            )
            db.add(spec)
            db.flush()
            job = RenderJob(spec_id=spec.id, spec_revision=1, inputs=plan, request_key=key)
            db.add(job)
            db.commit()
            return brand.id, job.id, asset.id


def check_compose(factory, settings):
    deadline = monotonic() + 240
    while monotonic() < deadline:
        with factory() as db:
            job = db.scalar(select(RenderJob).where(RenderJob.request_key == KEY))
            if job and job.status == "FAILED":
                raise AssertionError(
                    f"Compose render failed: {job.error and job.error.get('code')}"
                )
            if job and job.status == "SUCCEEDED":
                artifact = db.get(VideoArtifact, job.id)
                assert artifact.metadata_json["reel_export"] is True
                release, _ = releases.resolve_release(db, UUID(job.inputs["brand_id"]), job.id)
                print(
                    "Compose render has Reel export metadata and passes the real release resolver."
                )
                break
        sleep(2)
    else:
        raise AssertionError("Compose render timed out")
    check_signed_delivery(release, job.id, settings)


def check_signed_delivery(release, job_id, settings):
    import boto3
    from botocore.config import Config

    endpoint = "http://reel-smoke-s3:9000"
    client = boto3.client(
        "s3",
        endpoint_url=endpoint,
        region_name="us-east-1",
        aws_access_key_id="reel-smoke",
        aws_secret_access_key="reel-smoke-local-only",
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )
    bucket = "private-reel-smoke"
    deadline = monotonic() + 40
    while True:
        try:
            client.create_bucket(Bucket=bucket)
            break
        except client.exceptions.BucketAlreadyOwnedByYou:
            break
        except Exception:
            if monotonic() > deadline:
                raise
            sleep(2)
    client.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
    previous = releases.s3_client
    releases.s3_client = lambda _: client
    try:
        delivery = settings.model_copy(
            update={
                "media_s3_bucket": bucket,
                "media_s3_region": "us-east-1",
                "media_s3_bucket_owner": "123456789012",
            }
        )
        url = releases.stage_reel(release, job_id, delivery)
    finally:
        releases.s3_client = previous
    parsed = urlsplit(url)
    private_url = urlunsplit(parsed._replace(query="", fragment=""))
    try:
        urlopen(private_url, timeout=10)
    except HTTPError as exc:
        assert exc.code == 403
    else:
        raise AssertionError("Unsigned access to the render succeeded")
    with urlopen(url, timeout=15) as response:
        assert response.headers.get_content_type() == "video/mp4"
        data = response.read()
    assert hashlib.sha256(data).hexdigest() == release["sha256"]
    assert len(data) == release["file_bytes"]
    assert "versionId=" in parsed.query
    print("Signed version returned exact bytes. Unsigned object access was denied.")


if __name__ == "__main__":
    assert os.environ.get("INSTAGRAM_PUBLISHING_ENABLED") == "true"
    assert not os.environ.get("META_APP_SECRET")
    assert not os.environ.get("SOCIAL_ENCRYPTION_KEY")
    settings: Settings = get_settings()
    factory = get_factory(settings.database_url)
    if sys.argv[1] == "seed":
        seed_commercial(factory, settings)
    elif sys.argv[1] == "verify":
        check_compose(factory, settings)
    else:
        raise SystemExit("Use seed or verify.")
