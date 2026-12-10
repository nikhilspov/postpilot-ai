"""Official LinkedIn versioned REST API adapter (Posts, Images, and Videos APIs)."""

import asyncio
import json
import mimetypes
from typing import Any
from urllib.parse import quote, urlparse

import httpx

from app.adapters.base import PlatformAdapter, PublishPayload, PublishResult
from app.config import get_settings
from app.services.linkedin_oauth import get_active_linkedin_credentials

MAX_LINKEDIN_IMAGE_BYTES = 5 * 1024 * 1024
MAX_LINKEDIN_VIDEO_BYTES = 200 * 1024 * 1024


class LinkedInAdapter(PlatformAdapter):
    platform_name = "linkedin"

    def missing_credentials(self) -> list[str]:
        token, author_urn, source = get_active_linkedin_credentials()
        if token and author_urn and source in {"oauth", "env"}:
            return []
        if source == "expired_oauth":
            return ["LINKEDIN_OAUTH_RECONNECT_REQUIRED"]
        if source == "missing_scope":
            return ["w_member_social"]
        if source == "decrypt_error":
            return ["TOKEN_ENCRYPTION_KEY"]
        return ["LINKEDIN_ACCESS_TOKEN", "LINKEDIN_AUTHOR_URN"]

    def _credential_error_message(self, source: str) -> str:
        if source == "expired_oauth":
            return "LinkedIn OAuth access token has expired or is invalid. Please reconnect LinkedIn."
        if source == "missing_scope":
            return "LinkedIn account is missing the required 'w_member_social' publishing scope. Please reconnect LinkedIn."
        if source == "decrypt_error":
            return "Unable to decrypt stored LinkedIn OAuth token. Check TOKEN_ENCRYPTION_KEY or reconnect LinkedIn."
        return (
            "LinkedIn publishing disabled: connect LinkedIn via OAuth or configure "
            "LINKEDIN_ACCESS_TOKEN and LINKEDIN_AUTHOR_URN in backend/.env."
        )

    def _rest_headers(self, access_token: str) -> dict[str, str]:
        s = get_settings()
        return {
            "Authorization": f"Bearer {access_token}",
            "Linkedin-Version": s.linkedin_api_version,
            "X-Restli-Protocol-Version": "2.0.0",
            "Content-Type": "application/json",
        }

    @staticmethod
    def _is_valid_https_url(url: Any) -> bool:
        if not isinstance(url, str) or not url.strip():
            return False
        parsed = urlparse(url.strip())
        return parsed.scheme.lower() == "https" and bool(parsed.netloc)

    @staticmethod
    def _safe_json_dict(resp: httpx.Response) -> dict[str, Any] | None:
        try:
            data = resp.json()
        except (ValueError, TypeError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None

    @staticmethod
    def _http_error_message(step_name: str, status_code: int, detail: str | None = None) -> str:
        if status_code == 401:
            return f"LinkedIn rejected the access token (HTTP 401) during {step_name}. Please reconnect LinkedIn."
        if status_code == 403:
            return (
                f"LinkedIn denied permission (HTTP 403) during {step_name}. "
                "Verify the 'w_member_social' scope and account permissions."
            )
        if status_code >= 500:
            return f"LinkedIn API server error (HTTP {status_code}) during {step_name}. Please try again."
        suffix = f": {detail}" if detail else ""
        return f"LinkedIn {step_name} failed (HTTP {status_code}){suffix}."

    async def _upload_image(
        self,
        client: httpx.AsyncClient,
        payload: PublishPayload,
        access_token: str,
        author_urn: str,
    ) -> tuple[str | None, str | None]:
        """Initialize and upload an image via LinkedIn REST Images API. Returns (image_urn, error)."""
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
            headers=self._rest_headers(access_token),
            json={"initializeUploadRequest": {"owner": author_urn}},
        )
        if init_resp.status_code >= 400:
            return None, self._http_error_message("image upload initialization", init_resp.status_code)

        init_data = self._safe_json_dict(init_resp)
        val = init_data.get("value") if init_data else None
        if not isinstance(val, dict):
            return None, "LinkedIn Images API returned a malformed JSON response."

        upload_url = val.get("uploadUrl")
        image_urn = val.get("image")
        if not isinstance(image_urn, str) or not image_urn.strip() or not upload_url:
            return None, "LinkedIn Images API did not return an uploadUrl and image URN."
        if not self._is_valid_https_url(upload_url):
            return None, "LinkedIn Images API returned an invalid or non-HTTPS upload URL."

        # Pre-signed upload URLs must not receive the user's OAuth Bearer token.
        up_resp = await client.put(
            upload_url.strip(),
            headers={"Content-Type": mime_type},
            content=raw_bytes,
        )
        if up_resp.status_code >= 400:
            return None, self._http_error_message("image binary upload", up_resp.status_code)

        return image_urn, None

    async def _upload_video(
        self,
        client: httpx.AsyncClient,
        payload: PublishPayload,
        access_token: str,
        author_urn: str,
    ) -> tuple[str | None, str | None]:
        """Initialize, chunk-upload, finalize, and verify a video via LinkedIn REST Videos API."""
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
            headers=self._rest_headers(access_token),
            json={
                "initializeUploadRequest": {
                    "owner": author_urn,
                    "fileSizeBytes": file_size,
                    "uploadCaptions": False,
                    "uploadThumbnail": False,
                }
            },
        )
        if init_resp.status_code >= 400:
            return None, self._http_error_message("video upload initialization", init_resp.status_code)

        init_data = self._safe_json_dict(init_resp)
        val = init_data.get("value") if init_data else None
        if not isinstance(val, dict):
            return None, "LinkedIn Videos API returned a malformed JSON response."

        video_urn = val.get("video")
        upload_token = val.get("uploadToken", "")
        instructions = val.get("uploadInstructions")
        if (
            not isinstance(video_urn, str)
            or not video_urn.strip()
            or not isinstance(instructions, list)
            or not instructions
            or not all(isinstance(part, dict) for part in instructions)
        ):
            return None, "LinkedIn Videos API did not return valid upload instructions."

        uploaded_etags: list[str] = []
        with media_path.open("rb") as fh:
            for part in instructions:
                upload_url = part.get("uploadUrl")
                if not self._is_valid_https_url(upload_url):
                    return None, "LinkedIn Videos API returned an invalid or non-HTTPS upload URL."
                try:
                    first_byte = int(part.get("firstByte", 0))
                    last_byte = int(part.get("lastByte", file_size - 1))
                except (ValueError, TypeError):
                    return None, "LinkedIn Videos API returned invalid byte-range instructions."

                length = max(0, last_byte - first_byte + 1)
                fh.seek(first_byte)
                chunk = fh.read(length)
                # Pre-signed chunk upload URLs must not receive the user's OAuth Bearer token.
                part_resp = await client.put(
                    upload_url.strip(),
                    headers={"Content-Type": "application/octet-stream"},
                    content=chunk,
                )
                if part_resp.status_code >= 400:
                    return None, self._http_error_message("video chunk upload", part_resp.status_code)
                etag = part_resp.headers.get("etag") or part_resp.headers.get("ETag")
                if etag:
                    uploaded_etags.append(etag.strip('"'))

        fin_resp = await client.post(
            "https://api.linkedin.com/rest/videos?action=finalizeUpload",
            headers=self._rest_headers(access_token),
            json={
                "finalizeUploadRequest": {
                    "video": video_urn,
                    "uploadToken": upload_token,
                    "uploadedPartIds": uploaded_etags,
                }
            },
        )
        if fin_resp.status_code >= 400:
            return None, self._http_error_message("video finalization", fin_resp.status_code)

        # Poll video status and confirm readiness before creating /rest/posts.
        encoded_urn = quote(video_urn, safe="")
        for _ in range(6):
            status_resp = await client.get(
                f"https://api.linkedin.com/rest/videos/{encoded_urn}",
                headers=self._rest_headers(access_token),
            )
            if status_resp.status_code >= 400:
                return None, self._http_error_message("video status check", status_resp.status_code)
            if status_resp.status_code == 200:
                status_data = self._safe_json_dict(status_resp)
                if status_data is None:
                    return None, "LinkedIn video status endpoint returned a malformed JSON response."
                state = status_data.get("status")
                if state == "AVAILABLE":
                    return video_urn, None
                if state in {"PROCESSING_FAILED", "FAILED", "CANCELLED"}:
                    return None, "LinkedIn video processing failed."
            await asyncio.sleep(2)

        return None, "LinkedIn video processing did not finish in time; video readiness could not be confirmed."

    async def publish(self, payload: PublishPayload) -> PublishResult:
        access_token, author_urn, source = get_active_linkedin_credentials()
        if not access_token or not author_urn or source not in {"oauth", "env"}:
            return PublishResult(
                success=False,
                error_message=self._credential_error_message(source),
            )

        media_kind = payload.resolved_media_type()

        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                media_urn: str | None = None
                if media_kind == "image" and payload.resolved_media_path():
                    media_urn, err = await self._upload_image(
                        client, payload, access_token, author_urn
                    )
                    if err:
                        return PublishResult(success=False, error_message=err)
                elif media_kind == "video" and payload.resolved_media_path():
                    media_urn, err = await self._upload_video(
                        client, payload, access_token, author_urn
                    )
                    if err:
                        return PublishResult(success=False, error_message=err)

                post_body: dict = {
                    "author": author_urn,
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
                    headers=self._rest_headers(access_token),
                    json=post_body,
                )
                if post_resp.status_code >= 400:
                    detail = ""
                    if post_resp.status_code not in (401, 403) and post_resp.status_code < 500:
                        if post_resp.headers.get("content-type", "").startswith("application/json"):
                            err_data = self._safe_json_dict(post_resp)
                            raw_msg = err_data.get("message") if err_data else None
                            if isinstance(raw_msg, str) and raw_msg.strip():
                                detail = raw_msg.strip()[:200]
                        if not detail:
                            detail = "Verify w_member_social permission, LINKEDIN_API_VERSION, and author URN"
                    return PublishResult(
                        success=False,
                        error_message=self._http_error_message(
                            "post publishing", post_resp.status_code, detail
                        ),
                    )

                post_id = post_resp.headers.get("x-restli-id")
                if post_resp.text and post_resp.headers.get("content-type", "").startswith("application/json"):
                    body_data = self._safe_json_dict(post_resp)
                    if body_data is None:
                        return PublishResult(
                            success=False,
                            error_message="LinkedIn Posts API returned a malformed JSON response.",
                        )
                    if not post_id:
                        raw_id = body_data.get("id")
                        post_id = str(raw_id) if raw_id else None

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
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
            return PublishResult(
                success=False,
                error_message=f"Unexpected LinkedIn API response error: {type(exc).__name__}",
            )
