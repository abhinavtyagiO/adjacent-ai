"""Shared intake for brand uploads, selected stock, and operator acquisitions."""

import hashlib
import json
import tempfile
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert

from app.errors import DomainError
from app.media_library.models import MediaFile, MediaLibrary
from app.media_library.storage import media_storage
from app.video.models import MediaAsset
from app.video.process import MediaProcessor


def library_for(session, brand_id=None):
    """Resolve or create the platform library or an existing brand's private library."""
    library = MediaLibrary.brand_id == brand_id
    kind = "PLATFORM" if brand_id is None else "BRAND"
    row = session.scalar(select(MediaLibrary).where(library, MediaLibrary.kind == kind))
    if row is None:
        session.execute(
            insert(MediaLibrary).values(kind=kind, brand_id=brand_id).on_conflict_do_nothing()
        )
        row = session.scalar(select(MediaLibrary).where(library, MediaLibrary.kind == kind))
    return row


def digest_json(payload):
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def sha256(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


class Intake:
    """Save one physical file and independently track each source and permission grant."""

    def __init__(self, session, settings, storage=None):
        self.session, self.settings = session, settings
        self.storage = storage if storage is not None else media_storage(settings)
        self.processor = MediaProcessor(settings.media_process_timeout_seconds)

    def ingest(
        self,
        library,
        path,
        purpose,
        origin,
        description,
        tags,
        permissions,
        provenance,
        *,
        expected_hash=None,
        private_reference=True,
        defer_commit=False,
    ):
        """Validate a staged original, deduplicate it, and record its acquisition."""
        if not path.is_file():
            raise DomainError("MEDIA_INPUT_MISSING", "The supplied video file is unavailable", 422)
        if not 0 < path.stat().st_size <= self.settings.media_max_bytes:
            raise DomainError("MEDIA_SIZE", "The file is empty or exceeds the upload limit", 413)
        content_hash = sha256(path)
        if expected_hash is not None and content_hash != expected_hash:
            raise DomainError(
                "MEDIA_INPUT_CHANGED", "The supplied file differs from the manifest", 409
            )
        library_id, brand_id = library.id, library.brand_id
        query = select(MediaAsset).where(
            MediaAsset.library_id == library_id,
            MediaAsset.content_hash == content_hash,
            MediaAsset.source_type == origin["source_type"],
            MediaAsset.purpose == purpose,
            MediaAsset.source_identity == origin["source_identity"],
        )
        if existing := self.session.scalar(query):
            return existing
        file_id = (library_id, content_hash)
        known_file = self.session.get(MediaFile, file_id)
        if not defer_commit:
            self.session.commit()  # Store objects outside the acquisition transaction.
        with tempfile.TemporaryDirectory(prefix="adjacent-intake-") as temp:
            if known_file is None:
                known_file = self.stage_file(
                    library_id, path, content_hash, Path(temp), purpose, origin
                )
            self.validate_type(known_file.details, purpose, origin)
            self.session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"{library_id}/{content_hash}"},
            )
            if existing := self.session.scalar(query):
                if not defer_commit:
                    self.session.commit()
                return existing
            physical = self.session.get(MediaFile, file_id)
            if physical is None:
                physical = known_file
                keys = [physical.original_key, physical.thumbnail_key, physical.normalized_key]
                self.storage.publish(self.session, [key for key in keys if key])
                self.session.add(physical)
                self.session.flush()
            row = MediaAsset(
                library_id=library_id,
                content_hash=content_hash,
                purpose=purpose,
                media_type=physical.details["media_type"],
                source_type=origin["source_type"],
                source_identity=origin["source_identity"],
                original_key=physical.original_key,
                normalized_key=physical.normalized_key,
                thumbnail_key=physical.thumbnail_key,
                details={
                    **physical.details,
                    **origin,
                    "description": description,
                    "tags": tags,
                    "ownership_scope": str(brand_id or library_id),
                    "usage_permission": "PRIVATE_REFERENCE"
                    if private_reference
                    else "CAMPAIGN_RENDER",
                },
                permissions=permissions,
                provenance=provenance,
            )
            self.session.add(row)
            if defer_commit:
                self.session.flush()
            else:
                self.session.commit()
            return row

    @staticmethod
    def validate_type(details, purpose, origin):
        """Apply the same type rules to new and deduplicated bytes."""
        if origin.get("expected_media_type", details["media_type"]) != details["media_type"]:
            raise DomainError("MEDIA_TYPE_MISMATCH", "Media differs from the expected type", 422)
        if purpose in {"PRODUCT", "BRAND"} and details["media_type"] != "IMAGE":
            raise DomainError("MEDIA_TYPE_MISMATCH", "Product and brand assets must be images", 422)

    def stage_file(self, library_id, path, content_hash, folder, purpose, origin):
        """Process a stable temporary copy and reserve its immutable storage keys."""
        original = folder / "original"
        count = 0
        digest = hashlib.sha256()
        with path.open("rb") as source, original.open("wb") as target:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                count += len(chunk)
                if count > self.settings.media_max_bytes:
                    raise DomainError("MEDIA_SIZE", "The file exceeds the upload limit", 413)
                digest.update(chunk)
                target.write(chunk)
        if digest.hexdigest() != content_hash:
            raise DomainError("MEDIA_INPUT_CHANGED", "The supplied file changed", 409)
        details, derivative, thumb = self.processor.process(original, folder)
        self.validate_type(details, purpose, origin)
        base = f"libraries/{library_id}/files/{uuid4()}"
        return MediaFile(
            library_id=library_id,
            content_hash=content_hash,
            original_key=self.storage.stage(f"{base}/original.{details['extension']}", original),
            thumbnail_key=self.storage.stage(f"{base}/thumbnail.jpg", thumb),
            normalized_key=self.storage.stage(f"{base}/normalized.mp4", derivative)
            if derivative
            else None,
            details={**details, "render_hash": sha256(derivative) if derivative else content_hash},
        )

    def import_source(self, library, source, operator):
        """Ingest a platform acquisition whose rights never come from another copy."""
        provenance = {
            "source_type": source.source_type,
            "source_ref": source.source_ref,
            "filename": source.path.name,
            "recorded_by": operator,
        }
        permissions = source.permissions.model_dump(mode="json")
        return self.ingest(
            library,
            source.path,
            "BACKGROUND",
            {
                "source_type": source.source_type,
                "provider": None,
                "expected_media_type": "VIDEO",
                "source_identity": digest_json([provenance, permissions]),
            },
            source.description,
            source.tags,
            permissions,
            provenance,
            expected_hash=source.sha256,
        )
