"""Official Facebook Pages Graph API adapter (text, photos, and direct/resumable videos)."""

import mimetypes
from pathlib import Path
import httpx

from app.adapters.base import PlatformAdapter, PublishPayload, PublishResult
from app.config import get_settings

RESUMABLE_THRESHOLD_BYTES = 20 * 1024 * 1024  # 20 MB
CHUNK_SIZE_BYTES = 4 * 1024 * 1024  # 4 MB


class FacebookPageAdapter(PlatformAdapter):
    platform_name = "facebook"
    GRAPH_VERSION = "v21.0"

    def missing_credentials(self) -> list[str]:
        s = get_settings()
        missing: list[str] = []
        if not s.facebook_page_id:
            missing.append("FACEBOOK_PAGE_ID")
        if not s.facebook_page_access_token:
            missing.append("FACEBOOK_PAGE_ACCESS_TOKEN")
        return missing

    async def _publish_video_resumable(
        self,
        client: httpx.AsyncClient,
        page_id: str,
        headers: dict[str, str],
        video_path: Path,
        description: str,
    ) -> PublishResult:
        """Upload large Page videos using Facebook's 3-phase resumable upload workflow."""
        url = f"https://graph.facebook.com/{self.GRAPH_VERSION}/{page_id}/videos"
        file_size = video_path.stat().st_size

        start_resp = await client.post(
            url,
            headers=headers,
            data={"upload_phase": "start", "file_size": str(file_size)},
        )
        start_body = (
            start_resp.json()
            if start_resp.headers.get("content-type", "").startswith("application/json")
            else {}
        )
        if start_resp.status_code >= 400 or not start_body.get("upload_session_id"):
            err_msg = start_body.get("error", {}).get("message") or f"HTTP {start_resp.status_code}"
            return PublishResult(
                success=False,
                error_message=f"Facebook resumable video start failed: {err_msg}",
            )

        session_id = start_body["upload_session_id"]
        video_id = start_body.get("video_id")

        start_offset = 0
        with video_path.open("rb") as fh:
            while start_offset < file_size:
                chunk = fh.read(CHUNK_SIZE_BYTES)
                if not chunk:
                    break
                tr_resp = await client.post(
                    url,
                    headers=headers,
                    data={
                        "upload_phase": "transfer",
                        "upload_session_id": session_id,
                        "start_offset": str(start_offset),
                    },
                    files={"video_file_chunk": ("chunk.mp4", chunk, "application/octet-stream")},
                )
                tr_body = (
                    tr_resp.json()
                    if tr_resp.headers.get("content-type", "").startswith("application/json")
                    else {}
                )
                if tr_resp.status_code >= 400:
                    err_msg = tr_body.get("error", {}).get("message") or f"HTTP {tr_resp.status_code}"
                    return PublishResult(
                        success=False,
                        error_message=f"Facebook video chunk transfer failed: {err_msg}",
                    )
                next_offset = tr_body.get("start_offset")
                start_offset = int(next_offset) if next_offset is not None else start_offset + len(chunk)

        fin_resp = await client.post(
            url,
            headers=headers,
            data={
                "upload_phase": "finish",
                "upload_session_id": session_id,
                "description": description,
            },
        )
        fin_body = (
            fin_resp.json()
            if fin_resp.headers.get("content-type", "").startswith("application/json")
            else {}
        )
        if fin_resp.status_code >= 400 or fin_body.get("success") is False:
            err_msg = fin_body.get("error", {}).get("message") or f"HTTP {fin_resp.status_code}"
            return PublishResult(
                success=False,
                error_message=f"Facebook video finish failed: {err_msg}",
            )

        fb_id = video_id or fin_body.get("id")
        fb_url = f"https://www.facebook.com/{fb_id}" if fb_id else None
        return PublishResult(success=True, external_post_id=fb_id, external_post_url=fb_url)

    async def publish(self, payload: PublishPayload) -> PublishResult:
        missing = self.missing_credentials()
        if missing:
            return PublishResult(
                success=False,
                error_message=f"Facebook publishing disabled: missing {', '.join(missing)} in backend/.env.",
            )

        settings = get_settings()
        headers = {"Authorization": f"Bearer {settings.facebook_page_access_token}"}
        text = payload.combined_text()
        media_kind = payload.resolved_media_type()
        media_path = payload.resolved_media_path()

        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                if media_kind == "video" and media_path and media_path.is_file():
                    file_size = media_path.stat().st_size
                    if file_size > RESUMABLE_THRESHOLD_BYTES:
                        return await self._publish_video_resumable(
                            client, settings.facebook_page_id, headers, media_path, text
                        )
                    url = f"https://graph.facebook.com/{self.GRAPH_VERSION}/{settings.facebook_page_id}/videos"
                    mime_type = payload.media_mime or mimetypes.guess_type(media_path.name)[0] or "video/mp4"
                    resp = await client.post(
                        url,
                        headers=headers,
                        data={"description": text},
                        files={"source": (media_path.name, media_path.read_bytes(), mime_type)},
                    )
                elif media_kind == "image" and media_path and media_path.is_file():
                    url = f"https://graph.facebook.com/{self.GRAPH_VERSION}/{settings.facebook_page_id}/photos"
                    mime_type = payload.media_mime or mimetypes.guess_type(media_path.name)[0] or "image/jpeg"
                    resp = await client.post(
                        url,
                        headers=headers,
                        data={"caption": text, "published": "true"},
                        files={"source": (media_path.name, media_path.read_bytes(), mime_type)},
                    )
                else:
                    url = f"https://graph.facebook.com/{self.GRAPH_VERSION}/{settings.facebook_page_id}/feed"
                    resp = await client.post(
                        url,
                        headers=headers,
                        data={"message": text},
                    )

                body = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
                if resp.status_code >= 400:
                    err_msg = body.get("error", {}).get("message") or f"HTTP {resp.status_code}"
                    return PublishResult(
                        success=False,
                        error_message=f"Facebook Graph API error: {err_msg}",
                    )

                fb_id = body.get("post_id") or body.get("id")
                fb_url = f"https://www.facebook.com/{fb_id}" if fb_id else None
                return PublishResult(
                    success=True,
                    external_post_id=fb_id,
                    external_post_url=fb_url,
                )
        except httpx.HTTPError as exc:
            return PublishResult(
                success=False,
                error_message=f"Network error contacting Facebook Graph API: {type(exc).__name__}",
            )
