"""Check original frame sampling, multimodal evidence, revisions and private search offline."""

import asyncio

import pytest

from app.config import get_settings
from app.errors import DomainError
from app.media_understanding.evidence import validate_moment, validate_moments
from app.media_understanding.frames import PIXELS, extract_frames, sample_indices
from app.media_understanding.schemas import Moment, MomentCandidates, MomentResult, VisualResult
from app.media_understanding.worker import UnderstandingWorker
from app.transcription.schemas import TranscriptData, TranscriptSegment
from app.transcription.worker import TranscriptionWorker
from app.video.process import MediaProcessor
from tests.test_transcription import (
    AUTH,
    FakeDecoder,
    brand,
    ffmpeg,
    media_path,
    queue,
    sound_fixture,
    upload,
)

CONSENT = {
    "allow_plan_inference": True,
    "allow_frame_transfer": True,
    "allow_dialogue_transfer": True,
}


@pytest.mark.parametrize(
    ("state", "dependence", "cites_uncertain_speech", "message"),
    [
        (
            "UNCERTAIN_SPEECH",
            "NOT_NEEDED",
            False,
            "Mark unavailable or uncertain sound dependence unknown",
        ),
        ("DIALOGUE", "HELPFUL", False, "Sound dependence needs reliable linked dialogue"),
        (
            "UNCERTAIN_SPEECH",
            "ESSENTIAL",
            True,
            "Mark unavailable or uncertain sound dependence unknown",
        ),
    ],
)
def test_unsupported_audio_does_not_reject_a_grounded_visual_moment(
    state,
    dependence,
    cites_uncertain_speech,
    message,
):
    frames = [{"id": "f001", "at_ms": 300}]
    speech = (
        [
            {"id": 1, "start_ms": 100, "end_ms": 500, "text": "Unclear words", "uncertain": True},
        ]
        if state == "UNCERTAIN_SPEECH"
        else [
            {"id": 2, "start_ms": 2200, "end_ms": 2400, "text": "A later line", "uncertain": False},
        ]
    )
    moment = Moment(
        key="m1",
        start_ms=0,
        end_ms=600,
        title="Surprised reaction",
        action="A brow rises",
        expression="Raised eyebrows",
        frame_ids=["f001"],
        dialogue=[{"segment_id": 1, "reaction_frame_id": "f001", "relation": "A possible cue"}]
        if cites_uncertain_speech
        else [],
        interpretations=["Surprise"],
        creative_uses=["A reveal"],
        storytelling_mechanisms=["Reaction"],
        unsuitable_contexts=["Product proof"],
        audio_dependence=dependence,
        audio_reason="Unsupported audio interpretation",
        composition="Face in center",
        uncertainty=[],
    )
    with pytest.raises(DomainError) as error:
        validate_moment(moment, frames, speech, state, 3000)
    assert error.value.code == "MOMENT_AUDIO_UNSUPPORTED" and error.value.message == message

    accepted, validation = validate_moments(
        MomentResult(moments=[moment], reason=None),
        frames,
        speech,
        state,
        3000,
    )
    saved, dialogue_evidence = accepted[0]
    assert saved.audio_dependence == "UNKNOWN"
    assert saved.action == moment.action and saved.frame_ids == moment.frame_ids
    assert saved.creative_uses == moment.creative_uses and saved.audio_reason != moment.audio_reason
    assert saved.dialogue == dialogue_evidence == []
    assert validation["rejected_count"] == 0
    assert validation["normalized_audio"] == [
        {
            "key": "m1",
            "index": 0,
            "code": "MOMENT_AUDIO_UNSUPPORTED",
            "message": message,
            "original_dependence": dependence,
        }
    ]


def test_extra_samples_are_near_motion():
    times = list(range(0, 10000, 40))
    preview = bytes(16 * PIXELS) + b"\xff" * (24 * PIXELS)
    selected = [times[i] for i in sample_indices(times, preview)]
    assert selected[0] == 0 and selected[-1] == 9960
    assert len(selected) <= 12
    assert sum(3700 <= t <= 4300 for t in selected) >= 2


