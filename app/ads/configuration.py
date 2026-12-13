"""Validate the combinations offered by the initial video ad wizard."""

from datetime import timedelta
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, HttpUrl, model_validator

from app.errors import DomainError
from app.models import now


class Objective(StrEnum):
    AWARENESS = "AWARENESS"
    ENGAGEMENT = "ENGAGEMENT"
    WEBSITE_TRAFFIC = "WEBSITE_TRAFFIC"


# One explicit optimization per objective. Validate each against the selected account.
OBJECTIVES = {
    Objective.AWARENESS: ("OUTCOME_AWARENESS", "REACH"),
    Objective.ENGAGEMENT: ("OUTCOME_ENGAGEMENT", "THRUPLAY"),
    Objective.WEBSITE_TRAFFIC: ("OUTCOME_TRAFFIC", "LINK_CLICKS"),
}
Placement = Literal["FACEBOOK_REELS", "INSTAGRAM_REELS"]
CallToAction = Literal["LEARN_MORE", "SHOP_NOW", "SIGN_UP"]


class AdConfiguration(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    render_id: UUID
    connection_id: UUID
    ad_account_id: str = Field(pattern=r"^act_[0-9]{1,40}$")
    page_id: str = Field(pattern=r"^[0-9]{1,40}$")
    instagram_id: str | None = Field(None, pattern=r"^[0-9]{1,40}$")
    objective: Objective
    countries: list[str] = Field(min_length=1, max_length=15)
    age_min: int = Field(18, ge=18, le=65, strict=True)
    age_max: int = Field(65, ge=18, le=65, strict=True)
    placements: list[Placement] = Field(min_length=1, max_length=2)
    budget_minor: int = Field(gt=0, le=2_000_000_000, strict=True)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    start_at: AwareDatetime
    end_at: AwareDatetime
    primary_text: str = Field(min_length=1, max_length=500)
    headline: str = Field("", max_length=100)
    cta: CallToAction | None = None
    destination: HttpUrl | None = None

    @model_validator(mode="after")
    def validate_combination(self):
        if any(
            len(c) != 2 or not c.isascii() or not c.isalpha() or not c.isupper()
            for c in self.countries
        ) or len(set(self.countries)) != len(self.countries):
            raise ValueError("Choose distinct uppercase country codes")
        if self.age_min > self.age_max:
            raise ValueError("Minimum age must be at or below maximum age")
        if len(set(self.placements)) != len(self.placements):
            raise ValueError("Choose distinct placements")
        if ("INSTAGRAM_REELS" in self.placements) != bool(self.instagram_id):
            raise ValueError("Choose an Instagram identity for Instagram Reels")
        if not timedelta(days=1) <= self.end_at - self.start_at <= timedelta(days=30):
            raise ValueError("Choose a duration of 1–30 days")
        if self.objective == Objective.WEBSITE_TRAFFIC:
            if not self.cta or not self.destination or self.destination.scheme != "https":
                raise ValueError("Website traffic requires a CTA and HTTPS destination")
            if self.destination.username or self.destination.password:
                raise ValueError("Website destinations cannot include credentials")
        elif self.destination or self.cta or self.headline:
            raise ValueError("Website copy and CTA require the website traffic objective")
        return self

    def require_future_start(self):
        if self.start_at <= now():
            raise DomainError("AD_START_PASSED", "Choose an ad start time in the future.", 422)

    def require_delivery_window(self, *, resume):
        if not resume:
            self.require_future_start()
        elif self.end_at <= now():
            raise DomainError("AD_FLIGHT_ENDED", "The approved ad flight has ended.", 422)

    def campaign_fields(self, name):
        return {
            "name": name,
            "objective": OBJECTIVES[self.objective][0],
            "buying_type": "AUCTION",
            "special_ad_categories": [],
            "is_adset_budget_sharing_enabled": False,
            "status": "PAUSED",
        }

    def adset_fields(self, name, campaign):
        targeting = {
            "geo_locations": {"countries": self.countries},
            "age_min": self.age_min,
            "age_max": self.age_max,
            "publisher_platforms": [],
            "targeting_automation": {"advantage_audience": 0},
        }
        if "FACEBOOK_REELS" in self.placements:
            targeting["publisher_platforms"].append("facebook")
            targeting["facebook_positions"] = ["facebook_reels"]
        if "INSTAGRAM_REELS" in self.placements:
            targeting["publisher_platforms"].append("instagram")
            targeting["instagram_positions"] = ["reels"]
        return {
            "name": name,
            "campaign_id": campaign,
            "status": "PAUSED",
            "optimization_goal": OBJECTIVES[self.objective][1],
            "billing_event": "IMPRESSIONS",
            "bid_strategy": "LOWEST_COST_WITHOUT_CAP",
            "lifetime_budget": self.budget_minor,
            "start_time": self.start_at.isoformat(),
            "end_time": self.end_at.isoformat(),
            "targeting": targeting,
        }

    def creative_fields(self, name, video, image_hash):
        video_data = {"video_id": video, "image_hash": image_hash, "message": self.primary_text}
        if self.destination:
            video_data["title"] = self.headline
            video_data["call_to_action"] = {
                "type": self.cta,
                "value": {"link": str(self.destination)},
            }
        story = {"page_id": self.page_id, "video_data": video_data}
        if self.instagram_id:
            story["instagram_user_id"] = self.instagram_id
        return {"name": name, "object_story_spec": story}
