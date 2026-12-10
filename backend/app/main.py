"""PostPilot AI FastAPI entrypoint."""

import asyncio
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from urllib.parse import urlencode
import uuid

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse

from app.config import get_settings
from app.db import add_log, fetch_post_with_drafts, get_conn, init_db, new_id, utc_now_iso
from app.schemas import (
    ApprovalUpdate,
    MediaReprocessRequest,
    PlatformDraftUpdate,
    PublishRequest,
    ScheduleRequest,
)
from app.services.gemini_service import GeminiServiceError, generate_platform_captions
from app.services.image_optimizer import (
    generate_platform_image_variants,
    inspect_image_bytes,
)
from app.services.linkedin_oauth import (
    LinkedInOAuthError,
    build_authorization_url,
    complete_oauth_callback,
    consume_oauth_state,
    disconnect_linkedin_account,
    get_active_linkedin_credentials,
    get_linkedin_connection_status,
)
from app.services.publishing_service import (
    publish_post_platforms,
    run_due_schedules,
    schedule_post_platforms,
)
from app.services.video_processor import (
    MAX_VIDEO_BYTES,
    generate_video_thumbnail,
    inspect_video_file,
    process_platform_video_variants,
)

ALLOWED_PLATFORMS = {"linkedin", "instagram", "facebook"}
ALLOWED_IMAGE_TYPES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}
ALLOWED_VIDEO_TYPES = {
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
}
ALLOWED_ASPECT_PRESETS = {"auto", "1:1", "4:5", "1.91:1", "16:9"}
ALLOWED_CROP_MODES = {"auto", "fit", "manual"}
MAX_IMAGE_BYTES = 8 * 1024 * 1024  # 8 MB
SAFE_MEDIA_FILENAME_RE = re.compile(r"^[a-zA-Z0-9_-]+\.(jpg|jpeg|png|webp|mp4|mov)$")
SAFE_TOKEN_RE = re.compile(r"^[a-zA-Z0-9]{16,64}$")


async def _scheduler_loop() -> None:
    """Check every 20 seconds for scheduled posts that are ready to publish."""
    while True:
        await run_due_schedules()
        await asyncio.sleep(20)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    settings.database_path.parent.mkdir(parents=True, exist_ok=True)
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    settings.originals_dir.mkdir(parents=True, exist_ok=True)
    settings.variants_dir.mkdir(parents=True, exist_ok=True)
    settings.thumbnails_dir.mkdir(parents=True, exist_ok=True)
    init_db()
    scheduler_task = asyncio.create_task(_scheduler_loop())
    try:
        yield
    finally:
        scheduler_task.cancel()
        with suppress(asyncio.CancelledError):
            await scheduler_task


settings = get_settings()

app = FastAPI(
    title="PostPilot AI API",
    description="Autonomous AI-powered social media publishing agent backend.",
    version="0.3.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_origin, "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _parse_platforms(raw: str) -> list[str]:
    """Parse either JSON array or comma-separated platform names."""
    raw = raw.strip()
    if raw.startswith("["):
        try:
            items = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=422, detail="Invalid platforms JSON list.") from exc
    else:
        items = [part.strip() for part in raw.split(",") if part.strip()]

    cleaned: list[str] = []
    for item in items:
        name = str(item).strip().lower()
        if name not in ALLOWED_PLATFORMS:
            raise HTTPException(
                status_code=422,
                detail=f"Unsupported platform '{item}'. Allowed: linkedin, instagram, facebook.",
            )
        if name not in cleaned:
            cleaned.append(name)

    if not cleaned:
        raise HTTPException(status_code=422, detail="Select at least one platform.")
    return cleaned


def _serve_safe_file(base_dir: Path, filename: str) -> FileResponse:
    if not SAFE_MEDIA_FILENAME_RE.match(filename):
        raise HTTPException(status_code=400, detail="Invalid media filename.")
    resolved_base = base_dir.resolve()
    file_path = (resolved_base / filename).resolve()
    if not file_path.is_file() or file_path.parent != resolved_base:
        raise HTTPException(status_code=404, detail="Media file not found.")
    return FileResponse(file_path)


