"""Resolve eligible acquisitions and prepare bounded, evidence-linked media choices."""

from datetime import date
from itertools import zip_longest
from uuid import UUID

from sqlalchemy import or_, select

from app.creative.engine.validation import duration_bounds
from app.creative.research import audience_terms, normalize, terms
from app.errors import DomainError
from app.media_library.intake import digest_json
from app.media_library.models import MediaLibrary, MediaObject
from app.media_library.schemas import MomentFilters
from app.media_library.search import MomentAccess, MomentRetriever
from app.media_understanding.models import UnderstandingJob, VisualEvidence
from app.models import now
from app.transcription.models import MachineTranscript, MediaAnalysis
from app.video.automatic_media import stock_license
from app.video.models import MediaAsset

KEYABLE_TERMS = ("green screen", "green-screen", "greenscreen", "chroma key", "chroma-key")


def permitted_modes(asset, brand_id, inputs):
    """Check ownership, use, dates, territory and each recorded permission independently."""
    grants = asset.permissions
    if (
        asset.status != "READY"
        or grants.get("revoked")
        or (asset.brand_id is not None and asset.brand_id != brand_id)
    ):
        return []
    today = now().date()
    try:
        if (grants.get("valid_from") and today < date.fromisoformat(grants["valid_from"])) or (
            grants.get("valid_until") and today > date.fromisoformat(grants["valid_until"])
        ):
            return []
    except (TypeError, ValueError):
        return []
    for field, scope in (("territories", "region"), ("channels", "channel")):
        if grants.get(field) and normalize(inputs.get(scope) or "") not in {
            normalize(value) for value in grants[field]
        }:
            return []
    if grants.get("workspace_ids") and inputs.get("workspace_id") not in grants["workspace_ids"]:
        return []

    reference = bool(grants.get("license_reference"))
    if inputs["intended_use"] == "COMMERCIAL":
        if not (
            reference
            and grants.get("customer_preview") is True
            and grants.get("commercial_picture") is True
        ):
            return []
        audio, dialogue = grants.get("commercial_audio"), grants.get("commercial_dialogue")
    else:
        upload = (
            asset.brand_id == brand_id
            and asset.source_type == "UPLOAD"
            and asset.details.get("usage_permission") == "CAMPAIGN_RENDER"
            and grants.get("commercial_picture") is True
        )
        private_reference = bool(grants.get("private_authorization_ref")) or reference
        stock = (
            asset.brand_id == brand_id
            and asset.source_type == "PIXABAY"
            and asset.media_type in {"IMAGE", "VIDEO"}
            and asset.purpose == "BACKGROUND"
            and asset.details.get("usage_permission") == "CAMPAIGN_RENDER"
            and grants.get("commercial_picture") is True
            and stock_license(asset.details)
        )
        if not (upload or stock or private_reference and grants.get("private_draft") is True):
            return []
        audio, dialogue = grants.get("private_audio"), grants.get("private_dialogue")

    modes = ["MUTE"]
    if asset.media_type == "VIDEO" and asset.details.get("audio_streams"):
        if audio is True:
            modes.append("MUSIC")
        if audio is True and dialogue is True:
            modes.append("ORIGINAL")
        if dialogue is True and grants.get("store_dialogue") is True:
            modes.append("SUBTITLES")
            if audio is True:
                modes.append("DIALOGUE")
    return modes


def describe_file(session, asset):
    """Pin the catalogued original version and verify the acquisition's hash matches it."""
    obj = session.get(MediaObject, asset.original_key)
    if (
        obj is None
        or obj.expires_at is not None
        or obj.sha256 not in (None, asset.content_hash)
        or obj.backend == "s3"
        and obj.sha256 != asset.content_hash
    ):
        return None
    return {
        "key": obj.key,
        "version_id": obj.version_id,
        "sha256": asset.content_hash,
        "extension": asset.details["extension"],
        "bytes": obj.size_bytes or asset.details.get("file_bytes", 0),
        "location_digest": digest_json([obj.backend, obj.bucket, obj.region, obj.bucket_owner]),
    }


def visual_moment(observations):
    """Reuse the saved actions, changes and framing without inferring emotion from keywords."""
    first, last = observations[0], observations[-1]
    return {
        "action": first["action"],
        "end_action": last["action"] if last["action"] != first["action"] else None,
        "expression": first.get("expression"),
        "end_expression": (
            last.get("expression") if last.get("expression") != first.get("expression") else None
        ),
        "framing": first["framing"],
        "interpretations": [],
        "uses": [],
        "mechanisms": [],
        "unsuitable": [],
        "uncertainty": list(
            dict.fromkeys(note for o in observations for note in o.get("limitations", []))
        ),
        "evidence_scope": "VISUAL_ONLY",
    }


