"""Private operator commands. Run only from a trusted application shell."""

import argparse
import getpass
import json
import logging
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select

from app.config import get_settings
from app.db import get_factory
from app.errors import DomainError
from app.media_library.bulk import Batches, BatchRunner, error_record
from app.media_library.models import MediaLibrary
from app.media_library.review import Review, asset_record, operator_access, scoped_asset
from app.media_library.schemas import ImportSource, Manifest, MomentFilters, Permissions
from app.media_library.search import MomentRetriever
from app.media_library.storage import media_storage
from app.media_understanding.schemas import MomentCorrection
from app.media_understanding.service import UnderstandingService
from app.transcription.schemas import TranscriptCorrection
from app.video.models import MediaAsset

VIDEO_SUFFIXES = {".mp4", ".mov", ".mkv", ".webm"}


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    submit = commands.add_parser("submit", help="Register a batch without processing it")
    inputs = submit.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--manifest", type=Path)
    inputs.add_argument("--file", type=Path)
    inputs.add_argument("--directory", type=Path)
    submit.add_argument("--key")
    submit.add_argument("--concurrency", type=int, default=1)
    submit.add_argument("--inference-requests", type=int, default=0)
    submit.add_argument("--operator-account", type=UUID)
    submit.add_argument("--source-ref")
    for grant in (
        "analyze-visual",
        "analyze-audio",
        "store-dialogue",
        "transfer-frames",
        "transfer-dialogue",
    ):
        submit.add_argument(f"--{grant}", action="store_true")

    for name in ("run", "status", "pause", "resume", "retry"):
        command = commands.add_parser(name)
        command.add_argument("batch", type=UUID)
        if name == "run":
            command.add_argument(
                "--once", action="store_true", help="Run at most one wave of items"
            )
        if name == "retry":
            command.add_argument("item_key")
            command.add_argument("--acknowledge-inference", action="store_true")

    recovery = commands.add_parser(
        "recover-moments", help="Preview or queue one joint request per named audio failure"
    )
    recovery.add_argument("batch", type=UUID, help="Original batch ID")
    recovery.add_argument("--item", action="append", required=True, help="Original item key")
    recovery.add_argument("--key", help="New batch key when queueing")
    recovery.add_argument("--inference-requests", type=int, help="Approved request count")
    reconcile = commands.add_parser("reconcile", help="Remove expired unpublished storage objects")
    reconcile.add_argument("--limit", type=int, default=100)
    commands.add_parser("libraries", help="List the platform and existing private library IDs")

    assets = commands.add_parser("assets")
    assets.add_argument("--limit", type=int, default=20)
    assets.add_argument("--offset", type=int, default=0)
    search = commands.add_parser("search")
    search.add_argument("q", nargs="?", default="")
    for name in (
        "dialogue",
        "language",
        "composition",
        "audio-dependence",
        "analysis-status",
        "permission",
    ):
        search.add_argument(f"--{name}")
    for name, default in (
        ("min-duration-ms", None),
        ("max-duration-ms", None),
        ("limit", 20),
        ("offset", 0),
    ):
        search.add_argument(f"--{name}", type=int, default=default)
    inspect = commands.add_parser("inspect")
    inspect.add_argument("asset", type=UUID)
    inspect.add_argument("--analysis", type=UUID)
    inspect.add_argument("--transcript", type=UUID)
    inspect.add_argument("--export-dir", type=Path)
    correction_commands = {}
    for name in ("correct-transcript", "correct-moment"):
        correction = commands.add_parser(name)
        correction.add_argument("asset", type=UUID)
        correction.add_argument("analysis", type=UUID)
        if name == "correct-moment":
            correction.add_argument("moment_key")
        correction.add_argument("--file", required=True, type=Path)
        correction_commands[name] = correction
    for command in (assets, search, inspect, *correction_commands.values()):
        command.add_argument(
            "--library",
            action="append",
            type=UUID,
            default=[],
            help="Explicitly include this private library (repeatable)",
        )
    return root


def load_manifest(args):
    grants = {
        name: getattr(args, name)
        for name in (
            "analyze_visual",
            "analyze_audio",
            "store_dialogue",
            "transfer_frames",
            "transfer_dialogue",
        )
    }
    if args.manifest:
        if any(grants.values()) or any(
            (
                args.key,
                args.source_ref,
                args.operator_account,
                args.inference_requests,
                args.concurrency != 1,
            )
        ):
            raise DomainError(
                "IMPORT_MANIFEST_OPTIONS", "Set batch options inside the manifest", 422
            )
        manifest = Manifest.model_validate_json(args.manifest.read_bytes())
        base = args.manifest.resolve().parent
        for item in manifest.items:
            item.path = (base / item.path).resolve()
        return manifest
    if not args.key:
        raise DomainError("IMPORT_KEY_REQUIRED", "Supply --key for a file or directory import", 422)
    paths = (
        [args.file]
        if args.file
        else sorted(
            path
            for path in args.directory.iterdir()
            if not path.is_symlink() and path.is_file() and path.suffix.lower() in VIDEO_SUFFIXES
        )
    )
    permissions = Permissions(**grants)
    return Manifest(
        key=args.key,
        operator_account=args.operator_account,
        inference_requests=args.inference_requests,
        concurrency=args.concurrency,
        items=[
            ImportSource(
                key=path.name,
                path=path.resolve(),
                source_ref=args.source_ref,
                permissions=permissions,
            )
            for path in paths
        ],
    )


