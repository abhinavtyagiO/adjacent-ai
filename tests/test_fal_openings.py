import shutil
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.ugc import live
from app.ugc.fal import Fal, prompt
from app.ugc.models import Generation
from app.video.models import MediaAsset
from tests.test_silent_ugc import FILES, setup_library


def test_contract():
    c = get_settings()
    assert not live.enabled(c.model_copy(update={"fal_key": None}))
    assert not live.enabled(c.model_copy(update={"ugc_video_model": "unregistered"}))
    for url in (
        "http://fal.media/x",
        "https://fal.media.example/x",
        "https://fal.media@localhost/x",
    ):
        with pytest.raises(ValueError):
            Fal(c).download(url, None)
    assert "eyebrows rise" in Path("tests/fixtures/ugc/mia-prompt.txt").read_text()
    text = prompt(
        {"hair": "short"},
        {"camera": "tripod", "sequence": ["turn", "blink"], "feature": "private"},
        3,
        "9:16",
    )
    assert (
        "3-second" in text and "tripod" in text and "private" not in text and "bedroom" not in text
    )
    assert "selfie" not in text and "Remove all overlaid text" in text
    selfie = prompt({}, {"camera": "selfie"}, 3, "9:16", source_ms=3000)
    assert "phone selfie" in selfie and "original timing exactly" in selfie


@pytest.fixture
def setup(client, factory, tmp_path, monkeypatch):
    for k, v in dict(
        UGC_LIVE_GENERATION_ENABLED="true",
        FAL_KEY="offline-secret",
        UGC_GENERATION_SECONDS="6",
        UGC_WORKSPACE_MAX_CENTS="18",
        UGC_MAX_CENTS="18",
        UGC_OUTPUT_CENTS_PER_SECOND="2",
        UGC_INPUT_CENTS_PER_SECOND="1",
        API_ACCESS_TOKEN="test-creative-token",
        CREATIVE_WORKSPACE_ID=str(uuid4()),
        MEDIA_STORAGE_PATH=str(tmp_path / "media"),
    ).items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()
    c = get_settings()
    client.headers["Authorization"] = "Bearer test-creative-token"
    brand, _ = setup_library(factory, c, tmp_path)
    base = f"/v1/brands/{brand}/ugc"
    assert not client.get(base + "/openings").json()["references"]
    with factory.begin() as db:
        for a in db.scalars(
            select(MediaAsset).where(MediaAsset.purpose.in_(["UGC_PORTRAIT", "UGC_REFERENCE"]))
        ):
            a.permissions = dict(a.permissions, transfer_frames=True)
            a.details = dict(
                a.details,
                ugc=dict(a.details["ugc"], fal_authorized=True, replacement_authorized=True),
            )
    response = client.get(base + "/openings")
    assert "offline-secret" not in response.text
    ref = response.json()["references"][0]["id"]
    assert client.get(base + "/media/" + ref).headers["content-type"] == "video/mp4"
    return base, c, dict(creator="Kai", reference=ref, seconds=3)


@pytest.mark.parametrize("lost", [True, False])
def test_paid_boundary(client, factory, setup, monkeypatch, lost):
    base, c, body = setup
    calls = []

    def call(self, method, path, payload=None):
        if method == "POST":
            calls.append(payload)
            assert set(payload) == {
                "reference_image_urls",
                "reference_video_urls",
                "duration",
                "resolution",
                "audio",
                "aspect_ratio",
                "prompt",
            }
            if lost:
                raise TimeoutError
            return {"request_id": "receipt"}
        assert "/requests/receipt" in path
        return {"status": "COMPLETED", "video": {"url": "https://fal.media/sample.mp4"}}

    monkeypatch.setattr(Fal, "call", call)
    monkeypatch.setattr(
        Fal, "download", lambda self, url, path: shutil.copyfile(FILES / "creator.mp4", path)
    )

    def post(data):
        return client.post(base + "/openings", json=data)

    quote = post(body).json()
    assert quote["cents"] == 18
    confirmed = dict(body, confirm=quote["quote"])
    assert post(dict(body, confirm="wrong")).status_code == 422
    result = post(confirmed)
    assert result.status_code == 200, result.text
    key = result.json()["key"]
    assert post(confirmed).json()["key"] == key
    other = dict(body, creator="Alex")
    assert post(dict(other, confirm=post(other).json()["quote"])).status_code == 422

    def step(state):
        with factory.begin() as db:
            row = db.get(Generation, key)
            row.data = dict(row.data, due=0)
        live.tick(factory, c)
        with factory() as db:
            row = db.get(Generation, key)
            assert row.status == state, row.data.get("failure")
            assert "offline-secret" not in str(row.data) and "base64" not in str(row.data)

    if lost:
        step("UNKNOWN")
        step("UNKNOWN")
        with factory.begin() as db:
            live.operator(db, c, dict(action="reconcile", key=key, ticket="receipt"))
    else:
        step("IN_QUEUE")
    assert len(calls) == 1
    step("DOWNLOADING")
    # Existing illustration is 360p/15 fps. Mock only the provider probe for the acceptance gate.
    original = live.MediaProcessor

    class Probe(original):
        def describe(self, raw, size):
            return dict(original.describe(raw, size), width=720, height=1280, frame_rate=30)

    monkeypatch.setattr(live, "MediaProcessor", Probe)
    step("REVIEW")
    item = client.get(base + "/openings").json()["history"][0]
    assert client.get(base + "/media/" + item["asset"]).status_code == 200
    assert not any(i["asset_id"] == item["asset"] for i in client.get(base).json())
    assert client.post(base + "/decision", json=dict(action="accept", key=key)).status_code == 200
    assert any(i["asset_id"] == item["asset"] for i in client.get(base).json())
    assert post(confirmed).json()["key"] == key
    assert len(calls) == 1