def test_original_clock_and_bounded_frame_manifest(tmp_path):
    path = ffmpeg(tmp_path / "original.mov", video_offset_ms=500)
    frames = extract_frames(MediaProcessor(20), path, tmp_path, 2000)
    times = [f.frame.at_ms for f in frames]
    assert times[0] == 0 and 1960 <= times[-1] < 2000
    assert len(set(times)) == len(times) <= 12
    assert all(f.path.read_bytes().startswith(b"\xff\xd8") for f in frames)


class SpeechFixture(FakeDecoder):
    """Keep the first line well away from the second moment's refresh window."""

    def decode(self, path, config, track):
        self.calls += 1
        return TranscriptData(
            outcome="TRANSCRIBED",
            audio=track,
            language="en",
            language_probability=0.9,
            segments=[TranscriptSegment(id=1, start_ms=400, end_ms=550, text="exam clock")],
        ), {}


class FixtureVision:
    """Receive actual JPEGs but return fixed, typed analysis without network calls."""

    def __init__(self):
        self.calls = []
        self.usage_records = []
        self.invalid = False

    async def observations(self, payload, images):
        self.calls.append(("visual", payload))
        assert not {"speech", "audio_state"}.intersection(payload)
        assert len(images) == len(payload["frames"])
        assert all(jpeg.startswith(b"\xff\xd8") for _, jpeg in images)
        return VisualResult(
            observations=[
                {
                    "frame_ids": [f["id"] for f in payload["frames"]],
                    "action": "A gray rectangle stays still",
                    "expression": None,
                    "framing": "Centered still image",
                    "limitations": ["Synthetic clip"],
                }
            ]
        )

    async def moments(self, payload, images):
        self.calls.append(("joint", payload))
        assert images and payload["observations"]
        frames = payload["frames"]
        windows = payload["refresh_windows"] or [
            {"key": "m1", "start_ms": 0, "end_ms": 700},
            {"key": "m2", "start_ms": 1500, "end_ms": 2000},
        ]
        cards = []
        for w in windows:
            keys = [f["id"] for f in frames if w["start_ms"] <= f["at_ms"] < w["end_ms"]]
            assert keys
            speech = payload["speech"] if w["key"] == "m1" else []
            state = payload["audio_state"]
            linked = (
                [
                    {
                        "segment_id": speech[0]["id"],
                        "reaction_frame_id": keys[-1],
                        "relation": "The audible time reference provides context for the hold",
                    }
                ]
                if speech
                else []
            )
            dep = (
                "HELPFUL"
                if linked
                else "NOT_NEEDED"
                if state in {"DIALOGUE", "NO_AUDIO"}
                else "UNKNOWN"
            )
            cards.append(
                Moment(
                    **w,
                    title="Time cue" if speech else "Quiet setup",
                    action="The image holds",
                    expression=None,
                    frame_ids=["f999"] if self.invalid else keys,
                    dialogue=linked,
                    interpretations=["An intentional pause"],
                    creative_uses=["A time-related setup"],
                    storytelling_mechanisms=["Contrast"],
                    unsuitable_contexts=["Product proof"],
                    audio_dependence=dep,
                    audio_reason="The timing is inferred from the supplied cues",
                    composition="Center frame",
                    uncertainty=["Synthetic fixture"],
                )
            )
        return MomentResult(moments=cards, reason=None)


def prepare(client, factory, tmp_path):
    owner = brand(client, "moments")
    video = upload(client, owner, sound_fixture(tmp_path))
    trans = queue(client, media_path(owner, video))
    assert TranscriptionWorker(factory, get_settings(), SpeechFixture()).process_once()
    return owner, video, trans


def start(client, base, body):
    response = client.post(base, headers=AUTH, json=body)
    assert response.status_code == 202, response.json()
    return response.headers["Location"]