@app.get("/api/health")
def health_check() -> dict:
    """Return service health and configuration readiness without exposing any secrets."""
    current = get_settings()
    platforms = dict(current.platform_readiness)

    li_status = get_linkedin_connection_status()
    token, _urn, active_source = get_active_linkedin_credentials()
    li_decrypt_error = bool(li_status.get("decrypt_error") or active_source == "decrypt_error")
    li_publishing_ready = bool(li_status["publishing_ready"] and token and not li_decrypt_error)
    li_signed_in = bool(li_status.get("signed_in") and not li_decrypt_error)
    missing_li: list[str] = []

    if not li_publishing_ready:
        if li_decrypt_error:
            missing_li.append("TOKEN_ENCRYPTION_KEY")
        elif li_status["source"] == "oauth":
            if li_status["expired"]:
                missing_li.append("LINKEDIN_OAUTH_TOKEN_EXPIRED")
            if li_status["missing_scopes"]:
                missing_li.extend(li_status["missing_scopes"])
        else:
            if not li_status["oauth_configured"]:
                missing_li.append("LINKEDIN_OAUTH_CONFIG")
            missing_li.extend(platforms["linkedin"]["missing"])

    platforms["linkedin"] = {
        "configured": li_publishing_ready,
        "signed_in": li_signed_in,
        "connected": bool(li_status["connected"] and not li_decrypt_error),
        "publishing_ready": li_publishing_ready,
        "oauth_configured": bool(li_status["oauth_configured"]),
        "source": "decrypt_error" if li_decrypt_error else li_status["source"],
        "expired": bool(li_status["expired"]),
        "decrypt_error": li_decrypt_error,
        "reconnect_required": bool(li_status["reconnect_required"] or li_decrypt_error),
        "missing_scopes": list(li_status["missing_scopes"]),
        "missing": missing_li,
    }

    return {
        "status": "ok",
        "service": "PostPilot AI Backend",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "ai": {
            "gemini_configured": current.gemini_configured,
            "model": current.gemini_model,
        },
        "media": current.media_capabilities,
        "platforms": platforms,
    }


_SAFE_OAUTH_ERROR_REASONS = {
    "access_denied": "access_denied",
    "user_cancelled_login": "access_denied",
    "user_cancelled_authorize": "access_denied",
    "oauth_not_configured": "oauth_not_configured",
    "encryption_key_invalid": "oauth_not_configured",
    "invalid_state": "invalid_state",
    "state_expired": "state_expired",
    "missing_code": "missing_code",
    "missing_publish_scope": "missing_publish_scope",
    "network_error": "provider_error",
    "provider_error": "provider_error",
    "oauth_error": "oauth_error",
    "server_error": "provider_error",
    "temporarily_unavailable": "provider_error",
    "invalid_request": "oauth_error",
    "unauthorized_client": "oauth_error",
    "invalid_scope": "missing_publish_scope",
}
_SAFE_STATUS_FLAGS = {"connected", "error"}


def _frontend_oauth_redirect(status_flag: str, reason_code: str | None = None) -> RedirectResponse:
    """Redirect back to the fixed configured frontend origin with predefined status codes only."""
    base = get_settings().frontend_origin.rstrip("/")
    safe_flag = status_flag if status_flag in _SAFE_STATUS_FLAGS else "error"
    params: dict[str, str] = {"linkedin": safe_flag}
    if reason_code:
        params["reason"] = _SAFE_OAUTH_ERROR_REASONS.get(reason_code, "oauth_error")
    return RedirectResponse(url=f"{base}/?{urlencode(params)}", status_code=302)


@app.get("/api/auth/linkedin/status")
def linkedin_auth_status() -> dict:
    """Return safe LinkedIn OAuth/env connection metadata without any tokens or secrets."""
    return get_linkedin_connection_status()


@app.get("/api/auth/linkedin/login")
def linkedin_auth_login() -> RedirectResponse:
    """Generate a single-use CSRF state and redirect the browser to LinkedIn OAuth consent."""
    try:
        auth_url = build_authorization_url()
    except LinkedInOAuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return RedirectResponse(url=auth_url, status_code=302)


