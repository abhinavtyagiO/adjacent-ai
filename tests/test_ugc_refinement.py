import asyncio
import json
import os
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.creative.engine.models import CreativePlanRevision, CreativeRun
from app.creative.engine.worker import RunWorker
from app.models import Profile
from app.ugc.cli import execute
from app.ugc.hooks import acceptable, completion_signal, observed_categories, retrieve
from app.ugc.matching import assess
from app.ugc.models import Observation
from app.video.worker import RenderWorker
from tests.test_creative_workflow import seed
from tests.test_silent_ugc import FILES, setup_library


@pytest.fixture
def studio(client, factory, tmp_path, monkeypatch):
    monkeypatch.setenv("API_ACCESS_TOKEN", "test-creative-token")
    monkeypatch.setenv("MEDIA_STORAGE_PATH", str(tmp_path / "media"))
    monkeypatch.setenv("UGC_HOOK_INFERENCE_ENABLED", "true")
    get_settings.cache_clear()
    config = get_settings()
    client.headers["Authorization"] = "Bearer test-creative-token"
    brand, _ = setup_library(factory, config, tmp_path)
    return brand, config


def reaction(client, base):
    return next(i for i in client.get(base).json() if i.get("name") == "Kai")


def saved(factory, res):
    assert res.status_code == 200, res.text
    with factory() as db:
        return db.scalar(
            select(CreativePlanRevision).filter_by(run_id=UUID(res.json()["id"]))
        ).payload


def test_shared_reaction(client, factory, studio):
    brand, config = studio
    stories = {
        "opal": (
            "app blocking",
            "Block distracting apps for study",
            "endless scrolling",
            "Focus",
            "relatability",
        ),
        "strength": (
            "workout progress",
            "Compare squat reps before planning the next workout",
            "forgetting weights",
            "Plan training",
            "curiosity",
        ),
        "budget": (
            "spending by category",
            "Open monthly coffee spending",
            "small purchases add up",
            "See totals",
            "humor",
        ),
        "travel": (
            "flight discovery",
            "Compare fares on adjacent dates",
            "inflexible travel plans",
            "Find flight options",
            "curiosity",
        ),
    }
    demo = None
    shared = None
    for name, (feature, activity, problem, benefit, angle) in stories.items():
        if name != "opal":
            brand, _ = seed(factory, name)
            with factory.begin() as db:
                db.get(Profile, brand).status = "CONFIRMED"
        base = f"/v1/brands/{brand}/ugc"
        clip = reaction(client, base)
        assert not clip["moment"].get("feature") and not clip["moment"].get("problem")
        assert len(clip["hooks"][""]) >= 3
        if shared:
            assert shared == (clip["asset_id"], clip["moment"])
            assert client.get(base + "/media/" + demo).status_code == 404
        shared = clip["asset_id"], clip["moment"]
        source = (
            FILES / "demo.mp4" if name == "opal" else Path("tests/fixtures/ugc") / (name + ".mp4")
        )
        res = client.post(
            base + "/demo",
            params=dict(
                feature=feature, activity=activity, problem=problem, benefit=benefit, owned=True
            ),
            content=source.read_bytes(),
        )
        assert res.status_code == 200, res.text
        demo = res.json()["id"]
        hooks = reaction(client, base)["hooks"][demo]
        hook = next(line for line, meta in hooks.items() if meta["category"] == angle)
        res = client.post(
            base,
            json=dict(
                key="story-" + name,
                choice=dict(selected=hook, presented=[hook]),
                revision=5,
                footage=shared[0],
                demo=demo,
                hook=hook,
                seconds=7,
                approved=True,
            ),
        )
        payload = saved(factory, res)
        with factory() as db:
            trace = db.scalar(
                select(Observation).where(
                    Observation.data["recommendation"].astext == res.json()["id"]
                )
            )
            assert trace.data["selected_origin"] == hooks[hook]
            assert trace.data["demo"] == demo and trace.data["final"] == hook
        assert payload["hook_generation"] == hooks[hook]
        assert payload["plan"]["hook"] == hook and payload["compatibility"]["score"]["payoff"] > 0
        if out := os.getenv("UGC_SHOWCASE"):
            assert RenderWorker(factory, config).process_once()
            run = "/v1/creative-runs/" + res.json()["id"] + "/workspace"
            links = client.get(run).json()["renders"][0]["playback"]
            video = client.get(links["download_url"])
            assert video.content[4:8] == b"ftyp"
            (Path(out) / (name + ".mp4")).write_bytes(video.content)
            (Path(out) / (name + ".json")).write_text(
                json.dumps(
                    dict(hooks=hooks, creator=shared, feature=feature, problem=problem, **payload),
                    ensure_ascii=False,
                    indent=2,
                )
            )


