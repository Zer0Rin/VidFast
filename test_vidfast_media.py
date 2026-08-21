import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
import subprocess
import struct
import zlib

from vidfast_media import (
    ImageInfo,
    MediaError,
    _SipsEncoder,
    check_binary_media,
    inspect_image,
    prepare_image,
)


class FakeEncoder:
    def __init__(self, sizes, encoded_info=None):
        self.sizes = iter(sizes)
        self.qualities = []
        self.max_edges = []
        self.flatten_white = []
        self.encoded_info = encoded_info

    def encode(self, source, destination, quality, max_edge, flatten_white):
        self.qualities.append(quality)
        self.max_edges.append(max_edge)
        self.flatten_white.append(flatten_white)
        destination.write_bytes(b"x" * next(self.sizes))
        return self.encoded_info


class ImagePreparationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / "source.png"
        self.source.write_bytes(b"source")
        self.rule = {
            "min_edge": 300, "max_edge": 6000,
            "aspect_ratio_min": None, "aspect_ratio_max": None,
            "transport": {
                "hard_bytes": 5242880, "safe_bytes": 4194304,
                "auto_optimize_bytes": 4194304,
                "auto_optimize_inclusive": True,
            },
            "recommended": {"long_edge_min": 1920},
        }

    def test_compliant_user_file_is_not_reencoded(self):
        info = ImageInfo("png", 3000000, 2048, 2048, False)
        encoder = FakeEncoder([])
        result = prepare_image(self.source, self.rule, self.root / "work",
                               "1080p", info=info, encoder=encoder)
        self.assertEqual(result.path, self.source)
        self.assertFalse(result.changed)
        self.assertEqual(encoder.qualities, [])

    def test_seedance_tries_q90_q85_and_stops_when_safe(self):
        info = ImageInfo("png", 8000000, 3000, 2000, False)
        encoder = FakeEncoder([5000000, 3900000])
        result = prepare_image(self.source, self.rule, self.root / "work",
                               "1080p", info=info, encoder=encoder)
        self.assertEqual(encoder.qualities, [90, 85])
        self.assertTrue(result.changed)
        self.assertLess(result.after.bytes, 4194304)
        self.assertTrue(result.path.is_relative_to(self.root / "work"))

    def test_seedance_exactly_four_mib_triggers_optimization(self):
        encoder = FakeEncoder([3_900_000])
        prepare_image(self.source, self.rule, self.root / "work", "1080p",
                      info=ImageInfo("png", 4 * 1024 * 1024, 3000, 2000, False),
                      encoder=encoder)
        self.assertEqual(encoder.qualities, [90])

    def test_q80_failure_does_not_shrink_legal_dimensions(self):
        info = ImageInfo("png", 8000000, 3000, 2000, False)
        encoder = FakeEncoder([6000000, 5500000, 5000000])
        with self.assertRaisesRegex(MediaError, "q80"):
            prepare_image(self.source, self.rule, self.root / "work",
                          "1080p", info=info, encoder=encoder)
        self.assertEqual(encoder.qualities, [90, 85, 80])
        self.assertEqual(encoder.max_edges, [None, None, None])

    def test_too_small_and_h3_extreme_ratio_are_blocked(self):
        with self.assertRaisesRegex(MediaError, "最小边长"):
            prepare_image(self.source, self.rule, self.root / "work", "1080p",
                          info=ImageInfo("jpeg", 1000, 299, 1000, False),
                          encoder=FakeEncoder([]))
        h3 = dict(self.rule, min_edge=256, max_edge=5760,
                  aspect_ratio_min=0.4, aspect_ratio_max=2.5)
        with self.assertRaisesRegex(MediaError, "宽高比"):
            prepare_image(self.source, h3, self.root / "work", "2K",
                          info=ImageInfo("jpeg", 1000, 2000, 500, False),
                          encoder=FakeEncoder([]))

    def test_h3_warning_range_remains_original(self):
        h3 = dict(self.rule, transport={
            "hard_bytes": 30 * 1024 * 1024,
            "safe_bytes": 30 * 1024 * 1024,
            "warning_bytes": 10 * 1024 * 1024,
            "auto_optimize_bytes": 30 * 1024 * 1024,
            "auto_optimize_inclusive": False,
        })
        encoder = FakeEncoder([])
        result = prepare_image(self.source, h3, self.root / "work", "2K",
                               info=ImageInfo("png", 12 * 1024 * 1024,
                                              2048, 1024, False), encoder=encoder)
        self.assertEqual(result.path, self.source)
        self.assertFalse(result.changed)
        self.assertEqual(encoder.qualities, [])
        self.assertEqual([item.code for item in result.notices], ["large_file"])

    def test_h3_only_optimizes_above_thirty_mib(self):
        h3 = dict(self.rule, transport={
            "hard_bytes": 30 * 1024 * 1024,
            "safe_bytes": 30 * 1024 * 1024,
            "warning_bytes": 10 * 1024 * 1024,
            "auto_optimize_bytes": 30 * 1024 * 1024,
            "auto_optimize_inclusive": False,
        })
        exact_limit = FakeEncoder([])
        result = prepare_image(
            self.source, h3, self.root / "work", "2K",
            info=ImageInfo("png", 30 * 1024 * 1024, 2048, 1024, False),
            encoder=exact_limit)
        self.assertFalse(result.changed)
        self.assertEqual(exact_limit.qualities, [])
        over_limit = FakeEncoder([29 * 1024 * 1024])
        prepare_image(
            self.source, h3, self.root / "work", "2K",
            info=ImageInfo("png", 30 * 1024 * 1024 + 1, 2048, 1024, False),
            encoder=over_limit)
        self.assertEqual(over_limit.qualities, [90])

    def test_output_ratio_and_low_resolution_are_warnings(self):
        result = prepare_image(
            self.source, self.rule, self.root / "work", "16:9",
            info=ImageInfo("png", 1000, 1000, 1000, False),
            encoder=FakeEncoder([]), output_aspect_ratio="16:9")
        self.assertEqual(
            [item.code for item in result.notices],
            ["ratio_mismatch", "low_resolution"],
        )

    def test_4k_uses_registered_3840_long_edge_recommendation(self):
        rule = dict(self.rule)
        rule["recommended"] = {
            "long_edge_min": 1920,
            "long_edge_min_by_resolution": {"4k": 3840},
        }
        result = prepare_image(
            self.source, rule, self.root / "work", "4k",
            info=ImageInfo("png", 1000, 3000, 2000, False),
            encoder=FakeEncoder([]), output_aspect_ratio="3:2")
        codes = {notice.code for notice in result.notices}
        self.assertIn("low_resolution", codes)
        self.assertNotIn("ratio_mismatch", codes)

    def test_alpha_to_jpeg_reports_white_background(self):
        encoder = FakeEncoder([3900000])
        result = prepare_image(
            self.source, self.rule, self.root / "work", "1080p",
            info=ImageInfo("png", 8_000_000, 3000, 2000, True), encoder=encoder)
        self.assertTrue(encoder.flatten_white[0])
        self.assertIn("alpha_flattened_white", [item.code for item in result.notices])

    def test_oversized_edge_is_resampled_but_not_below_maximum(self):
        encoder = FakeEncoder([3_000_000])
        result = prepare_image(
            self.source, self.rule, self.root / "work", "1080p",
            info=ImageInfo("png", 1000, 7000, 4000, False), encoder=encoder)
        self.assertTrue(result.changed)
        self.assertEqual(encoder.max_edges, [6000])

    def test_resize_that_would_make_the_short_edge_illegal_is_blocked(self):
        with self.assertRaisesRegex(MediaError, "最小边长"):
            prepare_image(
                self.source, self.rule, self.root / "work", "1080p",
                info=ImageInfo("png", 1000, 300, 120_000, False),
                encoder=FakeEncoder([100]))