@app.get("/api/auth/linkedin/callback")
async def linkedin_auth_callback(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
) -> RedirectResponse:
    """Handle LinkedIn OAuth callback, enforcing single-use state on both success and denial."""
    del error_description  # Never reflect raw provider descriptions into frontend URLs.
    if error:
        try:
            consume_oauth_state(state or "")
        except LinkedInOAuthError as exc:
            safe_reason = _SAFE_OAUTH_ERROR_REASONS.get(exc.reason_code, "invalid_state")
            return _frontend_oauth_redirect("error", safe_reason)

        normalized_err = error.strip().lower()
        safe_reason = _SAFE_OAUTH_ERROR_REASONS.get(normalized_err, "provider_error")
        return _frontend_oauth_redirect("error", safe_reason)

    try:
        await complete_oauth_callback(code or "", state or "")
    except LinkedInOAuthError as exc:
        safe_reason = _SAFE_OAUTH_ERROR_REASONS.get(exc.reason_code, "oauth_error")
        return _frontend_oauth_redirect("error", safe_reason)

    return _frontend_oauth_redirect("connected")


@app.post("/api/auth/linkedin/disconnect")
def linkedin_auth_disconnect() -> dict:
    """Disconnect LinkedIn OAuth credentials while preserving posts, media, and logs."""
    removed = disconnect_linkedin_account()
    return {
        "provider": "linkedin",
        "disconnected": True,
        "removed": removed,
        "status": get_linkedin_connection_status(),
    }


@app.get("/api/uploads/{filename}")
def get_legacy_uploaded_image(filename: str) -> FileResponse:
    """Legacy route for Stage 1 images stored directly in uploads/."""
    return _serve_safe_file(get_settings().upload_dir, filename)


@app.get("/api/media/originals/{filename}")
def get_original_media(filename: str) -> FileResponse:
    """Serve original uploaded media for local composer/dashboard inspection."""
    return _serve_safe_file(get_settings().originals_dir, filename)


@app.get("/api/media/variants/{filename}")
def get_variant_media(filename: str) -> FileResponse:
    """Serve platform-optimized media variant for dashboard preview."""
    return _serve_safe_file(get_settings().variants_dir, filename)


@app.get("/api/media/thumbnails/{filename}")
def get_thumbnail_media(filename: str) -> FileResponse:
    """Serve generated video thumbnail for dashboard preview."""
    return _serve_safe_file(get_settings().thumbnails_dir, filename)


