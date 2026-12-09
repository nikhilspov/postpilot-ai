"""Video validation, ISO-BMFF/FFprobe metadata inspection, thumbnailing, and FFmpeg processing."""

from dataclasses import dataclass
import json
from pathlib import Path
import shutil
import struct
import subprocess
import uuid

from PIL import Image, ImageDraw

from app.config import get_settings

MAX_VIDEO_BYTES = 150 * 1024 * 1024  # 150 MB upload cap

PLATFORM_VIDEO_RULES: dict[str, dict] = {
    "linkedin": {
        "max_bytes": 200 * 1024 * 1024,
        "min_duration": 3.0,
        "max_duration": 600.0,
        "max_width": 1920,
        "preferred_mime": "video/mp4",
    },
    "instagram": {
        "max_bytes": 100 * 1024 * 1024,
        "min_duration": 3.0,
        "max_duration": 900.0,
        "max_width": 1080,
        "preferred_mime": "video/mp4",
    },
    "facebook": {
        "max_bytes": 500 * 1024 * 1024,
        "min_duration": 1.0,
        "max_duration": 2700.0,
        "max_width": 1920,
        "preferred_mime": "video/mp4",
    },
}


@dataclass
class VideoMetadata:
    width: int | None
    height: int | None
    aspect_ratio: float | None
    duration_seconds: float | None
    codec_name: str | None
    file_size_bytes: int
    container_format: str


@dataclass
class ProcessedVideoVariant:
    platform: str
    aspect_ratio_label: str
    filename: str
    output_path: Path
    mime_type: str
    width: int | None
    height: int | None
    duration_seconds: float | None
    file_size_bytes: int
    processing_status: str  # 'ready' | 'passthrough_no_ffmpeg' | 'failed'
    validation_warnings: list[str]


def _iter_bmff_boxes(data: bytes, start: int = 0, end: int | None = None):
    """Iterate top-level or nested ISO-BMFF (MP4/MOV) boxes safely without executing anything."""
    limit = len(data) if end is None else min(end, len(data))
    pos = start
    while pos + 8 <= limit:
        size = struct.unpack(">I", data[pos : pos + 4])[0]
        box_type = data[pos + 4 : pos + 8]
        header = 8
        if size == 1:
            if pos + 16 > limit:
                break
            size = struct.unpack(">Q", data[pos + 8 : pos + 16])[0]
            header = 16
        elif size == 0:
            size = limit - pos
        if size < header or pos + size > limit:
            break
        yield box_type, pos + header, pos + size
        pos += size


def _parse_mp4_mov_metadata(video_path: Path) -> tuple[float | None, int | None, int | None, str]:
    """Extract duration, width, height, and ftyp brand from MP4/MOV atoms in pure Python."""
    file_size = video_path.stat().st_size
    if file_size < 16:
        raise ValueError("Video file is too small to be a valid MP4 or MOV.")

    # Read up to first 4 MB + last 2 MB if huge, or whole file if <= 16 MB, to locate moov atom
    if file_size <= 16 * 1024 * 1024:
        raw = video_path.read_bytes()
    else:
        with video_path.open("rb") as fh:
            head = fh.read(6 * 1024 * 1024)
            fh.seek(max(0, file_size - 4 * 1024 * 1024))
            tail = fh.read()
        raw = head + tail

    has_ftyp = False
    brand = "mp4"
    duration_sec: float | None = None
    width: int | None = None
    height: int | None = None

    for btype, payload_start, payload_end in _iter_bmff_boxes(raw):
        if btype == b"ftyp":
            has_ftyp = True
            major = raw[payload_start : payload_start + 4].decode("ascii", errors="ignore").strip()
            if major == "qt":
                brand = "mov"
        elif btype == b"moov":
            for child_type, c_start, c_end in _iter_bmff_boxes(raw, payload_start, payload_end):
                if child_type == b"mvhd" and c_end - c_start >= 20:
                    version = raw[c_start]
                    if version == 0 and c_end - c_start >= 20:
                        timescale, dur = struct.unpack(">II", raw[c_start + 12 : c_start + 20])
                        if timescale > 0:
                            duration_sec = round(dur / timescale, 2)
                    elif version == 1 and c_end - c_start >= 32:
                        timescale = struct.unpack(">I", raw[c_start + 20 : c_start + 24])[0]
                        dur = struct.unpack(">Q", raw[c_start + 24 : c_start + 32])[0]
                        if timescale > 0:
                            duration_sec = round(dur / timescale, 2)
                elif child_type == b"trak":
                    for t_type, t_start, t_end in _iter_bmff_boxes(raw, c_start, c_end):
                        if t_type == b"tkhd":
                            version = raw[t_start]
                            offset = 76 if version == 0 else 88
                            if t_end - t_start >= offset + 8:
                                w_fixed, h_fixed = struct.unpack(
                                    ">II", raw[t_start + offset : t_start + offset + 8]
                                )
                                w_px = w_fixed >> 16
                                h_px = h_fixed >> 16
                                if w_px > 0 and h_px > 0:
                                    width, height = w_px, h_px

    if not has_ftyp and video_path.suffix.lower() not in {".mp4", ".mov"}:
        raise ValueError("Invalid video container: missing MP4/MOV ftyp header.")
    if not has_ftyp:
        raise ValueError("Uploaded file is not a valid MP4 or MOV video container.")

    return duration_sec, width, height, brand


