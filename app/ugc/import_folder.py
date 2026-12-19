"""Prepare a private review manifest or apply reviewed Silent UGC inputs."""

import argparse
import json
import shutil
from collections import Counter
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from types import SimpleNamespace

from pydantic import ValidationError
from sqlalchemy import select, text

from app.config import get_settings
from app.db import get_factory
from app.media_library.intake import digest_json, sha256
from app.video.models import MediaAsset
from app.video.process import MediaProcessor

from .library import Asset, CreatorProfile, Identity, Moment, ensure, identity, ingest
from .live import ACTIVE, allowed
from .models import Creator, Generation

IMAGES = {".jpg", ".jpeg", ".png", ".webp"}
VIDEOS = {".mp4", ".mov", ".webm"}
PORTRAIT = "portrait"


def discover(root, only):
    for category, kind, extensions in [
        ("creators", PORTRAIT, IMAGES),
        ("reactions", "reference", VIDEOS),
    ]:
        if only and category != only:
            continue
        folder = root / category
        paths = [] if folder.is_symlink() else list(folder.rglob("*"))
        if kind == "reference":
            paths.extend(root.iterdir())
        for path in sorted(paths):
            if path.is_file() and not path.is_symlink() and path.suffix.lower() in extensions:
                yield path, kind


def template(path, kind, duration):
    entry = dict(
        kind=kind,
        reviewed=False,
        source="",
        generation_authorized=False,
        fal_authorized=False,
        rights=dict(
            license_reference="",
            customer_preview=False,
            transfer_frames=False,
            analyze_visual=False,
        ),
    )
    if kind == PORTRAIT:
        entry.update(
            key=path.stem.casefold(),
            metadata=dict(
                name=path.stem,
                description="",
                appearance={},
                presentation="",
                personality="",
                contexts=[],
            ),
        )
    else:
        moment = Moment(activity="pending", end_ms=min(duration, 3000)).model_dump()
        entry.update(
            metadata={**moment, "activity": "", "caption_y": None},
            replacement_authorized=False,
            candidates=[],
        )
    return entry


def registered(db, digest, kind, lock):
    rows = db.scalars(
        select(MediaAsset).where(
            MediaAsset.content_hash == digest,
            MediaAsset.brand_id.is_(None),
            MediaAsset.purpose.in_(["UGC_PORTRAIT", "UGC_REFERENCE"]),
        )
    ).all()
    if not rows:
        return None
    ensure(
        len(rows) == 1 and rows[0].purpose == "UGC_" + kind.upper(),
        "Ambiguous existing acquisition",
    )
    row = rows[0]
    if lock:
        db.refresh(row, with_for_update=True)
    if kind == PORTRAIT:
        owners = [c for c in db.scalars(select(Creator)) if str(row.id) in c.data["portraits"]]
        ensure(len(owners) == 1, "Review unlinked or shared portrait in the creator CLI")
        if lock:
            db.refresh(owners[0], with_for_update=True)
            ensure(str(row.id) in owners[0].data["portraits"], "Portrait ownership changed")
        return row, owners[0], owners[0].data
    return row, None, row.details["ugc"]["moment"]


