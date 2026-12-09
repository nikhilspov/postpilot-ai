"""Base interfaces for platform publishing adapters."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path


@dataclass
class PublishPayload:
    """Normalized post content and platform-specific media passed to an adapter."""

    caption: str
    hashtags: list[str]
    media_type: str = "none"  # 'none' | 'image' | 'video'
    media_path: Path | None = None
    media_mime: str | None = None
    aspect_ratio: float | None = None
    duration_seconds: float | None = None
    public_media_url: str | None = None
    # Legacy aliases preserved for backward compatibility with earlier tests/callers
    image_path: Path | None = None
    public_image_url: str | None = None

    def resolved_media_path(self) -> Path | None:
        return self.media_path or self.image_path

    def resolved_public_url(self) -> str | None:
        return self.public_media_url or self.public_image_url

    def resolved_media_type(self) -> str:
        if self.media_type in {"image", "video"}:
            return self.media_type
        if self.image_path is not None or self.public_image_url is not None:
            return "image"
        return "none"

    def combined_text(self) -> str:
        """Combine caption and hashtags without duplicating tags already present."""
        base = self.caption.strip()
        missing_tags = [tag for tag in self.hashtags if tag.lower() not in base.lower()]
        if not missing_tags:
            return base
        return f"{base}\n\n{' '.join(missing_tags)}"


@dataclass
class PublishResult:
    """Explicit outcome returned by an adapter. Never fabricated."""

    success: bool
    external_post_id: str | None = None
    external_post_url: str | None = None
    error_message: str | None = None


class PlatformAdapter(ABC):
    """Contract implemented by every social platform integration."""

    platform_name: str

    @abstractmethod
    def missing_credentials(self) -> list[str]:
        """Return list of missing environment variable names."""

    def is_configured(self) -> bool:
        return len(self.missing_credentials()) == 0

    @abstractmethod
    async def publish(self, payload: PublishPayload) -> PublishResult:
        """Publish content using the platform's official API."""