def inspect_video_file(video_path: Path) -> VideoMetadata:
    """Inspect video dimensions, duration, and format using ffprobe if available or pure Python fallback."""
    settings = get_settings()
    file_size = video_path.stat().st_size

    if settings.ffprobe_path:
        try:
            proc = subprocess.run(
                [
                    settings.ffprobe_path,
                    "-v",
                    "quiet",
                    "-print_format",
                    "json",
                    "-show_format",
                    "-show_streams",
                    str(video_path),
                ],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout:
                info = json.loads(proc.stdout)
                streams = info.get("streams", [])
                v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
                fmt = info.get("format", {})
                if v_stream:
                    w = int(v_stream.get("width") or 0) or None
                    h = int(v_stream.get("height") or 0) or None
                    dur_raw = v_stream.get("duration") or fmt.get("duration")
                    dur = round(float(dur_raw), 2) if dur_raw else None
                    ratio = round(w / h, 4) if (w and h) else None
                    return VideoMetadata(
                        width=w,
                        height=h,
                        aspect_ratio=ratio,
                        duration_seconds=dur,
                        codec_name=v_stream.get("codec_name"),
                        file_size_bytes=file_size,
                        container_format=video_path.suffix.lstrip(".").lower() or "mp4",
                    )
        except Exception:
            pass

    dur, w, h, brand = _parse_mp4_mov_metadata(video_path)
    ratio = round(w / h, 4) if (w and h) else None
    return VideoMetadata(
        width=w,
        height=h,
        aspect_ratio=ratio,
        duration_seconds=dur,
        codec_name=None,
        file_size_bytes=file_size,
        container_format=brand,
    )


def generate_video_thumbnail(
    *,
    video_path: Path,
    thumbnails_dir: Path,
    metadata: VideoMetadata,
    uploaded_poster_bytes: bytes | None = None,
) -> str | None:
    """Create a JPEG thumbnail using FFmpeg, browser-captured poster, or Pillow fallback card."""
    thumbnails_dir.mkdir(parents=True, exist_ok=True)
    thumb_name = f"thumb_{uuid.uuid4().hex[:12]}.jpg"
    thumb_path = thumbnails_dir / thumb_name
    settings = get_settings()

    if settings.ffmpeg_path:
        seek_sec = 0.5
        if metadata.duration_seconds and metadata.duration_seconds > 2.0:
            seek_sec = min(2.0, round(metadata.duration_seconds * 0.2, 2))
        proc = subprocess.run(
            [
                settings.ffmpeg_path,
                "-y",
                "-ss",
                str(seek_sec),
                "-i",
                str(video_path),
                "-vframes",
                "1",
                "-q:v",
                "3",
                str(thumb_path),
            ],
            capture_output=True,
            timeout=30,
            check=False,
        )
        if proc.returncode == 0 and thumb_path.is_file() and thumb_path.stat().st_size > 0:
            return thumb_name

    if uploaded_poster_bytes:
        try:
            from io import BytesIO

            with Image.open(BytesIO(uploaded_poster_bytes)) as img:
                img.convert("RGB").save(thumb_path, format="JPEG", quality=86, optimize=True)
            return thumb_name
        except Exception:
            pass

    # Clean informative placeholder card when FFmpeg is absent and no poster frame was uploaded
    card = Image.new("RGB", (960, 540), (15, 23, 42))
    draw = ImageDraw.Draw(card)
    draw.rectangle([28, 28, 932, 512], outline=(99, 102, 241), width=3)
    res_text = f"{metadata.width}x{metadata.height}" if metadata.width and metadata.height else "Video Ready"
    dur_text = f"{metadata.duration_seconds:.1f}s" if metadata.duration_seconds else "Duration unknown"
    draw.text((64, 210), "PostPilot AI • Video Attachment", fill=(165, 180, 252))
    draw.text((64, 255), f"Resolution: {res_text}   |   Length: {dur_text}", fill=(241, 245, 249))
    draw.text(
        (64, 305),
        "Install FFmpeg for automatic frame thumbnails & transcoding.",
        fill=(148, 163, 184),
    )
    card.save(thumb_path, format="JPEG", quality=85)
    return thumb_name


def _aspect_label(ratio: float | None) -> str:
    if not ratio:
        return "original"
    if ratio < 0.68:
        return "9:16"
    if ratio < 0.9:
        return "4:5"
    if ratio <= 1.15:
        return "1:1"
    if ratio >= 1.65:
        return "16:9"
    return "1.91:1"


def process_platform_video_variants(
    *,
    original_path: Path,
    variants_dir: Path,
    platforms: list[str],
    metadata: VideoMetadata,
) -> list[ProcessedVideoVariant]:
    """Validate and optionally transcode/compress videos per platform without cropping content."""
    variants_dir.mkdir(parents=True, exist_ok=True)
    settings = get_settings()
    ffmpeg = settings.ffmpeg_path
    variants: list[ProcessedVideoVariant] = []
    ratio_lbl = _aspect_label(metadata.aspect_ratio)

    # Cache transcoded profiles keyed by (max_width) so identical profiles aren't re-encoded 3 times
    transcode_cache: dict[int, tuple[Path, VideoMetadata]] = {}

    for platform in platforms:
        rules = PLATFORM_VIDEO_RULES[platform]
        warnings: list[str] = []

        if metadata.duration_seconds is not None:
            if metadata.duration_seconds < rules["min_duration"]:
                warnings.append(
                    f"Video duration ({metadata.duration_seconds}s) is shorter than {platform}'s {rules['min_duration']}s minimum."
                )
            elif metadata.duration_seconds > rules["max_duration"]:
                warnings.append(
                    f"Video duration ({metadata.duration_seconds}s) exceeds {platform}'s {int(rules['max_duration'])}s limit."
                )

        if platform == "instagram" and metadata.aspect_ratio is not None:
            if not (0.5 <= metadata.aspect_ratio <= 1.91):
                warnings.append(
                    "Instagram Reels/video expects aspect ratio between 9:16 and 1.91:1 (video was not silently cropped)."
                )

        needs_transcode = (
            original_path.suffix.lower() != ".mp4"
            or metadata.file_size_bytes > rules["max_bytes"]
            or (metadata.width is not None and metadata.width > rules["max_width"])
        )

        out_name = f"{platform}_{uuid.uuid4().hex[:12]}.mp4"
        out_path = variants_dir / out_name

        if ffmpeg and needs_transcode:
            max_w = rules["max_width"]
            if max_w not in transcode_cache:
                cached_path = variants_dir / f"transcoded_{max_w}_{uuid.uuid4().hex[:8]}.mp4"
                scale_filter = f"scale='min({max_w},iw)':-2"
                proc = subprocess.run(
                    [
                        ffmpeg,
                        "-y",
                        "-i",
                        str(original_path),
                        "-vf",
                        scale_filter,
                        "-c:v",
                        "libx264",
                        "-preset",
                        "veryfast",
                        "-crf",
                        "24",
                        "-pix_fmt",
                        "yuv420p",
                        "-c:a",
                        "aac",
                        "-b:a",
                        "128k",
                        "-movflags",
                        "+faststart",
                        str(cached_path),
                    ],
                    capture_output=True,
                    timeout=180,
                    check=False,
                )
                if proc.returncode == 0 and cached_path.is_file():
                    transcoded_meta = inspect_video_file(cached_path)
                    transcode_cache[max_w] = (cached_path, transcoded_meta)

            if max_w in transcode_cache:
                src_cached, t_meta = transcode_cache[max_w]
                shutil.copy2(src_cached, out_path)
                variants.append(
                    ProcessedVideoVariant(
                        platform=platform,
                        aspect_ratio_label=ratio_lbl,
                        filename=out_name,
                        output_path=out_path,
                        mime_type="video/mp4",
                        width=t_meta.width,
                        height=t_meta.height,
                        duration_seconds=t_meta.duration_seconds,
                        file_size_bytes=t_meta.file_size_bytes,
                        processing_status="ready",
                        validation_warnings=warnings,
                    )
                )
                continue
            warnings.append("FFmpeg transcoding failed; using original video file.")

        # Passthrough path (either already optimal MP4 or FFmpeg not installed)
        ext = original_path.suffix.lower() or ".mp4"
        out_name = f"{platform}_{uuid.uuid4().hex[:12]}{ext}"
        out_path = variants_dir / out_name
        shutil.copy2(original_path, out_path)

        status = "ready"
        if not ffmpeg:
            status = "passthrough_no_ffmpeg"
            if ext != ".mp4":
                warnings.append(
                    f"FFmpeg is not installed to convert {ext.upper()} to MP4 for {platform}."
                )
            elif metadata.file_size_bytes > rules["max_bytes"]:
                warnings.append(
                    f"Video exceeds {platform} size limit and FFmpeg is not installed to compress it."
                )

        mime = "video/quicktime" if ext == ".mov" else "video/mp4"
        variants.append(
            ProcessedVideoVariant(
                platform=platform,
                aspect_ratio_label=ratio_lbl,
                filename=out_name,
                output_path=out_path,
                mime_type=mime,
                width=metadata.width,
                height=metadata.height,
                duration_seconds=metadata.duration_seconds,
                file_size_bytes=metadata.file_size_bytes,
                processing_status=status,
                validation_warnings=warnings,
            )
        )

    return variants
