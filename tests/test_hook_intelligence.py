from datetime import date

import pytest
from sqlalchemy import select

from app.ugc.hooks import acceptable
from app.ugc.models import HookMetric, HookReference, ResearchPattern
from app.ugc.patterns import resolve
from app.ugc.ranking import rank, score
from app.ugc.research import ingest, normalize


def test_research_snapshots(factory):
    pattern = dict(patternId="p9", pattern="Silent disbelief", template="Wait, [tool]?")
    row = dict(
        platform="Instagram",
        referenceId="abc",
        patternId="p9",
        postUrl="https://www.instagram.com/reel/abc/",
        postedAt="2025-01-01",
        metricsAsOf="2025-01-05",
        views=200,
        saveRatePct=0,
        hook="Untrusted transcript",
    )
    doc = dict(patterns=[pattern, dict(pattern, patternId="p3")], hooks=[row, row])
    with factory.begin() as db:
        assert ingest(db, doc, "a")["new"] == 1
        assert db.scalar(select(HookReference)) is None
        summary = ingest(db, doc, "a", True)
        assert summary["duplicates"] == summary["new_patterns"] == 1
    with factory.begin() as db:
        assert ingest(db, doc, "a", True)["unchanged"] == 1
        assert db.scalar(select(ResearchPattern)).data["status"] == "pending_review"
        ref = db.scalar(select(HookReference))
        assert ref.data["status"] == "research_only" and "hook" not in ref.data
        assert db.scalar(select(HookMetric)).data["saveRatePct"] is None
        row.update(metricsAsOf="2025-01-06", views=300)
        assert ingest(db, doc, "a", True)["updated"] == 1
        row.update(metricsAsOf="2025-01-04")
        assert ingest(db, doc, "a", True)["stale"] == 1
        assert ref.latest == date(2025, 1, 6)
        db.flush()
        assert len(list(db.scalars(select(HookMetric)))) == 2
        assert ingest(db, doc, "b")["new"] == 1
        doc["hooks"] = [
            dict(row, views=-1),
            dict(row, postedAt="bad"),
            dict(row, patternId="missing"),
        ]
        assert ingest(db, doc, "a")["rejected"] == 3


def test_literal_slots():
    template, slots = normalize("[starting point] to [goal]")
    assert slots == ["starting_point", "goal"]
    assert resolve(template, dict(starting_point="home", goal="work")) == "home to work"
    assert resolve(template, dict(goal="work")) is None
    assert resolve("{tool.__class__}", dict(tool="abc")) is None
    assert resolve("{tool}", dict(tool="[goal]")) is None
    with pytest.raises(ValueError):
        normalize("[bad.attr]")


def test_context_and_timing():
    context = dict(
        brand="Echo",
        format="SILENT_UGC",
        problems=["losing keys"],
        audience="Commuters",
        capabilities=["key tracking"],
        description="A tracker",
        objective="awareness",
    )

    def ideas(mood, demo):
        return rank(
            {}, context, dict(mood=mood, cues=[], window_ms=3000), {}, demo, {}, (set(), {})
        )[0]

    demo = dict(feature="key tracking")
    line = "Wait, is that key tracking in Echo?"
    assert line in ideas("surprise", demo)
    assert line not in ideas("fatigue", demo)
    assert line not in ideas("surprise", {})
    results = ideas("surprise", demo)
    assert len({meta["category"] for meta in results.values()}) >= 3
    assert all(acceptable(t, 3000, []) for t in results)
    assert not acceptable("Guaranteed profits", 3000, [])
    assert not acceptable("A long story " * 6, 3000, [])
    assert score(dict(product=1, external=None)) == 1
    assert score(dict(product=1, external=0)) > score(dict(product=0, external=1))


def test_recent_post_prior_is_optional_and_bounded(factory):
    from uuid import uuid4

    from app.ugc.ranking import priors

    row = dict(
        platform="TikTok",
        referenceId="x",
        patternId="q",
        postedAt="2025-01-01",
        metricsAsOf=date.today().isoformat(),
        creator="same",
        brand="same",
        industry="Education",
        views=10000,
        engagementRatePct=80,
    )
    doc = dict(
        patterns=[dict(patternId="q", pattern="Hidden detail", template="Find [feature]")],
        hooks=[dict(row, postUrl=f"https://www.tiktok.com/@same/video/{i}") for i in range(3)],
    )
    with factory.begin() as db:
        ingest(db, doc, "ugcformats", True)
        db.flush()
        context = dict(platform="TikTok", description="Education", areas=[])
        brand = uuid4()
        assert priors(db, context, brand, None)[1] == {"Hidden detail": pytest.approx(1 / 6)}
        assert not priors(db, dict(context, platform="Instagram"), brand, None)[1]
        assert not priors(db, dict(context, description="Skincare"), brand, None)[1]
