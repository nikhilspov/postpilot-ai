"""Tests for Step 3: LinkedIn OAuth routes, LinkedInAdapter OAuth integration, and /api/health."""

from datetime import datetime, timedelta, timezone
from io import BytesIO
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlparse

from cryptography.fernet import Fernet
from fastapi import HTTPException
from PIL import Image

_TMP_DIR = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_PATH"] = str(Path(_TMP_DIR.name) / "test_step3_linkedin.db")
os.environ["UPLOAD_DIR"] = str(Path(_TMP_DIR.name) / "uploads")

from app.adapters.base import PublishPayload  # noqa: E402
from app.adapters.linkedin import LinkedInAdapter  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import add_log, fetch_post_with_drafts, get_conn, init_db, new_id, utc_now_iso  # noqa: E402
from app.main import (  # noqa: E402
    health_check,
    linkedin_auth_callback,
    linkedin_auth_disconnect,
    linkedin_auth_login,
    linkedin_auth_status,
    set_platform_approval,
)
from app.schemas import ApprovalUpdate  # noqa: E402
from app.services.linkedin_oauth import create_oauth_state  # noqa: E402
from app.services.publishing_service import publish_post_platforms  # noqa: E402
from app.services.token_crypto import encrypt_token  # noqa: E402


def _run_coro(coro):
    """Drive a coroutine whose awaits resolve immediately without creating an OS socketpair."""
    try:
        coro.send(None)
    except StopIteration as stop:
        return stop.value
    raise AssertionError("Coroutine suspended unexpectedly on real I/O in mocked unit test.")


def _make_jpeg_bytes() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (600, 600), (20, 60, 120)).save(buf, format="JPEG")
    return buf.getvalue()


def _make_mp4_bytes(size: int = 2048) -> bytes:
    ftyp = struct.pack(">I", 20) + b"ftypisom\x00\x00\x02\x00isom"
    return ftyp + (b"\x00" * max(0, size - len(ftyp)))


class LinkedInRoutesAndAdapterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.fernet_key = Fernet.generate_key().decode("utf-8")
        cls._prev_db = os.environ.get("DATABASE_PATH")
        cls._prev_upload = os.environ.get("UPLOAD_DIR")
        os.environ["DATABASE_PATH"] = str(Path(_TMP_DIR.name) / "test_step3_linkedin.db")
        os.environ["UPLOAD_DIR"] = str(Path(_TMP_DIR.name) / "uploads")
        get_settings.cache_clear()
        init_db()

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._prev_db is not None:
            os.environ["DATABASE_PATH"] = cls._prev_db
        if cls._prev_upload is not None:
            os.environ["UPLOAD_DIR"] = cls._prev_upload
        get_settings.cache_clear()

    def setUp(self) -> None:
        os.environ["DATABASE_PATH"] = str(Path(_TMP_DIR.name) / "test_step3_linkedin.db")
        os.environ["UPLOAD_DIR"] = str(Path(_TMP_DIR.name) / "uploads")
        get_settings.cache_clear()
        init_db()
        with get_conn() as conn:
            conn.execute("DELETE FROM connected_accounts")
            conn.execute("DELETE FROM oauth_states")
            conn.execute("DELETE FROM posts")
            conn.commit()

    def _base_env(self) -> dict[str, str]:
        return {
            "FRONTEND_ORIGIN": "http://localhost:5173",
            "LINKEDIN_CLIENT_ID": "li_client_123",
            "LINKEDIN_CLIENT_SECRET": "li_secret_xyz",
            "LINKEDIN_REDIRECT_URI": "http://127.0.0.1:8001/api/auth/linkedin/callback",
            "LINKEDIN_OAUTH_SCOPES": "openid profile w_member_social",
            "TOKEN_ENCRYPTION_KEY": self.fernet_key,
            "LINKEDIN_ACCESS_TOKEN": "",
            "LINKEDIN_AUTHOR_URN": "",
            "FACEBOOK_PAGE_ID": "",
            "FACEBOOK_PAGE_ACCESS_TOKEN": "",
            "INSTAGRAM_BUSINESS_ACCOUNT_ID": "",
            "INSTAGRAM_ACCESS_TOKEN": "",
        }

    def _insert_oauth_account(
        self,
        *,
        token: str = "oauth_secret_token_123",
        author_urn: str = "urn:li:person:oauth_user",
        scopes: str = "openid profile w_member_social",
        expires_at: str | None = None,
    ) -> None:
        now = utc_now_iso()
        with patch.dict(os.environ, {"TOKEN_ENCRYPTION_KEY": self.fernet_key}, clear=False):
            get_settings.cache_clear()
            enc = encrypt_token(token)
        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO connected_accounts (
                    id, provider, account_id, author_urn, display_name, scopes,
                    encrypted_access_token, expires_at, connected_at, updated_at
                )
                VALUES (?, 'linkedin', 'oauth_user', ?, 'Nikhil S', ?, ?, ?, ?, ?)
                """,
                (new_id(), author_urn, scopes, enc, expires_at, now, now),
            )
            conn.commit()

    def test_oauth_status_and_login_redirect_and_missing_config(self) -> None:
        # Missing config -> 400 on /login, safe status
        with patch.dict(
            os.environ,
            {**self._base_env(), "LINKEDIN_CLIENT_ID": "", "LINKEDIN_CLIENT_SECRET": ""},
            clear=False,
        ):
            get_settings.cache_clear()
            st = linkedin_auth_status()
            self.assertFalse(st["oauth_configured"])
            self.assertFalse(st["connected"])
            with self.assertRaises(HTTPException) as ctx:
                linkedin_auth_login()
            self.assertEqual(ctx.exception.status_code, 400)

        # Configured -> 302 redirect to LinkedIn with stored state
        with patch.dict(os.environ, self._base_env(), clear=False):
            get_settings.cache_clear()
            resp = linkedin_auth_login()
            self.assertEqual(resp.status_code, 302)
            loc = resp.headers["location"]
            parsed = urlparse(loc)
            qs = parse_qs(parsed.query)
            self.assertEqual(parsed.netloc, "www.linkedin.com")
            self.assertNotIn("li_secret_xyz", loc)
            state = qs["state"][0]
            with get_conn() as conn:
                row = conn.execute("SELECT provider FROM oauth_states WHERE state = ?", (state,)).fetchone()
            self.assertIsNotNone(row)

    def test_callback_success_denial_and_invalid_replayed_expired_state(self) -> None:
        with patch.dict(os.environ, self._base_env(), clear=False):
            get_settings.cache_clear()

            # 1) Successful callback
            login_resp = linkedin_auth_login()
            state = parse_qs(urlparse(login_resp.headers["location"]).query)["state"][0]

            token_resp = MagicMock(status_code=200)
            token_resp.json.return_value = {
                "access_token": "oauth_live_tok_999",
                "expires_in": 3600,
                "scope": "openid profile w_member_social",
            }
            userinfo_resp = MagicMock(status_code=200)
            userinfo_resp.json.return_value = {"sub": "user77", "name": "Nikhil"}

            with patch("app.services.linkedin_oauth.httpx.AsyncClient") as mock_cls:
                client = AsyncMock()
                client.post.return_value = token_resp
                client.get.return_value = userinfo_resp
                mock_cls.return_value.__aenter__.return_value = client
                cb_resp = _run_coro(linkedin_auth_callback(code="code_ok", state=state))

            self.assertEqual(cb_resp.status_code, 302)
            loc = cb_resp.headers["location"]
            self.assertEqual(loc, "http://localhost:5173/?linkedin=connected")
            self.assertNotIn("oauth_live_tok_999", loc)
            self.assertNotIn("li_secret_xyz", loc)

            # 2) Replayed state -> error redirect
            replay_resp = _run_coro(linkedin_auth_callback(code="code_ok", state=state))
            self.assertEqual(replay_resp.status_code, 302)
            self.assertIn("linkedin=error", replay_resp.headers["location"])

            # 3) Invalid state -> error redirect
            invalid_resp = _run_coro(linkedin_auth_callback(code="code_ok", state="invalid_state_1234567890"))
            self.assertIn("linkedin=error", invalid_resp.headers["location"])

            # 4) Expired state -> error redirect
            exp_state = create_oauth_state()
            past_iso = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
            with get_conn() as conn:
                conn.execute("UPDATE oauth_states SET expires_at = ? WHERE state = ?", (past_iso, exp_state))
                conn.commit()
            exp_resp = _run_coro(linkedin_auth_callback(code="code_ok", state=exp_state))
            self.assertIn("linkedin=error", exp_resp.headers["location"])

            # 5) Authorization denial with valid state -> consumes state and redirects with sanitized error code only
            deny_state = create_oauth_state()
            deny_resp = _run_coro(
                linkedin_auth_callback(
                    error="access_denied",
                    error_description="The user cancelled LinkedIn login",
                    state=deny_state,
                )
            )
            self.assertEqual(deny_resp.status_code, 302)
            self.assertIn("linkedin=error", deny_resp.headers["location"])
            self.assertIn("reason=access_denied", deny_resp.headers["location"])
            self.assertNotIn("cancelled", deny_resp.headers["location"])
            with get_conn() as conn:
                leftover = conn.execute("SELECT state FROM oauth_states WHERE state = ?", (deny_state,)).fetchone()
            self.assertIsNone(leftover)

    def test_disconnect_preserves_posts_drafts_and_logs(self) -> None:
        with patch.dict(os.environ, self._base_env(), clear=False):
            get_settings.cache_clear()
            self._insert_oauth_account()

            # Seed existing post, draft, and audit log
            post_id = new_id()
            draft_id = new_id()
            now = utc_now_iso()
            with get_conn() as conn:
                conn.execute(
                    """
                    INSERT INTO posts (id, topic, source_text, tone_preference, status, created_at, updated_at)
                    VALUES (?, 'Keep My Post', 'Important content', 'auto', 'awaiting_approval', ?, ?)
                    """,
                    (post_id, now, now),
                )
                conn.execute(
                    """
                    INSERT INTO platform_drafts (id, post_id, platform, caption, hashtags, tone, call_to_action, approved, status, updated_at)
                    VALUES (?, ?, 'linkedin', 'Draft text', '["#AI"]', 'Pro', 'Comment!', 1, 'awaiting_approval', ?)
                    """,
                    (draft_id, post_id, now),
                )
                add_log(
                    conn,
                    post_id=post_id,
                    platform_draft_id=draft_id,
                    platform="linkedin",
                    action="approve",
                    status="success",
                    detail="Approved",
                )
                conn.commit()

            res = linkedin_auth_disconnect()
            self.assertTrue(res["disconnected"])
            self.assertTrue(res["removed"])
            self.assertFalse(linkedin_auth_status()["connected"])

            with get_conn() as conn:
                preserved = fetch_post_with_drafts(conn, post_id)
            self.assertIsNotNone(preserved)
            self.assertEqual(preserved["topic"], "Keep My Post")
            self.assertEqual(len(preserved["platforms"]), 1)
            self.assertEqual(len(preserved["logs"]), 1)

    def test_adapter_prefers_oauth_over_env_and_supports_text_image_video(self) -> None:
        env = {
            **self._base_env(),
            "LINKEDIN_ACCESS_TOKEN": "static_env_tok",
            "LINKEDIN_AUTHOR_URN": "urn:li:person:static_env",
        }
        with patch.dict(os.environ, env, clear=False):
            get_settings.cache_clear()
            self._insert_oauth_account(
                token="oauth_preferred_tok",
                author_urn="urn:li:person:oauth_preferred",
            )

            adapter = LinkedInAdapter()
            self.assertEqual(adapter.missing_credentials(), [])

            # 1) Text post uses OAuth token & URN, NOT static env
            post_resp = MagicMock(
                status_code=201,
                headers={"x-restli-id": "urn:li:share:101", "content-type": "application/json"},
                text="",
            )
            with patch("app.adapters.linkedin.httpx.AsyncClient") as mock_cls:
                client = AsyncMock()
                client.post.return_value = post_resp
                mock_cls.return_value.__aenter__.return_value = client
                res_text = _run_coro(adapter.publish(PublishPayload(caption="Hello LinkedIn", hashtags=["#AI"])))

            self.assertTrue(res_text.success)
            call_kwargs = client.post.call_args.kwargs
            self.assertEqual(call_kwargs["headers"]["Authorization"], "Bearer oauth_preferred_tok")
            self.assertEqual(call_kwargs["json"]["author"], "urn:li:person:oauth_preferred")

            # 2) Image post with OAuth
            settings = get_settings()
            img_path = settings.variants_dir / "li_oauth_img.jpg"
            img_path.write_bytes(_make_jpeg_bytes())
            init_img = MagicMock(status_code=200)
            init_img.json.return_value = {"value": {"uploadUrl": "https://up.li/i1", "image": "urn:li:image:55"}}
            put_ok = MagicMock(status_code=201, headers={"ETag": '"e1"'})
            with patch("app.adapters.linkedin.httpx.AsyncClient") as mock_cls:
                client = AsyncMock()
                client.post.side_effect = [init_img, post_resp]
                client.put.return_value = put_ok
                mock_cls.return_value.__aenter__.return_value = client
                res_img = _run_coro(
                    adapter.publish(
                        PublishPayload(
                            caption="Image post",
                            hashtags=[],
                            media_type="image",
                            media_path=img_path,
                            media_mime="image/jpeg",
                        )
                    )
                )
            self.assertTrue(res_img.success)

            # 3) Video post with OAuth
            vid_path = settings.variants_dir / "li_oauth_vid.mp4"
            vid_path.write_bytes(_make_mp4_bytes(2048))
            init_vid = MagicMock(status_code=200)
            init_vid.json.return_value = {
                "value": {
                    "video": "urn:li:video:77",
                    "uploadToken": "t",
                    "uploadInstructions": [{"uploadUrl": "https://up.li/v1", "firstByte": 0, "lastByte": 2047}],
                }
            }
            fin_vid = MagicMock(status_code=200)
            poll_vid = MagicMock(status_code=200)
            poll_vid.json.return_value = {"status": "AVAILABLE"}
            with patch("app.adapters.linkedin.httpx.AsyncClient") as mock_cls:
                client = AsyncMock()
                client.post.side_effect = [init_vid, fin_vid, post_resp]
                client.put.return_value = put_ok
                client.get.return_value = poll_vid
                mock_cls.return_value.__aenter__.return_value = client
                res_vid = _run_coro(
                    adapter.publish(
                        PublishPayload(
                            caption="Video post",
                            hashtags=[],
                            media_type="video",
                            media_path=vid_path,
                            media_mime="video/mp4",
                            duration_seconds=10.0,
                        )
                    )
                )
            self.assertTrue(res_vid.success)

    def test_adapter_static_env_fallback_and_expired_or_missing_scope_and_401(self) -> None:
        # 1) Static .env fallback when no OAuth row exists
        env = {
            **self._base_env(),
            "LINKEDIN_ACCESS_TOKEN": "static_fallback_tok",
            "LINKEDIN_AUTHOR_URN": "urn:li:person:static_user",
        }
        with patch.dict(os.environ, env, clear=False):
            get_settings.cache_clear()
            adapter = LinkedInAdapter()
            self.assertEqual(adapter.missing_credentials(), [])
            ok_resp = MagicMock(
                status_code=201,
                headers={"x-restli-id": "urn:li:share:202", "content-type": "application/json"},
                text="",
            )
            with patch("app.adapters.linkedin.httpx.AsyncClient") as mock_cls:
                client = AsyncMock()
                client.post.return_value = ok_resp
                mock_cls.return_value.__aenter__.return_value = client
                res = _run_coro(adapter.publish(PublishPayload(caption="Env fallback", hashtags=[])))
            self.assertTrue(res.success)
            self.assertEqual(
                client.post.call_args.kwargs["headers"]["Authorization"],
                "Bearer static_fallback_tok",
            )

        # 2) Expired OAuth token fails honestly (via publishing_service too)
        with patch.dict(os.environ, self._base_env(), clear=False):
            get_settings.cache_clear()
            past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            self._insert_oauth_account(expires_at=past)

            post_id = new_id()
            now = utc_now_iso()
            with get_conn() as conn:
                conn.execute(
                    "INSERT INTO posts (id, topic, source_text, tone_preference, status, created_at, updated_at) VALUES (?, 'T', 'S', 'auto', 'awaiting_approval', ?, ?)",
                    (post_id, now, now),
                )
                conn.execute(
                    "INSERT INTO platform_drafts (id, post_id, platform, caption, hashtags, tone, call_to_action, approved, status, updated_at) VALUES (?, ?, 'linkedin', 'Cap', '[]', 'Pro', '', 0, 'awaiting_approval', ?)",
                    (new_id(), post_id, now),
                )
                conn.commit()

            set_platform_approval(post_id, "linkedin", ApprovalUpdate(approved=True))
            pub_res = _run_coro(publish_post_platforms(post_id, ["linkedin"]))
            self.assertEqual(pub_res["status"], "failed")
            self.assertIn("expired", pub_res["platforms"][0]["error_message"].lower())

        # 3) Missing w_member_social scope fails honestly
        linkedin_auth_disconnect()
        with patch.dict(os.environ, self._base_env(), clear=False):
            get_settings.cache_clear()
            self._insert_oauth_account(scopes="openid profile")
            res_scope = _run_coro(LinkedInAdapter().publish(PublishPayload(caption="Cap", hashtags=[])))
            self.assertFalse(res_scope.success)
            self.assertIn("w_member_social", res_scope.error_message)

        # 4) HTTP 401 from LinkedIn never leaks token and asks to reconnect
        linkedin_auth_disconnect()
        with patch.dict(os.environ, self._base_env(), clear=False):
            get_settings.cache_clear()
            self._insert_oauth_account(token="super_secret_revoked_tok")
            unauth_resp = MagicMock(status_code=401, headers={"content-type": "application/json"})
            with patch("app.adapters.linkedin.httpx.AsyncClient") as mock_cls:
                client = AsyncMock()
                client.post.return_value = unauth_resp
                mock_cls.return_value.__aenter__.return_value = client
                res_401 = _run_coro(LinkedInAdapter().publish(PublishPayload(caption="Cap", hashtags=[])))
            self.assertFalse(res_401.success)
            self.assertIn("401", res_401.error_message)
            self.assertNotIn("super_secret_revoked_tok", res_401.error_message)

    def test_health_endpoint_reports_oauth_env_missing_and_preserves_fb_ig(self) -> None:
        # 1) Missing credentials, FB/IG configured check preserved
        env_missing = {
            **self._base_env(),
            "FACEBOOK_PAGE_ID": "fb_page_1",
            "FACEBOOK_PAGE_ACCESS_TOKEN": "fb_secret_tok",
        }
        with patch.dict(os.environ, env_missing, clear=False):
            get_settings.cache_clear()
            h1 = health_check()
            self.assertFalse(h1["platforms"]["linkedin"]["configured"])
            self.assertEqual(h1["platforms"]["linkedin"]["source"], "none")
            self.assertTrue(h1["platforms"]["facebook"]["configured"])
            self.assertFalse(h1["platforms"]["instagram"]["configured"])
            self.assertNotIn("fb_secret_tok", str(h1))
            self.assertNotIn("li_secret_xyz", str(h1))

        # 2) Static .env fallback
        env_li = {
            **env_missing,
            "LINKEDIN_ACCESS_TOKEN": "li_static_tok",
            "LINKEDIN_AUTHOR_URN": "urn:li:person:env1",
        }
        with patch.dict(os.environ, env_li, clear=False):
            get_settings.cache_clear()
            h2 = health_check()
            self.assertTrue(h2["platforms"]["linkedin"]["configured"])
            self.assertEqual(h2["platforms"]["linkedin"]["source"], "env")
            self.assertNotIn("li_static_tok", str(h2))

        # 3) Active OAuth overrides .env and hides secrets
        with patch.dict(os.environ, env_li, clear=False):
            get_settings.cache_clear()
            self._insert_oauth_account(token="oauth_secret_health_test")
            h3 = health_check()
            self.assertTrue(h3["platforms"]["linkedin"]["configured"])
            self.assertTrue(h3["platforms"]["linkedin"]["publishing_ready"])
            self.assertEqual(h3["platforms"]["linkedin"]["source"], "oauth")
            self.assertNotIn("oauth_secret_health_test", str(h3))
            self.assertNotIn(self.fernet_key, str(h3))

    def test_presigned_puts_omit_authorization_and_reject_non_https_urls(self) -> None:
        with patch.dict(os.environ, self._base_env(), clear=False):
            get_settings.cache_clear()
            self._insert_oauth_account(token="oauth_tok_presign_check")
            adapter = LinkedInAdapter()
            settings = get_settings()

            img_path = settings.variants_dir / "presign_img.jpg"
            img_path.write_bytes(_make_jpeg_bytes())
            vid_path = settings.variants_dir / "presign_vid.mp4"
            vid_path.write_bytes(_make_mp4_bytes(2048))

            post_ok = MagicMock(
                status_code=201,
                headers={"x-restli-id": "urn:li:share:555", "content-type": "application/json"},
                text="",
            )
            put_ok = MagicMock(status_code=201, headers={"ETag": '"etag1"'})

            # 1) Image pre-signed PUT omits Authorization; init & /rest/posts keep Bearer
            init_img = MagicMock(status_code=200)
            init_img.json.return_value = {
                "value": {"uploadUrl": "https://cdn.linkedin.example/upload/img1", "image": "urn:li:image:901"}
            }
            with patch("app.adapters.linkedin.httpx.AsyncClient") as mock_cls:
                client = AsyncMock()
                client.post.side_effect = [init_img, post_ok]
                client.put.return_value = put_ok
                mock_cls.return_value.__aenter__.return_value = client
                res_img = _run_coro(
                    adapter.publish(
                        PublishPayload(
                            caption="Img",
                            hashtags=[],
                            media_type="image",
                            media_path=img_path,
                            media_mime="image/jpeg",
                        )
                    )
                )
            self.assertTrue(res_img.success)
            img_put_headers = {k.lower(): v for k, v in client.put.call_args.kwargs["headers"].items()}
            self.assertNotIn("authorization", img_put_headers)
            self.assertEqual(img_put_headers.get("content-type"), "image/jpeg")
            self.assertEqual(
                client.post.call_args_list[0].kwargs["headers"]["Authorization"],
                "Bearer oauth_tok_presign_check",
            )
            self.assertEqual(
                client.post.call_args_list[1].kwargs["headers"]["Authorization"],
                "Bearer oauth_tok_presign_check",
            )

            # 2) Video pre-signed PUT omits Authorization; init/finalize/poll/posts keep Bearer
            init_vid = MagicMock(status_code=200)
            init_vid.json.return_value = {
                "value": {
                    "video": "urn:li:video:902",
                    "uploadToken": "utok",
                    "uploadInstructions": [
                        {"uploadUrl": "https://cdn.linkedin.example/upload/vid1", "firstByte": 0, "lastByte": 2047}
                    ],
                }
            }
            fin_vid = MagicMock(status_code=200)
            poll_vid = MagicMock(status_code=200)
            poll_vid.json.return_value = {"status": "AVAILABLE"}
            with patch("app.adapters.linkedin.httpx.AsyncClient") as mock_cls:
                client = AsyncMock()
                client.post.side_effect = [init_vid, fin_vid, post_ok]
                client.put.return_value = put_ok
                client.get.return_value = poll_vid
                mock_cls.return_value.__aenter__.return_value = client
                res_vid = _run_coro(
                    adapter.publish(
                        PublishPayload(
                            caption="Vid",
                            hashtags=[],
                            media_type="video",
                            media_path=vid_path,
                            media_mime="video/mp4",
                            duration_seconds=10.0,
                        )
                    )
                )
            self.assertTrue(res_vid.success)
            vid_put_headers = {k.lower(): v for k, v in client.put.call_args.kwargs["headers"].items()}
            self.assertNotIn("authorization", vid_put_headers)
            self.assertEqual(vid_put_headers.get("content-type"), "application/octet-stream")
            self.assertEqual(client.get.call_args.kwargs["headers"]["Authorization"], "Bearer oauth_tok_presign_check")

            # 3) Non-HTTPS upload URLs are rejected for both image and video
            bad_img_init = MagicMock(status_code=200)
            bad_img_init.json.return_value = {
                "value": {"uploadUrl": "http://insecure.example/img", "image": "urn:li:image:903"}
            }
            with patch("app.adapters.linkedin.httpx.AsyncClient") as mock_cls:
                client = AsyncMock()
                client.post.return_value = bad_img_init
                mock_cls.return_value.__aenter__.return_value = client
                bad_img_res = _run_coro(
                    adapter.publish(
                        PublishPayload(
                            caption="Bad Img URL",
                            hashtags=[],
                            media_type="image",
                            media_path=img_path,
                            media_mime="image/jpeg",
                        )
                    )
                )
            self.assertFalse(bad_img_res.success)
            self.assertIn("https", bad_img_res.error_message.lower())
            client.put.assert_not_called()

            bad_vid_init = MagicMock(status_code=200)
            bad_vid_init.json.return_value = {
                "value": {
                    "video": "urn:li:video:904",
                    "uploadToken": "t",
                    "uploadInstructions": [{"uploadUrl": "http://insecure.example/v1", "firstByte": 0, "lastByte": 2047}],
                }
            }
            with patch("app.adapters.linkedin.httpx.AsyncClient") as mock_cls:
                client = AsyncMock()
                client.post.return_value = bad_vid_init
                mock_cls.return_value.__aenter__.return_value = client
                bad_vid_res = _run_coro(
                    adapter.publish(
                        PublishPayload(
                            caption="Bad Vid URL",
                            hashtags=[],
                            media_type="video",
                            media_path=vid_path,
                            media_mime="video/mp4",
                            duration_seconds=10.0,
                        )
                    )
                )
            self.assertFalse(bad_vid_res.success)
            self.assertIn("https", bad_vid_res.error_message.lower())
            client.put.assert_not_called()

    def test_media_workflow_401_and_polling_failure_never_creates_post(self) -> None:
        with patch.dict(os.environ, self._base_env(), clear=False):
            get_settings.cache_clear()
            self._insert_oauth_account(token="oauth_media_401_tok")
            adapter = LinkedInAdapter()
            settings = get_settings()

            img_path = settings.variants_dir / "li_401_img.jpg"
            img_path.write_bytes(_make_jpeg_bytes())
            vid_path = settings.variants_dir / "li_401_vid.mp4"
            vid_path.write_bytes(_make_mp4_bytes(2048))

            # 4) Image upload PUT returns HTTP 401
            init_img = MagicMock(status_code=200)
            init_img.json.return_value = {
                "value": {"uploadUrl": "https://cdn.linkedin.example/img", "image": "urn:li:image:1"}
            }
            resp_401 = MagicMock(status_code=401, headers={})
            with patch("app.adapters.linkedin.httpx.AsyncClient") as mock_cls:
                client = AsyncMock()
                client.post.return_value = init_img
                client.put.return_value = resp_401
                mock_cls.return_value.__aenter__.return_value = client
                res = _run_coro(
                    adapter.publish(
                        PublishPayload(caption="Img", hashtags=[], media_type="image", media_path=img_path, media_mime="image/jpeg")
                    )
                )
            self.assertFalse(res.success)
            self.assertIn("401", res.error_message)
            self.assertEqual(client.post.call_count, 1)  # /rest/posts never called

            init_vid = MagicMock(status_code=200)
            init_vid.json.return_value = {
                "value": {
                    "video": "urn:li:video:2",
                    "uploadToken": "tok",
                    "uploadInstructions": [{"uploadUrl": "https://cdn.linkedin.example/v1", "firstByte": 0, "lastByte": 2047}],
                }
            }
            put_ok = MagicMock(status_code=201, headers={"ETag": '"e1"'})

            # 5) Video chunk upload PUT returns HTTP 401
            with patch("app.adapters.linkedin.httpx.AsyncClient") as mock_cls:
                client = AsyncMock()
                client.post.return_value = init_vid
                client.put.return_value = resp_401
                mock_cls.return_value.__aenter__.return_value = client
                res = _run_coro(
                    adapter.publish(
                        PublishPayload(caption="Vid", hashtags=[], media_type="video", media_path=vid_path, media_mime="video/mp4", duration_seconds=10.0)
                    )
                )
            self.assertFalse(res.success)
            self.assertIn("401", res.error_message)
            self.assertEqual(client.post.call_count, 1)

            # 6) Video finalization returns HTTP 401
            with patch("app.adapters.linkedin.httpx.AsyncClient") as mock_cls:
                client = AsyncMock()
                client.post.side_effect = [init_vid, resp_401]
                client.put.return_value = put_ok
                mock_cls.return_value.__aenter__.return_value = client
                res = _run_coro(
                    adapter.publish(
                        PublishPayload(caption="Vid", hashtags=[], media_type="video", media_path=vid_path, media_mime="video/mp4", duration_seconds=10.0)
                    )
                )
            self.assertFalse(res.success)
            self.assertIn("401", res.error_message)
            self.assertEqual(client.post.call_count, 2)  # init + finalize only, never /rest/posts

            # 7 & 8) Video polling returns HTTP 401 -> stops immediately and NEVER creates post
            fin_ok = MagicMock(status_code=200)
            with patch("app.adapters.linkedin.httpx.AsyncClient") as mock_cls:
                client = AsyncMock()
                client.post.side_effect = [init_vid, fin_ok]
                client.put.return_value = put_ok
                client.get.return_value = resp_401
                mock_cls.return_value.__aenter__.return_value = client
                res = _run_coro(
                    adapter.publish(
                        PublishPayload(caption="Vid", hashtags=[], media_type="video", media_path=vid_path, media_mime="video/mp4", duration_seconds=10.0)
                    )
                )
            self.assertFalse(res.success)
            self.assertIn("401", res.error_message)
            self.assertEqual(client.get.call_count, 1)
            self.assertEqual(client.post.call_count, 2)  # never calls /rest/posts

            # 8b) Video polling never confirms AVAILABLE (stays PROCESSING) -> fails, never calls /rest/posts
            still_processing = MagicMock(status_code=200)
            still_processing.json.return_value = {"status": "PROCESSING"}
            with (
                patch("app.adapters.linkedin.asyncio.sleep", new_callable=AsyncMock),
                patch("app.adapters.linkedin.httpx.AsyncClient") as mock_cls,
            ):
                client = AsyncMock()
                client.post.side_effect = [init_vid, fin_ok]
                client.put.return_value = put_ok
                client.get.return_value = still_processing
                mock_cls.return_value.__aenter__.return_value = client
                res = _run_coro(
                    adapter.publish(
                        PublishPayload(caption="Vid", hashtags=[], media_type="video", media_path=vid_path, media_mime="video/mp4", duration_seconds=10.0)
                    )
                )
            self.assertFalse(res.success)
            self.assertIn("readiness", res.error_message.lower())
            self.assertEqual(client.post.call_count, 2)

    def test_error_callback_requires_valid_state_and_sanitizes_reasons(self) -> None:
        with patch.dict(
            os.environ,
            {**self._base_env(), "FRONTEND_ORIGIN": "  http://localhost:5173/  "},
            clear=False,
        ):
            get_settings.cache_clear()

            # 9a) Missing state with error= must be rejected cleanly without echoing error_description
            r_missing = _run_coro(
                linkedin_auth_callback(
                    error="access_denied",
                    error_description="Phishing fake prompt https://evil.test",
                    state=None,
                )
            )
            loc = r_missing.headers["location"]
            self.assertTrue(loc.startswith("http://localhost:5173/?"))
            self.assertEqual(parse_qs(urlparse(loc).query)["reason"], ["invalid_state"])
            self.assertNotIn("Phishing", loc)
            self.assertNotIn("evil.test", loc)

            # 9b) Forged/invalid state with error=
            r_forged = _run_coro(
                linkedin_auth_callback(
                    error="access_denied",
                    error_description="Raw provider text",
                    state="forged_state_value_1234567890",
                )
            )
            self.assertEqual(parse_qs(urlparse(r_forged.headers["location"]).query)["reason"], ["invalid_state"])
            self.assertNotIn("Raw provider text", r_forged.headers["location"])

            # 9c) Expired state with error=
            exp_state = create_oauth_state()
            past_iso = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
            with get_conn() as conn:
                conn.execute("UPDATE oauth_states SET expires_at = ? WHERE state = ?", (past_iso, exp_state))
                conn.commit()
            r_expired = _run_coro(
                linkedin_auth_callback(
                    error="access_denied",
                    error_description="Should not appear",
                    state=exp_state,
                )
            )
            self.assertEqual(parse_qs(urlparse(r_expired.headers["location"]).query)["reason"], ["state_expired"])
            self.assertNotIn("Should not appear", r_expired.headers["location"])

            # 9d) Replayed valid denial state must fail on replay
            valid_state = create_oauth_state()
            r_first = _run_coro(
                linkedin_auth_callback(
                    error="custom_unknown_error",
                    error_description="Sensitive detail",
                    state=valid_state,
                )
            )
            self.assertEqual(parse_qs(urlparse(r_first.headers["location"]).query)["reason"], ["provider_error"])
            self.assertNotIn("custom_unknown_error", r_first.headers["location"])
            self.assertNotIn("Sensitive detail", r_first.headers["location"])

            r_replay = _run_coro(linkedin_auth_callback(error="access_denied", state=valid_state))
            self.assertEqual(parse_qs(urlparse(r_replay.headers["location"]).query)["reason"], ["invalid_state"])

            # 10) Token endpoint error_description never leaks in frontend redirect URL
            tok_state = create_oauth_state()
            err_tok = MagicMock(status_code=400)
            err_tok.json.return_value = {
                "error": "invalid_grant",
                "error_description": "SECRET_RAW_PROVIDER_DESC_XYZ",
            }
            with patch("app.services.linkedin_oauth.httpx.AsyncClient") as mock_cls:
                client = AsyncMock()
                client.post.return_value = err_tok
                mock_cls.return_value.__aenter__.return_value = client
                r_tok = _run_coro(linkedin_auth_callback(code="c1", state=tok_state))
            loc_tok = r_tok.headers["location"]
            self.assertEqual(parse_qs(urlparse(loc_tok).query)["reason"], ["provider_error"])
            self.assertNotIn("SECRET_RAW_PROVIDER_DESC_XYZ", loc_tok)

    def test_malformed_json_and_publish_failure_never_leaves_draft_publishing(self) -> None:
        with patch.dict(os.environ, self._base_env(), clear=False):
            get_settings.cache_clear()
            self._insert_oauth_account(token="oauth_json_resilience_tok")
            adapter = LinkedInAdapter()

            # 11a) Malformed JSON on 201 /rest/posts response -> failed PublishResult, no uncaught exception
            bad_post = MagicMock(
                status_code=201,
                headers={"content-type": "application/json"},
                text="{not-valid-json",
            )
            bad_post.json.side_effect = ValueError("Expecting property name")
            with patch("app.adapters.linkedin.httpx.AsyncClient") as mock_cls:
                client = AsyncMock()
                client.post.return_value = bad_post
                mock_cls.return_value.__aenter__.return_value = client
                res1 = _run_coro(adapter.publish(PublishPayload(caption="Hello", hashtags=[])))
            self.assertFalse(res1.success)
            self.assertIn("malformed", res1.error_message.lower())

            # 11b) Unexpected non-dict JSON structure on image init
            settings = get_settings()
            img_path = settings.variants_dir / "malformed_img.jpg"
            img_path.write_bytes(_make_jpeg_bytes())
            weird_init = MagicMock(status_code=200)
            weird_init.json.return_value = ["unexpected-list"]
            with patch("app.adapters.linkedin.httpx.AsyncClient") as mock_cls:
                client = AsyncMock()
                client.post.return_value = weird_init
                mock_cls.return_value.__aenter__.return_value = client
                res2 = _run_coro(
                    adapter.publish(
                        PublishPayload(caption="Img", hashtags=[], media_type="image", media_path=img_path, media_mime="image/jpeg")
                    )
                )
            self.assertFalse(res2.success)
            self.assertIn("malformed", res2.error_message.lower())

            # 12) Publishing failure via publish_post_platforms never leaves draft stuck in 'publishing'
            post_id = new_id()
            now = utc_now_iso()
            with get_conn() as conn:
                conn.execute(
                    "INSERT INTO posts (id, topic, source_text, tone_preference, status, created_at, updated_at) VALUES (?, 'T', 'S', 'auto', 'awaiting_approval', ?, ?)",
                    (post_id, now, now),
                )
                conn.execute(
                    "INSERT INTO platform_drafts (id, post_id, platform, caption, hashtags, tone, call_to_action, approved, status, updated_at) VALUES (?, ?, 'linkedin', 'Cap', '[]', 'Pro', '', 0, 'awaiting_approval', ?)",
                    (new_id(), post_id, now),
                )
                conn.commit()
            set_platform_approval(post_id, "linkedin", ApprovalUpdate(approved=True))

            with patch("app.adapters.linkedin.httpx.AsyncClient") as mock_cls:
                client = AsyncMock()
                client.post.return_value = bad_post
                mock_cls.return_value.__aenter__.return_value = client
                updated = _run_coro(publish_post_platforms(post_id, ["linkedin"]))
            self.assertEqual(updated["status"], "failed")
            self.assertEqual(updated["platforms"][0]["status"], "failed")
            self.assertTrue(updated["platforms"][0]["error_message"])

    def test_status_and_health_consistency_for_decrypt_error_and_missing_scope(self) -> None:
        # 13a) Missing w_member_social scope: signed_in=True, publishing_ready=False, consistent in /status and /health
        with patch.dict(os.environ, self._base_env(), clear=False):
            get_settings.cache_clear()
            self._insert_oauth_account(scopes="openid profile")
            st_scope = linkedin_auth_status()
            hl_scope = health_check()["platforms"]["linkedin"]

            self.assertTrue(st_scope["signed_in"])
            self.assertTrue(hl_scope["signed_in"])
            self.assertFalse(st_scope["publishing_ready"])
            self.assertFalse(hl_scope["publishing_ready"])
            self.assertFalse(st_scope["connected"])
            self.assertFalse(hl_scope["connected"])
            self.assertEqual(st_scope["missing_scopes"], ["w_member_social"])
            self.assertEqual(hl_scope["missing_scopes"], ["w_member_social"])
            self.assertTrue(st_scope["reconnect_required"])
            self.assertTrue(hl_scope["reconnect_required"])

        # 13b) Wrong/invalid TOKEN_ENCRYPTION_KEY: /status and /health both report decrypt_error, signed_in=False, connected=False
        linkedin_auth_disconnect()
        with patch.dict(os.environ, self._base_env(), clear=False):
            get_settings.cache_clear()
            self._insert_oauth_account(token="encrypted_with_key_1", scopes="openid profile w_member_social")

        other_key = Fernet.generate_key().decode("utf-8")
        with patch.dict(os.environ, {**self._base_env(), "TOKEN_ENCRYPTION_KEY": other_key}, clear=False):
            get_settings.cache_clear()
            st_dec = linkedin_auth_status()
            hl_dec = health_check()["platforms"]["linkedin"]

            self.assertEqual(st_dec["source"], "decrypt_error")
            self.assertEqual(hl_dec["source"], "decrypt_error")
            self.assertFalse(st_dec["signed_in"])
            self.assertFalse(hl_dec["signed_in"])
            self.assertFalse(st_dec["connected"])
            self.assertFalse(hl_dec["connected"])
            self.assertFalse(st_dec["publishing_ready"])
            self.assertFalse(hl_dec["publishing_ready"])
            self.assertTrue(st_dec["reconnect_required"])
            self.assertTrue(hl_dec["reconnect_required"])
            self.assertIn("TOKEN_ENCRYPTION_KEY", hl_dec["missing"])
            self.assertNotIn(other_key, str(st_dec))
            self.assertNotIn(other_key, str(hl_dec))


if __name__ == "__main__":
    unittest.main()
