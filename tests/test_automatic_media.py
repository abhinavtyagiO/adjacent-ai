"""Verify selection and search behavior without sending provider requests."""

from copy import deepcopy
from types import SimpleNamespace
from uuid import UUID

import pytest

from app.errors import DomainError
from app.video import automatic_media
from app.video.pixabay import LICENSE, parse_candidates


@pytest.fixture
def scene():
    return {
        "brand_id": UUID(int=20),
        "brief": {"duration_seconds": 10, "offering_key": None},
        "review": {"approved_brand_label": "Aspen"},
        "concept": {
            "on_screen_copy": {"text": "Confident coin call?"},
            "b_roll": ["Simple close-up of a phone and notebook; no visible app interface."],
            "story": {"opening": "A phone sits beside a notebook."},
            "asset_requirements": [
                {
                    "kind": "STOCK_BROLL",
                    "description": "License a neutral phone-and-notebook shot for a vertical edit.",
                }
            ],
        },
    }


def clip(number=1, tags="book, smartphone, notepad", duration=11, width=1080, height=1920):
    return parse_candidates(
        {
            "hits": [
                {
                    "id": number,
                    "pageURL": f"https://pixabay.com/videos/id-{number}/",
                    "user": "Fixture",
                    "tags": tags,
                    "duration": duration,
                    "videos": {
                        "medium": {
                            "url": f"https://cdn.pixabay.com/video/{number}.mp4",
                            "width": width,
                            "height": height,
                            "size": 2000,
                        }
                    },
                }
            ]
        },
        "VIDEO",
        4000,
    )[0]


def saved_clip(number, details, **changes):
    return SimpleNamespace(
        **{
            "id": UUID(int=number),
            "status": "READY",
            "source_type": "UPLOAD",
            "source_identity": "",
            "details": {"usage_permission": "CAMPAIGN_RENDER", **details},
            **changes,
        }
    )


def never(*_args, **_kwargs):
    pytest.fail("This path should not call the stock provider")


def report_to(log):
    return lambda stage, details: log.append((stage, deepcopy(details)))


def test_plan_is_deterministic_and_uses_approved_visual_context(scene):
    plan = automatic_media.plan_media(scene)
    assert plan.queries == ("phone notebook", "phone desk", "phone")
    assert plan.visual_terms == ("phone", "notebook") and plan.duration_seconds == 10
    assert "interface" in plan.excluded_terms
    assert all("aspen" not in query and "coin" not in query for query in plan.queries)
    assert automatic_media.plan_media(scene) == plan
    assert automatic_media.background_result(clip(), plan)["score"] is not None
    assert automatic_media.background_result(clip(tags="phone"), plan)["rejection_reasons"] == [
        "LOW_VISUAL_RELEVANCE"
    ]
    assert automatic_media.background_result(clip(tags="phone, desk, app interface"), plan)[
        "rejection_reasons"
    ] == ["EXCLUDED_VISUAL"]


def test_library_first_prefers_portrait_and_checks_permissions(monkeypatch, scene):
    landscape = saved_clip(1, clip(width=1920, height=1080))
    portrait = saved_clip(2, clip())
    unapproved = saved_clip(3, clip() | {"usage_permission": "REVOKED"})
    monkeypatch.setattr(
        automatic_media, "internal_candidates", lambda *_: [landscape, portrait, unapproved]
    )
    log = []
    selected = automatic_media.select_media(
        None,
        None,
        scene,
        automatic_media.plan_media(scene),
        report=report_to(log),
        provider=SimpleNamespace(search=never),
    )
    assert selected.background_asset_id == portrait.id
    assert log[-1][1]["selected_media"]["reused"] is True
    candidates = log[0][1]["media_searches"][0]["candidates"]
    assert [row["candidate_id"] for row in candidates] == list(
        map(
            str,
            (
                portrait.id,
                landscape.id,
                unapproved.id,
            ),
        )
    )
    assert candidates[-1]["rejection_reasons"] == ["PERMISSION_REQUIRED"]


def test_phone_and_notebook_requires_paper_context_for_notebook_computers(scene):
    plan = automatic_media.plan_media(scene)
    ambiguous = clip(tags="phone, notebook, ultrabook, macbook", duration=36)
    paper = clip(tags="phone, notebook, laptop, paper, pen", duration=11)
    desk = clip(tags="phone, desk, laptop, coffee, pen, book", duration=10)
    assert automatic_media.background_result(ambiguous, plan)["rejection_reasons"] == [
        "LOW_VISUAL_RELEVANCE"
    ]
    assert automatic_media.background_result(paper, plan)["matched_terms"] == ["phone", "notebook"]
    assert automatic_media.background_result(desk, plan)["score"] is not None
    longer = dict(desk, duration_seconds=36)
    assert (
        automatic_media.background_result(desk, plan)["score"]
        > (automatic_media.background_result(longer, plan)["score"])
    )