def enrich(db, existing, entry, mode):
    row, creator, current = existing
    entry.setdefault("asset_id", str(row.id))
    ensure(entry["asset_id"] == str(row.id), "Registered asset changed")
    entry.setdefault("metadata", current)
    entry.setdefault("baseline", digest_json(current))
    entry.setdefault("reviewed", False)
    if creator:
        entry.setdefault("key", creator.key)
        schema = Identity
        protected = {"portraits", "name"}
    else:
        schema = Moment
        protected = {"start_ms", "end_ms", "feature", "problem", "benefit", "angles"}
        entry.setdefault("candidates", [])
    proposed = schema.model_validate(entry["metadata"]).model_dump(mode="json")
    old = schema.model_validate(current).model_dump(mode="json")
    delta = {k: {"from": old[k], "to": v} for k, v in proposed.items() if old[k] != v}
    if not delta:
        entry["baseline"] = digest_json(current)
        return "skipped", "already registered"
    ensure(
        entry["baseline"] == digest_json(current),
        "Metadata changed since review; reconcile manually",
    )
    ensure(not protected.intersection(delta), "Cannot change identity, segment or product fields")
    ensure(all(d["to"] or not d["from"] for d in delta.values()), "Cannot erase reviewed fields")
    print(entry["path"], "diff", json.dumps(delta, ensure_ascii=False))
    proposal = digest_json([entry["asset_id"], current, proposed])
    if mode is None:
        entry["previewed"] = proposal
    if mode != "enrich" or entry["reviewed"] is not True:
        return "pending", "metadata review (--apply --enrich)"
    ensure(entry.get("previewed") == proposal, "Run --dry-run to review the current diff first")
    if creator:
        if db.scalar(
            select(Generation.key).where(
                Generation.status.in_(ACTIVE),
                Generation.data["request"]["creator"].astext == creator.key,
            )
        ):
            return "pending", "wait for active generation to finish"
        identity(db, creator.key, Identity.model_validate(proposed), creator.state)
    else:
        # Never replay acquisition: its source_identity includes the original annotations.
        row.details = {**row.details, "ugc": {**row.details["ugc"], "moment": proposed}}
    return "enriched", str(row.id)


def prepare(db, c, path, kind, digest, entry, duration, apply, existing):
    data = entry["metadata"]
    if kind == "reference":
        for span in [data, *entry.get("candidates", [])]:
            start, end = span["start_ms"], span.get("end_ms")
            if end is None and span is data:
                end = duration
            ensure(
                type(start) is int and type(end) is int and 0 <= start < end <= duration,
                "Invalid segment timestamps",
            )
        ensure(
            2000 <= (data.get("end_ms") or duration) - data["start_ms"] <= 45000,
            "Select 2–45 seconds",
        )
    if existing:
        if "asset_id" not in entry:
            # An import committed before the manifest was saved, or a parallel registration.
            entry["asset_id"] = str(existing[0].id)
            entry["reviewed"] = False
            if kind == PORTRAIT:
                data["portraits"] = existing[2]["portraits"]
        return enrich(db, existing, entry, apply)
    ensure("asset_id" not in entry, "Registered asset missing from this database")
    rights = entry["rights"]
    missing = [
        k
        for k in ("license_reference", "customer_preview", "transfer_frames", "analyze_visual")
        if not rights.get(k)
    ]
    missing += [
        k for k in ("source", "generation_authorized", "fal_authorized") if not entry.get(k)
    ]
    if kind == "reference" and not entry.get("replacement_authorized"):
        missing.append("replacement_authorized")
    if entry.get("reviewed") is not True:
        missing.append("metadata review")
    if kind == "reference":
        missing.extend(
            k for k in ("activity", "expression", "sequence", "quality") if not data.get(k)
        )
    if missing:
        return "pending", ", ".join(missing)
    item = Asset(
        path=path,
        kind=kind,
        source=entry["source"],
        rights=rights,
        generation_authorized=entry["generation_authorized"],
        fal_authorized=entry["fal_authorized"],
        replacement_authorized=entry.get("replacement_authorized", False),
        moment=data if kind == "reference" else None,
    )
    ensure(
        not item.rights.private_draft and not item.rights.commercial_picture,
        "Inputs cannot be rendered directly",
    )
    candidate = SimpleNamespace(
        permissions=item.rights.model_dump(mode="json"),
        status="READY",
        purpose="UGC_" + kind.upper(),
        brand_id=None,
        details={"ugc": item.model_dump()},
    )
    if not allowed(candidate, c):
        return "pending", "check grant dates and workspace/channel restrictions"
    if kind == PORTRAIT:
        key = entry["key"].strip()
        if apply:
            db.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                {"key": "ugc/creator/" + key},
            )
        ensure(key and not db.get(Creator, key), "Creator key in use; choose a new key")
        ensure(data.get("description") and data.get("appearance"), "Describe the portrait")
        person = CreatorProfile.model_validate(data)
    if apply != "apply":
        return "pending", "ready to import with --apply"
    asset = ingest(db, c, item, expected_hash=digest)
    if kind == PORTRAIT:
        ensure(not db.get(Creator, key), "Creator key already registered")
        identity(db, key, Identity(**person.model_dump(), portraits=[asset.id]), "active")
    return "imported", str(asset.id)


