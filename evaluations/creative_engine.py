"""Inspect co-located saved evidence and export a completed private validation run."""

import argparse
import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, select

from app.config import get_settings
from app.creative.engine.inference import planner_payload, recovery_payload, reservation
from app.creative.engine.models import CreativeRun, CreativeRunCall
from app.creative.engine.retrieval import catalog, check_live
from app.creative.engine.routes import get_run
from app.creative.engine.schemas import PlannerResult, RunRequest
from app.creative.engine.service import RunService
from app.creative.engine.validation import caption_deficits, normalize_format, validate_plan
from app.creative.models import Campaign
from app.creative.service import require, view
from app.db import session_factory
from app.errors import DomainError
from app.media_library.intake import digest_json
from app.media_library.models import MediaLibrary
from app.media_library.schemas import Permissions
from app.media_library.storage import media_storage
from app.media_understanding.models import MomentVersion
from app.models import Brand, Profile, now
from app.video.layered import check_v2_access
from app.video.models import MediaAsset, RenderJob, VideoArtifact, VideoSpec


def preflight(session, settings, args):
    """Select from saved records in a transaction the command always rolls back."""
    campaign = require(session, Campaign, args.campaign) if args.campaign else None
    brand = require(session, Brand, campaign.brand_id if campaign else args.brand)
    profile = session.get(Profile, brand.id)
    if profile is None:
        raise DomainError("ENGINE_PROFILE_REQUIRED", "The saved profile is unavailable")
    original_status = profile.status
    if not campaign and original_status == "DRAFT":
        # Preview the trigger without recording any approval or changing the saved profile.
        profile.status = "CONFIRMED"
    run = RunService(session, settings).submit(
        RunRequest(
            request_key="validation-preview",
            expected_revision=(campaign or brand).revision,
            inference_requests=0,
            intended_use=args.intended_use,
            region=args.region,
            channel=args.channel,
            duration_seconds=args.duration,
        ),
        {},
        brand_id=brand.id,
        campaign_id=campaign.id if campaign else None,
    )
    choices, coverage = catalog(session, run, settings) if run.research else ({}, {})
    return {
        "brand": brand.name,
        "brand_id": brand.id,
        "profile_status": original_status,
        "target": run.inputs["target"],
        "research_error": run.error,
        "profiles_in_database": session.scalar(select(func.count()).select_from(Profile)),
        "moment_revisions_in_database": session.scalar(
            select(func.count()).select_from(MomentVersion)
        ),
        "coverage": coverage,
        "eligible_media": [
            {
                "alias": alias,
                "file_hash": item["file"]["sha256"],
                "modes": item["modes"],
                "orientation": item["orientation"],
            }
            for alias, item in choices.items()
        ],
        "inference_requests": 0,
    }


def replay(session, settings, run_id):
    """Recheck saved planner outputs and rebuild context without dispatching a job."""
    run = require(session, CreativeRun, run_id)
    get_run(run_id, session)  # Reuse the private workspace boundary.
    attempts = {}
    for call in session.scalars(select(CreativeRunCall).where(CreativeRunCall.run_id == run_id)):
        if call.stage in {"PLANNER", "RECOVERY"} and call.state == "SUCCEEDED":
            attempts[call.stage] = [
                {
                    "key": plan.key,
                    "corrections": corrections,
                    "caption_deficits": caption_deficits(plan),
                    "flags": validate_plan(plan, run.research, run.catalogue),
                }
                for original in PlannerResult.model_validate(call.result).plans
                for plan, corrections in [normalize_format(original)]
            ]
    items, coverage = catalog(session, run, settings)
    payload = planner_payload(run, items, settings)
    coverage["included"] = list(payload["media"])
    coverage["detailed_observations"] = sum(
        bool(row.get("observations")) for row in payload["media"].values()
    )
    coverage["distinct_moment_clips"] = len(
        {items[alias]["file"]["sha256"] for alias in payload["media"] if alias.startswith("m")}
    )
    coverage["omitted_by_context"] = len(items) - len(payload["media"])
    coverage["media_fields"] = {
        field: sum(bool(media.get(field)) for media in payload["media"].values())
        for field in (
            "action",
            "expression",
            "interpretations",
            "uses",
            "mechanisms",
            "unsuitable",
            "observations",
            "speech",
        )
    }
    if run.inputs.get("requests", 0) == 3 and run.inputs.get("third_call") != "REFINEMENT":
        preview = SimpleNamespace(
            inputs=run.inputs,
            research=run.research,
            catalogue=items,
            diagnostics={"planner_payload": payload},
        )
        diagnostics = run.diagnostics.get("planner_attempts", {}).get("PLANNER", {})
        alternate = recovery_payload(preview, diagnostics, settings)
        coverage["recovery_new_moments"] = [
            alias
            for alias in alternate["media"]
            if alias.startswith("m") and alias not in payload["media"]
        ]
    return {
        "run_id": run.id,
        "model": run.inputs["model"],
        "brand_revision": run.brand_revision,
        "saved_outcome": run.outcome,
        "saved_attempts_revalidated": attempts,
        "refinement_eligible": any(
            not any(flag["severity"] == "BLOCK" for flag in plan["flags"])
            for plan in attempts.get("PLANNER", [])
        ),
        "replayed_context": coverage,
        "planner_token_reservation": reservation(run, "PLANNER", payload),
        "inference_requests": 0,
    }


