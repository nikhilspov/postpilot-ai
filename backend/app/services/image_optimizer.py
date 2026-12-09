"""Dynamic image inspection, subject-aware cropping, resizing, and platform optimization."""

from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
import uuid

from PIL import Image, ImageEnhance, ImageFilter, ImageOps

ASPECT_PRESETS: dict[str, tuple[int, int]] = {
    "1:1": (1080, 1080),
    "4:5": (1080, 1350),
    # 1080x566 = 1.9081, safely <= Instagram's strict 1.91 maximum
    "1.91:1": (1080, 566),
    "16:9": (1280, 720),
}

PLATFORM_IMAGE_RULES: dict[str, dict] = {
    "linkedin": {
        "max_bytes": 5 * 1024 * 1024,
        "min_ratio": 0.57,
        "max_ratio": 3.0,
        "preferred_mime": "image/jpeg",
    },
    "instagram": {
        "max_bytes": 8 * 1024 * 1024,
        "min_ratio": 0.8,
        "max_ratio": 1.91,
        "preferred_mime": "image/jpeg",
    },
    "facebook": {
        "max_bytes": 8 * 1024 * 1024,
        "min_ratio": 0.5,
        "max_ratio": 2.5,
        "preferred_mime": "image/jpeg",
    },
}


@dataclass
class ImageMetadata:
    width: int
    height: int
    aspect_ratio: float
    image_format: str
    mime_type: str
    file_size_bytes: int


@dataclass
class OptimizedImageVariant:
    platform: str
    aspect_ratio_label: str
    crop_mode: str
    filename: str
    output_path: Path
    mime_type: str
    width: int
    height: int
    file_size_bytes: int
    validation_warnings: list[str]


def inspect_image_bytes(raw_bytes: bytes, content_type: str | None = None) -> ImageMetadata:
    """Inspect uploaded image bytes (applying EXIF orientation) and return true metadata."""
    with Image.open(BytesIO(raw_bytes)) as img:
        oriented = ImageOps.exif_transpose(img)
        width, height = oriented.size
        fmt = (img.format or "JPEG").upper()

    mime_map = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}
    resolved_mime = mime_map.get(fmt) or content_type or "image/jpeg"
    ratio = round(width / max(height, 1), 4)
    return ImageMetadata(
        width=width,
        height=height,
        aspect_ratio=ratio,
        image_format=fmt,
        mime_type=resolved_mime,
        file_size_bytes=len(raw_bytes),
    )


def _auto_preset_for_platform(platform: str, source_ratio: float) -> str:
    """Choose the best native aspect-ratio preset for a platform given the source image."""
    if source_ratio < 0.92:
        return "4:5"
    if source_ratio <= 1.15:
        return "1:1"
    if platform == "facebook" and source_ratio >= 1.65:
        return "16:9"
    return "1.91:1"