@pytest.mark.integration
@pytest.mark.parametrize("invalid_refresh", [False, True])
def test_joint_analysis_search_corrections_and_selective_refresh(
    transcription_client,
    factory,
    tmp_path,
    invalid_refresh,
):
    client = transcription_client
    owner, video, transcript = prepare(client, factory, tmp_path)
    other = brand(client, "other")
    base = f"/v1/brands/{owner}/media/{video}/understandings"
    search = f"/v1/brands/{owner}/media/moments/search"
    assert client.post(base, json=CONSENT).status_code == 401
    assert (
        client.post(base, json=CONSENT | {"allow_frame_transfer": False}, headers=AUTH).status_code
        == 422
    )
    job = start(client, base, CONSENT)
    assert start(client, base, CONSENT) == job
    model = FixtureVision()
    worker = UnderstandingWorker(factory, get_settings(), analyzer=lambda *_: model)
    assert asyncio.run(worker.process_once())
    status = client.get(job, headers=AUTH).json()
    assert status["status"] == "SUCCEEDED", status
    assert len(status["usage"]) == 2
    assert [stage for stage, _ in model.calls] == ["visual", "joint"]
    assert model.calls[-1][1]["speech"][0]["text"] == "exam clock"
    cards = client.get(job + "/moments", headers=AUTH).json()
    assert len(cards) == 2
    assert cards[0]["dialogue_evidence"][0]["text"] == "exam clock"
    assert cards[1]["dialogue_evidence"] == []
    frame_url = job + "/frames/" + cards[0]["moment"]["frame_ids"][0]
    assert client.get(frame_url, headers=AUTH).headers["Cache-Control"] == "private, no-store"
    assert client.get(job.replace(owner, other) + "/moments", headers=AUTH).status_code == 404
    assert len(client.get(search, params={"q": "clock"}, headers=AUTH).json()["items"]) == 1
    assert (
        client.get(search.replace(owner, other), params={"q": "clock"}, headers=AUTH).json()[
            "items"
        ]
        == []
    )

    reviewed = cards[1]["moment"] | {"title": "Reviewed setup"}
    correction = {"expected_revision": 1, "moment": reviewed}
    edit = client.patch(job + "/moments/m2", headers=AUTH, json=correction)
    assert edit.status_code == 200, edit.json()
    assert edit.json()["origin"] == "USER_CORRECTED"
    assert client.get(job + "/moments?revision=1", headers=AUTH).json() == cards
    assert client.patch(job + "/moments/m2", headers=AUTH, json=correction).status_code == 409

    change = {
        "expected_revision": 1,
        "changes": [{"segment_id": 1, "text": "study timer"}],
        "refresh_understanding_id": status["id"],
        "confirm_refresh_plan_usage": True,
    }
    edited = client.patch(transcript + "/transcript", headers=AUTH, json=change)
    assert edited.status_code == 200, edited.json()
    assert edited.json()["revision"] == 2
    refresh = edited.headers["Link"].split(">")[0][1:]
    assert client.get(job, headers=AUTH).json()["transcript_stale"] is True
    assert client.get(search, params={"q": "clock"}, headers=AUTH).json()["items"] == []
    model.invalid = invalid_refresh
    assert asyncio.run(worker.process_once())
    updated = client.get(refresh, headers=AUTH).json()
    refreshed = client.get(refresh + "/moments", headers=AUTH).json()
    if invalid_refresh:
        assert updated["status"] == "PARTIAL"
        assert updated["diagnostics"]["moment_validation"]["unrefreshed_keys"] == ["m1"]
        assert [card["moment"] for card in refreshed] == [reviewed]
        assert client.get(job + "/moments?revision=1", headers=AUTH).json() == cards
        return
    assert updated["status"] == "SUCCEEDED", updated
    assert updated["diagnostics"]["frame_cache_hit"] and updated["diagnostics"]["visual_cache_hit"]
    assert updated["diagnostics"]["refreshed_moments"] == 1 and len(updated["usage"]) == 1
    assert [stage for stage, _ in model.calls] == ["visual", "joint", "joint"]
    assert len(model.calls[-1][1]["refresh_windows"]) == 1
    assert refreshed[0]["dialogue_evidence"][0]["text"] == "study timer"
    assert refreshed[1]["moment"] == reviewed and refreshed[1]["origin"] == "USER_CORRECTED"
    assert (
        client.get(search, params={"q": "timer"}, headers=AUTH).json()["items"][0]["analysis_id"]
        == updated["id"]
    )