def moment_choice(session, job, card, asset, item):
    """Project permitted card intelligence and retain timestamped visual evidence."""
    if not (asset.permissions.get("transfer_frames") and job.consent.get("allow_frame_transfer")):
        return None
    may_use_words = bool(
        asset.permissions.get("transfer_dialogue")
        and job.consent.get("allow_dialogue_transfer")
        and "SUBTITLES" in item["modes"]
    )
    payload = card.payload
    visual = session.get(VisualEvidence, job.visual_id) if job.visual_id else None
    if not visual or visual.library_id != asset.library_id or visual.source_hash != job.source_hash:
        return None
    frames = {f["id"]: f["at_ms"] for f in visual.frames if f["id"] in payload["frame_ids"]}
    if not frames:
        return None
    observations = sorted(
        (
            {**o, "frame_ids": sorted(set(o["frame_ids"]) & frames.keys(), key=frames.get)}
            for o in visual.observations
            if set(o["frame_ids"]).intersection(frames)
        ),
        key=lambda o: (frames[o["frame_ids"][0]], frames[o["frame_ids"][-1]]),
    )
    # Older joint cards can restate a transcript, including uncertain speech, in any field.
    # A missing linked segment does not establish that the joint model saw no dialogue.
    no_dialogue_input = job.audio_state in {
        "NO_AUDIO",
        "DIALOGUE_WITHHELD",
        "TRANSCRIPT_MISSING",
    }
    speech = []
    speech_boundaries = []
    track = None
    if (may_use_words or "ORIGINAL" in item["modes"]) and job.transcript_analysis_id:
        analysis = session.get(MediaAnalysis, job.transcript_analysis_id)
        machine = session.get(MachineTranscript, analysis.machine_id) if analysis else None
        track = machine.payload.get("audio") if machine else None
        if track and track["offset_ms"] is not None:
            speech_boundaries = [
                {"start_ms": row["start_ms"], "end_ms": row["end_ms"]}
                for row in machine.payload.get("segments", [])
            ]
            links = {
                (link["segment_id"], link["reaction_frame_id"]): link["relation"]
                for link in payload.get("dialogue", [])
            }
            dialogue_evidence = (
                card.dialogue_evidence if may_use_words and job.audio_state == "DIALOGUE" else []
            )
            speech = [
                {
                    **{
                        k: row[k]
                        for k in (
                            "id",
                            "start_ms",
                            "end_ms",
                            "text",
                            "reaction_frame_id",
                            "timing",
                            "uncertain",
                        )
                        if k in row
                    },
                    "relation": links.get((row["id"], row.get("reaction_frame_id"))),
                }
                for row in dialogue_evidence
            ]
    reliable_words = any(not row.get("uncertain") and row["text"] for row in speech)
    audiovisual = {}
    if reliable_words or (no_dialogue_input and card.origin == "MODEL"):
        context = {
            "title": payload.get("title"),
            "action": payload["action"],
            "expression": payload.get("expression"),
            "framing": payload["composition"],
            "interpretations": payload["interpretations"],
            "uses": payload["creative_uses"],
            "mechanisms": payload["storytelling_mechanisms"],
            "unsuitable": payload["unsuitable_contexts"],
            "uncertainty": payload["uncertainty"],
            "evidence_scope": "VISUAL_ONLY",
        }
        if reliable_words:
            audiovisual = {key: value for key, value in context.items() if key != "evidence_scope"}
            context = (
                visual_moment(observations)
                if observations
                else {
                    "action": "",
                    "framing": "",
                    "uncertainty": [],
                    "uses": [],
                    "mechanisms": [],
                    "interpretations": [],
                    "unsuitable": [],
                }
            )
            context["evidence_scope"] = "AUDIOVISUAL"
    elif observations:
        context = visual_moment(observations)
    else:
        return None
    dependence = payload["audio_dependence"]
    modes = [mode for mode in item["modes"] if mode != "MUSIC"]
    if not reliable_words:
        modes = [mode for mode in modes if mode in {"MUTE", "ORIGINAL"}]
        if dependence == "ESSENTIAL":
            return None
    elif dependence == "ESSENTIAL":
        modes = [mode for mode in modes if mode == "DIALOGUE"]
    if not modes:
        return None
    if not reliable_words and dependence != "NOT_NEEDED":
        dependence = "UNKNOWN"
    # Playback permission is independent of transcript transfer. Keep timing on the server.
    timed_audio = "ORIGINAL" in modes and track is not None and track["offset_ms"] is not None
    pin_transcript = reliable_words or timed_audio
    return {
        **item,
        **context,
        "modes": modes,
        "original_requires_full_clip": "ORIGINAL" in modes
        and not (timed_audio and (speech_boundaries or reliable_words)),
        "analysis_id": str(job.id),
        "moment_revision": card.revision,
        "moment_key": card.key,
        "transcript_id": str(job.transcript_analysis_id) if pin_transcript else None,
        "transcript_revision": job.transcript_revision if pin_transcript else None,
        "stream_index": track["index"] if pin_transcript else None,
        "range": [payload["start_ms"], payload["end_ms"]],
        "frames": frames,
        "observations": observations,
        "dependence": dependence,
        "speech": speech if reliable_words else [],
        "speech_boundaries": (
            [
                {"start_ms": start, "end_ms": end}
                for start, end in sorted(
                    {(line["start_ms"], line["end_ms"]) for line in [*speech_boundaries, *speech]}
                )
            ]
            if pin_transcript
            else []
        ),
        "audiovisual": audiovisual,
        "keyable": item["keyable"]
        or any(
            word in normalize(context["framing"] or audiovisual.get("framing", ""))
            for word in KEYABLE_TERMS
        ),
    }


