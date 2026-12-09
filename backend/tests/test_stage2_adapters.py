"""Stage 2/3 backend tests for upgraded LinkedIn, Instagram, and Facebook adapters + approval gate."""

from datetime import datetime, timedelta, timezone
from io import BytesIO
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException
from PIL import Image

_TMP_DIR = tempfile.TemporaryDirectory()
os.environ["DATABASE_PATH"] = str(Path(_TMP_DIR.name) / "test_stage2.db")
os.environ["UPLOAD_DIR"] = str(Path(_TMP_DIR.name) / "uploads")

from app.adapters import get_adapter  # noqa: E402
from app.adapters.base import PublishPayload  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import fetch_post_with_drafts, get_conn, init_db, new_id, utc_now_iso  # noqa: E402
from app.main import get_approved_public_media, set_platform_approval  # noqa: E402
from app.schemas import ApprovalUpdate  # noqa: E402
from app.services.publishing_service import (  # noqa: E402
    publish_post_platforms,
    schedule_post_platforms,
)


def _run_coro(coro):
    """Drive a coroutine whose awaits resolve immediately without creating an OS socketpair."""
    try:
        coro.send(None)
    except StopIteration as stop:
        return stop.value
    raise AssertionError("Coroutine suspended unexpectedly on real I/O in mocked unit test.")


def _make_jpeg_bytes(width: int = 1080, height: int = 1080) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (width, height), (30, 80, 140)).save(buf, format="JPEG")
    return buf.getvalue()


def _make_mp4_bytes(size: int = 1024) -> bytes:
    ftyp = struct.pack(">I", 20) + b"ftypisom\x00\x00\x02\x00isom"
    return ftyp + (b"\x00" * max(0, size - len(ftyp)))