def export(session, settings, run_id, output):
    """Export saved decisions and authorized MP4s. Recheck grants before copying bytes."""
    run = require(session, CreativeRun, run_id)
    report = get_run(run_id, session)
    report["research"] = run.research
    report["candidate_catalogue"] = {
        key: {
            k: v
            for k, v in item.items()
            if k not in {"file", "speech", "speech_boundaries", "audiovisual", "grant_digest"}
        }
        for key, item in (run.catalogue or {}).items()
    }
    report["stage_results"] = [
        view(call)
        for call in session.scalars(
            select(CreativeRunCall)
            .where(CreativeRunCall.run_id == run.id)
            .order_by(CreativeRunCall.started_at)
        )
    ]
    if run.inputs.get("third_call") == "REFINEMENT":
        offered = set().union(
            *(
                (run.diagnostics.get(name) or {}).get("media", {})
                for name in ("planner_payload", "evaluator_payload", "refinement_payload")
            )
        )
        for alias in sorted(offered):
            check_live(session, run, run.catalogue[alias], transfer=True)
        report["candidate_catalogue"] = {
            alias: record
            for alias, record in report["candidate_catalogue"].items()
            if alias in offered
        }
        report["planner_input"] = run.diagnostics.get("planner_payload")
        report["evaluator_input"] = run.diagnostics.get("evaluator_payload")
        report["refinement_input"] = run.diagnostics.get("refinement_payload")
        report["stage_contracts"] = run.diagnostics.get("stage_contracts", {})
        control = run.diagnostics.get("refinement", {})
        report["controlled_comparison"] = {
            "brand_revision": run.brand_revision,
            "model": run.inputs["model"],
            "test_a": ["PLANNER", "EVALUATOR"],
            "test_b": ["PLANNER", "EVALUATOR", "REFINEMENT"],
            "decision": control,
        }
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    storage = media_storage(settings)
    for render in report["renders"]:
        job = require(session, RenderJob, render["id"])
        spec = require(session, VideoSpec, job.spec_id)
        render["plan_id"], render["plan_revision"] = spec.plan_id, spec.plan_revision
        if "controlled_comparison" in report:
            candidate = next(
                (
                    plan["candidate_key"]
                    for plan in report["plans"]
                    if plan["plan_id"] == spec.plan_id and plan["revision"] == spec.plan_revision
                ),
                None,
            )
            arms = report["controlled_comparison"]["decision"]
            render["comparison_arm"] = (
                "B"
                if candidate and candidate == arms.get("revised_candidate")
                else "A"
                if candidate and candidate == arms.get("baseline_candidate")
                else None
            )
        artifact = session.get(VideoArtifact, job.id)
        if artifact is None:
            continue
        try:
            check_v2_access(session, spec)
            with (
                storage.read(artifact.output_key) as source,
                (output / f"{job.id}.mp4").open("xb") as target,
            ):
                shutil.copyfileobj(source, target)
            with (
                storage.read(artifact.thumbnail_key) as source,
                (output / f"{job.id}.jpg").open("xb") as target,
            ):
                shutil.copyfileobj(source, target)
        except DomainError as exc:
            render["export_error"] = exc.code
    (output / "report.json").write_text(json.dumps(jsonable_encoder(report), indent=2) + "\n")