def run(root, manifest, c, *, mode=None, only=None):
    ensure(root.is_dir() and manifest.suffix == ".json", "Supply a folder and a .json manifest")
    doc = json.loads(manifest.read_text()) if manifest.exists() else {"version": 1, "assets": {}}
    ensure(doc.get("version") == 1 and isinstance(doc["assets"], dict), "Invalid manifest")
    ensure(mode in (None, "apply", "enrich"), "Invalid import mode")
    assets = doc["assets"]
    factory = get_factory(c.database_url)
    processor = MediaProcessor(c.media_process_timeout_seconds)
    counts = Counter(imported=0, enriched=0, skipped=0, pending=0, failed=0)
    seen = set()
    review = []
    for path, kind in discover(root, only):
        name = str(path.relative_to(root))
        entry = None
        try:
            size = path.stat().st_size
            ensure(0 < size <= c.media_max_bytes, "Invalid file size")
            digest = sha256(path)
            if digest in seen:
                status, note = "skipped", "duplicate in batch"
            else:
                seen.add(digest)
                with TemporaryDirectory() as tmp:
                    source = Path(tmp) / "original"
                    shutil.copyfile(path, source)
                    ensure(sha256(source) == digest, "File changed during scan")
                    info, _, _ = processor.process(source, Path(tmp))
                ensure(
                    info["media_type"] == ("IMAGE" if kind == PORTRAIT else "VIDEO"),
                    "Wrong media category",
                )
                duration = int((info["duration_seconds"] or 0) * 1000)
                with factory() as db:
                    if not mode:
                        db.execute(text("SET TRANSACTION READ ONLY"))
                    else:
                        db.execute(
                            text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                            {"key": "ugc/input/" + digest},
                        )
                    existing = registered(db, digest, kind, mode == "enrich")
                    if digest not in assets:
                        assets[digest] = (
                            dict(kind=kind, asset_id=str(existing[0].id), metadata=existing[2])
                            if existing
                            else template(path, kind, duration)
                        )
                    entry = assets[digest]
                    ensure(entry["kind"] == kind, "Wrong manifest category")
                    entry.update(path=name, technical=info)
                    status, note = prepare(
                        db, c, path, kind, digest, entry, duration, mode, existing
                    )
                    if status in ("imported", "enriched"):
                        db.flush()
                        baseline = digest_json(registered(db, digest, kind, False)[2])
                        db.commit()
                        entry["asset_id"] = note
                        entry["reviewed"] = False
                        if kind == PORTRAIT and status == "imported":
                            entry["metadata"]["portraits"] = [note]
                        entry["baseline"] = baseline
                        entry.pop("previewed", None)
        except ValidationError as exc:
            status, note = "failed", ", ".join(str(e["loc"]) + " " + e["msg"] for e in exc.errors())
        except Exception as exc:
            status = "failed"
            note = (
                str(exc)
                if type(exc) is ValueError
                else getattr(exc, "code", None) or type(exc).__name__
            )
        if isinstance(entry, dict):
            entry["result"] = {"status": status, "note": note}
        counts[status] += 1
        if status == "pending":
            review.append(f"{name}: {note}")
        else:
            print(status, name, note)
    if review:
        print("Pending operator review", *review, sep="\n  ")
    with NamedTemporaryFile(mode="w", dir=manifest.parent, delete=False) as out:
        json.dump(doc, out, indent=2, ensure_ascii=False)
        out.write("\n")
    Path(out.name).replace(manifest)
    print(dict(counts))
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--manifest", type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", action="store_true")
    modes.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--enrich", action="store_true", help="Only apply previewed existing metadata edits"
    )
    category = parser.add_mutually_exclusive_group()
    category.add_argument("--creators-only", action="store_true")
    category.add_argument("--reactions-only", action="store_true")
    args = parser.parse_args()
    counts = run(
        args.root,
        args.manifest or args.root / "ugc-manifest.json",
        get_settings(),
        mode=("enrich" if args.enrich else "apply") if args.apply else None,
        only="creators" if args.creators_only else "reactions" if args.reactions_only else None,
    )
    raise SystemExit(1 if counts["failed"] else 0)


if __name__ == "__main__":
    main()