def opportunity_terms(row):
    """Rank novelty by visible reactions and mechanisms as well as by source clip."""
    return terms(
        " ".join(
            [
                row["expression"] or "",
                row.get("end_action") or "",
                row.get("end_expression") or "",
                row.get("framing") or "",
                *row["interpretations"],
                *row["mechanisms"],
            ]
        )
    )


def diverse_order(rows, selected):
    """Yield novel reaction signals and unused clips before near repeats."""
    covered = set().union(*(opportunity_terms(row) for row in selected))
    clips = {row["file"]["sha256"] for row in selected}
    candidates = [(row, opportunity_terms(row)) for row in rows if row not in selected]
    while candidates:
        index = max(
            range(len(candidates)),
            key=lambda i: (
                candidates[i][0]["file"]["sha256"] not in clips,
                len(candidates[i][1] - covered),
                candidates[i][0]["rank"],
            ),
        )
        row, signals = candidates.pop(index)
        covered |= signals
        clips.add(row["file"]["sha256"])
        yield row


def catalog(session, run, settings):
    """Find relevant and varied beats, plus described backgrounds and permitted music."""
    inputs = run.inputs
    libraries = frozenset(
        session.scalars(
            select(MediaLibrary.id).where(
                or_(MediaLibrary.kind == "PLATFORM", MediaLibrary.brand_id == run.brand_id)
            )
        )
    )
    pool, backgrounds, music = {}, [], []
    rejected_permissions = missing_originals = 0
    for asset in session.scalars(
        select(MediaAsset).where(MediaAsset.library_id.in_(libraries)).order_by(MediaAsset.id)
    ):
        if asset.details.get("ugc"):
            continue
        modes = permitted_modes(asset, run.brand_id, inputs)
        if not modes:
            rejected_permissions += 1
            continue
        file = describe_file(session, asset)
        if not file:
            missing_originals += 1
            continue
        details = asset.details
        # Operator descriptions are useful context. Filenames, URLs and license text are omitted.
        description = str(details.get("description") or "")[:320]
        tags = [str(tag)[:60] for tag in (details.get("tags") or [])[:12]]
        declared_keyable = details.get("composition_role") == "KEYED_FOREGROUND" or any(
            k in normalize(" ".join([description, *tags])) for k in KEYABLE_TERMS
        )
        item = {
            "asset_id": str(asset.id),
            "file": file,
            "media_type": asset.media_type,
            "duration_ms": int((details.get("duration_seconds") or 0) * 1000),
            "orientation": details.get("orientation"),
            "description": description,
            "tags": tags,
            "modes": modes,
            "keyable": declared_keyable,
            "grant_digest": digest_json(asset.permissions),
        }
        pool[asset.id] = (asset, item)
        if asset.purpose == "BACKGROUND" and not declared_keyable and description:
            backgrounds.append(item)
        if (
            "MUSIC" in modes
            and "background music" in map(normalize, tags)
            and ("SUBTITLES" in modes or "instrumental" in map(normalize, tags))
        ):
            music.append(item)

    retriever = MomentRetriever(session)
    transfer_ids = [
        asset_id
        for asset_id, (asset, _) in pool.items()
        if asset.permissions.get("transfer_frames")
    ]
    rows, offset, observed_keyed = [], 0, set()
    while True:
        batch = retriever.search(
            MomentAccess(libraries), MomentFilters(limit=100, offset=offset), asset_ids=transfer_ids
        )
        for job, card in batch:
            asset, item = pool[job.asset_id]
            candidate = moment_choice(session, job, card, asset, item)
            if candidate:
                rows.append(candidate)
                if candidate["keyable"]:
                    observed_keyed.add(candidate["asset_id"])
        if len(batch) < 100:
            break
        offset += len(batch)

    target = run.inputs["target"]
    minimum_ms, maximum_ms = duration_bounds(run.research)
    signals = audience_terms(target.get("audience") or "")
    signals |= terms(
        " ".join(
            (
                target.get("concern") or "",
                target.get("objective") or "",
                target.get("offering_key") or "",
            )
        )
    )
    signals |= terms(
        " ".join(
            i["text"][:120]
            for i in run.research["items"]
            if i["kind"] == "CUSTOMER_CONCERN"
            or i.get("capability")
            or i["path"].startswith("/customer_personas_and_audience_segments/")
        )[:2400]
    )
    for row in rows:
        row["rank"] = (
            3
            * len(
                terms(" ".join([row["action"], row["expression"] or "", row["description"]]))
                & signals
            )
            + len(
                terms(
                    " ".join(row["uses"] + row["mechanisms"] + [d["text"] for d in row["speech"]])
                )
                & signals
            )
            - 2 * len(terms(" ".join(row["unsuitable"])) & signals)
        )
    ranked = sorted(rows, key=lambda x: (-x["rank"], x["analysis_id"], x["moment_key"]))
    background_candidates = ranked
    if inputs.get("require_reaction_audio"):
        ranked = [
            row
            for row in ranked
            if set(row["modes"]) & {"ORIGINAL", "DIALOGUE"}
            and (not row.get("original_requires_full_clip") or row["duration_ms"] <= maximum_ms)
        ]

    selected, counts, routes = [], {}, {}
    hard_limit = min(
        settings.creative_engine_max_moments,
        settings.creative_engine_relevant_moments + settings.creative_engine_diverse_moments,
    )

    def take(options, limit, route):
        added = 0
        for item in options:
            clip = item["file"]["sha256"]
            if added >= limit or len(selected) >= hard_limit:
                break
            if item in selected or counts.get(clip, 0) >= settings.creative_engine_moments_per_clip:
                continue
            counts[clip] = counts.get(clip, 0) + 1
            selected.append(item)
            added += 1
        routes[route] = added

    diversity = min(settings.creative_engine_diverse_moments, hard_limit)
    take(ranked, min(settings.creative_engine_relevant_moments, hard_limit - diversity), "relevant")
    relevant_end = len(selected)
    take(diverse_order(ranked, selected), diversity, "diverse")
    diverse_end = len(selected)
    take(ranked, hard_limit - len(selected), "backfill")
    # Alternate the two routes so context trimming does not remove all novelty.
    selected = [
        row
        for pair in zip_longest(selected[:relevant_end], selected[relevant_end:diverse_end])
        for row in pair
        if row is not None
    ] + selected[diverse_end:]
    reserve = []
    if run.inputs.get("requests", 0) == 3 and run.inputs.get("third_call") != "REFINEMENT":
        reserve_limit = min(8, settings.creative_engine_diverse_moments, hard_limit)
        for row in diverse_order(ranked, selected):
            if len(reserve) >= reserve_limit:
                break
            clip = row["file"]["sha256"]
            if counts.get(clip, 0) < settings.creative_engine_moments_per_clip:
                reserve.append({**row, "recovery_only": True})
                counts[clip] = counts.get(clip, 0) + 1
    backgrounds = [
        row
        for row in backgrounds
        if row["asset_id"] not in observed_keyed
        and (row["media_type"] == "IMAGE" or row["duration_ms"] >= minimum_ms)
    ]
    # Also offer analyzed unkeyed video as a background, even when no tag was supplied.
    for row in background_candidates:
        if (
            not row["keyable"]
            and row["asset_id"] not in observed_keyed
            and row["duration_ms"] >= minimum_ms
            and row["dependence"] != "ESSENTIAL"
            and not any(b["asset_id"] == row["asset_id"] for b in backgrounds)
        ):
            backgrounds.append(
                {
                    **row,
                    "description": row["action"],
                    "modes": ["MUTE"],
                    # Keep the transcript pin if the free-text card uses dialogue.
                    "speech": [],
                }
            )
    backgrounds.sort(
        key=lambda x: (
            -len(terms(" ".join([x["description"], *x["tags"]])) & signals),
            x["asset_id"],
        )
    )
    original_backgrounds = len(backgrounds)
    backgrounds = backgrounds[: settings.creative_engine_max_backgrounds]
    output = {
        **{f"b{i}": row for i, row in enumerate(backgrounds, 1)},
        **{f"m{i}": row for i, row in enumerate([*selected, *reserve], 1)},
        **{f"a{i}": row for i, row in enumerate(music[:2], 1)},
    }
    return output, {
        "eligible_acquisitions": len(pool),
        "excluded_by_availability_or_permissions": rejected_permissions,
        "excluded_missing_original": missing_originals,
        "eligible_moments": len(ranked),
        "excluded_reactions_without_usable_audio": len(rows) - len(ranked),
        "omitted_moments": len(ranked) - len(selected) - len(reserve),
        "reserved_moments": len(reserve),
        "moment_routes": routes,
        "omitted_backgrounds": original_backgrounds - len(backgrounds),
    }