def test_reservation_race_and_timeout(setup, factory):
    from concurrent.futures import ThreadPoolExecutor
    from uuid import UUID

    base, c, body = setup
    brand = UUID(base.split("/")[3])

    def compete(name):
        with factory.begin() as db:
            req, cost = live.direction(db, c, name, UUID(body["reference"]), 3)
            try:
                return live.reserve(
                    db, c, brand, req, cost, live.quote_for(db, c, brand, req, cost)
                ).key
            except ValueError as exc:
                assert "budget" in str(exc)
                return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = list(filter(None, pool.map(compete, ["Kai", "Alex"])))
    assert len(winners) == 1
    with factory.begin() as db:
        live.update(db.get(Generation, winners[0]), "IN_PROGRESS", started=1)
    live.tick(factory, c, object())
    with factory.begin() as db:
        row = db.get(Generation, winners[0])
        assert row.status == "TIMEOUT" and row.data["reserved_cents"] == 18
        live.operator(
            db, c, dict(action="settle", key=row.key, actual_cents=12, evidence="fixture")
        )
        assert row.data["actual_cents"] == 12 and not row.data["reserved_cents"]


def test_timeline(client, setup, factory):
    from tests.test_ugc_refinement import saved

    base, c, body = setup
    assert client.post(base + "/openings", json=dict(body, seconds=46)).status_code == 422
    assert client.post(base + "/openings", json=dict(body, force=True)).status_code == 422
    clip = client.get(base).json()[0]
    demo = client.post(
        base + "/demo",
        params=dict(
            feature="app blocking",
            activity="Block distractions",
            problem="scrolling",
            benefit="Focus",
            owned=True,
        ),
        content=(FILES / "demo.mp4").read_bytes(),
    ).json()["id"]
    for opening in [3, 4]:
        draft = dict(
            key=f"cut{opening}",
            revision=5,
            footage=clip["asset_id"],
            demo=demo,
            seconds=8,
            opening=opening,
            demo_offset=500,
            clip_offset=300,
            approved=True,
            hook="Why scroll during study time?",
            supporting="Set a focus block",
        )
        plan = saved(factory, client.post(base, json=draft))["plan"]
        assert plan["beats"][1]["output"] == {"start_ms": opening * 1000, "end_ms": 8000}
        assert plan["slots"][1]["source"]["start_ms"] == 500
        assert plan["slots"][0]["source"]["start_ms"] == 300
    assert client.post(base, json=dict(draft, key="overflow", demo_offset=4000)).status_code == 422
    assert not client.get(base + "/openings").json()["history"]


def test_private_editor(client, setup, factory):
    from tests.test_ugc_refinement import saved

    base, _, _ = setup
    clip = client.get(base).json()[0]
    draft = dict(
        key="full-window",
        revision=5,
        footage=clip["asset_id"],
        seconds=3,
        approved=True,
        hook="Why does homework suddenly make every notification interesting?",
        caption_y=0.88,
        style=dict(x=0.32, scale=0.7, theme="black", size=54, align="left"),
    )
    payload = saved(factory, client.post(base, json=draft))
    assert payload["plan"]["beats"][0]["caption_time"]["end_ms"] == 3000
    assert payload["caption_y"] == 0.88 and payload["style"] == draft["style"]
    demo = client.post(
        base + "/demo",
        params=dict(feature="demo", activity="demo", problem="demo", benefit="demo", owned=True),
        content=(FILES / "demo.mp4").read_bytes(),
    ).json()["id"]
    draft.update(key="manual-pair", demo=demo, seconds=7, opening=3)
    assert client.post(base, json=draft).status_code == 422
    draft.update(manual_demo=True)
    payload = saved(factory, client.post(base, json=draft))
    assert payload["compatibility"]["manual"]
    assert payload["plan"]["slots"][1]["output"]["start_ms"] == 3000
    for invalid in [
        dict(variations=2),
        dict(commercial=True),
        dict(caption_y=1),
        dict(demo_offset=9000),
    ]:
        assert client.post(base, json=dict(draft, key="invalid-pair", **invalid)).status_code == 422
    assert not client.get(base + "/openings").json()["history"]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="Requires FFmpeg")
def test_reference_preview_starts_at_selected_moment(tmp_path):
    import subprocess
    from types import SimpleNamespace

    from app.ugc.evidence import stage_preview
    from app.video.process import MediaProcessor

    # A white performance between black lead-in and tail footage.
    source = tmp_path / "source.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=black:s=90x160:r=10:d=4,drawbox=color=white:t=fill:enable='gte(t,1)*lt(t,3)'",
            str(source),
        ],
        check=True,
    )
    intake = SimpleNamespace(
        processor=MediaProcessor(30), storage=SimpleNamespace(stage=lambda key, path: path)
    )
    preview = stage_preview(intake, source, tmp_path, SimpleNamespace(start_ms=1000), 3000, "ref")
    frames = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(preview),
            "-vf",
            "scale=1:1",
            "-pix_fmt",
            "gray",
            "-f",
            "rawvideo",
            "-",
        ]
    )
    assert len(frames) == 20
    assert min(frames) > 240
