"""SQLite database helper, schema migrations, and media metadata persistence."""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import sqlite3
from typing import Iterator
import uuid

from app.config import get_settings


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def new_id() -> str:
    """Generate a unique string identifier."""
    return str(uuid.uuid4())


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    existing = {
        row[1] for row in conn.execute(f"PRAGMA table_info({table});").fetchall()
    }
    if column not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl};")


def init_db() -> None:
    """Create tables and apply additive schema upgrades without losing existing data."""
    settings = get_settings()
    settings.database_path.parent.mkdir(parents=True, exist_ok=True)
    settings.originals_dir.mkdir(parents=True, exist_ok=True)
    settings.variants_dir.mkdir(parents=True, exist_ok=True)
    settings.thumbnails_dir.mkdir(parents=True, exist_ok=True)

    with closing(sqlite3.connect(settings.database_path)) as conn:
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS posts (
                id TEXT PRIMARY KEY,
                topic TEXT NOT NULL,
                source_text TEXT NOT NULL,
                tone_preference TEXT NOT NULL DEFAULT 'auto',
                image_filename TEXT,
                image_mime TEXT,
                media_type TEXT NOT NULL DEFAULT 'none',
                original_media_filename TEXT,
                media_width INTEGER,
                media_height INTEGER,
                media_aspect_ratio REAL,
                media_duration_seconds REAL,
                media_size_bytes INTEGER,
                media_processing_status TEXT NOT NULL DEFAULT 'none',
                thumbnail_filename TEXT,
                crop_mode TEXT NOT NULL DEFAULT 'auto',
                aspect_preset TEXT NOT NULL DEFAULT 'auto',
                crop_focus_x REAL NOT NULL DEFAULT 0.5,
                crop_focus_y REAL NOT NULL DEFAULT 0.5,
                status TEXT NOT NULL DEFAULT 'draft',
                scheduled_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS platform_drafts (
                id TEXT PRIMARY KEY,
                post_id TEXT NOT NULL,
                platform TEXT NOT NULL,
                caption TEXT NOT NULL,
                hashtags TEXT NOT NULL DEFAULT '[]',
                tone TEXT NOT NULL DEFAULT '',
                call_to_action TEXT NOT NULL DEFAULT '',
                approved INTEGER NOT NULL DEFAULT 0,
                approved_at TEXT,
                status TEXT NOT NULL DEFAULT 'awaiting_approval',
                external_post_id TEXT,
                external_post_url TEXT,
                error_message TEXT,
                published_at TEXT,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (post_id) REFERENCES posts(id) ON DELETE CASCADE,
                UNIQUE (post_id, platform)
            );

            CREATE TABLE IF NOT EXISTS media_variants (
                id TEXT PRIMARY KEY,
                post_id TEXT NOT NULL,
                platform TEXT NOT NULL,
                media_type TEXT NOT NULL,
                aspect_ratio_label TEXT NOT NULL,
                crop_mode TEXT NOT NULL,
                filename TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                width INTEGER,
                height INTEGER,
                duration_seconds REAL,
                file_size_bytes INTEGER,
                processing_status TEXT NOT NULL DEFAULT 'ready',
                validation_warnings TEXT NOT NULL DEFAULT '[]',
                public_token TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (post_id) REFERENCES posts(id) ON DELETE CASCADE,
                UNIQUE (post_id, platform)
            );

            CREATE TABLE IF NOT EXISTS publish_logs (
                id TEXT PRIMARY KEY,
                post_id TEXT NOT NULL,
                platform_draft_id TEXT,
                platform TEXT NOT NULL,
                action TEXT NOT NULL,
                status TEXT NOT NULL,
                detail TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (post_id) REFERENCES posts(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS connected_accounts (
                id TEXT PRIMARY KEY,
                provider TEXT UNIQUE NOT NULL,
                account_id TEXT,
                author_urn TEXT NOT NULL,
                display_name TEXT,
                scopes TEXT,
                encrypted_access_token TEXT NOT NULL,
                encrypted_refresh_token TEXT,
                expires_at TEXT,
                connected_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS oauth_states (
                state TEXT PRIMARY KEY,
                provider TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )

        # Additive migration for pre-existing Stage 1/2 SQLite databases
        post_migrations = {
            "media_type": "TEXT NOT NULL DEFAULT 'none'",
            "original_media_filename": "TEXT",
            "media_width": "INTEGER",
            "media_height": "INTEGER",
            "media_aspect_ratio": "REAL",
            "media_duration_seconds": "REAL",
            "media_size_bytes": "INTEGER",
            "media_processing_status": "TEXT NOT NULL DEFAULT 'none'",
            "thumbnail_filename": "TEXT",
            "crop_mode": "TEXT NOT NULL DEFAULT 'auto'",
            "aspect_preset": "TEXT NOT NULL DEFAULT 'auto'",
            "crop_focus_x": "REAL NOT NULL DEFAULT 0.5",
            "crop_focus_y": "REAL NOT NULL DEFAULT 0.5",
        }
        for col, ddl in post_migrations.items():
            _ensure_column(conn, "posts", col, ddl)

        conn.commit()


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    """Yield a SQLite connection with row_factory, foreign keys, and safe rollback."""
    settings = get_settings()
    conn = sqlite3.connect(
        settings.database_path,
        timeout=15.0,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def serialize_platform_draft(row: sqlite3.Row) -> dict:
    """Convert a platform_drafts SQLite row into an API-friendly dictionary."""
    try:
        hashtags = json.loads(row["hashtags"]) if row["hashtags"] else []
    except json.JSONDecodeError:
        hashtags = []
    return {
        "id": row["id"],
        "post_id": row["post_id"],
        "platform": row["platform"],
        "caption": row["caption"],
        "hashtags": hashtags,
        "tone": row["tone"],
        "call_to_action": row["call_to_action"],
        "approved": bool(row["approved"]),
        "approved_at": row["approved_at"],
        "status": row["status"],
        "external_post_id": row["external_post_id"],
        "external_post_url": row["external_post_url"],
        "error_message": row["error_message"],
        "published_at": row["published_at"],
        "updated_at": row["updated_at"],
    }


def serialize_media_variant(row: sqlite3.Row) -> dict:
    """Convert a media_variants SQLite row into an API-friendly dictionary."""
    try:
        warnings = json.loads(row["validation_warnings"]) if row["validation_warnings"] else []
    except json.JSONDecodeError:
        warnings = []
    return {
        "id": row["id"],
        "post_id": row["post_id"],
        "platform": row["platform"],
        "media_type": row["media_type"],
        "aspect_ratio_label": row["aspect_ratio_label"],
        "crop_mode": row["crop_mode"],
        "filename": row["filename"],
        "preview_url": f"/api/media/variants/{row['filename']}",
        "mime_type": row["mime_type"],
        "width": row["width"],
        "height": row["height"],
        "duration_seconds": row["duration_seconds"],
        "file_size_bytes": row["file_size_bytes"],
        "processing_status": row["processing_status"],
        "validation_warnings": warnings,
        "created_at": row["created_at"],
    }


def fetch_post_with_drafts(conn: sqlite3.Connection, post_id: str) -> dict | None:
    """Load a single post, its platform drafts, media variants, and audit logs."""
    post_row = conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
    if not post_row:
        return None

    draft_rows = conn.execute(
        "SELECT * FROM platform_drafts WHERE post_id = ? ORDER BY platform ASC",
        (post_id,),
    ).fetchall()

    variant_rows = conn.execute(
        "SELECT * FROM media_variants WHERE post_id = ? ORDER BY platform ASC",
        (post_id,),
    ).fetchall()

    log_rows = conn.execute(
        "SELECT * FROM publish_logs WHERE post_id = ? ORDER BY created_at DESC LIMIT 30",
        (post_id,),
    ).fetchall()

    media_type = post_row["media_type"] or ("image" if post_row["image_filename"] else "none")
    orig_file = post_row["original_media_filename"] or post_row["image_filename"]

    original_url = None
    if orig_file:
        if post_row["original_media_filename"]:
            original_url = f"/api/media/originals/{orig_file}"
        else:
            original_url = f"/api/uploads/{orig_file}"

    thumb_url = (
        f"/api/media/thumbnails/{post_row['thumbnail_filename']}"
        if post_row["thumbnail_filename"]
        else None
    )

    variants = [serialize_media_variant(r) for r in variant_rows]
    variants_by_platform = {v["platform"]: v for v in variants}

    return {
        "id": post_row["id"],
        "topic": post_row["topic"],
        "source_text": post_row["source_text"],
        "tone_preference": post_row["tone_preference"],
        "image_filename": post_row["image_filename"],
        "image_url": original_url if media_type == "image" else thumb_url,
        "image_mime": post_row["image_mime"],
        "media_type": media_type,
        "media": {
            "type": media_type,
            "original_filename": orig_file,
            "original_url": original_url,
            "thumbnail_url": thumb_url,
            "mime_type": post_row["image_mime"],
            "width": post_row["media_width"],
            "height": post_row["media_height"],
            "aspect_ratio": post_row["media_aspect_ratio"],
            "duration_seconds": post_row["media_duration_seconds"],
            "file_size_bytes": post_row["media_size_bytes"],
            "processing_status": post_row["media_processing_status"],
            "crop_mode": post_row["crop_mode"],
            "aspect_preset": post_row["aspect_preset"],
            "crop_focus_x": post_row["crop_focus_x"],
            "crop_focus_y": post_row["crop_focus_y"],
            "variants": variants,
            "variants_by_platform": variants_by_platform,
        },
        "status": post_row["status"],
        "scheduled_at": post_row["scheduled_at"],
        "created_at": post_row["created_at"],
        "updated_at": post_row["updated_at"],
        "platforms": [serialize_platform_draft(r) for r in draft_rows],
        "logs": [dict(r) for r in log_rows],
    }


def add_log(
    conn: sqlite3.Connection,
    *,
    post_id: str,
    platform: str,
    action: str,
    status: str,
    detail: str,
    platform_draft_id: str | None = None,
) -> None:
    """Record a sanitized audit event in publish_logs."""
    conn.execute(
        """
        INSERT INTO publish_logs (id, post_id, platform_draft_id, platform, action, status, detail, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (new_id(), post_id, platform_draft_id, platform, action, status, detail, utc_now_iso()),
    )
