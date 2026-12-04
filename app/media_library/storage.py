"""Route mixed local and S3 media through a database object catalog."""

import hashlib
from datetime import timedelta

from botocore.exceptions import BotoCoreError
from sqlalchemy import select

from app.db import get_factory
from app.errors import DomainError
from app.media_library.models import MediaObject
from app.models import now
from app.video.s3 import S3Storage, s3_client
from app.video.storage import LocalStorage

RESERVATION_TTL = timedelta(hours=1)


class CatalogStorage:
    """Keep old local lookups and register every new library object before writing it."""

    def __init__(self, settings, factory, local=None):
        self.settings, self.factory = settings, factory
        self.local = local if local is not None else LocalStorage(settings.media_storage_path)

    def provider(self, obj):
        if obj is None or obj.backend == "local":
            return self.local
        # A configuration change must not redirect saved keys to another bucket.
        try:
            return S3Storage(s3_client(obj.region), obj.bucket, obj.bucket_owner, obj.version_id)
        except BotoCoreError as exc:
            raise DomainError(
                "MEDIA_STORAGE_UNAVAILABLE", "S3 credentials or region are unavailable", 503
            ) from exc

    def lookup(self, key):
        with self.factory() as session:
            obj = session.get(MediaObject, key)
        if obj is not None and obj.expires_at is not None:
            raise DomainError("MEDIA_FILE_MISSING", "The object has not been published", 404)
        return self.provider(obj)

    def read(self, key):
        return self.lookup(key).read(key)

    def size(self, key):
        return self.lookup(key).size(key)

    def stream(self, key, start=0, length=None):
        return self.lookup(key).stream(key, start, length)

    def write(self, key, source):
        """Keep final render artifacts on their existing local path."""
        self.local.write(key, source)

    def delete(self, key):
        """Roll back a final render artifact written to the local path."""
        self.local.delete(key)

    def stage(self, key, path):
        """Reserve a new key, write its bytes, and record the returned object version."""
        with path.open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
            size = handle.tell()
            handle.seek(0)
            remote = self.settings.media_storage_backend == "s3"
            obj = MediaObject(
                key=key,
                backend="s3" if remote else "local",
                bucket=self.settings.media_s3_bucket if remote else None,
                region=self.settings.media_s3_region if remote else None,
                bucket_owner=self.settings.media_s3_bucket_owner if remote else None,
                sha256=digest,
                size_bytes=size,
                expires_at=now() + RESERVATION_TTL,
            )
            with self.factory.begin() as session:
                session.add(obj)
            provider = self.provider(obj)
            try:
                if remote:
                    version = provider.write(key, handle, digest=digest, size=size)
                    if version is not None:
                        with self.factory.begin() as session:
                            session.get(MediaObject, key).version_id = version
                else:
                    provider.write(key, handle)
            except OSError as exc:
                raise DomainError(
                    "MEDIA_STORAGE_UNAVAILABLE", "The local object could not be stored", 503
                ) from exc
        return key

    @staticmethod
    def publish(session, keys):
        """Publish only in the transaction that installs the corresponding catalog reference."""
        for key in keys:
            obj = session.get(MediaObject, key, with_for_update=True)
            if obj is None or obj.expires_at is None or obj.expires_at <= now():
                raise DomainError("MEDIA_STORAGE_RESERVATION_LOST", "Stage the object again", 409)
            obj.expires_at = None

    def reconcile(self, limit=100):
        """Remove expired unpublished objects. A failed deletion leaves its reservation intact."""
        removed, failed = [], []
        with self.factory() as session:
            candidates = session.scalars(
                select(MediaObject.key)
                .where(MediaObject.expires_at <= now())
                .order_by(MediaObject.expires_at, MediaObject.key)
                .limit(limit)
            ).all()
        for key in candidates:
            with self.factory.begin() as session:
                obj = session.scalar(
                    select(MediaObject)
                    .where(MediaObject.key == key, MediaObject.expires_at <= now())
                    .with_for_update(skip_locked=True)
                )
                if obj is None:
                    continue
                try:
                    self.provider(obj).delete(key)
                except (DomainError, OSError):
                    failed.append(key)
                    continue
                session.delete(obj)
                removed.append(key)
        return {"removed": len(removed), "failed": len(failed)}


def media_storage(settings, factory=None, *, local=None):
    """Share one storage router across existing upload, analysis and playback paths."""
    return CatalogStorage(settings, factory or get_factory(settings.database_url), local=local)
