"""Google Gemini caption generation service using server-side credentials only."""

import json
from typing import Any

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel, Field

from app.config import get_settings


class GeminiServiceError(RuntimeError):
    """Structured error raised when the Gemini API fails, preserving HTTP status."""

    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code


class GeneratedVariant(BaseModel):
    platform: str = Field(..., description="Platform name: linkedin, instagram, or facebook")
    tone: str = Field(..., description="Short label describing the applied tone")
    caption: str = Field(
        ...,
        description="Platform-tailored post caption without duplicate hashtag block at the end unless natural",
    )
    hashtags: list[str] = Field(..., description="Platform-appropriate hashtags starting with #")
    call_to_action: str = Field(..., description="Short engagement prompt or CTA used")


class GeneratedCampaign(BaseModel):
    variants: list[GeneratedVariant]


PLATFORM_GUIDELINES: dict[str, str] = {
    "linkedin": (
        "LinkedIn: Professional, insightful, and credible. Use a strong opening hook, short scannable "
        "paragraphs or bullet points, a clear takeaway, an engaging professional question CTA, and 3-5 focused hashtags."
    ),
    "instagram": (
        "Instagram: Punchy, visual, and energetic. Open with an attention-grabbing first line, keep sentences "
        "easy to scan, reference the attached image if provided, include a friendly CTA (save/comment/share), and 8-12 relevant hashtags."
    ),
    "facebook": (
        "Facebook: Warm, approachable, and community-driven. Tell a concise story or share a relatable update, "
        "invite conversation in the comments, and use 2-4 clean hashtags."
    ),
}


def _classify_gemini_error(exc: genai_errors.APIError, model_name: str) -> GeminiServiceError:
    """Translate Gemini APIError into a clear error without leaking keys or falling back."""
    code = getattr(exc, "code", None) or 0
    status = str(getattr(exc, "status", "") or "").upper()
    msg = str(getattr(exc, "message", "") or str(exc))
    lower_msg = msg.lower()

    if code in (401, 403) or "API_KEY_INVALID" in status or "api key not valid" in lower_msg:
        return GeminiServiceError(
            "Invalid or unauthorized GEMINI_API_KEY. Verify your key in postpilot-ai/backend/.env.",
            status_code=401,
        )
    if code == 404 or "NOT_FOUND" in status:
        return GeminiServiceError(
            f"Configured Gemini model '{model_name}' was not found or is unavailable for your account (404). "
            "Check GEMINI_MODEL in backend/.env.",
            status_code=404,
        )
    if code == 429 or "RESOURCE_EXHAUSTED" in status or "quota" in lower_msg or "rate" in lower_msg:
        return GeminiServiceError(
            f"Gemini API rate limit or quota exceeded for model '{model_name}' (429). "
            "Wait a moment and retry, or check your Google AI Studio quota.",
            status_code=429,
        )
    return GeminiServiceError(
        f"Gemini API error ({code or 'unknown'}) for model '{model_name}': {msg}",
        status_code=502,
    )


def generate_platform_captions(
    *,
    topic: str,
    source_text: str,
    platforms: list[str],
    tone_preference: str = "auto",
    image_bytes: bytes | None = None,
    image_mime: str | None = None,
    media_context: str | None = None,
) -> list[dict[str, Any]]:
    """Generate distinct, platform-adapted captions via Google Gemini API."""
    settings = get_settings()
    if not settings.gemini_configured:
        raise ValueError(
            "GEMINI_API_KEY is not set on the backend. Add it to postpilot-ai/backend/.env and restart the server."
        )

    model_name = settings.gemini_model
    client = genai.Client(api_key=settings.gemini_api_key)

    selected_rules = "\n".join(
        f"- {PLATFORM_GUIDELINES[p]}" for p in platforms if p in PLATFORM_GUIDELINES
    )
    tone_instruction = (
        "Choose the best native tone for each platform."
        if tone_preference == "auto"
        else f"Blend a '{tone_preference}' brand voice with each platform's native style."
    )

    media_note = f"\nAttached media details: {media_context}" if media_context else ""

    prompt_text = f"""You are PostPilot AI, an expert social media strategist.
Create separate, genuinely distinct social media posts tailored for each requested platform.

Requested platforms: {", ".join(platforms)}
Topic: {topic}
Tone preference: {tone_instruction}

Source brief / notes from the user:
{source_text}{media_note}

Platform rules:
{selected_rules}

Requirements:
1. Generate EXACTLY one variant for each requested platform ({", ".join(platforms)}).
2. Do NOT reuse the exact same text across platforms—adapt structure, length, hook, and CTA.
3. Put hashtags in the `hashtags` array (each starting with `#`) rather than dumping a raw tag wall at the end of `caption`.
4. Stay faithful to the facts in the user's brief and uploaded image (if any); do not invent fake metrics, discounts, or dates.
"""

    contents: list[Any] = [prompt_text]
    if image_bytes and image_mime:
        contents.append(types.Part.from_bytes(data=image_bytes, mime_type=image_mime))

    try:
        response = client.models.generate_content(
            model=model_name,
            contents=contents,
            config=types.GenerateContentConfig(
                temperature=0.7,
                response_mime_type="application/json",
                response_schema=GeneratedCampaign,
            ),
        )
    except genai_errors.APIError as exc:
        raise _classify_gemini_error(exc, model_name) from exc

    if not response.text:
        raise GeminiServiceError("Gemini returned an empty response. Please try again.", status_code=502)

    try:
        parsed = json.loads(response.text)
    except json.JSONDecodeError as exc:
        raise GeminiServiceError("Gemini returned malformed JSON. Please retry.", status_code=502) from exc

    raw_variants = parsed.get("variants", [])

    by_platform: dict[str, dict[str, Any]] = {}
    for item in raw_variants:
        plat = str(item.get("platform", "")).strip().lower()
        if plat in platforms:
            tags = [
                t if str(t).startswith("#") else f"#{str(t).lstrip('#')}"
                for t in item.get("hashtags", [])
                if str(t).strip()
            ]
            by_platform[plat] = {
                "platform": plat,
                "tone": str(item.get("tone", "Tailored")).strip() or "Tailored",
                "caption": str(item.get("caption", "")).strip(),
                "hashtags": tags,
                "call_to_action": str(item.get("call_to_action", "")).strip(),
            }

    missing = [p for p in platforms if p not in by_platform or not by_platform[p]["caption"]]
    if missing:
        raise GeminiServiceError(
            f"Gemini did not return complete captions for: {', '.join(missing)}. Please retry.",
            status_code=502,
        )

    return [by_platform[p] for p in platforms]
