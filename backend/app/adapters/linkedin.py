"""Official LinkedIn versioned REST API adapter (Posts, Images, and Videos APIs)."""

import asyncio
import mimetypes
from urllib.parse import quote

import httpx

from app.adapters.base import PlatformAdapter, PublishPayload, PublishResult
from app.config import get_settings

MAX_LINKEDIN_IMAGE_BYTES = 5 * 1024 * 1024
MAX_LINKEDIN_VIDEO_BYTES = 200 * 1024 * 1024


class LinkedInAdapter(PlatformAdapter):
    platform_name = "linkedin"

    def missing_credentials(self) -> list[str]:
        s = get_settings()
        missing: list[str] = []
        if not s.linkedin_access_token:
            missing.append("LINKEDIN_ACCESS_TOKEN")
        if not s.linkedin_author_urn:
            missing.append("LINKEDIN_AUTHOR_URN")
        return missing

    def _rest_headers(self) -> dict[str, str]:
        s = get_settings()
        return {
            "Authorization": f"Bearer {s.linkedin_access_token}",
            "Linkedin-Version": s.linkedin_api_version,
            "X-Restli-Protocol-Version": "2.0.0",
            "Content-Type": "application/json",
        }

    async def _upload_image(self, client: httpx.AsyncClient, payload: PublishPayload) -> tuple[str | None, str | None]:
        """Initialize and upload an image via LinkedIn REST Images API. Returns (image_urn, error)."""
        s = get_settings()
        media_path = payload.resolved_media_path()
        if not media_path or not media_path.is_file():
            return None, "Optimized image file was not found on disk."

        raw_bytes = media_path.read_bytes()
        if len(raw_bytes) > MAX_LINKEDIN_IMAGE_BYTES:
            return None, "Image exceeds LinkedIn's 5 MB limit."

        mime_type = payload.media_mime or mimetypes.guess_type(media_path.name)[0] or "image/jpeg"
        if mime_type not in {"image/jpeg", "image/png"}:
            return None, f"LinkedIn Images API requires JPEG or PNG (got {mime_type})."

        init_resp = await client.post(
            "https://api.linkedin.com/rest/images?action=initializeUpload",
            headers=self._rest_headers(),
            json={"initializeUploadRequest": {"owner": s.linkedin_author_urn}},
        )
        if init_resp.status_code >= 400:
            return None, f"LinkedIn image upload init failed (HTTP {init_resp.status_code}). Check w_member_social scope."

        val = init_resp.json().get("value", {})
        upload_url = val.get("uploadUrl")
        image_urn = val.get("image")
        if not upload_url or not image_urn:
            return None, "LinkedIn Images API did not return an uploadUrl and image URN."

        up_resp = await client.put(
            upload_url,
            headers={
                "Authorization": f"Bearer {s.linkedin_access_token}",
                "Content-Type": mime_type,
            },
            content=raw_bytes,
        )
        if up_resp.status_code >= 400:
            return None, f"LinkedIn image binary upload failed (HTTP {up_resp.status_code})."

        return image_urn, None

    async def _upload_video(self, client: httpx.AsyncClient, payload: PublishPayload) -> tuple[str | None, str | None]:
        """Initialize, chunk-upload, finalize, and verify a video via LinkedIn REST Videos API."""
        s = get_settings()
        media_path = payload.resolved_media_path()
        if not media_path or not media_path.is_file():
            return None, "Video file was not found on disk."

        file_size = media_path.stat().st_size
        if file_size > MAX_LINKEDIN_VIDEO_BYTES:
            return None, "Video exceeds LinkedIn's 200 MB upload limit."
        if payload.duration_seconds is not None and (
            payload.duration_seconds < 3.0 or payload.duration_seconds > 600.0
        ):
            return None, "LinkedIn video duration must be between 3 seconds and 10 minutes."

        init_resp = await client.post(
            "https://api.linkedin.com/rest/videos?action=initializeUpload",
            headers=self._rest_headers(),
            json={
                "initializeUploadRequest": {
                    "owner": s.linkedin_author_urn,
                    "fileSizeBytes": file_size,
                    "uploadCaptions": False,
                    "uploadThumbnail": False,
                }
            },
        )
        if init_resp.status_code >= 400:
            return None, f"LinkedIn video upload init failed (HTTP {init_resp.status_code})."

        val = init_resp.json().get("value", {})
        video_urn = val.get("video")
        upload_token = val.get("uploadToken", "")
        instructions = val.get("uploadInstructions", [])
        if not video_urn or not instructions:
            return None, "LinkedIn Videos API did not return upload instructions."

        uploaded_etags: list[str] = []
        with media_path.open("rb") as fh:
            for part in instructions:
                upload_url = part.get("uploadUrl")
                first_byte = int(part.get("firstByte", 0))
                last_byte = int(part.get("lastByte", file_size - 1))
                length = max(0, last_byte - first_byte + 1)
                fh.seek(first_byte)
                chunk = fh.read(length)
                part_resp = await client.put(
                    upload_url,
                    headers={"Content-Type": "application/octet-stream"},
                    content=chunk,
                )
                if part_resp.status_code >= 400:
                    return None, f"LinkedIn video chunk upload failed (HTTP {part_resp.status_code})."
                etag = part_resp.headers.get("etag") or part_resp.headers.get("ETag")
                if etag:
                    uploaded_etags.append(etag.strip('"'))

        fin_resp = await client.post(
            "https://api.linkedin.com/rest/videos?action=finalizeUpload",
            headers=self._rest_headers(),
            json={
                "finalizeUploadRequest": {
                    "video": video_urn,
                    "uploadToken": upload_token,
                    "uploadedPartIds": uploaded_etags,
                }
            },
        )
        if fin_resp.status_code >= 400:
            return None, f"LinkedIn video finalizeUpload failed (HTTP {fin_resp.status_code})."

        # Brief status poll so LinkedIn finishes indexing the video before /rest/posts
        encoded_urn = quote(video_urn, safe="")
        for _ in range(6):
            status_resp = await client.get(
                f"https://api.linkedin.com/rest/videos/{encoded_urn}",
                headers=self._rest_headers(),
            )
            if status_resp.status_code == 200:
                state = status_resp.json().get("status")
                if state == "AVAILABLE":
                    return video_urn, None
                if state == "PROCESSING_FAILED":
                    return None, "LinkedIn video processing failed."
            await asyncio.sleep(2)

        return video_urn, None

    async def publish(self, payload: PublishPayload) -> PublishResult:
        missing = self.missing_credentials()
        if missing:
            return PublishResult(
                success=False,
                error_message=f"LinkedIn publishing disabled: missing {', '.join(missing)} in backend/.env.",
            )

        settings = get_settings()
        media_kind = payload.resolved_media_type()

        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                media_urn: str | None = None
                if media_kind == "image" and payload.resolved_media_path():
                    media_urn, err = await self._upload_image(client, payload)
                    if err:
                        return PublishResult(success=False, error_message=err)
                elif media_kind == "video" and payload.resolved_media_path():
                    media_urn, err = await self._upload_video(client, payload)
                    if err:
                        return PublishResult(success=False, error_message=err)

                post_body: dict = {
                    "author": settings.linkedin_author_urn,
                    "commentary": payload.combined_text(),
                    "visibility": "PUBLIC",
                    "distribution": {
                        "feedDistribution": "MAIN_FEED",
                        "targetEntities": [],
                        "thirdPartyDistributionChannels": [],
                    },
                    "lifecycleState": "PUBLISHED",
                    "isReshareDisabledByAuthor": False,
                }
                if media_urn:
                    post_body["content"] = {"media": {"id": media_urn}}

                post_resp = await client.post(
                    "https://api.linkedin.com/rest/posts",
                    headers=self._rest_headers(),
                    json=post_body,
                )
                if post_resp.status_code >= 400:
                    detail = (
                        post_resp.json().get("message")
                        if post_resp.headers.get("content-type", "").startswith("application/json")
                        else ""
                    )
                    return PublishResult(
                        success=False,
                        error_message=(
                            f"LinkedIn REST Posts API error (HTTP {post_resp.status_code}): "
                            f"{detail or 'Verify w_member_social permission, LINKEDIN_API_VERSION, and author URN.'}"
                        ),
                    )

                post_id = post_resp.headers.get("x-restli-id") or (
                    post_resp.json().get("id")
                    if post_resp.headers.get("content-type", "").startswith("application/json") and post_resp.text
                    else None
                )
                post_url = f"https://www.linkedin.com/feed/update/{post_id}/" if post_id else None
                return PublishResult(
                    success=True,
                    external_post_id=post_id,
                    external_post_url=post_url,
                )
        except httpx.HTTPError as exc:
            return PublishResult(
                success=False,
                error_message=f"Network error contacting LinkedIn API: {type(exc).__name__}",
            )
