"""Publishing and scheduling service enforcing human approval and honest status reporting."""

from datetime import datetime, timezone
import json
from pathlib import Path

from app.adapters import get_adapter
from app.adapters.base import PublishPayload, PublishResult
from app.config import get_settings
from app.db import add_log, fetch_post_with_drafts, get_conn, new_id, utc_now_iso


def _compute_overall_post_status(statuses: list[str], scheduled_at: str | None) -> str:
    if not statuses:
        return "draft"
    if all(s == "published" for s in statuses):
        return "published"
    if any(s == "publishing" for s in statuses):
        return "publishing"
    if any(s == "published" for s in statuses):
        return "partially_published"
    if all(s == "failed" for s in statuses):
        return "failed"
    if scheduled_at:
        return "scheduled"
    return "awaiting_approval"


async def publish_post_platforms(post_id: str, platforms: list[str]) -> dict:
    """Publish only explicitly approved platform drafts using platform-optimized media."""
    settings = get_settings()
    target_platforms = [p.lower() for p in platforms]

    jobs: list[dict] = []
    with get_conn() as conn:
        post_row = conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
        if not post_row:
            raise LookupError("Post not found.")

        media_type = post_row["media_type"] or ("image" if post_row["image_filename"] else "none")

        for plat in target_platforms:
            draft = conn.execute(
                "SELECT * FROM platform_drafts WHERE post_id = ? AND platform = ?",
                (post_id, plat),
            ).fetchone()
            if not draft:
                raise ValueError(f"No draft found for platform '{plat}'.")
            if not bool(draft["approved"]):
                raise PermissionError(
                    f"Cannot publish '{plat}' because it has not been explicitly approved by the user."
                )
            if draft["status"] == "published":
                continue

            variant = conn.execute(
                "SELECT * FROM media_variants WHERE post_id = ? AND platform = ?",
                (post_id, plat),
            ).fetchone()

            public_token: str | None = None
            variant_path: Path | None = None
            variant_mime: str | None = post_row["image_mime"]
            variant_ratio: float | None = post_row["media_aspect_ratio"]
            variant_duration: float | None = post_row["media_duration_seconds"]

            if variant:
                variant_path = settings.variants_dir / variant["filename"]
                variant_mime = variant["mime_type"]
                if variant["width"] and variant["height"]:
                    variant_ratio = round(variant["width"] / variant["height"], 4)
                if variant["duration_seconds"] is not None:
                    variant_duration = variant["duration_seconds"]

                # Generate an approval-gated public token only when publishing an approved variant
                public_token = variant["public_token"] or new_id().replace("-", "")
                conn.execute(
                    "UPDATE media_variants SET public_token = ? WHERE id = ?",
                    (public_token, variant["id"]),
                )
            elif post_row["image_filename"]:
                variant_path = settings.upload_dir / post_row["image_filename"]

            now = utc_now_iso()
            conn.execute(
                "UPDATE platform_drafts SET status = 'publishing', error_message = NULL, updated_at = ? WHERE id = ?",
                (now, draft["id"]),
            )
            jobs.append(
                {
                    "draft_id": draft["id"],
                    "platform": plat,
                    "caption": draft["caption"],
                    "hashtags": json.loads(draft["hashtags"]) if draft["hashtags"] else [],
                    "media_type": media_type,
                    "media_path": variant_path,
                    "media_mime": variant_mime,
                    "aspect_ratio": variant_ratio,
                    "duration_seconds": variant_duration,
                    "public_token": public_token,
                }
            )

        if not jobs:
            raise ValueError("No un-published approved platforms selected.")

        conn.execute(
            "UPDATE posts SET status = 'publishing', updated_at = ? WHERE id = ?",
            (utc_now_iso(), post_id),
        )
        conn.commit()

    # Execute each platform adapter independently
    for job in jobs:
        public_media_url: str | None = None
        if job["public_token"] and settings.public_base_url:
            public_media_url = f"{settings.public_base_url}/api/public-media/{job['public_token']}"

        payload = PublishPayload(
            caption=job["caption"],
            hashtags=job["hashtags"],
            media_type=job["media_type"],
            media_path=job["media_path"],
            media_mime=job["media_mime"],
            aspect_ratio=job["aspect_ratio"],
            duration_seconds=job["duration_seconds"],
            public_media_url=public_media_url,
        )
        adapter = get_adapter(job["platform"])
        try:
            result = await adapter.publish(payload)
        except Exception as exc:
            result = PublishResult(
                success=False,
                error_message=f"Publishing failed unexpectedly ({type(exc).__name__}).",
            )
        now = utc_now_iso()

        with get_conn() as conn:
            if result.success:
                conn.execute(
                    """
                    UPDATE platform_drafts
                    SET status = 'published', external_post_id = ?, external_post_url = ?,
                        error_message = NULL, published_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (result.external_post_id, result.external_post_url, now, now, job["draft_id"]),
                )
                add_log(
                    conn,
                    post_id=post_id,
                    platform_draft_id=job["draft_id"],
                    platform=job["platform"],
                    action="publish",
                    status="success",
                    detail=f"Published via official {job['platform']} API (ID: {result.external_post_id or 'n/a'}).",
                )
            else:
                err_msg = result.error_message or "Unknown publishing error."
                conn.execute(
                    """
                    UPDATE platform_drafts
                    SET status = 'failed', error_message = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (err_msg, now, job["draft_id"]),
                )
                add_log(
                    conn,
                    post_id=post_id,
                    platform_draft_id=job["draft_id"],
                    platform=job["platform"],
                    action="publish",
                    status="failed",
                    detail=err_msg,
                )
            conn.commit()

    with get_conn() as conn:
        post_row = conn.execute("SELECT scheduled_at FROM posts WHERE id = ?", (post_id,)).fetchone()
        draft_rows = conn.execute(
            "SELECT status FROM platform_drafts WHERE post_id = ?", (post_id,)
        ).fetchall()
        overall = _compute_overall_post_status(
            [r["status"] for r in draft_rows],
            post_row["scheduled_at"] if post_row else None,
        )
        conn.execute(
            "UPDATE posts SET status = ?, scheduled_at = NULL, updated_at = ? WHERE id = ?",
            (overall, utc_now_iso(), post_id),
        )
        conn.commit()
        return fetch_post_with_drafts(conn, post_id)