def _find_subject_focus(img: Image.Image, target_ratio: float) -> tuple[float, float]:
    """Estimate the visual subject center (0..1, 0..1) using edge-energy saliency."""
    thumb = img.convert("L")
    thumb.thumbnail((160, 160), Image.Resampling.BILINEAR)
    edges = thumb.filter(ImageFilter.FIND_EDGES)
    tw, th = edges.size
    if tw < 4 or th < 4:
        return (0.5, 0.5)

    pixels = list(
        edges.get_flattened_data()
        if hasattr(edges, "get_flattened_data")
        else edges.getdata()
    )
    # Compute crop box dimensions on the thumbnail at target_ratio
    src_ratio = tw / th
    if src_ratio > target_ratio:
        win_h = th
        win_w = max(1, int(round(th * target_ratio)))
    else:
        win_w = tw
        win_h = max(1, int(round(tw / target_ratio)))

    # Prefix sum for fast 2D saliency window scoring
    prefix = [[0] * (tw + 1) for _ in range(th + 1)]
    for y in range(th):
        row_acc = 0
        row_off = y * tw
        for x in range(tw):
            row_acc += pixels[row_off + x]
            prefix[y + 1][x + 1] = prefix[y][x + 1] + row_acc

    max_x = max(0, tw - win_w)
    max_y = max(0, th - win_h)
    step_x = max(1, max_x // 16) if max_x else 1
    step_y = max(1, max_y // 16) if max_y else 1

    best_score = -1.0
    best_cx, best_cy = 0.5, 0.5

    y_candidates = list(range(0, max_y + 1, step_y)) or [0]
    x_candidates = list(range(0, max_x + 1, step_x)) or [0]

    for y0 in y_candidates:
        y1 = min(th, y0 + win_h)
        for x0 in x_candidates:
            x1 = min(tw, x0 + win_w)
            energy = prefix[y1][x1] - prefix[y0][x1] - prefix[y1][x0] + prefix[y0][x0]
            cx = (x0 + win_w / 2) / tw
            cy = (y0 + win_h / 2) / th
            # Gentle center preference on near-ties
            center_dist = abs(cx - 0.5) + abs(cy - 0.5)
            score = energy * (1.0 - 0.08 * center_dist)
            if score > best_score:
                best_score = score
                best_cx, best_cy = cx, cy

    return (round(best_cx, 4), round(best_cy, 4))


def _crop_to_aspect(
    img: Image.Image, target_w: int, target_h: int, focus_x: float, focus_y: float
) -> Image.Image:
    """Crop image proportionally to target aspect ratio around (focus_x, focus_y) and resize without distortion."""
    src_w, src_h = img.size
    target_ratio = target_w / target_h
    src_ratio = src_w / max(src_h, 1)

    if abs(src_ratio - target_ratio) < 0.005:
        crop_box = (0, 0, src_w, src_h)
    elif src_ratio > target_ratio:
        crop_h = src_h
        crop_w = max(1, int(round(src_h * target_ratio)))
        cx = int(round(focus_x * src_w))
        x0 = max(0, min(src_w - crop_w, cx - crop_w // 2))
        crop_box = (x0, 0, x0 + crop_w, crop_h)
    else:
        crop_w = src_w
        crop_h = max(1, int(round(src_w / target_ratio)))
        cy = int(round(focus_y * src_h))
        y0 = max(0, min(src_h - crop_h, cy - crop_h // 2))
        crop_box = (0, y0, crop_w, y0 + crop_h)

    cropped = img.crop(crop_box)
    # Never upscale tiny images above 1.25x if smaller, while maintaining exact target aspect ratio
    cw, ch = cropped.size
    if cw < target_w and ch < target_h:
        scale_limit = min(1.25, target_w / max(cw, 1))
        out_w = max(320, int(round(cw * scale_limit)))
        out_h = max(320, int(round(out_w / target_ratio)))
        return cropped.resize((out_w, out_h), Image.Resampling.LANCZOS)

    return cropped.resize((target_w, target_h), Image.Resampling.LANCZOS)


def _fit_without_cropping(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    """Fit full image inside target frame using a soft blurred backdrop—no stretching or subject loss."""
    bg = ImageOps.fit(img, (target_w, target_h), method=Image.Resampling.BILINEAR)
    bg = bg.filter(ImageFilter.GaussianBlur(radius=28))
    bg = ImageEnhance.Brightness(bg).enhance(0.45)

    contained = ImageOps.contain(img, (target_w, target_h), method=Image.Resampling.LANCZOS)
    offset_x = (target_w - contained.width) // 2
    offset_y = (target_h - contained.height) // 2
    bg.paste(contained, (offset_x, offset_y))
    return bg


def _encode_under_limit(
    img: Image.Image, dest_path: Path, max_bytes: int, keep_png: bool = False
) -> tuple[str, int]:
    """Encode image to disk with adaptive compression so file size meets platform API limits."""
    if keep_png:
        buf = BytesIO()
        img.save(buf, format="PNG", optimize=True)
        data = buf.getvalue()
        if len(data) <= max_bytes:
            dest_path.write_bytes(data)
            return ("image/png", len(data))
        # Fall back to high-quality JPEG if PNG exceeds platform byte budget
        dest_path = dest_path.with_suffix(".jpg")

    rgb = img.convert("RGB")
    for quality in (88, 82, 76, 68):
        buf = BytesIO()
        rgb.save(buf, format="JPEG", quality=quality, optimize=True, progressive=True)
        data = buf.getvalue()
        if len(data) <= max_bytes or quality == 68:
            dest_path.write_bytes(data)
            return ("image/jpeg", len(data))

    raise RuntimeError("Failed to compress image.")


def generate_platform_image_variants(
    *,
    original_path: Path,
    variants_dir: Path,
    platforms: list[str],
    aspect_preset: str = "auto",
    crop_mode: str = "auto",
    focus_x: float = 0.5,
    focus_y: float = 0.5,
) -> list[OptimizedImageVariant]:
    """Generate separate optimized image files for each target platform."""
    variants_dir.mkdir(parents=True, exist_ok=True)
    results: list[OptimizedImageVariant] = []

    with Image.open(original_path) as raw_img:
        base_img = ImageOps.exif_transpose(raw_img)
        if base_img.mode in ("RGBA", "LA", "P"):
            rgba = base_img.convert("RGBA")
            white_bg = Image.new("RGB", rgba.size, (15, 23, 42))
            white_bg.paste(rgba, mask=rgba.split()[-1])
            rgb_source = white_bg
            has_alpha = True
        else:
            rgb_source = base_img.convert("RGB")
            has_alpha = False

    src_w, src_h = rgb_source.size
    src_ratio = src_w / max(src_h, 1)

    for platform in platforms:
        rules = PLATFORM_IMAGE_RULES[platform]
        warnings: list[str] = []

        chosen_preset = (
            _auto_preset_for_platform(platform, src_ratio)
            if aspect_preset == "auto"
            else aspect_preset
        )
        if chosen_preset not in ASPECT_PRESETS:
            chosen_preset = "1:1"

        target_w, target_h = ASPECT_PRESETS[chosen_preset]
        target_ratio = target_w / target_h

        if not (rules["min_ratio"] <= target_ratio <= rules["max_ratio"]):
            warnings.append(
                f"Preset {chosen_preset} was adjusted to match {platform} official ratio bounds."
            )
            chosen_preset = "1.91:1" if target_ratio > rules["max_ratio"] else "4:5"
            target_w, target_h = ASPECT_PRESETS[chosen_preset]
            target_ratio = target_w / target_h

        if crop_mode == "fit":
            processed = _fit_without_cropping(rgb_source, target_w, target_h)
        elif crop_mode == "manual":
            processed = _crop_to_aspect(rgb_source, target_w, target_h, focus_x, focus_y)
        else:
            auto_x, auto_y = _find_subject_focus(rgb_source, target_ratio)
            processed = _crop_to_aspect(rgb_source, target_w, target_h, auto_x, auto_y)

        # Instagram strictly requires JPEG; LinkedIn/Facebook accept JPEG (or PNG when alpha/graphic)
        keep_png = (
            platform != "instagram"
            and has_alpha
            and original_path.suffix.lower() == ".png"
        )
        ext = ".png" if keep_png else ".jpg"
        out_name = f"{platform}_{uuid.uuid4().hex[:12]}{ext}"
        out_path = variants_dir / out_name

        if platform == "instagram" and original_path.suffix.lower() in {".png", ".webp"}:
            warnings.append("Converted to sRGB JPEG to satisfy Instagram Graph API requirements.")
        elif platform == "linkedin" and original_path.suffix.lower() == ".webp":
            warnings.append("Converted from WebP to JPEG for LinkedIn Images API compatibility.")

        mime_type, byte_len = _encode_under_limit(
            processed, out_path, rules["max_bytes"], keep_png=keep_png
        )
        actual_name = out_path.name if mime_type == "image/png" or ext == ".jpg" else out_path.with_suffix(".jpg").name
        final_path = variants_dir / actual_name

        if byte_len > rules["max_bytes"]:
            warnings.append(
                f"Compressed size ({byte_len // 1024} KB) still exceeds {platform} limit."
            )

        results.append(
            OptimizedImageVariant(
                platform=platform,
                aspect_ratio_label=chosen_preset,
                crop_mode=crop_mode,
                filename=actual_name,
                output_path=final_path,
                mime_type=mime_type,
                width=processed.width,
                height=processed.height,
                file_size_bytes=byte_len,
                validation_warnings=warnings,
            )
        )

    return results
