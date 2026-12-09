"""Tests for FFmpeg/FFprobe discovery, explicit config overrides, caching, and diagnostics."""

import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from app.config import get_settings
from app.main import health_check
from app.services.media_tools import resolve_executable


class MediaToolsDiscoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.bin_dir = Path(self.tmp.name) / "bin"
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        self.fake_ffmpeg = self.bin_dir / "ffmpeg.exe"
        self.fake_ffprobe = self.bin_dir / "ffprobe.exe"
        self.fake_ffmpeg.write_bytes(b"fake")
        self.fake_ffprobe.write_bytes(b"fake")

        self._orig_ffmpeg = os.environ.pop("FFMPEG_PATH", None)
        self._orig_ffprobe = os.environ.pop("FFPROBE_PATH", None)
        get_settings.cache_clear()

    def tearDown(self) -> None:
        if self._orig_ffmpeg is not None:
            os.environ["FFMPEG_PATH"] = self._orig_ffmpeg
        else:
            os.environ.pop("FFMPEG_PATH", None)
        if self._orig_ffprobe is not None:
            os.environ["FFPROBE_PATH"] = self._orig_ffprobe
        else:
            os.environ.pop("FFPROBE_PATH", None)
        get_settings.cache_clear()
        self.tmp.cleanup()

    def test_explicit_executable_and_directory_paths(self) -> None:
        # 1) Explicit full file path for ffmpeg, explicit directory for ffprobe
        os.environ["FFMPEG_PATH"] = str(self.fake_ffmpeg)
        os.environ["FFPROBE_PATH"] = str(self.bin_dir)
        get_settings.cache_clear()

        settings = get_settings()
        self.assertEqual(Path(settings.ffmpeg_path), self.fake_ffmpeg.resolve())
        self.assertEqual(Path(settings.ffprobe_path), self.fake_ffprobe.resolve())
        self.assertTrue(settings.media_capabilities["ffmpeg_available"])
        self.assertTrue(settings.media_capabilities["ffprobe_available"])
        self.assertEqual(settings.media_capabilities["ffmpeg_source"], "explicit_env")
        self.assertEqual(settings.media_capabilities["diagnostics"], [])

    def test_invalid_explicit_path_reports_false_and_diagnostic(self) -> None:
        missing_path = str(Path(self.tmp.name) / "does_not_exist" / "ffmpeg.exe")
        os.environ["FFMPEG_PATH"] = missing_path
        get_settings.cache_clear()

        settings = get_settings()
        self.assertIsNone(settings.ffmpeg_path)
        self.assertFalse(settings.media_capabilities["ffmpeg_available"])
        self.assertEqual(settings.media_capabilities["ffmpeg_source"], "invalid_explicit_env")
        self.assertTrue(
            any("FFMPEG_PATH" in msg for msg in settings.media_capabilities["diagnostics"])
        )

    def test_standard_path_discovery_via_shutil_which(self) -> None:
        real_which = shutil.which

        def fake_which(cmd: str, path: str | None = None):
            if path is None and cmd == "ffmpeg":
                return str(self.fake_ffmpeg)
            if path is None and cmd == "ffprobe":
                return str(self.fake_ffprobe)
            return real_which(cmd, path=path)

        with patch("app.services.media_tools.shutil.which", side_effect=fake_which):
            res_ff = resolve_executable("ffmpeg", env_var_name="FFMPEG_PATH")
            res_fp = resolve_executable("ffprobe", env_var_name="FFPROBE_PATH")

        self.assertTrue(res_ff.available)
        self.assertEqual(res_ff.source, "path")
        self.assertTrue(res_fp.available)
        self.assertEqual(res_fp.source, "path")

    def test_windows_registry_path_fallback_when_process_path_is_stale(self) -> None:
        real_which = shutil.which

        def fake_which(cmd: str, path: str | None = None):
            if path is None:
                return None  # Simulate stale terminal/IDE PATH missing ffmpeg
            return real_which(cmd, path=path)

        with (
            patch("app.services.media_tools.sys.platform", "win32"),
            patch("app.services.media_tools._windows_registry_search_path", return_value=str(self.bin_dir)),
            patch("app.services.media_tools.shutil.which", side_effect=fake_which),
        ):
            get_settings.cache_clear()
            body = health_check()

        self.assertTrue(body["media"]["ffmpeg_available"])
        self.assertTrue(body["media"]["ffprobe_available"])
        self.assertEqual(body["media"]["ffmpeg_source"], "windows_registry_path")
        self.assertEqual(body["media"]["ffprobe_source"], "windows_registry_path")
        self.assertEqual(body["media"]["diagnostics"], [])

    def test_missing_executables_produce_useful_diagnostics_and_cached_health(self) -> None:
        with (
            patch("app.services.media_tools.shutil.which", return_value=None),
            patch("app.services.media_tools._windows_registry_search_path", return_value=""),
            patch("app.config.resolve_executable", wraps=resolve_executable) as spy_resolve,
        ):
            get_settings.cache_clear()
            first = health_check()
            second = health_check()

        self.assertFalse(first["media"]["ffmpeg_available"])
        self.assertFalse(first["media"]["ffprobe_available"])
        self.assertEqual(first["media"]["ffmpeg_source"], "missing")
        self.assertEqual(len(first["media"]["diagnostics"]), 2)
        self.assertEqual(first["media"], second["media"])
        # Resolved only once per Settings cache lifecycle (2 binaries: ffmpeg + ffprobe), not re-run per health check
        self.assertEqual(spy_resolve.call_count, 2)


if __name__ == "__main__":
    unittest.main()