def run_batch(factory, settings, batch_id, once):
    runner = BatchRunner(factory, settings)
    with factory() as session:
        concurrency = Batches(session, settings).get(batch_id).concurrency
    with ThreadPoolExecutor(max_workers=concurrency) as workers:
        while True:
            futures = [workers.submit(runner.process_once, batch_id) for _ in range(concurrency)]
            for future in futures:
                future.result()
            with factory() as session:
                summary = Batches(session, settings).summary(batch_id)
            remaining = [
                item for item in summary["items"] if item["status"] in {"PENDING", "RUNNING"}
            ]
            waiting = bool(remaining) and all(
                item["status"] == "PENDING"
                and (item["error"] or {}).get("code")
                in {
                    "UNDERSTANDING_ACTIVE",
                    "MEDIA_ANALYSIS_ACTIVE",
                }
                for item in remaining
            )
            if once or waiting or summary["status"] not in {"QUEUED", "RUNNING"}:
                return summary
            time.sleep(min(settings.worker_poll_seconds, 5))


def review_command(args, session, settings, storage):
    access = operator_access(session, args.library)
    if args.command == "assets":
        page = MomentFilters(limit=args.limit, offset=args.offset)
        matches = session.scalars(
            select(MediaAsset)
            .where(MediaAsset.library_id.in_(access.library_ids))
            .order_by(MediaAsset.created_at.desc(), MediaAsset.id)
            .limit(page.limit)
            .offset(page.offset)
        )
        return [asset_record(asset) for asset in matches]
    if args.command == "search":
        filters = MomentFilters.model_validate(
            {name: getattr(args, name) for name in MomentFilters.model_fields}
        )
        service = UnderstandingService(session, settings)
        return [
            service.card_record(job, card).model_dump(mode="json")
            for job, card in MomentRetriever(session).search(access, filters)
        ]
    if args.command == "inspect":
        return Review(session, settings, storage, access).inspect(
            args.asset,
            analysis_id=args.analysis,
            transcript_id=args.transcript,
            export_dir=args.export_dir,
        )
    asset = scoped_asset(session, access, args.asset)
    service = UnderstandingService(session, settings)
    if args.command == "correct-transcript":
        correction = TranscriptCorrection.model_validate_json(args.file.read_bytes())
        if correction.refresh_understanding_id is not None:
            raise DomainError(
                "IMPORT_REFRESH_REQUIRED", "Use a new authorized batch to refresh", 422
            )
        return service.transcripts.correct(asset, args.analysis, correction).model_dump(mode="json")
    job = service.job(asset, args.analysis, lock=True)
    correction = MomentCorrection.model_validate_json(args.file.read_bytes())
    return service.correct(asset, job, args.moment_key, correction).model_dump(mode="json")


def execute(args, factory, settings):
    storage = media_storage(settings, factory)
    if args.command == "run":
        return run_batch(factory, settings, args.batch, args.once)
    if args.command == "reconcile":
        if not 1 <= args.limit <= 1000:
            raise DomainError("INVALID_LIMIT", "Choose a reconciliation limit from 1 to 1000", 422)
        return storage.reconcile(args.limit)
    if args.command == "submit":
        manifest = load_manifest(args)
        with factory.begin() as session:
            batches = Batches(session, settings)
            batch = batches.submit(manifest, getpass.getuser()[:160])
            session.flush()
            return batches.summary(batch.id)
    with factory.begin() as session:
        if args.command == "recover-moments":
            batches = Batches(session, settings)
            if args.key is None and args.inference_requests is None:
                return batches.plan_moment_recovery(args.batch, args.item)
            if args.key is None or args.inference_requests is None:
                raise DomainError(
                    "MOMENT_RECOVERY_BUDGET", "Supply a batch key and approved request count", 422
                )
            batch = batches.submit_moment_recovery(
                args.batch,
                args.item,
                key=args.key,
                budget=args.inference_requests,
                operator=getpass.getuser()[:160],
            )
            session.flush()
            return batches.summary(batch.id)
        if args.command == "libraries":
            return [
                {"id": row.id, "kind": row.kind, "brand_id": row.brand_id}
                for row in session.scalars(
                    select(MediaLibrary).order_by(MediaLibrary.kind, MediaLibrary.id)
                )
            ]
        if args.command in {"pause", "resume", "retry", "status"}:
            batches = Batches(session, settings)
            if args.command == "retry":
                batches.retry(
                    args.batch, args.item_key, acknowledge_inference=args.acknowledge_inference
                )
            if args.command in {"pause", "resume"}:
                batches.pause(args.batch, args.command == "pause")
            session.flush()
            return batches.summary(args.batch)
        return review_command(args, session, settings, storage)


def main():
    args = parser().parse_args()
    try:
        settings = get_settings()
        logging.basicConfig(level=settings.log_level)
        result = execute(args, get_factory(settings.database_url), settings)
    except ValidationError as exc:
        print(exc.json(include_input=False, include_context=False), file=sys.stderr)
        return 2
    except DomainError as exc:
        print(json.dumps(error_record(exc)), file=sys.stderr)
        return 1
    except OSError:
        print("The specified source or output path is unavailable.", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
