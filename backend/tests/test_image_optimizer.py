"""Tests for dynamic image inspection, subject-aware cropping, fit mode, and compression."""

from io import BytesIO
from pathlib import Path
import tempfile
import unittest

from PIL import Image, ImageDraw

from app.services.image_optimizer import (
    generate_platform_image_variants,
    inspect_image_bytes,
)


class ImageOptimizerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_dir = Path(self.tmp.name) / "originals"
        self.var_dir = Path(self.tmp.name) / "variants"
        self.orig_dir.mkdir(parents=True, exist_ok=True)
        self.var_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _make_sample_image(self, width: int, height: int, fmt: str = "PNG") -> bytes:
        img = Image.new("RGB", (width, height), (20, 28, 45))
        draw = ImageDraw.Draw(img)
        # Put a bright high-contrast subject on the left side to test saliency cropping
        draw.rectangle([40, height // 4, width // 3, (height * 3) // 4], fill=(245, 180, 40))
        draw.ellipse([70, height // 3, width // 4, (height * 2) // 3], fill=(255, 255, 255))
        buf = BytesIO()
        img.save(buf, format=fmt)
        return buf.getvalue()

    def test_inspect_image_dimensions_and_ratio(self) -> None:
        raw = self._make_sample_image(1600, 900, fmt="PNG")
        meta = inspect_image_bytes(raw, "image/png")
        self.assertEqual(meta.width, 1600)
        self.assertEqual(meta.height, 900)
        self.assertEqual(meta.image_format, "PNG")
        self.assertEqual(meta.mime_type, "image/png")
        self.assertAlmostEqual(meta.aspect_ratio, 1.7778, places=3)

    def test_generate_variants_for_all_platforms_and_instagram_jpeg_conversion(self) -> None:
        raw = self._make_sample_image(1800, 1000, fmt="WEBP")
        orig_path = self.orig_dir / "sample.webp"
        orig_path.write_bytes(raw)

        variants = generate_platform_image_variants(
            original_path=orig_path,
            variants_dir=self.var_dir,
            platforms=["linkedin", "instagram", "facebook"],
            aspect_preset="auto",
            crop_mode="auto",
        )
        self.assertEqual(len(variants), 3)
        by_plat = {v.platform: v for v in variants}

        # Instagram MUST be converted to JPEG and stay within 4:5..1.91:1
        ig = by_plat["instagram"]
        self.assertEqual(ig.mime_type, "image/jpeg")
        self.assertTrue(ig.output_path.is_file())
        ig_ratio = ig.width / ig.height
        self.assertGreaterEqual(ig_ratio, 0.8)
        self.assertLessEqual(ig_ratio, 1.91)

        # LinkedIn & Facebook converted from WebP cleanly
        self.assertEqual(by_plat["linkedin"].mime_type, "image/jpeg")
        self.assertEqual(by_plat["facebook"].mime_type, "image/jpeg")

    def test_fit_without_cropping_preserves_target_ratio_without_distortion(self) -> None:
        raw = self._make_sample_image(2000, 800, fmt="JPEG")
        orig_path = self.orig_dir / "wide.jpg"
        orig_path.write_bytes(raw)

        variants = generate_platform_image_variants(
            original_path=orig_path,
            variants_dir=self.var_dir,
            platforms=["instagram"],
            aspect_preset="4:5",
            crop_mode="fit",
        )
        v = variants[0]
        self.assertEqual((v.width, v.height), (1080, 1350))
        self.assertEqual(v.crop_mode, "fit")

    def test_manual_crop_and_compression_under_limit(self) -> None:
        raw = self._make_sample_image(2400, 1600, fmt="JPEG")
        orig_path = self.orig_dir / "photo.jpg"
        orig_path.write_bytes(raw)

        variants = generate_platform_image_variants(
            original_path=orig_path,
            variants_dir=self.var_dir,
            platforms=["linkedin"],
            aspect_preset="1:1",
            crop_mode="manual",
            focus_x=0.15,
            focus_y=0.5,
        )
        v = variants[0]
        self.assertEqual((v.width, v.height), (1080, 1080))
        self.assertLessEqual(v.file_size_bytes, 5 * 1024 * 1024)


if __name__ == "__main__":
    unittest.main()