def check_live(session, run, selected, *, transfer=False, lock=False):
    """Recheck original identity and the current acquisition grant before each use."""
    asset = session.get(
        MediaAsset,
        UUID(selected["asset_id"]),
        populate_existing=True,
        with_for_update={"read": True} if lock else None,
    )
    if asset is None:
        raise DomainError("ENGINE_MEDIA_MISSING", "Selected media is unavailable", 409)
    modes = permitted_modes(asset, run.brand_id, run.inputs)
    if asset.details.get("ugc"):
        from app.ugc.library import eligible

        if not eligible(session, asset, run.brand_id, run.inputs):
            raise DomainError("UGC_REVIEW_CHANGED", "Review the creator and usage permissions", 409)
    digest = digest_json(asset.permissions)
    sound_grant = asset.details.get("private_foreground_sound_grant") or {}
    picture_grant_unchanged = (
        run.inputs["intended_use"] == "PRIVATE_DRAFT"
        and selected.get("mode", "MUTE") == "MUTE"
        and sound_grant.get("before") == selected["grant_digest"]
        and sound_grant.get("after") == digest
    )
    if (
        not modes
        or selected.get("mode", "MUTE") not in modes
        or describe_file(session, asset) != selected["file"]
        or (digest != selected["grant_digest"] and not picture_grant_unchanged)
    ):
        raise DomainError("ENGINE_MEDIA_CHANGED", "Selected media or its grants changed", 409)
    if transfer and selected.get("analysis_id") and not asset.permissions.get("transfer_frames"):
        raise DomainError("ENGINE_MEDIA_CHANGED", "Model transfer is no longer permitted", 409)
    if selected.get("analysis_id"):
        job = session.get(UnderstandingJob, UUID(selected["analysis_id"]), populate_existing=True)
        if job is None or job.asset_id != asset.id or job.source_hash != asset.content_hash:
            raise DomainError("ENGINE_MOMENT_CHANGED", "Selected source no longer matches", 409)
        if transfer and (
            not job.consent.get("allow_frame_transfer")
            or selected.get("speech")
            and not (
                job.consent.get("allow_dialogue_transfer")
                and asset.permissions.get("transfer_dialogue")
            )
        ):
            raise DomainError(
                "ENGINE_MEDIA_CHANGED", "Analysis transfer is no longer permitted", 409
            )
        if selected.get("transcript_id") and (
            transfer or selected.get("mode") in {"DIALOGUE", "SUBTITLES", "ORIGINAL"}
        ):
            transcript = session.get(
                MediaAnalysis, UUID(selected["transcript_id"]), populate_existing=True
            )
            if (
                transcript is None
                or transcript.transcript_revision != selected["transcript_revision"]
            ):
                raise DomainError(
                    "ENGINE_TRANSCRIPT_CHANGED", "The selected transcript changed", 409
                )
    return asset
