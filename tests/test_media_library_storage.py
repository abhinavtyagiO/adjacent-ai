"""Exercise the S3 SDK contract and mixed storage against a disposable PostgreSQL catalog."""

import hashlib
from base64 import b64encode
from datetime import timedelta
from io import BytesIO

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.response import StreamingBody
from botocore.stub import ANY, Stubber
from sqlalchemy import select

from app.errors import DomainError
from app.media_library.models import MediaObject
from app.media_library.storage import media_storage
from app.models import now
from app.video.s3 import S3Storage
from app.video.storage import LocalStorage

OWNER = "123456789012"


def test_s3_checksum_version_and_byte_ranges():
    client = boto3.client(
        "s3", region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test"
    )
    storage = S3Storage(client, "private-media-test", OWNER)
    key = "libraries/example/original.mp4"
    params = {"Bucket": "private-media-test", "Key": key, "ExpectedBucketOwner": OWNER}
    checksum = b64encode(hashlib.sha256(b"hello").digest()).decode()
    version = S3Storage(client, "private-media-test", OWNER, "v1")
    with Stubber(client) as stub:
        stub.add_response(
            "put_object",
            {"VersionId": "v1"},
            params
            | {
                "Body": ANY,
                "ContentLength": 5,
                "ChecksumSHA256": checksum,
                "IfNoneMatch": "*",
            },
        )
        stub.add_response("head_object", {"ContentLength": 5}, params | {"VersionId": "v1"})
        stub.add_response(
            "get_object",
            {"Body": StreamingBody(BytesIO(b"ell"), 3)},
            params
            | {
                "VersionId": "v1",
                "Range": "bytes=1-3",
            },
        )
        stub.add_client_error(
            "get_object",
            "AccessDenied",
            http_status_code=403,
            expected_params=params | {"VersionId": "v1"},
        )
        assert storage.write(key, BytesIO(b"hello")) == "v1"
        assert version.size(key) == 5 and b"".join(version.stream(key, 1, 3)) == b"ell"
        with pytest.raises(DomainError) as error:
            version.read(key)
        assert error.value.code == "MEDIA_STORAGE_UNAVAILABLE"
        stub.assert_no_pending_responses()


class InMemoryS3:
    """Stub object bytes and provider failures without opening a network connection."""

    def __init__(self):
        self.data = {}
        self.fail_write = False
        self.fail_delete = False

    def put_object(self, Key, Body, ExpectedBucketOwner, **_):
        assert ExpectedBucketOwner == OWNER
        self.data[Key] = Body.read()
        if self.fail_write:
            # The object made it to S3 but no version could be recorded.
            raise ClientError(
                {"Error": {"Code": "InternalError", "Message": "upstream"}}, "PutObject"
            )
        return {"VersionId": "saved-version"}

    def get_object(self, Key, VersionId, ExpectedBucketOwner, **_):
        assert ExpectedBucketOwner == OWNER and VersionId == "saved-version"
        data = self.data[Key]
        return {"Body": StreamingBody(BytesIO(data), len(data))}

    def delete_object(self, Key, **_):
        if self.fail_delete:
            raise ClientError(
                {"Error": {"Code": "AccessDenied", "Message": "private"}}, "DeleteObject"
            )
        self.data.pop(Key, None)
        return {}


@pytest.mark.integration
def test_catalog_reuses_local_keys_and_reconciles_interrupted_s3_writes(
    factory, settings, tmp_path, monkeypatch
):
    local_root = tmp_path / "local"
    local = LocalStorage(local_root)
    local.write("media/old/original.mp4", BytesIO(b"legacy"))
    settings = settings.model_copy(
        update={
            "media_storage_path": local_root,
            "media_storage_backend": "s3",
            "media_s3_bucket": "private-media-test",
            "media_s3_region": "us-east-1",
            "media_s3_bucket_owner": OWNER,
        }
    )
    stub = InMemoryS3()
    monkeypatch.setattr("app.media_library.storage.s3_client", lambda _: stub)
    store = media_storage(settings, factory)
    path = tmp_path / "original.mp4"
    path.write_bytes(b"new-bytes")
    original = store.stage("libraries/test/files/original.mp4", path)
    with pytest.raises(DomainError, match="has not been published"):
        store.read(original)
    with factory.begin() as session:
        store.publish(session, [original])
        meta = session.get(MediaObject, original)
        assert (meta.backend, meta.bucket, meta.version_id, meta.size_bytes) == (
            "s3",
            "private-media-test",
            "saved-version",
            len(b"new-bytes"),
        )
        assert meta.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()

    # New uploads can switch backend without moving or redirecting an existing object.
    switched = media_storage(
        settings.model_copy(update={"media_storage_backend": "local", "media_s3_bucket_owner": ""}),
        factory,
    )
    with switched.read(original) as source:
        assert source.read() == b"new-bytes"
    with switched.read("media/old/original.mp4") as source:
        assert source.read() == b"legacy"

    orphan = "libraries/test/files/unpublished.mp4"
    stub.fail_write = True
    with pytest.raises(DomainError, match="S3 could not complete"):
        store.stage(orphan, path)
    assert store.reconcile() == {"removed": 0, "failed": 0}
    with factory.begin() as session:
        session.get(MediaObject, orphan).expires_at = now() - timedelta(seconds=1)

    stub.fail_delete = True
    assert store.reconcile() == {"removed": 0, "failed": 1}
    stub.fail_delete = False
    assert store.reconcile() == {"removed": 1, "failed": 0}
    assert store.reconcile() == {"removed": 0, "failed": 0}
    assert stub.data == {original: b"new-bytes"}
    with factory() as session:
        assert session.scalars(select(MediaObject.key)).all() == [original]