def test_optional_batch(client, studio, factory, monkeypatch):
    brand, config = studio
    base = f"/v1/brands/{brand}/ugc"
    clip = reaction(client, base)
    body = dict(revision=5, footage=clip["asset_id"], seconds=6)
    endpoint = base + "/hooks"
    assert client.post(endpoint, json=dict(body, key="noconsent")).status_code == 422
    monkeypatch.setattr("app.ugc.adapt.extraction_binding", lambda *a, **k: {})
    calls = []
    copy = "POV: Your thumb opens Instagram before the textbook."

    class Fake:
        name = "openai"
        settings = config

        async def request_structured(self, payload, schema, *args):
            calls.append(payload)
            if case == "failure":
                raise TimeoutError()
            if case == "invalid":
                return {"wrong": []}
            return {
                "hooks": [
                    dict(pattern_id="seed.discovery", text=copy),
                    dict(pattern_id="seed.humor", text="I stopped scrolling forever."),
                    dict(pattern_id="seed.curiosity", text="POV: This app triples focus."),
                    dict(pattern_id="unknown", text="Why scroll during class?"),
                ]
            }

    worker = RunWorker(factory, config, Fake())
    for case in ["success", "invalid", "failure", "budget", "disabled"]:
        if case == "disabled":
            monkeypatch.setenv("UGC_HOOK_INFERENCE_ENABLED", "false")
            get_settings.cache_clear()
        request = dict(body, key="try-" + case, allow_inference=True)
        res = client.post(endpoint, json=request)
        assert res.status_code == 200, res.text
        status = res.json()
        if case != "disabled":
            uid = status["id"]
            assert client.post(endpoint, json=request).json() == status
            if case == "budget":
                with factory.begin() as db:
                    run = db.get(CreativeRun, UUID(uid))
                    run.inputs = dict(run.inputs, token_budget=1)
            asyncio.run(worker.process_once())
            status = client.get(endpoint + "/" + uid).json()
        if case == "success":
            assert status["status"] == "ready", status
            assert calls[0]["creator"]["activity"] == "Checking a phone"
            assert calls[0]["context"]["brand"] == "Opal"
            assert status["hooks"] == [copy]
            for text, method in [
                (copy, "llm"),
                ("When a quick scroll turns into a study break.", "user"),
            ]:
                result = client.post(
                    base,
                    json=dict(body, key="keep-" + method, hook=text, approved=True, hook_run=uid),
                )
                payload = saved(factory, result)
                assert (
                    payload["hook_generation"]["method"] == method
                    and payload["plan"]["hook"] == text
                )
        else:
            # Recent drafts affect novelty even when inference is disabled.
            current = list(reaction(client, base)["hooks"][""])
            assert status["status"] == "fallback" and status["hooks"] == current
            assert set(current) == set(clip["hooks"][""])
    assert len(calls) == 3


def test_concepts_and_tone():
    def score(activity, expression="neutral", area="focus", demo=None, objective="Awareness"):
        return assess(
            dict(moment=dict(activity=activity, expression=expression), available=6000),
            demo,
            dict(areas=[area], audience="Students", vocabulary=[], objective=objective),
            0,
            6,
        )

    assert score("Distracted student")["total"] > score("Checking phone")["total"]
    assert (
        score("Checking phone", "surprised")["total"]
        > score("Checking phone", "exhausted")["total"]
    )
    assert "discovery" in score("Checking phone", "surprised")["cues"]
    assert "frustration" in score("Checking phone", "annoyed")["cues"]
    assert score("After exercise", "exhausted", "exercise")["score"]["action"] == 4
    assert (
        score("Checking phone", "annoyed", objective="Show frustration")["total"]
        > score("Checking phone", "surprised", objective="Show frustration")["total"]
    )
    assert not score("Lifting weights at gym")
    assert not score(
        "Checking phone", demo=dict(moment=dict(feature="Flight search"), available=4000)
    )
    assert not acceptable("I saved 90% with an app.", 6000, [])
    assert not acceptable(
        "Imagine finishing your entire chapter before opening Instagram.", 1500, []
    )