@pytest.mark.integration
def test_partial_and_invalid_output_keep_saved_frames_and_visuals(
    transcription_client,
    factory,
    tmp_path,
):
    client = transcription_client
    owner = brand(client, "partial")
    video = upload(client, owner, ffmpeg(tmp_path / "silent.mov"))
    base = f"/v1/brands/{owner}/media/{video}/understandings"
    offline = start(client, base, {})
    model = FixtureVision()
    worker = UnderstandingWorker(factory, get_settings(), analyzer=lambda *_: model)
    assert asyncio.run(worker.process_once())
    row = client.get(offline, headers=AUTH).json()
    assert row["status"] == "PARTIAL" and row["error"]["code"] == "VISION_INFERENCE_NOT_AUTHORIZED"
    assert row["audio_state"] == "NO_AUDIO" and row["frames"] and not row["usage"]
    assert not model.calls

    unavailable = start(client, base, CONSENT)
    assert asyncio.run(UnderstandingWorker(factory, get_settings()).process_once())
    failed = client.get(unavailable, headers=AUTH).json()
    assert failed["error"]["code"] == "VISION_PROVIDER_UNAVAILABLE"
    assert failed["status"] == "PARTIAL" and not failed["usage"]

    model.invalid = True
    invalid = start(client, base, CONSENT)
    assert asyncio.run(worker.process_once())
    row = client.get(invalid, headers=AUTH).json()
    assert row["error"]["code"] == "MOMENT_EVIDENCE_INVALID"
    assert row["status"] == "PARTIAL" and row["observations"]
    assert client.get(invalid + "/moments", headers=AUTH).json() == []


@pytest.mark.integration
def test_withheld_dialogue_explicitly_partial(transcription_client, factory, tmp_path):
    client = transcription_client
    owner, video, _ = prepare(client, factory, tmp_path)
    base = f"/v1/brands/{owner}/media/{video}/understandings"
    ref = start(client, base, CONSENT | {"allow_dialogue_transfer": False})
    model = FixtureVision()
    assert asyncio.run(
        UnderstandingWorker(factory, get_settings(), analyzer=lambda *_: model).process_once()
    )
    row = client.get(ref, headers=AUTH).json()
    assert row["status"] == "PARTIAL" and row["audio_state"] == "DIALOGUE_WITHHELD"
    assert model.calls[-1][1]["speech"] == []
    assert "exam clock" not in str(model.calls)


@pytest.mark.integration
def test_valid_cards_remain_searchable_and_bad_cards_have_diagnostics(
    transcription_client,
    factory,
    tmp_path,
):
    class MixedCards(FixtureVision):
        async def moments(self, payload, images):
            first, second = (await super().moments(payload, images)).model_dump()["moments"]
            return MomentCandidates(
                moments=[
                    second | {"key": "m3", "frame_ids": ["f999"]},
                    {"key": "m4", "title": "raw rejected copy"},
                    first
                    | {
                        "key": "m5",
                        "dialogue": [
                            {
                                "segment_id": 999,
                                "reaction_frame_id": first["frame_ids"][0],
                                "relation": "An invented quote",
                            }
                        ],
                    },
                    first
                    | {"title": "Grounded reaction", "dialogue": [], "audio_dependence": "HELPFUL"},
                ],
                reason=None,
            )

    client = transcription_client
    owner, video, _ = prepare(client, factory, tmp_path)
    base = f"/v1/brands/{owner}/media/{video}/understandings"
    ref = start(client, base, CONSENT)
    model = MixedCards()
    assert asyncio.run(
        UnderstandingWorker(factory, get_settings(), analyzer=lambda *_: model).process_once()
    )
    status = client.get(ref, headers=AUTH).json()
    validation = status["diagnostics"]["moment_validation"]
    assert (
        status["status"] == "PARTIAL"
        and status["error"] is None
        and status["audio_state"] == "DIALOGUE"
    )
    assert (
        validation["generated_count"],
        validation["accepted_count"],
        validation["rejected_count"],
    ) == (4, 1, 3)
    assert {item["key"]: item["code"] for item in validation["rejected"]} == {
        "m3": "MOMENT_EVIDENCE_INVALID",
        "m4": "MOMENT_SCHEMA_INVALID",
        "m5": "MOMENT_EVIDENCE_INVALID",
    }
    assert validation["normalized_audio"][0]["key"] == "m1"
    assert "raw rejected copy" not in str(status) and "An invented quote" not in str(status)
    cards = client.get(ref + "/moments", headers=AUTH).json()
    assert len(cards) == 1 and cards[0]["moment"]["audio_dependence"] == "UNKNOWN"
    assert cards[0]["dialogue_evidence"] == []
    search = f"/v1/brands/{owner}/media/moments/search"
    assert client.get(search, params={"q": "Grounded"}, headers=AUTH).json()["items"] == cards
