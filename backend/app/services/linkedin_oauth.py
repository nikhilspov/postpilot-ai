"""Official LinkedIn OAuth 2.0 + OpenID Connect service layer.

Reconnect Policy:
    Standard LinkedIn OAuth 2.0 access tokens have a finite lifetime (typically 60 days)
    and do not support silent background refresh without special partner approval. When a
    stored OAuth access token expires or fails validation, PostPilot AI fails closed
    (reporting `expired=True` / `source="expired_oauth"`) and requires the user to
    reconnect via the LinkedIn OAuth consent flow.
"""

from datetime import datetime, timedelta, timezone
import json
import secrets
import sqlite3
from typing import Any
from urllib.parse import urlencode

import httpx

from app.config import get_settings
from app.db import get_conn, new_id
from app.services.token_crypto import (
    TokenEncryptionError,
    decrypt_token,
    encrypt_token,
    validate_encryption_key,
)

LINKEDIN_PROVIDER = "linkedin"
LINKEDIN_AUTH_URL = "https://www.linkedin.com/oauth/v2/authorization"
LINKEDIN_TOKEN_URL = "https://www.linkedin.com/oauth/v2/accessToken"
LINKEDIN_USERINFO_URL = "https://api.linkedin.com/v2/userinfo"
OAUTH_STATE_TTL_MINUTES = 10
REQUIRED_PUBLISH_SCOPE = "w_member_social"


_TOKEN_ERROR_MESSAGES = {
    "invalid_grant": "LinkedIn token exchange failed: invalid or expired authorization code.",
    "invalid_client": "LinkedIn token exchange failed: invalid client configuration.",
    "invalid_request": "LinkedIn token exchange failed: invalid OAuth token request.",
    "unauthorized_client": "LinkedIn token exchange failed: client is not authorized for this grant.",
    "unsupported_grant_type": "LinkedIn token exchange failed: unsupported grant type.",
    "access_denied": "LinkedIn token exchange failed: access was denied.",
}