class InspectionAndBinaryMediaTests(unittest.TestCase):
    @staticmethod
    def _write_transparent_colored_png(path, width=64, height=64):
        """Write a valid RGBA PNG using only the standard library."""
        def chunk(kind, payload):
            return (struct.pack(">I", len(payload)) + kind + payload +
                    struct.pack(">I", zlib.crc32(kind + payload) & 0xffffffff))

        pixel = bytes((255, 0, 0, 0))  # Transparent red: must not become red/black.
        rows = b"".join(b"\x00" + pixel * width for _ in range(height))
        png = (b"\x89PNG\r\n\x1a\n" +
               chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)) +
               chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
        path.write_bytes(png)

    @staticmethod
    def _bmp_rgb_at(path, x, y):
        """Read one uncompressed 24/32-bit BMP pixel with the standard library."""
        data = path.read_bytes()
        if data[:2] != b"BM":
            raise AssertionError("sips did not produce a BMP")
        offset = struct.unpack_from("<I", data, 10)[0]
        width = struct.unpack_from("<i", data, 18)[0]
        height = struct.unpack_from("<i", data, 22)[0]
        bits_per_pixel = struct.unpack_from("<H", data, 28)[0]
        compression = struct.unpack_from("<I", data, 30)[0]
        if (width <= x or abs(height) <= y or bits_per_pixel not in (24, 32) or
                compression not in (0, 3)):
            raise AssertionError("unexpected BMP layout")
        row_size = ((width * bits_per_pixel + 31) // 32) * 4
        source_y = y if height < 0 else height - 1 - y
        pixel_offset = offset + source_y * row_size + x * (bits_per_pixel // 8)
        blue, green, red = data[pixel_offset:pixel_offset + 3]
        return red, green, blue

    def test_inspect_image_parses_sips_properties(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture.png"
            path.write_bytes(b"fixture")
            seen = []

            def runner(command, **kwargs):
                seen.append((command, kwargs))
                return SimpleNamespace(
                    returncode=0,
                    stdout=(f"{path}:\n  format: png\n  pixelWidth: 640\n"
                            "  pixelHeight: 480\n  hasAlpha: yes\n"),
                    stderr="",
                )

            self.assertEqual(
                inspect_image(path, runner=runner),
                ImageInfo("png", 7, 640, 480, True),
            )
            self.assertEqual(seen[0][0][:2], ["/usr/bin/sips", "-g"])

    def test_binary_media_blocks_files_larger_than_known_hard_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "clip.mp4"
            path.write_bytes(b"video")
            with self.assertRaisesRegex(MediaError, "大小"):
                check_binary_media(path, {
                    "extensions": [".mp4"],
                    "transport": {"hard_bytes": 4},
                })

    def test_binary_media_rejects_disallowed_extension(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "clip.mov"
            path.write_bytes(b"video")
            with self.assertRaisesRegex(MediaError, "不支持"):
                check_binary_media(path, {"extensions": [".mp4"], "transport": {}})

    def test_alpha_crop_command_preserves_requested_jpeg_quality(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.png"
            destination = root / "work" / "result.jpg"
            source.write_bytes(b"source")
            commands = []

            def runner(command, **kwargs):
                commands.append(command)
                if "--out" in command:
                    output = Path(command[command.index("--out") + 1])
                    output.parent.mkdir(parents=True, exist_ok=True)
                    output.write_bytes(b"encoded")
                inspected = Path(command[-1])
                image_format = "jpeg" if inspected.suffix == ".jpg" else "png"
                return SimpleNamespace(
                    returncode=0,
                    stdout=(f"{inspected}:\n  format: {image_format}\n"
                            "  pixelWidth: 64\n  pixelHeight: 64\n"
                            f"  hasAlpha: {'no' if image_format == 'jpeg' else 'yes'}\n"),
                    stderr="",
                )

            _SipsEncoder(runner=runner).encode(
                source, destination, quality=85, max_edge=None, flatten_white=True)
        crop_command = next(command for command in commands
                            if "--cropToHeightWidth" in command)
        self.assertEqual(
            crop_command[:7],
            ["/usr/bin/sips", "-s", "format", "jpeg", "-s", "formatOptions", "85"],
        )

    @unittest.skipUnless(Path("/usr/bin/sips").exists(), "requires macOS sips")
    def test_sips_alpha_conversion_flattens_transparent_colored_pixels_to_white(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image = root / "fixture.png"
            self._write_transparent_colored_png(image)
            result = prepare_image(
                image,
                {"extensions": [".png", ".jpg", ".jpeg"], "min_edge": 1,
                 "max_edge": 128,
                 "transport": {"hard_bytes": 10_000_000, "safe_bytes": 1_000_000,
                               "auto_optimize_bytes": 1,
                               "auto_optimize_inclusive": True},
                 "recommended": {}},
                root / "work", "1080p")
            bitmap = root / "result.bmp"
            subprocess.run(
                ["/usr/bin/sips", "-s", "format", "bmp", str(result.path), "--out", str(bitmap)],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
            red, green, blue = self._bmp_rgb_at(bitmap, 32, 32)
            self.assertGreaterEqual(red, 250)
            self.assertGreaterEqual(green, 250)
            self.assertGreaterEqual(blue, 250)
            self.assertEqual(result.after.format, "jpeg")
            self.assertFalse(result.after.has_alpha)
            self.assertIn("alpha_flattened_white", [notice.code for notice in result.notices])


if __name__ == "__main__":
    unittest.main(verbosity=2)
