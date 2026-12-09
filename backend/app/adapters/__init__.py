"""Platform adapter registry."""

from app.adapters.base import PlatformAdapter
from app.adapters.facebook import FacebookPageAdapter
from app.adapters.instagram import InstagramAdapter
from app.adapters.linkedin import LinkedInAdapter

ADAPTERS: dict[str, PlatformAdapter] = {
    "linkedin": LinkedInAdapter(),
    "facebook": FacebookPageAdapter(),
    "instagram": InstagramAdapter(),
}


def get_adapter(platform: str) -> PlatformAdapter:
    adapter = ADAPTERS.get(platform.lower())
    if not adapter:
        raise ValueError(f"No publishing adapter registered for '{platform}'.")
    return adapter