def test_completion():
    samples = [
        ("one", "post", dict(views=100000, completion_rate=1)),
        ("one", "post", dict(views=10, completion_rate=0)),
        ("bad", "x", dict(completion_rate=90)),
        ("empty", "y", {}),
    ]
    samples.extend(("many", i, dict(views=80, completion_rate=0.7)) for i in range(5))
    scores = completion_signal(samples)
    assert set(scores) == {"one", "many"}
    assert 0.5 > scores["many"] > scores["one"] == 0.0625
    assert completion_signal([]) == {}


def test_observation_context(client, factory, studio):
    brand, config = studio
    base = f"/v1/brands/{brand}/ugc"
    clip = reaction(client, base)
    selected = next(line for line, meta in clip["hooks"][""].items() if meta["category"] == "humor")
    res = client.post(
        base,
        json=dict(
            footage=clip["asset_id"],
            revision=5,
            key="observed",
            hook=selected,
            seconds=6,
            approved=True,
        ),
    )
    with factory.begin() as db:
        run = db.get(CreativeRun, UUID(res.json()["id"]))
        row = db.scalar(select(CreativePlanRevision).filter_by(run_id=run.id))
        common = dict(
            action="observe",
            plan_id=str(row.plan_id),
            revision=row.revision,
            source="fixture",
            at="2026-01-01T00:00:00Z",
            kind="observed",
            metrics=dict(completion_rate=0.8, views=100),
        )
        for i in range(4):
            execute(db, config, dict(common, published_id=str(i)))
        execute(
            db,
            config,
            dict(
                common,
                published_id="0",
                at="2026-01-02T00:00:00Z",
                metrics=dict(completion_rate=0.4, views=100),
            ),
        )
        execute(
            db,
            config,
            dict(
                common,
                published_id="other",
                kind="attributed",
                attribution_method="fixture",
                metrics=dict(completion_rate=0, views=100),
            ),
        )
        db.flush()
        context = dict(platform="Instagram", objective=row.payload["plan"]["objective"])
        workspace = run.inputs["workspace_id"]
        scores = observed_categories(db, brand, workspace, context)
        assert scores == {"humor": 0.16}
        assert retrieve(db, [], scores)[0]["category"] == "humor"
        assert not observed_categories(db, brand, "outside", context)
        for other in [dict(context, platform="TikTok"), dict(context, objective="Sales")]:
            assert not observed_categories(db, brand, workspace, other)


def test_download_is_separate_from_performance(client, factory, studio, monkeypatch):
    from fastapi import Response

    from app.video.models import VideoArtifact

    brand, _ = studio
    base = f"/v1/brands/{brand}/ugc"
    clip = reaction(client, base)
    hook = next(iter(clip["hooks"][""]))
    result = client.post(
        base,
        json=dict(
            footage=clip["asset_id"],
            revision=5,
            key="download",
            hook=hook,
            seconds=6,
            approved=True,
        ),
    )
    assert result.status_code == 200
    with factory.begin() as db:
        draft = db.scalar(
            select(Observation).where(Observation.data["kind"].astext == "draft_requested")
        )
        uid = UUID(draft.data["render"])
        db.add(
            VideoArtifact(id=uid, output_key="fixture", thumbnail_key="preview", metadata_json={})
        )
    monkeypatch.setattr("app.video.routes.object_response", lambda *args: Response(content=b"test"))
    url = f"/v1/renders/{uid}/video"
    assert client.get(url).status_code == 200
    with factory() as db:
        assert db.get(Observation, f"download.{uid}") is None
    for _ in range(2):
        assert client.get(url + "?download=true").status_code == 200
    with factory() as db:
        assert db.get(Observation, f"download.{uid}").data["kind"] == "download_requested"