def test_stock_fallback_rejects_short_or_irrelevant_and_downloads_only_winner(monkeypatch, scene):
    monkeypatch.setattr(automatic_media, "internal_candidates", lambda *_: [])
    monkeypatch.setattr(automatic_media, "existing_stock", lambda *_: None)
    searches, acquired, log = [], [], []
    saved = saved_clip(20, clip(3, "smartphone, desk"), source_type="PIXABAY")
    monkeypatch.setattr(
        automatic_media,
        "VideoService",
        lambda *_: SimpleNamespace(asset=lambda *_: saved),
    )

    def search(_session, query, media_type):
        assert media_type == "VIDEO"
        searches.append(query)
        if query == "phone notebook":
            return "first", [clip(1, duration=9), clip(2, "underwater, jellyfish")], False
        return "second", [clip(3, "smartphone, desk"), clip(4, "smartphone, hiking")], True

    def acquire(_session, _settings, _brand, candidate, _provider):
        acquired.append(candidate["provider_asset_id"])
        return saved

    monkeypatch.setattr(automatic_media, "acquire_stock", acquire)
    selected = automatic_media.select_media(
        None,
        None,
        scene,
        automatic_media.plan_media(scene),
        report=report_to(log),
        provider=SimpleNamespace(search=search),
    )
    assert selected.background_asset_id == saved.id
    assert searches == ["phone notebook", "phone desk"] and acquired == ["3"]
    final = log[-1][1]
    first, second = final["media_searches"][1:]
    assert first["eligible_count"] == 0 and second["cache_hit"] is True
    assert first["candidates"][0]["rejection_reasons"] == ["INSUFFICIENT_DURATION"]
    assert first["candidates"][1]["rejection_reasons"] == ["LOW_VISUAL_RELEVANCE"]
    assert final["selected_media"]["source"] == "PIXABAY"
    assert final["selected_media"]["permission"] == "CAMPAIGN_RENDER"
    assert final["selected_media"]["license_url"] == LICENSE
    assert final["acquisition_seconds"] >= 0


def test_reselection_excludes_the_same_stock_identity(monkeypatch, scene):
    original = saved_clip(2, clip(1), source_type="PIXABAY", source_identity="VIDEO:1")
    monkeypatch.setattr(automatic_media, "internal_candidates", lambda *_: [original])
    session = SimpleNamespace(scalars=lambda _statement: [original])
    log = []
    with pytest.raises(DomainError) as failure:
        automatic_media.select_media(
            session,
            None,
            scene,
            automatic_media.plan_media(scene),
            excluded_asset_ids=[original.id],
            report=report_to(log),
            provider=SimpleNamespace(search=lambda *_: ("cached", [clip(1)], True), download=never),
        )
    assert failure.value.code == "NO_RELEVANT_MEDIA"
    searches = log[-1][1]["media_searches"]
    assert len(searches) == 4
    assert all(
        "ALREADY_USED" in search["candidates"][0]["rejection_reasons"] for search in searches
    )


def test_provider_failure_preserves_failed_search_and_does_not_retry(monkeypatch, scene):
    monkeypatch.setattr(automatic_media, "internal_candidates", lambda *_: [])
    log = []

    def search(_session, _query, _kind):
        raise DomainError("PIXABAY_RATE_LIMITED", "Wait before searching", 429)

    with pytest.raises(DomainError) as failure:
        automatic_media.select_media(
            None,
            None,
            scene,
            automatic_media.plan_media(scene),
            report=report_to(log),
            provider=SimpleNamespace(search=search, download=never),
        )
    assert failure.value.code == "PIXABAY_RATE_LIMITED"
    assert len(log[-1][1]["media_searches"]) == 2
    assert log[-1][1]["media_searches"][-1]["error_code"] == "PIXABAY_RATE_LIMITED"


def test_product_photo_must_be_an_authorized_upload_for_the_right_offering(monkeypatch, scene):
    scene["brief"]["offering_key"] = "gel-cleanser"
    scene["concept"]["asset_requirements"] = [
        {
            "kind": "PRODUCT_DEMO",
            "description": "Use an actual photo of the gel cleanser bottle.",
        }
    ]
    plan = automatic_media.plan_media(scene)
    assert plan.template == "PRODUCT_REVEAL" and plan.queries == ()
    wrong = saved_clip(1, clip(tags="other, face cream, bottle"))
    stock = saved_clip(2, clip(tags="gel cleanser, bottle"), source_type="PIXABAY")
    right = saved_clip(3, clip(tags="gel cleanser, bottle"))
    assets = [wrong, stock]
    monkeypatch.setattr(automatic_media, "internal_candidates", lambda *_: assets)
    provider = SimpleNamespace(search=never, download=never)
    with pytest.raises(DomainError) as failure:
        automatic_media.select_media(None, None, scene, plan, provider=provider)
    assert failure.value.code == "PRODUCT_MEDIA_REQUIRED"
    assert failure.value.details["required_asset"] == plan.product_need
    assets.append(right)
    result = automatic_media.select_media(None, None, scene, plan, provider=provider)
    assert result.product_asset_ids == (right.id,)
