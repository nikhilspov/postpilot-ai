"""Application configuration loaded strictly from server-side environment variables."""

from functools import lru_cache
from pathlib import Path
import os

from cryptography.fernet import Fernet
from dotenv import load_dotenv

from app.services.media_tools import ExecutableResolution, resolve_executable

BASE_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = BASE_DIR / ".env"

# Load backend/.env if present; never overwrite already-set OS environment variables.
load_dotenv(dotenv_path=ENV_FILE, override=False)


DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"


class Settings:
    """Typed, safe access to backend settings without exposing secrets."""

    def __init__(self) -> None:
        self.app_env: str = os.getenv("APP_ENV", "development")
        self.host: str = os.getenv("HOST", "127.0.0.1")
        self.port: int = int(os.getenv("PORT", "8001"))
        self.frontend_origin: str = os.getenv("FRONTEND_ORIGIN", "http://localhost:5173").strip() or "http://localhost:5173"

        db_raw = os.getenv("DATABASE_PATH", "./data/postpilot.db")
        upload_raw = os.getenv("UPLOAD_DIR", "./uploads")
        self.database_path: Path = (BASE_DIR / db_raw).resolve()
        self.upload_dir: Path = (BASE_DIR / upload_raw).resolve()
        self.originals_dir: Path = self.upload_dir / "originals"
        self.variants_dir: Path = self.upload_dir / "variants"
        self.thumbnails_dir: Path = self.upload_dir / "thumbnails"

        self.gemini_api_key: str = os.getenv("GEMINI_API_KEY", "").strip()
        self.gemini_model: str = os.getenv("GEMINI_MODEL", "").strip() or DEFAULT_GEMINI_MODEL

        self.linkedin_access_token: str = os.getenv("LINKEDIN_ACCESS_TOKEN", "").strip()
        self.linkedin_author_urn: str = os.getenv("LINKEDIN_AUTHOR_URN", "").strip()
        self.linkedin_api_version: str = os.getenv("LINKEDIN_API_VERSION", "202504").strip()
        self.linkedin_client_id: str = os.getenv("LINKEDIN_CLIENT_ID", "").strip()
        self.linkedin_client_secret: str = os.getenv("LINKEDIN_CLIENT_SECRET", "").strip()
        self.linkedin_redirect_uri: str = os.getenv(
            "LINKEDIN_REDIRECT_URI",
            "http://127.0.0.1:8001/api/auth/linkedin/callback",
        ).strip()
        raw_li_scopes = os.getenv(
            "LINKEDIN_OAUTH_SCOPES", "openid profile w_member_social"
        ).strip()
        self.linkedin_oauth_scopes: list[str] = [
            scope for scope in raw_li_scopes.replace(",", " ").split() if scope
        ] or ["openid", "profile", "w_member_social"]

        self.facebook_page_id: str = os.getenv("FACEBOOK_PAGE_ID", "").strip()
        self.facebook_page_access_token: str = os.getenv("FACEBOOK_PAGE_ACCESS_TOKEN", "").strip()

        self.instagram_business_account_id: str = os.getenv("INSTAGRAM_BUSINESS_ACCOUNT_ID", "").strip()
        self.instagram_access_token: str = os.getenv("INSTAGRAM_ACCESS_TOKEN", "").strip()
        self.public_base_url: str = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
        self.token_encryption_key: str = os.getenv("TOKEN_ENCRYPTION_KEY", "").strip()

        self.ffmpeg_resolution: ExecutableResolution = resolve_executable(
            "ffmpeg",
            explicit_value=os.getenv("FFMPEG_PATH", ""),
            env_var_name="FFMPEG_PATH",
        )
        self.ffprobe_resolution: ExecutableResolution = resolve_executable(
            "ffprobe",
            explicit_value=os.getenv("FFPROBE_PATH", ""),
            env_var_name="FFPROBE_PATH",
        )
        self.ffmpeg_path: str | None = self.ffmpeg_resolution.path
        self.ffprobe_path: str | None = self.ffprobe_resolution.path

    @property
    def gemini_configured(self) -> bool:
        return bool(self.gemini_api_key)

    @property
    def token_encryption_configured(self) -> bool:
        if not self.token_encryption_key:
            return False
        try:
            Fernet(self.token_encryption_key.encode("utf-8"))
            return True
        except (ValueError, TypeError):
            return False

    @property
    def linkedin_oauth_configured(self) -> bool:
        return bool(
            self.linkedin_client_id
            and self.linkedin_client_secret
            and self.linkedin_redirect_uri
            and self.token_encryption_configured
        )

    @property
    def media_capabilities(self) -> dict[str, object]:
        diagnostics = [
            msg
            for msg in (
                self.ffmpeg_resolution.diagnostic,
                self.ffprobe_resolution.diagnostic,
            )
            if msg
        ]
        return {
            "image_optimization": True,
            "ffmpeg_available": self.ffmpeg_resolution.available,
            "ffprobe_available": self.ffprobe_resolution.available,
            "ffmpeg_source": self.ffmpeg_resolution.source,
            "ffprobe_source": self.ffprobe_resolution.source,
            "diagnostics": diagnostics,
        }

    @property
    def platform_readiness(self) -> dict[str, dict[str, object]]:
        """Report which publishing integrations have required server credentials (booleans only)."""
        return {
            "linkedin": {
                "configured": bool(self.linkedin_access_token and self.linkedin_author_urn),
                "missing": [
                    name
                    for name, val in [
                        ("LINKEDIN_ACCESS_TOKEN", self.linkedin_access_token),
                        ("LINKEDIN_AUTHOR_URN", self.linkedin_author_urn),
                    ]
                    if not val
                ],
            },
            "facebook": {
                "configured": bool(self.facebook_page_id and self.facebook_page_access_token),
                "missing": [
                    name
                    for name, val in [
                        ("FACEBOOK_PAGE_ID", self.facebook_page_id),
                        ("FACEBOOK_PAGE_ACCESS_TOKEN", self.facebook_page_access_token),
                    ]
                    if not val
                ],
            },
            "instagram": {
                "configured": bool(self.instagram_business_account_id and self.instagram_access_token),
                "missing": [
                    name
                    for name, val in [
                        ("INSTAGRAM_BUSINESS_ACCOUNT_ID", self.instagram_business_account_id),
                        ("INSTAGRAM_ACCESS_TOKEN", self.instagram_access_token),
                    ]
                    if not val
                ],
            },
        }


@lru_cache
def get_settings() -> Settings:
    return Settings()