def schedule_post_platforms(post_id: str, scheduled_at_iso: str, platforms: list[str]) -> dict:
    """Validate future UTC timestamp and approval, then save schedule in SQLite."""
    try:
        parsed_dt = datetime.fromisoformat(scheduled_at_iso.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("Invalid scheduled_at timestamp. Use ISO-8601 format.") from exc

    if parsed_dt.tzinfo is None:
        parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)

    if parsed_dt <= datetime.now(timezone.utc):
        raise ValueError("Scheduled time must be in the future.")

    normalized_iso = parsed_dt.astimezone(timezone.utc).isoformat()
    target_platforms = [p.lower() for p in platforms]

    with get_conn() as conn:
        post_row = conn.execute("SELECT id FROM posts WHERE id = ?", (post_id,)).fetchone()
        if not post_row:
            raise LookupError("Post not found.")

        for plat in target_platforms:
            draft = conn.execute(
                "SELECT id, approved, status FROM platform_drafts WHERE post_id = ? AND platform = ?",
                (post_id, plat),
            ).fetchone()
            if not draft:
                raise ValueError(f"No draft found for '{plat}'.")
            if not bool(draft["approved"]):
                raise PermissionError(
                    f"Cannot schedule '{plat}' before it is explicitly approved."
                )

        now = utc_now_iso()
        conn.execute(
            "UPDATE posts SET status = 'scheduled', scheduled_at = ?, updated_at = ? WHERE id = ?",
            (normalized_iso, now, post_id),
        )
        add_log(
            conn,
            post_id=post_id,
            platform=",".join(target_platforms),
            action="schedule",
            status="success",
            detail=f"Scheduled approved platforms for {normalized_iso}.",
        )
        conn.commit()
        return fetch_post_with_drafts(conn, post_id)


async def run_due_schedules() -> None:
    """Background worker tick: publish due scheduled posts that have approved drafts."""
    now_iso = utc_now_iso()
    with get_conn() as conn:
        due_rows = conn.execute(
            "SELECT id, scheduled_at FROM posts WHERE status = 'scheduled' AND scheduled_at IS NOT NULL"
        ).fetchall()

    for row in due_rows:
        try:
            due_dt = datetime.fromisoformat(row["scheduled_at"].replace("Z", "+00:00"))
            now_dt = datetime.fromisoformat(now_iso)
            if due_dt <= now_dt:
                with get_conn() as conn:
                    approved_rows = conn.execute(
                        "SELECT platform FROM platform_drafts WHERE post_id = ? AND approved = 1 AND status != 'published'",
                        (row["id"],),
                    ).fetchall()
                plats = [r["platform"] for r in approved_rows]
                if plats:
                    await publish_post_platforms(row["id"], plats)
        except Exception:
            continue
