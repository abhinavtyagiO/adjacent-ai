"""Private S3 object operations with exact checksums and versioned reads."""

import hashlib
from base64 import b64encode
from functools import lru_cache

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.errors import DomainError


@lru_cache(maxsize=8)
def s3_client(region):
    """Use the AWS credential chain and a bounded request deadline."""
    return boto3.session.Session().client(
        "s3",
        region_name=region,
        config=Config(connect_timeout=5, read_timeout=60, retries={"total_max_attempts": 2}),
    )


class S3Storage:
    """Address one private bucket and optionally a specific object version."""

    def __init__(self, client, bucket, owner, version_id=None):
        self.client, self.bucket, self.owner, self.version_id = client, bucket, owner, version_id

    def request(self, operation, key, *, exact_version=True, **args):
        params = {"Bucket": self.bucket, "Key": key}
        if self.owner:
            params["ExpectedBucketOwner"] = self.owner
        if exact_version and self.version_id is not None:
            params["VersionId"] = self.version_id
        try:
            return getattr(self.client, operation)(**params, **args)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code")
            if code in {"NoSuchKey", "NoSuchVersion", "NotFound", "404"}:
                raise DomainError(
                    "MEDIA_FILE_MISSING", "The private object is unavailable", 404
                ) from exc
            raise DomainError(
                "MEDIA_STORAGE_UNAVAILABLE", "S3 could not complete the request", 503
            ) from exc
        except BotoCoreError as exc:
            raise DomainError(
                "MEDIA_STORAGE_UNAVAILABLE", "S3 could not complete the request", 503
            ) from exc

    def write(self, key, source, *, digest=None, size=None, content_type=None):
        """Write immutable bytes from a seekable input and return the S3 version."""
        if digest is None or size is None:
            offset = source.tell()
            hasher = hashlib.sha256()
            for block in iter(lambda: source.read(1024 * 1024), b""):
                hasher.update(block)
            digest, size = hasher.hexdigest(), source.tell() - offset
            source.seek(offset)
        return self.request(
            "put_object",
            key,
            exact_version=False,
            Body=source,
            ContentLength=size,
            ChecksumSHA256=b64encode(bytes.fromhex(digest)).decode(),
            IfNoneMatch="*",
            **({"ContentType": content_type} if content_type else {}),
        ).get("VersionId")

    def read(self, key):
        return self.request("get_object", key)["Body"]

    def size(self, key):
        return self.request("head_object", key)["ContentLength"]

    def stream(self, key, start=0, length=None):
        if length == 0:
            return
        end = "" if length is None else str(start + length - 1)
        body = self.request("get_object", key, Range=f"bytes={start}-{end}")["Body"]
        try:
            yield from body.iter_chunks(chunk_size=256 * 1024)
        finally:
            body.close()

    def delete(self, key):
        self.request("delete_object", key)
