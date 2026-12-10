"""Unit tests for Fernet token encryption and additive OAuth SQLite schema."""

from contextlib import closing
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from cryptography.fernet import Fernet

_TMP_DIR = tempfile.TemporaryDirectory()
os.environ["DATABASE_PATH"] = str(Path(_TMP_DIR.name) / "test_oauth_foundation.db")
os.environ["UPLOAD_DIR"] = str(Path(_TMP_DIR.name) / "uploads")

from app.config import get_settings  # noqa: E402
from app.db import init_db, new_id, utc_now_iso  # noqa: E402
from app.services.token_crypto import (  # noqa: E402
    TokenEncryptionError,
    decrypt_token,
    encrypt_token,
)


class TokenCryptoAndDbTests(unittest.TestCase):
    def setUp(self) -> None:
        get_settings.cache_clear()

    def tearDown(self) -> None:
        get_settings.cache_clear()

    def test_encrypt_and_decrypt_round_trip(self) -> None:
        key = Fernet.generate_key().decode("utf-8")
        sample_token = "sample_oauth_bearer_secret_12345"

        with patch.dict(os.environ, {"TOKEN_ENCRYPTION_KEY": key}, clear=False):
            get_settings.cache_clear()
            encrypted = encrypt_token(sample_token)
            self.assertNotEqual(encrypted, sample_token)
            self.assertNotIn(sample_token, encrypted)

            decrypted = decrypt_token(encrypted)
            self.assertEqual(decrypted, sample_token)

    def test_wrong_key_cannot_decrypt_and_does_not_leak_secrets(self) -> None:
        key_a = Fernet.generate_key().decode("utf-8")
        key_b = Fernet.generate_key().decode("utf-8")
        sample_token = "private_linkedin_token_xyz"

        with patch.dict(os.environ, {"TOKEN_ENCRYPTION_KEY": key_a}, clear=False):
            get_settings.cache_clear()
            encrypted = encrypt_token(sample_token)

        with patch.dict(os.environ, {"TOKEN_ENCRYPTION_KEY": key_b}, clear=False):
            get_settings.cache_clear()
            with self.assertRaises(TokenEncryptionError) as ctx:
                decrypt_token(encrypted)

        msg = str(ctx.exception)
        self.assertNotIn(key_a, msg)
        self.assertNotIn(key_b, msg)
        self.assertNotIn(sample_token, msg)
        self.assertNotIn(encrypted, msg)

    def test_missing_or_invalid_encryption_key_fails_safely(self) -> None:
        with patch.dict(os.environ, {"TOKEN_ENCRYPTION_KEY": ""}, clear=False):
            get_settings.cache_clear()
            with self.assertRaises(TokenEncryptionError) as missing_ctx:
                encrypt_token("abc")
        self.assertIn("TOKEN_ENCRYPTION_KEY", str(missing_ctx.exception))

        bad_key = "not-a-valid-fernet-key-secret"
        with patch.dict(os.environ, {"TOKEN_ENCRYPTION_KEY": bad_key}, clear=False):
            get_settings.cache_clear()
            with self.assertRaises(TokenEncryptionError) as bad_ctx:
                encrypt_token("abc")
        self.assertNotIn(bad_key, str(bad_ctx.exception))

    def test_init_db_creates_new_tables_and_preserves_existing_data(self) -> None:
        # First initialize and seed pre-existing post data
        init_db()
        db_path = get_settings().database_path
        post_id = new_id()
        draft_id = new_id()
        now = utc_now_iso()

        with closing(sqlite3.connect(db_path)) as conn:
            conn.execute(
                """
                INSERT INTO posts (id, topic, source_text, tone_preference, status, created_at, updated_at)
                VALUES (?, 'Existing Topic', 'Existing brief', 'auto', 'awaiting_approval', ?, ?)
                """,
                (post_id, now, now),
            )
            conn.execute(
                """
                INSERT INTO platform_drafts (id, post_id, platform, caption, hashtags, tone, call_to_action, approved, status, updated_at)
                VALUES (?, ?, 'linkedin', 'Keep me safe', '["#AI"]', 'Pro', 'Share', 1, 'awaiting_approval', ?)
                """,
                (draft_id, post_id, now),
            )
            conn.commit()

        # Re-running init_db() must be idempotent and keep existing rows intact
        init_db()

        with closing(sqlite3.connect(db_path)) as conn:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            self.assertTrue(
                {
                    "posts",
                    "platform_drafts",
                    "media_variants",
                    "publish_logs",
                    "connected_accounts",
                    "oauth_states",
                }.issubset(tables)
            )

            ca_cols = {
                row[1]
                for row in conn.execute("PRAGMA table_info(connected_accounts)").fetchall()
            }
            self.assertEqual(
                ca_cols,
                {
                    "id",
                    "provider",
                    "account_id",
                    "author_urn",
                    "display_name",
                    "scopes",
                    "encrypted_access_token",
                    "encrypted_refresh_token",
                    "expires_at",
                    "connected_at",
                    "updated_at",
                },
            )

            os_cols = {
                row[1] for row in conn.execute("PRAGMA table_info(oauth_states)").fetchall()
            }
            self.assertEqual(os_cols, {"state", "provider", "expires_at", "created_at"})

            saved_post = conn.execute("SELECT topic FROM posts WHERE id = ?", (post_id,)).fetchone()
            saved_draft = conn.execute(
                "SELECT caption, approved FROM platform_drafts WHERE id = ?", (draft_id,)
            ).fetchone()
            self.assertEqual(saved_post[0], "Existing Topic")
            self.assertEqual(saved_draft[0], "Keep me safe")
            self.assertEqual(saved_draft[1], 1)


if __name__ == "__main__":
    unittest.main()
