"""Official Instagram Professional (Graph API) adapter for images and Reels/video."""

import asyncio
import httpx

from app.adapters.base import PlatformAdapter, PublishPayload, PublishResult
from app.config import get_settings


class InstagramAdapter(PlatformAdapter):
    platform_name = "instagram"
    GRAPH_VERSION = "v21.0"

    def missing_credentials(self) -> list[str]:
        s = get_settings()
        missing: list[str] = []
        if not s.instagram_business_account_id:
            missing.append("INSTAGRAM_BUSINESS_ACCOUNT_ID")
        if not s.instagram_access_token:
            missing.append("INSTAGRAM_ACCESS_TOKEN")
        return missing

    async def _poll_container(
        self, client: httpx.AsyncClient, container_id: str, headers: dict[str, str], max_attempts: int = 12
    ) -> tuple[bool, str | None]:
        """Poll Meta container status_code until FINISHED or terminal error."""
        url = f"https://graph.facebook.com/{self.GRAPH_VERSION}/{container_id}"
        for _ in range(max_attempts):
            resp = await client.get(
                url,
                headers=headers,
                params={"fields": "status_code,status"},
            )
            body = (
                resp.json()
                if resp.headers.get("content-type", "").startswith("application/json")
                else {}
            )
            status_code = body.get("status_code")
            if status_code == "FINISHED" or status_code == "PUBLISHED":
                return True, None
            if status_code in {"ERROR", "EXPIRED"}:
                detail = body.get("status") or status_code
                return False, f"Instagram media container failed ({detail})."
            await asyncio.sleep(3)
        return False, "Instagram media container is still processing; please retry publishing shortly."

    async def publish(self, payload: PublishPayload) -> PublishResult:
        missing = self.missing_credentials()
        if missing:
            return PublishResult(
                success=False,
                error_message=f"Instagram publishing disabled: missing {', '.join(missing)} in backend/.env.",
            )

        media_kind = payload.resolved_media_type()
        if media_kind == "none":
            return PublishResult(
                success=False,
                error_message="Instagram requires an image or video post; text-only posts are not supported.",
            )

        public_url = payload.resolved_public_url()
        if not public_url or not public_url.startswith("https://"):
            return PublishResult(
                success=False,
                error_message=(
                    "Instagram Graph API requires an approved media item and a public HTTPS PUBLIC_BASE_URL "
                    "(Meta servers must be able to fetch the media URL)."
                ),
            )

        if media_kind == "image":
            if payload.aspect_ratio is not None and not (0.8 <= payload.aspect_ratio <= 1.91):
                return PublishResult(
                    success=False,
                    error_message="Instagram feed images must have an aspect ratio between 4:5 (0.8) and 1.91:1.",
                )
            if payload.media_mime and payload.media_mime != "image/jpeg":
                return PublishResult(
                    success=False,
                    error_message="Instagram Graph API requires JPEG format for image posts.",
                )
        elif media_kind == "video":
            if payload.duration_seconds is not None and (
                payload.duration_seconds < 3.0 or payload.duration_seconds > 900.0
            ):
                return PublishResult(
                    success=False,
                    error_message="Instagram Reels/video duration must be between 3 seconds and 15 minutes.",
                )

        settings = get_settings()
        headers = {"Authorization": f"Bearer {settings.instagram_access_token}"}
        ig_id = settings.instagram_business_account_id
        text = payload.combined_text()

        container_data: dict[str, str] = {"caption": text}
        if media_kind == "video":
            container_data["media_type"] = "REELS"
            container_data["video_url"] = public_url
            container_data["share_to_feed"] = "true"
        else:
            container_data["image_url"] = public_url

        try:
            async with httpx.AsyncClient(timeout=45.0) as client:
                create_url = f"https://graph.facebook.com/{self.GRAPH_VERSION}/{ig_id}/media"
                create_resp = await client.post(
                    create_url,
                    headers=headers,
                    data=container_data,
                )
                create_body = (
                    create_resp.json()
                    if create_resp.headers.get("content-type", "").startswith("application/json")
                    else {}
                )
                if create_resp.status_code >= 400 or not create_body.get("id"):
                    err_msg = create_body.get("error", {}).get("message") or f"HTTP {create_resp.status_code}"
                    return PublishResult(
                        success=False,
                        error_message=f"Instagram container creation failed: {err_msg}",
                    )

                creation_id = create_body["id"]

                if media_kind == "video":
                    ready, poll_err = await self._poll_container(client, creation_id, headers)
                    if not ready:
                        return PublishResult(success=False, error_message=poll_err)

                pub_url = f"https://graph.facebook.com/{self.GRAPH_VERSION}/{ig_id}/media_publish"
                pub_resp = await client.post(
                    pub_url,
                    headers=headers,
                    data={"creation_id": creation_id},
                )
                pub_body = (
                    pub_resp.json()
                    if pub_resp.headers.get("content-type", "").startswith("application/json")
                    else {}
                )
                if pub_resp.status_code >= 400 or not pub_body.get("id"):
                    err_msg = pub_body.get("error", {}).get("message") or f"HTTP {pub_resp.status_code}"
                    return PublishResult(
                        success=False,
                        error_message=f"Instagram publish failed: {err_msg}",
                    )

                ig_post_id = pub_body["id"]
                return PublishResult(
                    success=True,
                    external_post_id=ig_post_id,
                    external_post_url="https://www.instagram.com/",
                )
        except httpx.HTTPError as exc:
            return PublishResult(
                success=False,
                error_message=f"Network error contacting Instagram Graph API: {type(exc).__name__}",
            )
