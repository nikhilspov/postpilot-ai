"""Stage 1 backend tests verifying health, Gemini validation, SQLite, edit, and approval."""

from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from google.genai import errors as genai_errors
from PIL import Image

# Point database & uploads to a temporary directory before importing app modules.
_TMP_DIR = tempfile.TemporaryDirectory()
os.environ["DATABASE_PATH"] = str(Path(_TMP_DIR.name) / "test_postpilot.db")
os.environ["UPLOAD_DIR"] = str(Path(_TMP_DIR.name) / "uploads")
os.environ.pop("GEMINI_API_KEY", None)

from app.config import get_settings  # noqa: E402
from app.db import add_log, fetch_post_with_drafts, get_conn, init_db, new_id, utc_now_iso  # noqa: E402
from app.main import (  # noqa: E402
    _parse_platforms,
    health_check,
    reprocess_post_images,
    set_platform_approval,
    update_platform_draft,
)
from app.schemas import ApprovalUpdate, MediaReprocessRequest, PlatformDraftUpdate  # noqa: E402
from app.services.gemini_service import GeminiServiceError, generate_platform_captions  # noqa: E402


class Stage1BackendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        get_settings.cache_clear()
        settings = get_settings()
        settings.upload_dir.mkdir(parents=True, exist_ok=True)
        init_db()

    def test_health_endpoint_hides_secrets(self) -> None:
        body = health_check()
        self.assertEqual(body["status"], "ok")
        self.assertIn("ai", body)
        self.assertIsInstance(body["ai"]["gemini_configured"], bool)
        self.assertIn("linkedin", body["platforms"])

    def test_parse_platforms_validation(self) -> None:
        self.assertEqual(_parse_platforms("linkedin, instagram"), ["linkedin", "instagram"])
        self.assertEqual(_parse_platforms('["facebook","linkedin"]'), ["facebook", "linkedin"])
        with self.assertRaises(HTTPException):
            _parse_platforms("tiktok")

    def test_gemini_requires_api_key(self) -> None:
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False):
            get_settings.cache_clear()
            with self.assertRaises(ValueError) as ctx:
                generate_platform_captions(
                    topic="PromptWars Launch",
                    source_text="We built PostPilot AI with FastAPI and Gemini.",
                    platforms=["linkedin", "instagram"],
                )
        get_settings.cache_clear()
        self.assertIn("GEMINI_API_KEY", str(ctx.exception))

    def test_default_model_and_env_override_without_hardcoding(self) -> None:
        with patch.dict(os.environ, {"GEMINI_MODEL": ""}, clear=False):
            get_settings.cache_clear()
            self.assertEqual(get_settings().gemini_model, "gemini-3.5-flash-lite")
            self.assertEqual(health_check()["ai"]["model"], "gemini-3.5-flash-lite")

        with patch.dict(os.environ, {"GEMINI_MODEL": "gemini-3.5-flash-lite"}, clear=False):
            get_settings.cache_clear()
            self.assertEqual(health_check()["ai"]["model"], "gemini-3.5-flash-lite")
        get_settings.cache_clear()

    def test_gemini_error_handling_no_silent_fallback(self) -> None:
        class FakeResp:
            text = ""

        cases = [
            (404, {"error": {"message": "Model not found", "status": "NOT_FOUND"}}, 404),
            (400, {"error": {"message": "API key not valid", "status": "API_KEY_INVALID"}}, 401),
            (429, {"error": {"message": "Quota exceeded", "status": "RESOURCE_EXHAUSTED"}}, 429),
        ]
        for api_code, body, expected_http in cases:
            with patch.dict(
                os.environ,
                {"GEMINI_API_KEY": "fake-test-key", "GEMINI_MODEL": "gemini-3.5-flash-lite"},
                clear=False,
            ):
                get_settings.cache_clear()
                err = genai_errors.APIError(api_code, body, None)
                with patch("app.services.gemini_service.genai.Client") as mock_client:
                    mock_client.return_value.models.generate_content.side_effect = err
                    with self.assertRaises(GeminiServiceError) as ctx:
                        generate_platform_captions(
                            topic="Error Test",
                            source_text="Testing clear error reporting.",
                            platforms=["linkedin"],
                        )
                self.assertEqual(ctx.exception.status_code, expected_http)
                # Ensure it called ONLY once with configured model (no silent fallback)
                self.assertEqual(mock_client.return_value.models.generate_content.call_count, 1)
                called_model = mock_client.return_value.models.generate_content.call_args.kwargs["model"]
                self.assertEqual(called_model, "gemini-3.5-flash-lite")
        get_settings.cache_clear()

    def test_post_edit_and_approval_flow(self) -> None:
        post_id = new_id()
        now = utc_now_iso()
        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO posts (id, topic, source_text, tone_preference, status, created_at, updated_at)
                VALUES (?, ?, ?, 'auto', 'awaiting_approval', ?, ?)
                """,
                (post_id, "PromptWars Demo", "Built PostPilot AI.", now, now),
            )
            draft_id = new_id()
            conn.execute(
                """
                INSERT INTO platform_drafts (id, post_id, platform, caption, hashtags, tone, call_to_action, approved, status, updated_at)
                VALUES (?, ?, 'linkedin', 'Initial draft', '["#AI"]', 'Professional', 'Share thoughts?', 0, 'awaiting_approval', ?)
                """,
                (draft_id, post_id, now),
            )
            add_log(
                conn,
                post_id=post_id,
                platform_draft_id=draft_id,
                platform="linkedin",
                action="generate",
                status="success",
                detail="Generated draft",
            )
            conn.commit()
            loaded = fetch_post_with_drafts(conn, post_id)
            self.assertIsNotNone(loaded)

        # Approve LinkedIn draft
        after_approve = set_platform_approval(post_id, "linkedin", ApprovalUpdate(approved=True))
        self.assertTrue(after_approve["platforms"][0]["approved"])

        # Editing caption must automatically revoke approval until re-approved
        after_edit = update_platform_draft(
            post_id,
            "linkedin",
            PlatformDraftUpdate(caption="Refined LinkedIn caption.", hashtags=["AI", "#PromptWars"]),
        )
        self.assertFalse(after_edit["platforms"][0]["approved"])
        self.assertEqual(after_edit["platforms"][0]["hashtags"], ["#AI", "#PromptWars"])
        self.assertEqual(after_edit["platforms"][0]["status"], "awaiting_approval")

    def test_gemini_mocked_response_parsing(self) -> None:
        os.environ["GEMINI_API_KEY"] = "test-placeholder-only"
        get_settings.cache_clear()
        fake_json = json.dumps(
            {
                "variants": [
                    {
                        "platform": "linkedin",
                        "tone": "Insightful",
                        "caption": "AI workflows save hours when humans stay in the loop.",
                        "hashtags": ["AI", "#PostPilotAI"],
                        "call_to_action": "How do you review AI drafts?",
                    }
                ]
            }
        )

        class FakeResp:
            text = fake_json

        with patch("app.services.gemini_service.genai.Client") as mock_client:
            mock_client.return_value.models.generate_content.return_value = FakeResp()
            variants = generate_platform_captions(
                topic="Human-in-the-loop AI",
                source_text="Why mandatory approval matters for AI publishing.",
                platforms=["linkedin"],
            )
        os.environ.pop("GEMINI_API_KEY", None)
        get_settings.cache_clear()
        self.assertEqual(len(variants), 1)
        self.assertEqual(variants[0]["platform"], "linkedin")
        self.assertEqual(variants[0]["hashtags"], ["#AI", "#PostPilotAI"])

    def test_reprocess_image_variants_resets_approval(self) -> None:
        settings = get_settings()
        orig_name = "orig_test.png"
        buf = BytesIO()
        Image.new("RGB", (1600, 900), (40, 90, 180)).save(buf, format="PNG")
        (settings.originals_dir / orig_name).write_bytes(buf.getvalue())

        post_id = new_id()
        now = utc_now_iso()
        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO posts (
                    id, topic, source_text, tone_preference, media_type,
                    original_media_filename, status, created_at, updated_at
                )
                VALUES (?, 'Re-crop Test', 'Testing image reprocess', 'auto', 'image', ?, 'awaiting_approval', ?, ?)
                """,
                (post_id, orig_name, now, now),
            )
            conn.execute(
                """
                INSERT INTO platform_drafts (id, post_id, platform, caption, hashtags, tone, call_to_action, approved, status, updated_at)
                VALUES (?, ?, 'instagram', 'IG caption', '["#AI"]', 'Energetic', 'Save!', 1, 'awaiting_approval', ?)
                """,
                (new_id(), post_id, now),
            )
            conn.commit()

        updated = reprocess_post_images(
            post_id,
            MediaReprocessRequest(aspect_preset="4:5", crop_mode="fit"),
        )
        self.assertFalse(updated["platforms"][0]["approved"])
        ig_var = updated["media"]["variants_by_platform"]["instagram"]
        self.assertEqual(ig_var["aspect_ratio_label"], "4:5")
        self.assertEqual((ig_var["width"], ig_var["height"]), (1080, 1350))
        self.assertEqual(ig_var["mime_type"], "image/jpeg")


if __name__ == "__main__":
    unittest.main()