def private_grant(session, args):
    """Record previously granted private use on named acquisitions only."""
    if not args.authorization_ref.strip():
        raise DomainError(
            "ENGINE_DRAFT_AUTHORIZATION", "Supply a written private-use authorization"
        )
    for asset_id in sorted(set(args.asset)):
        asset = require(session, MediaAsset, asset_id, True)
        if asset.status != "READY" or asset.permissions.get("revoked"):
            raise DomainError("ENGINE_DRAFT_AUTHORIZATION", "The acquisition is unavailable")
        # Keep commercial grants and any restriction dates, workspace or territory intact.
        changes = {
            "private_draft": True,
            "private_authorization_ref": args.authorization_ref,
            "private_audio": args.allow_audio,
            "private_dialogue": args.allow_dialogue,
        }
        valid = Permissions.model_validate(
            {
                key: val
                for key, val in {**asset.permissions, **changes}.items()
                if key in Permissions.model_fields
            }
        )
        asset.permissions = {
            **asset.permissions,
            **valid.model_dump(mode="json", include=set(changes)),
        }
    session.commit()


def private_foreground_sound(session, authorization_ref):
    """Extend only existing private picture grants on shared foreground assets."""
    if not authorization_ref.strip():
        raise DomainError(
            "ENGINE_DRAFT_AUTHORIZATION", "Supply written private audio authorization"
        )
    assets = list(
        session.scalars(
            select(MediaAsset)
            .join(MediaLibrary, MediaLibrary.id == MediaAsset.library_id)
            .where(
                MediaLibrary.kind == "PLATFORM",
                MediaAsset.brand_id.is_(None),
                MediaAsset.status == "READY",
                MediaAsset.media_type == "VIDEO",
                MediaAsset.details["composition_role"].astext == "KEYED_FOREGROUND",
            )
            .order_by(MediaAsset.id)
            .with_for_update(of=MediaAsset)
        )
    )
    updated = already_enabled = 0
    for asset in assets:
        grants = asset.permissions
        if (
            grants.get("revoked")
            or not grants.get("private_draft")
            or not asset.details.get("audio_streams")
        ):
            continue
        if grants.get("private_audio") is True and grants.get("private_dialogue") is True:
            already_enabled += 1
            continue
        new_grants = {**grants, "private_audio": True, "private_dialogue": True}
        Permissions.model_validate(
            {key: value for key, value in new_grants.items() if key in Permissions.model_fields}
        )
        asset.permissions = new_grants
        asset.details = {
            **asset.details,
            "private_foreground_sound_grant": {
                "authorization_ref": authorization_ref,
                "before": digest_json(grants),
                "after": digest_json(new_grants),
                "at": now().isoformat(),
            },
        }
        updated += 1
    session.commit()
    return {
        "foreground_clips_checked": len(assets),
        "updated": updated,
        "already_enabled": already_enabled,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    preview = commands.add_parser(
        "preflight", help="Check saved input and permission-filtered media"
    )
    target = preview.add_mutually_exclusive_group(required=True)
    target.add_argument("--brand", type=UUID)
    target.add_argument("--campaign", type=UUID)
    preview.add_argument(
        "--intended-use", choices=("PRIVATE_DRAFT", "COMMERCIAL"), default="PRIVATE_DRAFT"
    )
    preview.add_argument("--region")
    preview.add_argument("--channel")
    preview.add_argument("--duration", type=int)
    result = commands.add_parser("export", help="Export a completed run and playable artifacts")
    saved = commands.add_parser("replay", help="Validate saved outputs and rebuild context offline")
    saved.add_argument("run_id", type=UUID)
    result.add_argument("run_id", type=UUID)
    result.add_argument("output", type=Path)
    grants = commands.add_parser(
        "private-draft-grant",
        help="Record written private test authorization on exact assets",
    )
    grants.add_argument("--asset", action="append", type=UUID, required=True)
    grants.add_argument("--authorization-ref", required=True)
    grants.add_argument("--allow-audio", action="store_true")
    grants.add_argument("--allow-dialogue", action="store_true")
    sound = commands.add_parser(
        "private-foreground-sound",
        help="Enable authorized sound for shared foreground videos with existing private grants",
    )
    sound.add_argument("--authorization-ref", required=True)
    args = parser.parse_args()
    settings = get_settings()
    factory = session_factory(settings.database_url)
    try:
        with factory() as session:
            if args.command == "preflight":
                print(json.dumps(jsonable_encoder(preflight(session, settings, args)), indent=2))
            elif args.command == "export":
                export(session, settings, args.run_id, args.output)
            elif args.command == "replay":
                print(
                    json.dumps(jsonable_encoder(replay(session, settings, args.run_id)), indent=2)
                )
            elif args.command == "private-foreground-sound":
                print(json.dumps(private_foreground_sound(session, args.authorization_ref)))
            else:
                private_grant(session, args)
    except DomainError as exc:
        parser.exit(1, f"{exc.code}: {exc.message}\n")
    finally:
        factory.kw["bind"].dispose()


if __name__ == "__main__":
    main()