@app.get("/api/public-media/{public_token}")
def get_approved_public_media(public_token: str) -> FileResponse:
    """Expose a media variant publicly ONLY when its platform draft is explicitly approved."""
    if not SAFE_TOKEN_RE.match(public_token):
        raise HTTPException(status_code=400, detail="Invalid media token.")

    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT mv.filename, mv.mime_type, pd.approved
            FROM media_variants mv
            JOIN platform_drafts pd
              ON pd.post_id = mv.post_id AND pd.platform = mv.platform
            WHERE mv.public_token = ?
            """,
            (public_token,),
        ).fetchone()

    if not row:
        raise HTTPException(status_code=404, detail="Media token not found.")
    if not bool(row["approved"]):
        raise HTTPException(status_code=403, detail="Media is not approved for public access.")

    return _serve_safe_file(get_settings().variants_dir, row["filename"])


@app.post("/api/posts/generate")
async def create_and_generate_post(
    topic: str = Form(..., min_length=2, max_length=200),
    source_text: str = Form(..., min_length=5, max_length=5000),
    platforms: str = Form(...),
    tone_preference: str = Form("auto"),
    media_type: str = Form("auto"),
    aspect_preset: str = Form("auto"),
    crop_mode: str = Form("auto"),
    crop_focus_x: float = Form(0.5),
    crop_focus_y: float = Form(0.5),
    image: UploadFile | None = File(None),
    media_file: UploadFile | None = File(None),
    video_poster: UploadFile | None = File(None),
) -> dict:
    """Create a post draft, optimize image/video variants per platform, and generate Gemini captions."""
    selected_platforms = _parse_platforms(platforms)
    clean_topic = topic.strip()
    clean_source = source_text.strip()
    clean_tone = tone_preference.strip().lower() or "auto"
    clean_media_type = media_type.strip().lower() or "auto"
    clean_preset = aspect_preset.strip() or "auto"
    clean_crop_mode = crop_mode.strip().lower() or "auto"

    if clean_preset not in ALLOWED_ASPECT_PRESETS:
        raise HTTPException(status_code=422, detail="Invalid aspect_preset value.")
    if clean_crop_mode not in ALLOWED_CROP_MODES:
        raise HTTPException(status_code=422, detail="Invalid crop_mode value.")
    if not (0.0 <= crop_focus_x <= 1.0 and 0.0 <= crop_focus_y <= 1.0):
        raise HTTPException(status_code=422, detail="Crop focus coordinates must be between 0 and 1.")
    if len(clean_topic) < 2 or len(clean_source) < 5:
        raise HTTPException(status_code=422, detail="Topic and source text cannot be blank.")

    upload = media_file if (media_file is not None and media_file.filename) else image
    settings = get_settings()

    resolved_media_type = "none"
    orig_filename: str | None = None
    orig_mime: str | None = None
    media_width: int | None = None
    media_height: int | None = None
    media_ratio: float | None = None
    media_duration: float | None = None
    media_size: int | None = None
    media_proc_status = "none"
    thumb_filename: str | None = None
    variant_records: list[dict] = []

    gemini_image_bytes: bytes | None = None
    gemini_image_mime: str | None = None
    gemini_media_context: str | None = None

    if upload is not None and upload.filename and clean_media_type != "none":
        ctype = (upload.content_type or "").lower()
        suffix = Path(upload.filename).suffix.lower()

        is_image = ctype in ALLOWED_IMAGE_TYPES or (
            clean_media_type == "image" and suffix in {".jpg", ".jpeg", ".png", ".webp"}
        )
        is_video = ctype in ALLOWED_VIDEO_TYPES or (
            clean_media_type == "video" and suffix in {".mp4", ".mov"}
        )

        if clean_media_type == "image" and not is_image:
            raise HTTPException(status_code=422, detail="Unsupported image format. Upload JPG, PNG, or WebP.")
        if clean_media_type == "video" and not is_video:
            raise HTTPException(status_code=422, detail="Unsupported video format. Upload MP4 or MOV.")
        if not is_image and not is_video:
            raise HTTPException(
                status_code=422,
                detail="Unsupported media file. Upload a JPG/PNG/WebP image or MP4/MOV video.",
            )

        raw_bytes = await upload.read()
        if len(raw_bytes) == 0:
            raise HTTPException(status_code=422, detail="Uploaded media file is empty.")

        if is_image:
            if len(raw_bytes) > MAX_IMAGE_BYTES:
                raise HTTPException(status_code=422, detail="Image is too large. Maximum size is 8 MB.")
            try:
                img_meta = inspect_image_bytes(raw_bytes, ctype or None)
            except Exception as exc:
                raise HTTPException(status_code=422, detail=f"Invalid image file: {exc}") from exc

            resolved_media_type = "image"
            ext = ALLOWED_IMAGE_TYPES.get(img_meta.mime_type, ".jpg")
            orig_filename = f"orig_{uuid.uuid4().hex[:16]}{ext}"
            orig_path = settings.originals_dir / orig_filename
            orig_path.write_bytes(raw_bytes)

            orig_mime = img_meta.mime_type
            media_width = img_meta.width
            media_height = img_meta.height
            media_ratio = img_meta.aspect_ratio
            media_size = img_meta.file_size_bytes
            media_proc_status = "ready"

            optimized = generate_platform_image_variants(
                original_path=orig_path,
                variants_dir=settings.variants_dir,
                platforms=selected_platforms,
                aspect_preset=clean_preset,
                crop_mode=clean_crop_mode,
                focus_x=crop_focus_x,
                focus_y=crop_focus_y,
            )
            for item in optimized:
                variant_records.append(
                    {
                        "platform": item.platform,
                        "media_type": "image",
                        "aspect_ratio_label": item.aspect_ratio_label,
                        "crop_mode": item.crop_mode,
                        "filename": item.filename,
                        "mime_type": item.mime_type,
                        "width": item.width,
                        "height": item.height,
                        "duration_seconds": None,
                        "file_size_bytes": item.file_size_bytes,
                        "processing_status": "ready",
                        "validation_warnings": item.validation_warnings,
                    }
                )

            # Send optimized JPEG/PNG preview bytes to Gemini for sharp visual context
            first_var_path = optimized[0].output_path if optimized else orig_path
            gemini_image_bytes = first_var_path.read_bytes()
            gemini_image_mime = optimized[0].mime_type if optimized else orig_mime
            gemini_media_context = (
                f"Image ({media_width}x{media_height}, aspect {media_ratio}, preset {clean_preset})."
            )

        else:
            if len(raw_bytes) > MAX_VIDEO_BYTES:
                raise HTTPException(
                    status_code=422,
                    detail="Video is too large. Maximum upload size is 150 MB.",
                )
            resolved_media_type = "video"
            ext = ".mov" if (ctype == "video/quicktime" or suffix == ".mov") else ".mp4"
            orig_filename = f"orig_{uuid.uuid4().hex[:16]}{ext}"
            orig_path = settings.originals_dir / orig_filename
            orig_path.write_bytes(raw_bytes)

            try:
                vid_meta = inspect_video_file(orig_path)
            except ValueError as exc:
                orig_path.unlink(missing_ok=True)
                raise HTTPException(status_code=422, detail=str(exc)) from exc

            poster_bytes: bytes | None = None
            if video_poster is not None and video_poster.filename:
                poster_bytes = await video_poster.read()

            thumb_filename = generate_video_thumbnail(
                video_path=orig_path,
                thumbnails_dir=settings.thumbnails_dir,
                metadata=vid_meta,
                uploaded_poster_bytes=poster_bytes,
            )
            processed_videos = process_platform_video_variants(
                original_path=orig_path,
                variants_dir=settings.variants_dir,
                platforms=selected_platforms,
                metadata=vid_meta,
            )

            orig_mime = "video/quicktime" if ext == ".mov" else "video/mp4"
            media_width = vid_meta.width
            media_height = vid_meta.height
            media_ratio = vid_meta.aspect_ratio
            media_duration = vid_meta.duration_seconds
            media_size = vid_meta.file_size_bytes
            media_proc_status = (
                processed_videos[0].processing_status if processed_videos else "ready"
            )

            for item in processed_videos:
                variant_records.append(
                    {
                        "platform": item.platform,
                        "media_type": "video",
                        "aspect_ratio_label": item.aspect_ratio_label,
                        "crop_mode": "passthrough",
                        "filename": item.filename,
                        "mime_type": item.mime_type,
                        "width": item.width,
                        "height": item.height,
                        "duration_seconds": item.duration_seconds,
                        "file_size_bytes": item.file_size_bytes,
                        "processing_status": item.processing_status,
                        "validation_warnings": item.validation_warnings,
                    }
                )

            if thumb_filename:
                thumb_path = settings.thumbnails_dir / thumb_filename
                if thumb_path.is_file():
                    gemini_image_bytes = thumb_path.read_bytes()
                    gemini_image_mime = "image/jpeg"
            gemini_media_context = (
                f"Video ({vid_meta.width or '?'}x{vid_meta.height or '?'}, "
                f"{vid_meta.duration_seconds or '?'}s, {vid_meta.container_format.upper()})."
            )

    try:
        variants = generate_platform_captions(
            topic=clean_topic,
            source_text=clean_source,
            platforms=selected_platforms,
            tone_preference=clean_tone,
            image_bytes=gemini_image_bytes,
            image_mime=gemini_image_mime,
            media_context=gemini_media_context,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except GeminiServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"AI caption generation failed: {type(exc).__name__}: {str(exc)}",
        ) from exc

    post_id = new_id()
    now = utc_now_iso()

    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO posts (
                id, topic, source_text, tone_preference, image_filename, image_mime,
                media_type, original_media_filename, media_width, media_height,
                media_aspect_ratio, media_duration_seconds, media_size_bytes,
                media_processing_status, thumbnail_filename, crop_mode, aspect_preset,
                crop_focus_x, crop_focus_y, status, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'awaiting_approval', ?, ?)
            """,
            (
                post_id,
                clean_topic,
                clean_source,
                clean_tone,
                orig_filename if resolved_media_type == "image" else None,
                orig_mime,
                resolved_media_type,
                orig_filename,
                media_width,
                media_height,
                media_ratio,
                media_duration,
                media_size,
                media_proc_status,
                thumb_filename,
                clean_crop_mode,
                clean_preset,
                crop_focus_x,
                crop_focus_y,
                now,
                now,
            ),
        )

        for vrec in variant_records:
            conn.execute(
                """
                INSERT INTO media_variants (
                    id, post_id, platform, media_type, aspect_ratio_label, crop_mode,
                    filename, mime_type, width, height, duration_seconds, file_size_bytes,
                    processing_status, validation_warnings, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_id(),
                    post_id,
                    vrec["platform"],
                    vrec["media_type"],
                    vrec["aspect_ratio_label"],
                    vrec["crop_mode"],
                    vrec["filename"],
                    vrec["mime_type"],
                    vrec["width"],
                    vrec["height"],
                    vrec["duration_seconds"],
                    vrec["file_size_bytes"],
                    vrec["processing_status"],
                    json.dumps(vrec["validation_warnings"]),
                    now,
                ),
            )

        for variant in variants:
            draft_id = new_id()
            conn.execute(
                """
                INSERT INTO platform_drafts (
                    id, post_id, platform, caption, hashtags, tone, call_to_action,
                    approved, status, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 0, 'awaiting_approval', ?)
                """,
                (
                    draft_id,
                    post_id,
                    variant["platform"],
                    variant["caption"],
                    json.dumps(variant["hashtags"]),
                    variant["tone"],
                    variant["call_to_action"],
                    now,
                ),
            )
            add_log(
                conn,
                post_id=post_id,
                platform_draft_id=draft_id,
                platform=variant["platform"],
                action="generate",
                status="success",
                detail=f"Generated {variant['tone']} caption variant via Gemini ({resolved_media_type}).",
            )

        conn.commit()
        created = fetch_post_with_drafts(conn, post_id)

    return created


@app.post("/api/posts/{post_id}/media/reprocess")
def reprocess_post_images(post_id: str, payload: MediaReprocessRequest) -> dict:
    """Re-crop/re-optimize image variants from the preserved original and reset draft approvals."""
    settings = get_settings()
    now = utc_now_iso()

    with get_conn() as conn:
        post_row = conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
        if not post_row:
            raise HTTPException(status_code=404, detail="Post not found.")
        if post_row["media_type"] != "image" or not post_row["original_media_filename"]:
            raise HTTPException(status_code=400, detail="Only image posts can be re-cropped.")

        orig_path = settings.originals_dir / post_row["original_media_filename"]
        if not orig_path.is_file():
            raise HTTPException(status_code=404, detail="Original image file not found.")

        drafts = conn.execute(
            "SELECT platform, status FROM platform_drafts WHERE post_id = ?", (post_id,)
        ).fetchall()
        editable_platforms = [d["platform"] for d in drafts if d["status"] != "published"]
        if not editable_platforms:
            raise HTTPException(status_code=409, detail="All platforms are already published.")

        optimized = generate_platform_image_variants(
            original_path=orig_path,
            variants_dir=settings.variants_dir,
            platforms=editable_platforms,
            aspect_preset=payload.aspect_preset,
            crop_mode=payload.crop_mode,
            focus_x=payload.crop_focus_x,
            focus_y=payload.crop_focus_y,
        )

        for item in optimized:
            conn.execute(
                """
                INSERT INTO media_variants (
                    id, post_id, platform, media_type, aspect_ratio_label, crop_mode,
                    filename, mime_type, width, height, duration_seconds, file_size_bytes,
                    processing_status, validation_warnings, public_token, created_at
                )
                VALUES (?, ?, ?, 'image', ?, ?, ?, ?, ?, ?, NULL, ?, 'ready', ?, NULL, ?)
                ON CONFLICT(post_id, platform) DO UPDATE SET
                    aspect_ratio_label = excluded.aspect_ratio_label,
                    crop_mode = excluded.crop_mode,
                    filename = excluded.filename,
                    mime_type = excluded.mime_type,
                    width = excluded.width,
                    height = excluded.height,
                    file_size_bytes = excluded.file_size_bytes,
                    processing_status = excluded.processing_status,
                    validation_warnings = excluded.validation_warnings,
                    public_token = NULL,
                    created_at = excluded.created_at
                """,
                (
                    new_id(),
                    post_id,
                    item.platform,
                    item.aspect_ratio_label,
                    item.crop_mode,
                    item.filename,
                    item.mime_type,
                    item.width,
                    item.height,
                    item.file_size_bytes,
                    json.dumps(item.validation_warnings),
                    now,
                ),
            )
            conn.execute(
                """
                UPDATE platform_drafts
                SET approved = 0, approved_at = NULL, status = 'awaiting_approval', updated_at = ?
                WHERE post_id = ? AND platform = ? AND status != 'published'
                """,
                (now, post_id, item.platform),
            )

        conn.execute(
            """
            UPDATE posts
            SET crop_mode = ?, aspect_preset = ?, crop_focus_x = ?, crop_focus_y = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                payload.crop_mode,
                payload.aspect_preset,
                payload.crop_focus_x,
                payload.crop_focus_y,
                now,
                post_id,
            ),
        )
        add_log(
            conn,
            post_id=post_id,
            platform=",".join(editable_platforms),
            action="media_reprocess",
            status="success",
            detail=f"Re-optimized images ({payload.aspect_preset}, {payload.crop_mode}); approvals reset.",
        )
        conn.commit()
        return fetch_post_with_drafts(conn, post_id)