def _seed_post_with_variants(
    platforms: list[str],
    media_type: str = "none",
    variant_file: str | None = None,
    variant_mime: str = "image/jpeg",
    width: int | None = None,
    height: int | None = None,
    duration: float | None = None,
    public_token: str | None = None,
) -> str:
    post_id = new_id()
    now = utc_now_iso()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO posts (
                id, topic, source_text, tone_preference, media_type,
                media_width, media_height, media_duration_seconds,
                status, created_at, updated_at
            )
            VALUES (?, 'Hackathon Update', 'Built PostPilot AI.', 'auto', ?, ?, ?, ?, 'awaiting_approval', ?, ?)
            """,
            (post_id, media_type, width, height, duration, now, now),
        )
        for plat in platforms:
            conn.execute(
                """
                INSERT INTO platform_drafts (id, post_id, platform, caption, hashtags, tone, call_to_action, approved, status, updated_at)
                VALUES (?, ?, ?, ?, '["#PostPilotAI"]', 'Tailored', 'Learn more!', 0, 'awaiting_approval', ?)
                """,
                (new_id(), post_id, plat, f"Tailored post for {plat}", now),
            )
            if variant_file and media_type in {"image", "video"}:
                conn.execute(
                    """
                    INSERT INTO media_variants (
                        id, post_id, platform, media_type, aspect_ratio_label, crop_mode,
                        filename, mime_type, width, height, duration_seconds, file_size_bytes,
                        processing_status, validation_warnings, public_token, created_at
                    )
                    VALUES (?, ?, ?, ?, '1:1', 'auto', ?, ?, ?, ?, ?, 1024, 'ready', '[]', ?, ?)
                    """,
                    (
                        new_id(),
                        post_id,
                        plat,
                        media_type,
                        variant_file,
                        variant_mime,
                        width,
                        height,
                        duration,
                        public_token,
                        now,
                    ),
                )
        conn.commit()
    return post_id


class Stage2PublishingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        for key in (
            "LINKEDIN_ACCESS_TOKEN",
            "LINKEDIN_AUTHOR_URN",
            "FACEBOOK_PAGE_ID",
            "FACEBOOK_PAGE_ACCESS_TOKEN",
            "INSTAGRAM_BUSINESS_ACCOUNT_ID",
            "INSTAGRAM_ACCESS_TOKEN",
            "PUBLIC_BASE_URL",
        ):
            os.environ.pop(key, None)
        get_settings.cache_clear()
        settings = get_settings()
        settings.originals_dir.mkdir(parents=True, exist_ok=True)
        settings.variants_dir.mkdir(parents=True, exist_ok=True)
        settings.thumbnails_dir.mkdir(parents=True, exist_ok=True)
        init_db()

    def test_cannot_publish_without_approval(self) -> None:
        post_id = _seed_post_with_variants(["linkedin"])
        with self.assertRaises(PermissionError):
            _run_coro(publish_post_platforms(post_id, ["linkedin"]))

    def test_public_media_blocked_until_approved(self) -> None:
        settings = get_settings()
        fname = "gated_variant.jpg"
        (settings.variants_dir / fname).write_bytes(_make_jpeg_bytes())
        token = "AbCdEfGh1234567890"
        post_id = _seed_post_with_variants(
            ["instagram"],
            media_type="image",
            variant_file=fname,
            width=1080,
            height=1080,
            public_token=token,
        )

        # Unapproved -> must return 403
        with self.assertRaises(HTTPException) as ctx:
            get_approved_public_media(token)
        self.assertEqual(ctx.exception.status_code, 403)

        # Approved -> serves FileResponse
        set_platform_approval(post_id, "instagram", ApprovalUpdate(approved=True))
        resp = get_approved_public_media(token)
        self.assertTrue(str(resp.path).endswith(fname))

    def test_missing_credentials_marks_failed_never_fakes_success(self) -> None:
        get_settings.cache_clear()
        post_id = _seed_post_with_variants(["linkedin", "facebook", "instagram"])
        for plat in ("linkedin", "facebook", "instagram"):
            set_platform_approval(post_id, plat, ApprovalUpdate(approved=True))

        updated = _run_coro(publish_post_platforms(post_id, ["linkedin", "facebook", "instagram"]))
        self.assertEqual(updated["status"], "failed")
        for plat_row in updated["platforms"]:
            self.assertEqual(plat_row["status"], "failed")
            self.assertIsNone(plat_row["external_post_id"])
            self.assertTrue(plat_row["error_message"])

    def test_linkedin_rest_image_and_video_publishing(self) -> None:
        settings = get_settings()
        img_name = "li_img.jpg"
        vid_name = "li_vid.mp4"
        (settings.variants_dir / img_name).write_bytes(_make_jpeg_bytes())
        (settings.variants_dir / vid_name).write_bytes(_make_mp4_bytes(2048))

        os.environ["LINKEDIN_ACCESS_TOKEN"] = "li-secret-token"
        os.environ["LINKEDIN_AUTHOR_URN"] = "urn:li:person:abc123"
        get_settings.cache_clear()

        # 1) Image post via /rest/images + /rest/posts
        img_post_id = _seed_post_with_variants(
            ["linkedin"], media_type="image", variant_file=img_name, width=1080, height=1080
        )
        set_platform_approval(img_post_id, "linkedin", ApprovalUpdate(approved=True))

        init_img_resp = MagicMock(status_code=200)
        init_img_resp.json.return_value = {
            "value": {"uploadUrl": "https://upload.linkedin.test/img1", "image": "urn:li:image:111"}
        }
        put_resp = MagicMock(status_code=201, headers={"ETag": '"etag1"'})
        post_resp = MagicMock(
            status_code=201,
            headers={"x-restli-id": "urn:li:share:99999", "content-type": "application/json"},
            text='{"id":"urn:li:share:99999"}',
        )
        post_resp.json.return_value = {"id": "urn:li:share:99999"}

        with patch("app.adapters.linkedin.httpx.AsyncClient") as mock_cls:
            client = AsyncMock()
            client.post.side_effect = [init_img_resp, post_resp]
            client.put.return_value = put_resp
            mock_cls.return_value.__aenter__.return_value = client
            updated_img = _run_coro(publish_post_platforms(img_post_id, ["linkedin"]))

        self.assertEqual(updated_img["status"], "published")
        self.assertEqual(updated_img["platforms"][0]["external_post_id"], "urn:li:share:99999")

        # 2) Video post via /rest/videos initialize -> PUT -> finalize -> poll AVAILABLE -> /rest/posts
        vid_post_id = _seed_post_with_variants(
            ["linkedin"],
            media_type="video",
            variant_file=vid_name,
            variant_mime="video/mp4",
            width=1280,
            height=720,
            duration=12.0,
        )
        set_platform_approval(vid_post_id, "linkedin", ApprovalUpdate(approved=True))

        init_vid_resp = MagicMock(status_code=200)
        init_vid_resp.json.return_value = {
            "value": {
                "video": "urn:li:video:222",
                "uploadToken": "tok1",
                "uploadInstructions": [
                    {"uploadUrl": "https://upload.linkedin.test/v1", "firstByte": 0, "lastByte": 2047}
                ],
            }
        }
        fin_vid_resp = MagicMock(status_code=200)
        poll_vid_resp = MagicMock(status_code=200)
        poll_vid_resp.json.return_value = {"status": "AVAILABLE"}
        post_vid_resp = MagicMock(
            status_code=201,
            headers={"x-restli-id": "urn:li:share:88888", "content-type": "application/json"},
            text="",
        )

        with patch("app.adapters.linkedin.httpx.AsyncClient") as mock_cls:
            client = AsyncMock()
            client.post.side_effect = [init_vid_resp, fin_vid_resp, post_vid_resp]
            client.put.return_value = put_resp
            client.get.return_value = poll_vid_resp
            mock_cls.return_value.__aenter__.return_value = client
            updated_vid = _run_coro(publish_post_platforms(vid_post_id, ["linkedin"]))

        os.environ.pop("LINKEDIN_ACCESS_TOKEN", None)
        os.environ.pop("LINKEDIN_AUTHOR_URN", None)
        get_settings.cache_clear()

        self.assertEqual(updated_vid["status"], "published")
        self.assertEqual(updated_vid["platforms"][0]["external_post_id"], "urn:li:share:88888")

    def test_instagram_reels_container_polling_and_https_validation(self) -> None:
        os.environ["INSTAGRAM_BUSINESS_ACCOUNT_ID"] = "17841400000000000"
        os.environ["INSTAGRAM_ACCESS_TOKEN"] = "fake-token-never-logged"
        get_settings.cache_clear()

        adapter = get_adapter("instagram")
        bad_res = _run_coro(
            adapter.publish(
                PublishPayload(
                    caption="Hello IG!",
                    hashtags=["#AI"],
                    media_type="video",
                    public_media_url="http://localhost:8001/api/public-media/abc",
                )
            )
        )
        self.assertFalse(bad_res.success)
        self.assertIn("HTTPS PUBLIC_BASE_URL", bad_res.error_message)
        self.assertNotIn("fake-token-never-logged", bad_res.error_message)

        create_resp = MagicMock(status_code=200, headers={"content-type": "application/json"})
        create_resp.json.return_value = {"id": "179000111"}
        status_resp = MagicMock(status_code=200, headers={"content-type": "application/json"})
        status_resp.json.return_value = {"status_code": "FINISHED"}
        pub_resp = MagicMock(status_code=200, headers={"content-type": "application/json"})
        pub_resp.json.return_value = {"id": "180000222"}

        with patch("app.adapters.instagram.httpx.AsyncClient") as mock_cls:
            client = AsyncMock()
            client.post.side_effect = [create_resp, pub_resp]
            client.get.return_value = status_resp
            mock_cls.return_value.__aenter__.return_value = client
            ok_res = _run_coro(
                adapter.publish(
                    PublishPayload(
                        caption="Reel demo!",
                        hashtags=["#Reels"],
                        media_type="video",
                        duration_seconds=12.0,
                        public_media_url="https://demo.example.com/api/public-media/abc123",
                    )
                )
            )

        os.environ.pop("INSTAGRAM_BUSINESS_ACCOUNT_ID", None)
        os.environ.pop("INSTAGRAM_ACCESS_TOKEN", None)
        get_settings.cache_clear()

        self.assertTrue(ok_res.success)
        self.assertEqual(ok_res.external_post_id, "180000222")

    def test_facebook_resumable_video_upload(self) -> None:
        settings = get_settings()
        vid_path = settings.variants_dir / "fb_big.mp4"
        vid_path.write_bytes(_make_mp4_bytes(4096))

        os.environ["FACEBOOK_PAGE_ID"] = "123456789"
        os.environ["FACEBOOK_PAGE_ACCESS_TOKEN"] = "fb-page-secret"
        get_settings.cache_clear()

        adapter = get_adapter("facebook")
        start_resp = MagicMock(status_code=200, headers={"content-type": "application/json"})
        start_resp.json.return_value = {"upload_session_id": "sess_1", "video_id": "vid_999"}
        tr_resp = MagicMock(status_code=200, headers={"content-type": "application/json"})
        tr_resp.json.return_value = {"start_offset": "4096"}
        fin_resp = MagicMock(status_code=200, headers={"content-type": "application/json"})
        fin_resp.json.return_value = {"success": True}

        with (
            patch("app.adapters.facebook.RESUMABLE_THRESHOLD_BYTES", 1024),
            patch("app.adapters.facebook.httpx.AsyncClient") as mock_cls,
        ):
            client = AsyncMock()
            client.post.side_effect = [start_resp, tr_resp, fin_resp]
            mock_cls.return_value.__aenter__.return_value = client
            res = _run_coro(
                adapter.publish(
                    PublishPayload(
                        caption="Facebook video post!",
                        hashtags=["#Video"],
                        media_type="video",
                        media_path=vid_path,
                        media_mime="video/mp4",
                    )
                )
            )

        os.environ.pop("FACEBOOK_PAGE_ID", None)
        os.environ.pop("FACEBOOK_PAGE_ACCESS_TOKEN", None)
        get_settings.cache_clear()

        self.assertTrue(res.success)
        self.assertEqual(res.external_post_id, "vid_999")

    def test_schedule_validation(self) -> None:
        post_id = _seed_post_with_variants(["facebook"])
        future_iso = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        past_iso = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()

        with self.assertRaises(PermissionError):
            schedule_post_platforms(post_id, future_iso, ["facebook"])

        set_platform_approval(post_id, "facebook", ApprovalUpdate(approved=True))
        with self.assertRaises(ValueError):
            schedule_post_platforms(post_id, past_iso, ["facebook"])

        scheduled = schedule_post_platforms(post_id, future_iso, ["facebook"])
        self.assertEqual(scheduled["status"], "scheduled")
        self.assertTrue(scheduled["scheduled_at"])

        with get_conn() as conn:
            loaded = fetch_post_with_drafts(conn, post_id)
            self.assertEqual(loaded["status"], "scheduled")


if __name__ == "__main__":
    unittest.main()
