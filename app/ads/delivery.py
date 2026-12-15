"""Check the prepared Meta objects before the separately approved delivery write."""

import hashlib
import json
from datetime import datetime, timedelta

from app.errors import DomainError

APPROVAL_TTL = timedelta(minutes=5)


def approval_hash(row):
    payload = {"configuration": row.configuration, "release": row.release, "remote": row.remote}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def isolated_tree(meta, grant, remote):
    for parent, edge, expected in (
        (remote["campaign"], "adsets", remote["adset"]),
        (remote["adset"], "ads", remote["ad"]),
    ):
        children = meta.edge(f"{parent}/{edge}", grant, "id")
        if [child.get("id") for child in children] != [expected]:
            return False
    return True


def changed():
    return DomainError("AD_DELIVERY_CHANGED", "Review the exact configuration again in Meta.", 409)


def subset(actual, expected):
    """Require the authorized fields, tolerating only additional keys from Meta."""
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            subset(actual.get(key), value) for key, value in expected.items()
        )
    if isinstance(expected, list):
        return isinstance(actual, list) and sorted(actual) == sorted(expected)
    return (
        str(actual).lower() == str(expected).lower()
        if isinstance(expected, bool)
        else (actual == expected or type(expected) is int and actual == str(expected))
    )


def same_time(value, expected):
    try:
        return datetime.fromisoformat(value) == expected
    except (TypeError, ValueError):
        return False


def verify_delivery(meta, grant, ad, remote):
    token = grant["token"]
    campaign = meta.read(
        remote["campaign"],
        token,
        fields="id,account_id,objective,configured_status,lifetime_budget,daily_budget,"
        "special_ad_categories,is_adset_budget_sharing_enabled,buying_type",
    )
    adset = meta.read(
        remote["adset"],
        token,
        fields="id,account_id,campaign_id,configured_status,lifetime_budget,daily_budget,start_time,end_time,"
        "targeting,optimization_goal,billing_event,bid_strategy",
    )
    ad_record = meta.read(
        remote["ad"],
        token,
        fields="id,account_id,adset_id,configured_status,creative{id}",
    )
    creative = meta.read(
        remote["creative"], token, fields="id,account_id,object_story_spec,asset_feed_spec"
    )
    account_id = ad.ad_account_id.removeprefix("act_")
    expected_campaign = ad.campaign_fields("")
    expected_set = ad.adset_fields("", remote["campaign"])
    expected_story = ad.creative_fields("", remote["video"], remote["image"])["object_story_spec"]
    expected_target = expected_set["targeting"]
    target = adset.get("targeting")
    # Exact targeting avoids accepting extra interests, audiences or other placement overrides.
    if target != expected_target:
        raise changed()
    if not subset(
        campaign,
        {
            "id": remote["campaign"],
            "account_id": account_id,
            "objective": expected_campaign["objective"],
            "configured_status": "PAUSED",
            "special_ad_categories": [],
            "buying_type": "AUCTION",
            "is_adset_budget_sharing_enabled": False,
        },
    ) or any(
        campaign.get(key) not in (None, 0, "0") for key in ("lifetime_budget", "daily_budget")
    ):
        raise changed()
    if not subset(
        adset,
        {
            "id": remote["adset"],
            "account_id": account_id,
            **{
                k: expected_set[k]
                for k in (
                    "campaign_id",
                    "lifetime_budget",
                    "optimization_goal",
                    "billing_event",
                    "bid_strategy",
                )
            },
        },
    ) or adset.get("daily_budget") not in (None, 0, "0"):
        raise changed()
    if not same_time(adset.get("start_time"), ad.start_at) or not same_time(
        adset.get("end_time"), ad.end_at
    ):
        raise changed()
    if not subset(
        ad_record,
        {
            "id": remote["ad"],
            "account_id": account_id,
            "adset_id": remote["adset"],
            "creative": {"id": remote["creative"]},
        },
    ) or not subset(
        creative,
        {"id": remote["creative"], "account_id": account_id, "object_story_spec": expected_story},
    ):
        raise changed()
    story = creative["object_story_spec"]
    if (
        story.get("instagram_user_id") != ad.instagram_id
        or creative.get("asset_feed_spec")
        or any(story.get(key) for key in ("link_data", "photo_data", "text_data", "template_data"))
    ):
        raise changed()
    video = story["video_data"]
    if video.get("call_to_action") != expected_story["video_data"].get("call_to_action"):
        raise changed()
    if not isolated_tree(meta, grant, remote):
        raise changed()
    return adset.get("configured_status"), ad_record.get("configured_status")