@app.get("/api/posts")
def list_posts() -> list[dict]:
    """List all posts newest-first with their platform drafts, media variants, and logs."""
    with get_conn() as conn:
        rows = conn.execute("SELECT id FROM posts ORDER BY created_at DESC LIMIT 50").fetchall()
        return [
            post
            for r in rows
            if (post := fetch_post_with_drafts(conn, r["id"])) is not None
        ]


@app.get("/api/posts/{post_id}")
def get_post(post_id: str) -> dict:
    """Fetch a single post and its platform variants."""
    with get_conn() as conn:
        post = fetch_post_with_drafts(conn, post_id)
        if not post:
            raise HTTPException(status_code=404, detail="Post not found.")
        return post


@app.put("/api/posts/{post_id}/platforms/{platform}")
def update_platform_draft(post_id: str, platform: str, payload: PlatformDraftUpdate) -> dict:
    """Update caption/hashtags for a platform and reset approval until reviewed again."""
    plat = platform.strip().lower()
    if plat not in ALLOWED_PLATFORMS:
        raise HTTPException(status_code=422, detail="Unsupported platform.")

    now = utc_now_iso()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, status FROM platform_drafts WHERE post_id = ? AND platform = ?",
            (post_id, plat),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Platform draft not found.")
        if row["status"] == "published":
            raise HTTPException(status_code=409, detail="Published posts cannot be edited.")

        conn.execute(
            """
            UPDATE platform_drafts
            SET caption = ?, hashtags = ?, approved = 0, approved_at = NULL,
                status = 'awaiting_approval', error_message = NULL, updated_at = ?
            WHERE id = ?
            """,
            (payload.caption, json.dumps(payload.hashtags), now, row["id"]),
        )
        conn.execute("UPDATE posts SET updated_at = ? WHERE id = ?", (now, post_id))
        conn.commit()
        return fetch_post_with_drafts(conn, post_id)


