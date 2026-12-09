"""Tests for MP4/MOV validation, pure-Python BMFF inspection, thumbnails, and missing-FFmpeg fallback."""

from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from app.config import get_settings
from app.services.video_processor import (
    generate_video_thumbnail,
    inspect_video_file,
    process_platform_video_variants,
)


def _atom(tag: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", 8 + len(payload)) + tag + payload


def _build_minimal_mp4(width: int = 1280, height: int = 720, duration_sec: int = 12) -> bytes:
    """Construct a valid minimal ISO-BMFF MP4 header with ftyp + moov (mvhd + trak/tkhd)."""
    ftyp = _atom(b"ftyp", b"isom\x00\x00\x02\x00isomiso2mp41")

    # mvhd version 0: 4 bytes flags + 4 creation + 4 mod + 4 timescale + 4 duration + remaining 80 bytes
    mvhd_payload = struct.pack(">IIIIII", 0, 0, 0, 1000, duration_sec * 1000, 0x00010000) + (b"\x00" * 76)
    mvhd = _atom(b"mvhd", mvhd_payload)

    # tkhd version 0: offset 76 -> width (16.16 fixed), height (16.16 fixed)
    tkhd_payload = bytearray(84)
    struct.pack_into(">II", tkhd_payload, 76, width << 16, height << 16)
    tkhd = _atom(b"tkhd", bytes(tkhd_payload))
    trak = _atom(b"trak", tkhd)

    moov = _atom(b"moov", mvhd + trak)
    return ftyp + moov


class VideoProcessorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_dir = Path(self.tmp.name) / "originals"
        self.var_dir = Path(self.tmp.name) / "variants"
        self.thumb_dir = Path(self.tmp.name) / "thumbnails"
        self.orig_dir.mkdir(parents=True, exist_ok=True)
        self.var_dir.mkdir(parents=True, exist_ok=True)
        self.thumb_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_pure_python_mp4_metadata_inspection_without_ffprobe(self) -> None:
        mp4_path = self.orig_dir / "demo.mp4"
        mp4_path.write_bytes(_build_minimal_mp4(1920, 1080, 15))

        settings = get_settings()
        with patch.object(settings, "ffprobe_path", None):
            meta = inspect_video_file(mp4_path)

        self.assertEqual(meta.width, 1920)
        self.assertEqual(meta.height, 1080)
        self.assertEqual(meta.duration_seconds, 15.0)
        self.assertAlmostEqual(meta.aspect_ratio, 1.7778, places=3)

    def test_rejects_invalid_non_mp4_file(self) -> None:
        bad_path = self.orig_dir / "fake.mp4"
        bad_path.write_bytes(b"NOT_A_REAL_VIDEO_FILE_CONTENT_123456")

        settings = get_settings()
        with patch.object(settings, "ffprobe_path", None):
            with self.assertRaises(ValueError):
                inspect_video_file(bad_path)

    def test_graceful_fallback_when_ffmpeg_missing(self) -> None:
        mp4_path = self.orig_dir / "short.mp4"
        mp4_path.write_bytes(_build_minimal_mp4(1080, 1920, 10))

        settings = get_settings()
        with patch.object(settings, "ffprobe_path", None), patch.object(settings, "ffmpeg_path", None):
            meta = inspect_video_file(mp4_path)
            thumb_name = generate_video_thumbnail(
                video_path=mp4_path,
                thumbnails_dir=self.thumb_dir,
                metadata=meta,
            )
            variants = process_platform_video_variants(
                original_path=mp4_path,
                variants_dir=self.var_dir,
                platforms=["linkedin", "instagram", "facebook"],
                metadata=meta,
            )

        self.assertIsNotNone(thumb_name)
        self.assertTrue((self.thumb_dir / thumb_name).is_file())
        self.assertEqual(len(variants), 3)
        for v in variants:
            self.assertEqual(v.processing_status, "passthrough_no_ffmpeg")
            self.assertEqual(v.aspect_ratio_label, "9:16")
            self.assertTrue(v.output_path.is_file())


if __name__ == "__main__":
    unittest.main()
