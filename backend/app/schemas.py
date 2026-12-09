"""Pydantic request and response schemas with strict input validation."""

from typing import Literal
from pydantic import BaseModel, Field, field_validator

PlatformName = Literal["linkedin", "instagram", "facebook"]
MediaType = Literal["none", "image", "video"]
CropMode = Literal["auto", "fit", "manual"]
AspectPreset = Literal["auto", "1:1", "4:5", "1.91:1", "16:9"]
PostStatus = Literal[
    "draft",
    "awaiting_approval",
    "scheduled",
    "publishing",
    "published",
    "partially_published",
    "failed",
]
DraftStatus = Literal["draft", "awaiting_approval", "publishing", "published", "failed"]


class PlatformDraftUpdate(BaseModel):
    """Payload to edit a platform caption/hashtags before approval."""

    caption: str = Field(..., min_length=1, max_length=3000)
    hashtags: list[str] = Field(default_factory=list, max_length=30)

    @field_validator("caption")
    @classmethod
    def strip_caption(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Caption cannot be empty.")
        return cleaned

    @field_validator("hashtags")
    @classmethod
    def normalize_hashtags(cls, tags: list[str]) -> list[str]:
        normalized: list[str] = []
        for tag in tags:
            cleaned = tag.strip()
            if not cleaned:
                continue
            if not cleaned.startswith("#"):
                cleaned = f"#{cleaned.lstrip('#')}"
            normalized.append(cleaned[:60])
        return normalized


class ApprovalUpdate(BaseModel):
    """Explicit user approval toggle for a platform variant."""

    approved: bool


class PublishRequest(BaseModel):
    """Platforms selected for immediate publishing (must already be approved)."""

    platforms: list[PlatformName] = Field(..., min_length=1)


class ScheduleRequest(BaseModel):
    """Schedule a post for future publishing (UTC ISO-8601 timestamp)."""

    scheduled_at: str = Field(..., min_length=10, max_length=64)
    platforms: list[PlatformName] = Field(..., min_length=1)


class MediaReprocessRequest(BaseModel):
    """Re-optimize an existing post's image variants with updated crop/aspect settings."""

    crop_mode: CropMode = "auto"
    aspect_preset: AspectPreset = "auto"
    crop_focus_x: float = Field(default=0.5, ge=0.0, le=1.0)
    crop_focus_y: float = Field(default=0.5, ge=0.0, le=1.0)
