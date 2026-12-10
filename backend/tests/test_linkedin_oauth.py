"""Unit tests for LinkedIn OAuth configuration, security hardening, concurrency, and fallback."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlparse

from cryptography.fernet import Fernet
import httpx

_TMP_DIR = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_PATH"] = str(Path(_TMP_DIR.name) / "test_linkedin_oauth.db")
os.environ["UPLOAD_DIR"] = str(Path(_TMP_DIR.name) / "uploads")

from app.config import get_settings  # noqa: E402
from app.db import get_conn, init_db, new_id, utc_now_iso  # noqa: E402
from app.services.linkedin_oauth import (  # noqa: E402
    LinkedInOAuthError,
    build_authorization_url,
    complete_oauth_callback,
    consume_oauth_state,
    create_oauth_state,
    disconnect_linkedin_account,
    get_active_linkedin_credentials,
    get_linkedin_connection_status,
)
from app.services.token_crypto import decrypt_token  # noqa: E402


def _run_coro(coro):
    """Drive a coroutine whose awaits resolve immediately without creating an OS socketpair."""
    try:
        coro.send(None)
    except StopIteration as stop:
        return stop.value
    raise AssertionError("Coroutine suspended unexpectedly on real I/O in mocked unit test.")


class LinkedInOAuthServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.fernet_key = Fernet.generate_key().decode("utf-8")
        cls._prev_db = os.environ.get("DATABASE_PATH")
        cls._prev_upload = os.environ.get("UPLOAD_DIR")
        os.environ["DATABASE_PATH"] = str(Path(_TMP_DIR.name) / "test_linkedin_oauth.db")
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
        os.environ["DATABASE_PATH"] = str(Path(_TMP_DIR.name) / "test_linkedin_oauth.db")
        os.environ["UPLOAD_DIR"] = str(Path(_TMP_DIR.name) / "uploads")
        get_settings.cache_clear()
        init_db()
        with get_conn() as conn:
            conn.execute("DELETE FROM connected_accounts")
            conn.execute("DELETE FROM oauth_states")
            conn.commit()

    def _oauth_env(self) -> dict[str, str]:
        return {
            "LINKEDIN_CLIENT_ID": "test_li_client_id",
            "LINKEDIN_CLIENT_SECRET": "test_li_client_secret_value",
            "LINKEDIN_REDIRECT_URI": "http://127.0.0.1:8001/api/auth/linkedin/callback",
            "LINKEDIN_OAUTH_SCOPES": "openid profile w_member_social",
            "TOKEN_ENCRYPTION_KEY": self.fernet_key,
            "LINKEDIN_ACCESS_TOKEN": "",
            "LINKEDIN_AUTHOR_URN": "",
        }

    def test_oauth_readiness_requires_valid_encryption_key(self) -> None:
        base = self._oauth_env()

        with patch.dict(os.environ, {**base, "TOKEN_ENCRYPTION_KEY": ""}, clear=False):
            get_settings.cache_clear()
            self.assertFalse(get_settings().token_encryption_configured)
            self.assertFalse(get_settings().linkedin_oauth_configured)
            self.assertFalse(get_linkedin_connection_status()["oauth_configured"])

        with patch.dict(os.environ, {**base, "TOKEN_ENCRYPTION_KEY": "bad-key"}, clear=False):
            get_settings.cache_clear()
            self.assertFalse(get_settings().token_encryption_configured)
            self.assertFalse(get_settings().linkedin_oauth_configured)
            with self.assertRaises(LinkedInOAuthError) as ctx:
                build_authorization_url()
            self.assertNotIn("bad-key", str(ctx.exception))

        with patch.dict(os.environ, base, clear=False):
            get_settings.cache_clear()
            self.assertTrue(get_settings().linkedin_oauth_configured)

    def test_missing_oauth_configuration_fails_cleanly(self) -> None:
        with patch.dict(
            os.environ,
            {
                "LINKEDIN_CLIENT_ID": "",
                "LINKEDIN_CLIENT_SECRET": "",
                "TOKEN_ENCRYPTION_KEY": self.fernet_key,
            },
            clear=False,
        ):
            get_settings.cache_clear()
            with self.assertRaises(LinkedInOAuthError) as ctx:
                build_authorization_url()
        self.assertIn("LINKEDIN_CLIENT_ID", str(ctx.exception))
        self.assertIn("LINKEDIN_CLIENT_SECRET", str(ctx.exception))

    def test_build_authorization_url_stores_state_and_omits_secret(self) -> None:
        with patch.dict(os.environ, self._oauth_env(), clear=False):
            get_settings.cache_clear()
            url = build_authorization_url()

        parsed = urlparse(url)
        qs = parse_qs(parsed.query)
        self.assertEqual(parsed.netloc, "www.linkedin.com")
        self.assertEqual(parsed.path, "/oauth/v2/authorization")
        self.assertEqual(qs["response_type"], ["code"])
        self.assertEqual(qs["client_id"], ["test_li_client_id"])
        self.assertEqual(qs["redirect_uri"], ["http://127.0.0.1:8001/api/auth/linkedin/callback"])
        self.assertEqual(qs["scope"], ["openid profile w_member_social"])
        self.assertNotIn("test_li_client_secret_value", url)

        state = qs["state"][0]
        self.assertGreaterEqual(len(state), 32)
        with get_conn() as conn:
            row = conn.execute("SELECT provider FROM oauth_states WHERE state = ?", (state,)).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["provider"], "linkedin")

    def test_state_is_single_use_and_rejects_expired_and_naive_timestamps(self) -> None:
        state = create_oauth_state()
        consume_oauth_state(state)

        with self.assertRaises(LinkedInOAuthError):
            consume_oauth_state(state)

        # Expired state must fail
        expired_state = create_oauth_state()
        past_iso = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        with get_conn() as conn:
            conn.execute(
                "UPDATE oauth_states SET expires_at = ? WHERE state = ?",
                (past_iso, expired_state),
            )
            conn.commit()
        with self.assertRaises(LinkedInOAuthError) as ctx:
            consume_oauth_state(expired_state)
        self.assertIn("expired", str(ctx.exception).lower())

        # Timezone-naive future state timestamp is handled safely without TypeError
        naive_state = create_oauth_state()
        naive_future = (datetime.now(timezone.utc) + timedelta(minutes=5)).replace(tzinfo=None).isoformat()
        with get_conn() as conn:
            conn.execute(
                "UPDATE oauth_states SET expires_at = ? WHERE state = ?",
                (naive_future, naive_state),
            )
            conn.commit()
        consume_oauth_state(naive_state)

    def test_concurrent_oauth_state_consumption_allows_exactly_one_winner(self) -> None:
        state = create_oauth_state()
        results: list[str] = []

        def attempt(_idx: int) -> str:
            try:
                consume_oauth_state(state)
                return "ok"
            except LinkedInOAuthError:
                return "rejected"

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(attempt, range(6)))

        self.assertEqual(results.count("ok"), 1)
        self.assertEqual(results.count("rejected"), 5)

    def test_complete_oauth_callback_encrypts_access_and_refresh_tokens(self) -> None:
        with patch.dict(os.environ, self._oauth_env(), clear=False):
            get_settings.cache_clear()
            auth_url = build_authorization_url()
            state = parse_qs(urlparse(auth_url).query)["state"][0]

            token_resp = MagicMock(status_code=200, headers={"content-type": "application/json"})
            token_resp.json.return_value = {
                "access_token": "real_li_secret_token_987",
                "refresh_token": "real_li_refresh_secret_456",
                "expires_in": 5184000,
                "scope": "openid profile w_member_social",
            }
            userinfo_resp = MagicMock(status_code=200, text='{"sub":"abc999","name":"Nikhil S"}')
            userinfo_resp.json.return_value = {"sub": "abc999", "name": "Nikhil S"}

            with patch("app.services.linkedin_oauth.httpx.AsyncClient") as mock_cls:
                client = AsyncMock()
                client.post.return_value = token_resp
                client.get.return_value = userinfo_resp
                mock_cls.return_value.__aenter__.return_value = client

                summary = _run_coro(complete_oauth_callback("auth_code_123", state))

            summary_str = str(summary)
            self.assertNotIn("real_li_secret_token_987", summary_str)
            self.assertNotIn("real_li_refresh_secret_456", summary_str)
            self.assertTrue(summary["connected"])
            self.assertTrue(summary["publishing_ready"])
            self.assertEqual(summary["author_urn"], "urn:li:person:abc999")
            self.assertEqual(summary["display_name"], "Nikhil S")

            with get_conn() as conn:
                db_row = conn.execute(
                    "SELECT encrypted_access_token, encrypted_refresh_token FROM connected_accounts WHERE provider = 'linkedin'"
                ).fetchone()
            self.assertIsNotNone(db_row)
            self.assertNotEqual(db_row["encrypted_access_token"], "real_li_secret_token_987")
            self.assertNotIn("real_li_secret_token_987", db_row["encrypted_access_token"])
            self.assertIsNotNone(db_row["encrypted_refresh_token"])
            self.assertNotEqual(db_row["encrypted_refresh_token"], "real_li_refresh_secret_456")
            self.assertEqual(decrypt_token(db_row["encrypted_refresh_token"]), "real_li_refresh_secret_456")

            status = get_linkedin_connection_status()
            self.assertTrue(status["connected"])
            self.assertTrue(status["publishing_ready"])
            self.assertFalse(status["reconnect_required"])
            self.assertEqual(status["source"], "oauth")
            self.assertNotIn("real_li_secret_token_987", str(status))

            token, urn, source = get_active_linkedin_credentials()
            self.assertEqual(token, "real_li_secret_token_987")
            self.assertEqual(urn, "urn:li:person:abc999")
            self.assertEqual(source, "oauth")

            self.assertTrue(disconnect_linkedin_account())
            self.assertFalse(get_linkedin_connection_status()["connected"])

    def test_rejects_boolean_expires_in_and_missing_publish_scope(self) -> None:
        with patch.dict(os.environ, self._oauth_env(), clear=False):
            get_settings.cache_clear()

            # 1) Boolean expires_in must be rejected
            state1 = create_oauth_state()
            bool_exp_resp = MagicMock(status_code=200, headers={"content-type": "application/json"})
            bool_exp_resp.json.return_value = {
                "access_token": "tok_bool",
                "expires_in": True,
                "scope": "openid profile w_member_social",
            }
            with patch("app.services.linkedin_oauth.httpx.AsyncClient") as mock_cls:
                client = AsyncMock()
                client.post.return_value = bool_exp_resp
                mock_cls.return_value.__aenter__.return_value = client
                with self.assertRaises(LinkedInOAuthError) as ctx1:
                    _run_coro(complete_oauth_callback("code1", state1))
            self.assertIn("expires_in", str(ctx1.exception))

            # 2) Missing w_member_social scope must be rejected
            state2 = create_oauth_state()
            no_scope_resp = MagicMock(status_code=200, headers={"content-type": "application/json"})
            no_scope_resp.json.return_value = {
                "access_token": "tok_noscope",
                "expires_in": 3600,
                "scope": "openid profile",
            }
            with patch("app.services.linkedin_oauth.httpx.AsyncClient") as mock_cls:
                client = AsyncMock()
                client.post.return_value = no_scope_resp
                mock_cls.return_value.__aenter__.return_value = client
                with self.assertRaises(LinkedInOAuthError) as ctx2:
                    _run_coro(complete_oauth_callback("code2", state2))
            self.assertIn("w_member_social", str(ctx2.exception))
            self.assertEqual(ctx2.exception.status_code, 403)

            # 3) If a DB row exists without w_member_social, status must NOT report publishing readiness
            with get_conn() as conn:
                conn.execute(
                    """
                    INSERT INTO connected_accounts (
                        id, provider, account_id, author_urn, display_name, scopes,
                        encrypted_access_token, expires_at, connected_at, updated_at
                    )
                    VALUES (?, 'linkedin', 'sub1', 'urn:li:person:sub1', 'Test', 'openid profile', 'enc', NULL, ?, ?)
                    """,
                    (new_id(), utc_now_iso(), utc_now_iso()),
                )
                conn.commit()
            status = get_linkedin_connection_status()
            self.assertTrue(status["signed_in"])
            self.assertFalse(status["publishing_ready"])
            self.assertFalse(status["connected"])
            self.assertEqual(status["missing_scopes"], ["w_member_social"])
            token, _urn, source = get_active_linkedin_credentials()
            self.assertIsNone(token)
            self.assertEqual(source, "missing_scope")

    def test_malformed_json_and_http_errors_fail_safely(self) -> None:
        with patch.dict(os.environ, self._oauth_env(), clear=False):
            get_settings.cache_clear()

            # 1) Network error on token exchange
            s1 = create_oauth_state()
            with patch("app.services.linkedin_oauth.httpx.AsyncClient") as mock_cls:
                client = AsyncMock()
                client.post.side_effect = httpx.ConnectError("connection reset")
                mock_cls.return_value.__aenter__.return_value = client
                with self.assertRaises(LinkedInOAuthError) as ctx1:
                    _run_coro(complete_oauth_callback("c1", s1))
            self.assertEqual(ctx1.exception.status_code, 502)
            self.assertNotIn("test_li_client_secret_value", str(ctx1.exception))

            # 2) Malformed JSON on 200 token response
            s2 = create_oauth_state()
            bad_json_token = MagicMock(status_code=200)
            bad_json_token.json.side_effect = ValueError("Expecting value")
            with patch("app.services.linkedin_oauth.httpx.AsyncClient") as mock_cls:
                client = AsyncMock()
                client.post.return_value = bad_json_token
                mock_cls.return_value.__aenter__.return_value = client
                with self.assertRaises(LinkedInOAuthError) as ctx2:
                    _run_coro(complete_oauth_callback("c2", s2))
            self.assertEqual(ctx2.exception.status_code, 502)

            # 3) Malformed JSON on 200 userinfo response
            s3 = create_oauth_state()
            good_token = MagicMock(status_code=200)
            good_token.json.return_value = {
                "access_token": "tok_ok",
                "expires_in": 3600,
                "scope": "openid profile w_member_social",
            }
            bad_userinfo = MagicMock(status_code=200)
            bad_userinfo.json.side_effect = ValueError("<html>bad gateway</html>")
            with patch("app.services.linkedin_oauth.httpx.AsyncClient") as mock_cls:
                client = AsyncMock()
                client.post.return_value = good_token
                client.get.return_value = bad_userinfo
                mock_cls.return_value.__aenter__.return_value = client
                with self.assertRaises(LinkedInOAuthError) as ctx3:
                    _run_coro(complete_oauth_callback("c3", s3))
            self.assertEqual(ctx3.exception.status_code, 502)
            self.assertNotIn("tok_ok", str(ctx3.exception))

    def test_corrupted_expires_at_fails_closed_and_naive_expiry_works(self) -> None:
        with patch.dict(os.environ, self._oauth_env(), clear=False):
            get_settings.cache_clear()
            now = utc_now_iso()
            with get_conn() as conn:
                conn.execute(
                    """
                    INSERT INTO connected_accounts (
                        id, provider, account_id, author_urn, display_name, scopes,
                        encrypted_access_token, expires_at, connected_at, updated_at
                    )
                    VALUES (?, 'linkedin', 'sub1', 'urn:li:person:sub1', 'Test', 'openid profile w_member_social', 'enc', 'not-a-timestamp', ?, ?)
                    """,
                    (new_id(), now, now),
                )
                conn.commit()

            status = get_linkedin_connection_status()
            self.assertTrue(status["expired"])
            self.assertFalse(status["connected"])
            self.assertFalse(status["publishing_ready"])
            self.assertTrue(status["reconnect_required"])

            token, urn, source = get_active_linkedin_credentials()
            self.assertIsNone(token)
            self.assertEqual(urn, "urn:li:person:sub1")
            self.assertEqual(source, "expired_oauth")

    def test_static_env_fallback_preserved(self) -> None:
        env = {
            **self._oauth_env(),
            "LINKEDIN_ACCESS_TOKEN": "static_env_token_abc",
            "LINKEDIN_AUTHOR_URN": "urn:li:person:env_user",
        }
        with patch.dict(os.environ, env, clear=False):
            get_settings.cache_clear()
            status = get_linkedin_connection_status()
            self.assertTrue(status["connected"])
            self.assertTrue(status["publishing_ready"])
            self.assertEqual(status["source"], "env")
            self.assertNotIn("static_env_token_abc", str(status))

            token, urn, source = get_active_linkedin_credentials()
            self.assertEqual(token, "static_env_token_abc")
            self.assertEqual(urn, "urn:li:person:env_user")
            self.assertEqual(source, "env")

    def test_invalid_state_never_calls_token_endpoint_and_invalid_code_fails_safely(self) -> None:
        with patch.dict(os.environ, self._oauth_env(), clear=False):
            get_settings.cache_clear()
            with patch("app.services.linkedin_oauth.httpx.AsyncClient") as mock_cls:
                with self.assertRaises(LinkedInOAuthError):
                    _run_coro(complete_oauth_callback("some_code", "invalid_state_value_1234567890"))
                mock_cls.assert_not_called()

            state = create_oauth_state()
            err_resp = MagicMock(status_code=400, headers={"content-type": "application/json"})
            err_resp.json.return_value = {
                "error": "invalid_grant",
                "error_description": "Authorization code expired",
            }
            with patch("app.services.linkedin_oauth.httpx.AsyncClient") as mock_cls:
                client = AsyncMock()
                client.post.return_value = err_resp
                mock_cls.return_value.__aenter__.return_value = client
                with self.assertRaises(LinkedInOAuthError) as ctx:
                    _run_coro(complete_oauth_callback("bad_code", state))

            msg = str(ctx.exception)
            self.assertIn("invalid or expired authorization code", msg)
            self.assertNotIn("Authorization code expired", msg)
            self.assertNotIn("test_li_client_secret_value", msg)


if __name__ == "__main__":
    unittest.main()
