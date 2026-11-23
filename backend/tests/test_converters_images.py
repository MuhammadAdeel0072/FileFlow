"""Converter tests — images (Stage 2).

Every test OPENS the output with Pillow and checks format and
dimensions (or file size for compression) — not just existence.
"""

from pathlib import Path

from PIL import Image

from app.conversions.images import image_compress, image_convert, image_resize
from tests.helpers import make_image_bytes


def test_image_convert_png_to_jpg(tmp_path: Path) -> None:
    src = tmp_path / "pic.png"
    src.write_bytes(make_image_bytes("PNG", (200, 100)))
    out = tmp_path / "pic.jpg"
    image_convert(src, out, {})
    with Image.open(out) as img:
        assert img.format == "JPEG"
        assert img.size == (200, 100)


def test_image_convert_jpg_to_webp(tmp_path: Path) -> None:
    src = tmp_path / "pic.jpg"
    src.write_bytes(make_image_bytes("JPEG", (120, 80)))
    out = tmp_path / "pic.webp"
    image_convert(src, out, {})
    with Image.open(out) as img:
        assert img.format == "WEBP"
        assert img.size == (120, 80)


def test_image_convert_webp_to_png(tmp_path: Path) -> None:
    src = tmp_path / "pic.webp"
    src.write_bytes(make_image_bytes("WEBP", (64, 64)))
    out = tmp_path / "pic.png"
    image_convert(src, out, {})
    with Image.open(out) as img:
        assert img.format == "PNG"
        assert img.size == (64, 64)


def test_image_resize_exact_dimensions(tmp_path: Path) -> None:
    src = tmp_path / "pic.png"
    src.write_bytes(make_image_bytes("PNG", (200, 100)))
    out = tmp_path / "small.png"
    image_resize(src, out, {"width": 50, "height": 25})
    with Image.open(out) as img:
        assert img.format == "PNG"
        assert img.size == (50, 25)


def test_image_resize_preserves_aspect_with_one_side(tmp_path: Path) -> None:
    src = tmp_path / "pic.png"
    src.write_bytes(make_image_bytes("PNG", (200, 100)))
    out = tmp_path / "half.png"
    image_resize(src, out, {"width": 100})
    with Image.open(out) as img:
        assert img.size == (100, 50)


def test_image_compress_smaller_valid_jpg(tmp_path: Path) -> None:
    src = tmp_path / "pic.jpg"
    src.write_bytes(make_image_bytes("JPEG", (400, 300)))
    out = tmp_path / "pic-small.jpg"
    image_compress(src, out, {})
    with Image.open(out) as img:
        assert img.format == "JPEG"
        assert img.size == (400, 300)
    assert out.stat().st_size < src.stat().st_size