class LinkedInOAuthError(RuntimeError):
    """Sanitized OAuth error preserving an appropriate HTTP status code and reason code."""

    def __init__(
        self,
        message: str,
        status_code: int = 400,
        reason_code: str = "oauth_error",
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.reason_code = reason_code


def _parse_utc_timestamp(raw: str) -> datetime:
    """Parse an ISO-8601 timestamp into a timezone-aware UTC datetime."""
    cleaned = raw.strip() if isinstance(raw, str) else ""
    if not cleaned:
        raise ValueError("Empty timestamp")
    dt = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_scopes(raw: str | None) -> list[str]:
    """Normalize whitespace- or comma-separated OAuth scopes."""
    if not raw or not isinstance(raw, str):
        return []
    return [part for part in raw.replace(",", " ").split() if part]


def _safe_json_object(resp: httpx.Response, endpoint_name: str) -> dict[str, Any]:
    """Parse a JSON object response safely, raising LinkedInOAuthError on malformed data."""
    try:
        data = resp.json()
    except (ValueError, json.JSONDecodeError) as exc:
        raise LinkedInOAuthError(
            f"{endpoint_name} returned a malformed or non-JSON response.",
            status_code=502,
            reason_code="provider_error",
        ) from exc
    if not isinstance(data, dict):
        raise LinkedInOAuthError(
            f"{endpoint_name} returned an unexpected JSON structure.",
            status_code=502,
            reason_code="provider_error",
        )
    return data


def _require_oauth_settings() -> None:
    """Ensure LinkedIn OAuth app settings and TOKEN_ENCRYPTION_KEY are valid."""
    settings = get_settings()
    missing: list[str] = []
    if not settings.linkedin_client_id:
        missing.append("LINKEDIN_CLIENT_ID")
    if not settings.linkedin_client_secret:
        missing.append("LINKEDIN_CLIENT_SECRET")
    if not settings.linkedin_redirect_uri:
        missing.append("LINKEDIN_REDIRECT_URI")

    if missing:
        raise LinkedInOAuthError(
            f"LinkedIn OAuth is not configured: missing {', '.join(missing)} in backend/.env.",
            status_code=400,
            reason_code="oauth_not_configured",
        )

    try:
        validate_encryption_key()
    except TokenEncryptionError as exc:
        raise LinkedInOAuthError(
            str(exc),
            status_code=500,
            reason_code="encryption_key_invalid",
        ) from exc


def create_oauth_state() -> str:
    """Generate a cryptographically random CSRF state and store it with a 10-minute TTL."""
    state = secrets.token_urlsafe(32)
    now_dt = datetime.now(timezone.utc)
    expires_dt = now_dt + timedelta(minutes=OAUTH_STATE_TTL_MINUTES)
    now_iso = now_dt.isoformat()
    expires_iso = expires_dt.isoformat()

    with get_conn() as conn:
        conn.execute("DELETE FROM oauth_states WHERE expires_at <= ?", (now_iso,))
        conn.execute(
            """
            INSERT INTO oauth_states (state, provider, expires_at, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (state, LINKEDIN_PROVIDER, expires_iso, now_iso),
        )
        conn.commit()
    return state


def consume_oauth_state(state: str) -> None:
    """Atomically validate and consume a single-use OAuth state token."""
    cleaned = state.strip() if isinstance(state, str) else ""
    if len(cleaned) < 16:
        raise LinkedInOAuthError(
            "Missing or invalid OAuth state parameter.",
            status_code=400,
            reason_code="invalid_state",
        )

    now_dt = datetime.now(timezone.utc)
    with get_conn() as conn:
        if sqlite3.sqlite_version_info >= (3, 35, 0):
            row = conn.execute(
                """
                DELETE FROM oauth_states
                WHERE state = ? AND provider = ?
                RETURNING expires_at
                """,
                (cleaned, LINKEDIN_PROVIDER),
            ).fetchone()
        else:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute(
                "SELECT expires_at FROM oauth_states WHERE state = ? AND provider = ?",
                (cleaned, LINKEDIN_PROVIDER),
            ).fetchone()
            if row:
                conn.execute("DELETE FROM oauth_states WHERE state = ?", (cleaned,))
        conn.commit()

    if not row:
        raise LinkedInOAuthError(
            "Invalid or already-used OAuth state. Please restart LinkedIn sign-in.",
            status_code=400,
            reason_code="invalid_state",
        )

    try:
        expires_dt = _parse_utc_timestamp(row["expires_at"])
    except ValueError as exc:
        raise LinkedInOAuthError(
            "Corrupted OAuth state timestamp.",
            status_code=400,
            reason_code="invalid_state",
        ) from exc

    if expires_dt <= now_dt:
        raise LinkedInOAuthError(
            "LinkedIn sign-in session expired (10-minute limit). Please try again.",
            status_code=400,
            reason_code="state_expired",
        )


def build_authorization_url() -> str:
    """Build the LinkedIn OAuth 2.0 consent URL using a fresh single-use state."""
    _require_oauth_settings()
    settings = get_settings()
    state = create_oauth_state()

    params = {
        "response_type": "code",
        "client_id": settings.linkedin_client_id,
        "redirect_uri": settings.linkedin_redirect_uri,
        "state": state,
        "scope": " ".join(settings.linkedin_oauth_scopes),
    }
    return f"{LINKEDIN_AUTH_URL}?{urlencode(params)}"


async def exchange_code_for_token(code: str) -> dict[str, Any]:
    """Exchange a LinkedIn authorization code for an access token server-side."""
    cleaned_code = code.strip() if isinstance(code, str) else ""
    if not cleaned_code:
        raise LinkedInOAuthError(
            "Missing LinkedIn authorization code.",
            status_code=400,
            reason_code="missing_code",
        )

    _require_oauth_settings()
    settings = get_settings()

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                LINKEDIN_TOKEN_URL,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                data={
                    "grant_type": "authorization_code",
                    "code": cleaned_code,
                    "client_id": settings.linkedin_client_id,
                    "client_secret": settings.linkedin_client_secret,
                    "redirect_uri": settings.linkedin_redirect_uri,
                },
            )
    except httpx.HTTPError as exc:
        raise LinkedInOAuthError(
            f"Network error contacting LinkedIn token endpoint: {type(exc).__name__}",
            status_code=502,
            reason_code="network_error",
        ) from exc

    if resp.status_code >= 400:
        err_body: dict[str, Any] = {}
        try:
            parsed = resp.json()
            if isinstance(parsed, dict):
                err_body = parsed
        except (ValueError, json.JSONDecodeError):
            err_body = {}

        err_code = str(err_body.get("error") or "").strip().lower()
        safe_msg = _TOKEN_ERROR_MESSAGES.get(
            err_code,
            f"LinkedIn token exchange failed (HTTP {resp.status_code}).",
        )
        status = 400 if resp.status_code < 500 else 502
        raise LinkedInOAuthError(
            safe_msg,
            status_code=status,
            reason_code="provider_error",
        )

    body = _safe_json_object(resp, "LinkedIn token endpoint")
    access_token = str(body.get("access_token") or "").strip()
    if not access_token:
        raise LinkedInOAuthError(
            "LinkedIn token response did not include an access_token.",
            status_code=502,
            reason_code="provider_error",
        )

    return body


async def fetch_userinfo(access_token: str) -> dict[str, str]:
    """Fetch authenticated member profile via LinkedIn OpenID Connect userinfo endpoint."""
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.get(
                LINKEDIN_USERINFO_URL,
                headers={"Authorization": f"Bearer {access_token}"},
            )
    except httpx.HTTPError as exc:
        raise LinkedInOAuthError(
            f"Network error contacting LinkedIn userinfo endpoint: {type(exc).__name__}",
            status_code=502,
            reason_code="network_error",
        ) from exc

    if resp.status_code >= 400:
        raise LinkedInOAuthError(
            f"Failed to retrieve LinkedIn profile via userinfo (HTTP {resp.status_code}). "
            "Verify 'openid' and 'profile' scopes.",
            status_code=401 if resp.status_code in (401, 403) else 502,
            reason_code="provider_error",
        )

    data = _safe_json_object(resp, "LinkedIn userinfo endpoint")
    sub = str(data.get("sub") or "").strip()
    if not sub:
        raise LinkedInOAuthError(
            "LinkedIn userinfo response did not include member 'sub' identifier.",
            status_code=502,
            reason_code="provider_error",
        )

    display_name = str(data.get("name") or "").strip()
    if not display_name:
        given = str(data.get("given_name") or "").strip()
        family = str(data.get("family_name") or "").strip()
        display_name = f"{given} {family}".strip() or "LinkedIn Member"

    return {
        "account_id": sub,
        "author_urn": f"urn:li:person:{sub}",
        "display_name": display_name,
    }


def _parse_expires_in(raw: Any) -> int | None:
    """Validate LinkedIn expires_in seconds strictly, rejecting booleans and invalid values."""
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise LinkedInOAuthError(
            "LinkedIn token response contained an invalid 'expires_in' value.",
            status_code=502,
            reason_code="provider_error",
        )
    seconds = int(raw)
    if seconds <= 0:
        raise LinkedInOAuthError(
            "LinkedIn token response contained a non-positive 'expires_in' value.",
            status_code=502,
            reason_code="provider_error",
        )
    return seconds


def _save_connected_account(
    *,
    account_id: str,
    author_urn: str,
    display_name: str,
    scopes: str,
    access_token: str,
    refresh_token: str | None,
    expires_in: int | None,
) -> dict[str, Any]:
    """Encrypt tokens and upsert the connected LinkedIn account into SQLite."""
    encrypted_access = encrypt_token(access_token)
    encrypted_refresh = encrypt_token(refresh_token) if refresh_token else None

    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    expires_iso: str | None = None
    if expires_in is not None:
        validated_seconds = _parse_expires_in(expires_in)
        if validated_seconds is not None:
            expires_iso = (now_dt + timedelta(seconds=validated_seconds)).isoformat()

    with get_conn() as conn:
        existing = conn.execute(
            "SELECT id, connected_at FROM connected_accounts WHERE provider = ?",
            (LINKEDIN_PROVIDER,),
        ).fetchone()
        record_id = existing["id"] if existing else new_id()
        connected_at = existing["connected_at"] if existing else now_iso

        conn.execute(
            """
            INSERT INTO connected_accounts (
                id, provider, account_id, author_urn, display_name, scopes,
                encrypted_access_token, encrypted_refresh_token, expires_at,
                connected_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(provider) DO UPDATE SET
                account_id = excluded.account_id,
                author_urn = excluded.author_urn,
                display_name = excluded.display_name,
                scopes = excluded.scopes,
                encrypted_access_token = excluded.encrypted_access_token,
                encrypted_refresh_token = excluded.encrypted_refresh_token,
                expires_at = excluded.expires_at,
                updated_at = excluded.updated_at
            """,
            (
                record_id,
                LINKEDIN_PROVIDER,
                account_id,
                author_urn,
                display_name,
                scopes,
                encrypted_access,
                encrypted_refresh,
                expires_iso,
                connected_at,
                now_iso,
            ),
        )
        conn.commit()

    return {
        "provider": LINKEDIN_PROVIDER,
        "connected": True,
        "publishing_ready": True,
        "account_id": account_id,
        "author_urn": author_urn,
        "display_name": display_name,
        "scopes": _parse_scopes(scopes),
        "expires_at": expires_iso,
        "connected_at": connected_at,
        "updated_at": now_iso,
    }


async def complete_oauth_callback(code: str, state: str) -> dict[str, Any]:
    """Validate single-use CSRF state, exchange code, verify scopes, fetch profile, and store encrypted tokens."""
    consume_oauth_state(state)
    token_data = await exchange_code_for_token(code)

    access_token = str(token_data["access_token"])
    refresh_token_raw = token_data.get("refresh_token")
    refresh_token = str(refresh_token_raw).strip() if refresh_token_raw else None
    expires_in = _parse_expires_in(token_data.get("expires_in"))

    raw_scope = token_data.get("scope")
    if raw_scope is not None:
        granted_scopes = _parse_scopes(str(raw_scope))
    else:
        granted_scopes = list(get_settings().linkedin_oauth_scopes)

    if REQUIRED_PUBLISH_SCOPE not in granted_scopes:
        raise LinkedInOAuthError(
            f"LinkedIn did not grant the required '{REQUIRED_PUBLISH_SCOPE}' permission for publishing.",
            status_code=403,
            reason_code="missing_publish_scope",
        )

    profile = await fetch_userinfo(access_token)
    return _save_connected_account(
        account_id=profile["account_id"],
        author_urn=profile["author_urn"],
        display_name=profile["display_name"],
        scopes=" ".join(granted_scopes),
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=expires_in,
    )


def _fetch_connected_account_row(columns: str) -> sqlite3.Row | None:
    """Read the LinkedIn connected_accounts row, safely handling uninitialized DBs."""
    try:
        with get_conn() as conn:
            return conn.execute(
                f"SELECT {columns} FROM connected_accounts WHERE provider = ?",
                (LINKEDIN_PROVIDER,),
            ).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return None
        raise


def get_linkedin_connection_status() -> dict[str, Any]:
    """Return safe, non-secret connection and publishing-readiness status for LinkedIn."""
    settings = get_settings()
    row = _fetch_connected_account_row(
        "account_id, author_urn, display_name, scopes, encrypted_access_token, expires_at, connected_at, updated_at"
    )

    if row:
        expired = False
        if row["expires_at"]:
            try:
                exp_dt = _parse_utc_timestamp(row["expires_at"])
                expired = exp_dt <= datetime.now(timezone.utc)
            except ValueError:
                # Fail closed on malformed/corrupted expiry timestamps
                expired = True

        scopes = _parse_scopes(row["scopes"])
        has_publish_scope = REQUIRED_PUBLISH_SCOPE in scopes
        missing_scopes = [] if has_publish_scope else [REQUIRED_PUBLISH_SCOPE]

        decrypt_error = False
        if not expired:
            if not settings.token_encryption_configured:
                decrypt_error = True
            elif has_publish_scope:
                try:
                    decrypt_token(row["encrypted_access_token"])
                except TokenEncryptionError:
                    decrypt_error = True

        signed_in = (not expired) and (not decrypt_error)
        publishing_ready = signed_in and has_publish_scope

        return {
            "provider": LINKEDIN_PROVIDER,
            "oauth_configured": settings.linkedin_oauth_configured,
            "signed_in": signed_in,
            "connected": publishing_ready,
            "publishing_ready": publishing_ready,
            "expired": expired,
            "decrypt_error": decrypt_error,
            "reconnect_required": expired or (not has_publish_scope) or decrypt_error,
            "missing_scopes": missing_scopes,
            "source": "decrypt_error" if decrypt_error else "oauth",
            "account_id": row["account_id"],
            "author_urn": row["author_urn"],
            "display_name": row["display_name"],
            "scopes": scopes,
            "expires_at": row["expires_at"],
            "connected_at": row["connected_at"],
            "updated_at": row["updated_at"],
        }

    env_connected = bool(settings.linkedin_access_token and settings.linkedin_author_urn)
    return {
        "provider": LINKEDIN_PROVIDER,
        "oauth_configured": settings.linkedin_oauth_configured,
        "signed_in": False,
        "connected": env_connected,
        "publishing_ready": env_connected,
        "expired": False,
        "decrypt_error": False,
        "reconnect_required": False,
        "missing_scopes": [],
        "source": "env" if env_connected else "none",
        "account_id": None,
        "author_urn": settings.linkedin_author_urn if env_connected else None,
        "display_name": "Configured via .env" if env_connected else None,
        "scopes": [],
        "expires_at": None,
        "connected_at": None,
        "updated_at": None,
    }


def disconnect_linkedin_account() -> bool:
    """Remove stored LinkedIn OAuth credentials from SQLite."""
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM connected_accounts WHERE provider = ?",
            (LINKEDIN_PROVIDER,),
        )
        conn.commit()
        return cur.rowcount > 0


def get_active_linkedin_credentials() -> tuple[str | None, str | None, str]:
    """Resolve active LinkedIn (access_token, author_urn, source) from OAuth DB or .env fallback.

    If an OAuth access token is expired, malformed, or lacks `w_member_social`, this fails
    closed and returns `(None, author_urn, reason)` so the user is prompted to reconnect.
    """
    row = _fetch_connected_account_row(
        "author_urn, scopes, encrypted_access_token, expires_at"
    )

    if row:
        if row["expires_at"]:
            try:
                exp_dt = _parse_utc_timestamp(row["expires_at"])
                if exp_dt <= datetime.now(timezone.utc):
                    return None, row["author_urn"], "expired_oauth"
            except ValueError:
                return None, row["author_urn"], "expired_oauth"

        if not get_settings().token_encryption_configured:
            return None, row["author_urn"], "decrypt_error"

        scopes = _parse_scopes(row["scopes"])
        if REQUIRED_PUBLISH_SCOPE not in scopes:
            return None, row["author_urn"], "missing_scope"

        try:
            token = decrypt_token(row["encrypted_access_token"])
            return token, row["author_urn"], "oauth"
        except TokenEncryptionError:
            return None, row["author_urn"], "decrypt_error"

    settings = get_settings()
    if settings.linkedin_access_token and settings.linkedin_author_urn:
        return settings.linkedin_access_token, settings.linkedin_author_urn, "env"

    return None, None, "none"