@app.post("/api/posts/{post_id}/platforms/{platform}/approve")
def set_platform_approval(post_id: str, platform: str, payload: ApprovalUpdate) -> dict:
    """Explicitly approve or unapprove a platform variant before publishing."""
    plat = platform.strip().lower()
    if plat not in ALLOWED_PLATFORMS:
        raise HTTPException(status_code=422, detail="Unsupported platform.")

    now = utc_now_iso()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, status FROM platform_drafts WHERE post_id = ? AND platform = ?",
            (post_id, plat),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Platform draft not found.")
        if row["status"] == "published":
            raise HTTPException(status_code=409, detail="This platform variant is already published.")

        approved_val = 1 if payload.approved else 0
        approved_at = now if payload.approved else None

        conn.execute(
            """
            UPDATE platform_drafts
            SET approved = ?, approved_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (approved_val, approved_at, now, row["id"]),
        )
        add_log(
            conn,
            post_id=post_id,
            platform_draft_id=row["id"],
            platform=plat,
            action="approve",
            status="success",
            detail="User approved caption for publishing." if payload.approved else "User revoked approval.",
        )
        conn.execute("UPDATE posts SET updated_at = ? WHERE id = ?", (now, post_id))
        conn.commit()
        return fetch_post_with_drafts(conn, post_id)


@app.post("/api/posts/{post_id}/publish")
async def publish_post(post_id: str, payload: PublishRequest) -> dict:
    """Publish approved platform variants via official APIs (never fakes success)."""
    try:
        return await publish_post_platforms(post_id, list(payload.platforms))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/posts/{post_id}/schedule")
def schedule_post(post_id: str, payload: ScheduleRequest) -> dict:
    """Schedule approved platform variants for future publishing."""
    try:
        return schedule_post_platforms(post_id, payload.scheduled_at, list(payload.platforms))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
