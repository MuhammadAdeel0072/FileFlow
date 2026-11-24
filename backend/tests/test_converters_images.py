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


# ---------------------------------------------------------------------------
# Stage 5 fixes (P1-15 / P2-6)
# ---------------------------------------------------------------------------

import pytest

from app.conversions.images import (
    MAX_IMAGE_RESIZE_DIMENSION,
    MAX_IMAGE_RESIZE_MEGAPIXELS,
)
from app.conversions.registry import ConversionError, registry


def test_image_resize_rejects_huge_dimensions(tmp_path: Path) -> None:
    """P1-15: the handler caps each side at 10,000 px."""
    src = tmp_path / "pic.png"
    src.write_bytes(make_image_bytes("PNG", (200, 100)))
    out = tmp_path / "huge.png"
    with pytest.raises(ConversionError, match="at most 10000 pixels"):
        image_resize(src, out, {"width": 20000, "height": 100})
    with pytest.raises(ConversionError, match="at most 10000 pixels"):
        image_resize(src, out, {"width": 100, "height": 10001})
    assert MAX_IMAGE_RESIZE_DIMENSION == 10_000
    assert MAX_IMAGE_RESIZE_MEGAPIXELS == 100


def test_image_resize_megapixel_cap_constant_matches_upload_cap() -> None:
    """P1-15: handler and upload caps agree (100 MP == 10000 x 10000)."""
    assert MAX_IMAGE_RESIZE_DIMENSION * MAX_IMAGE_RESIZE_DIMENSION == (
        MAX_IMAGE_RESIZE_MEGAPIXELS * 1_000_000
    )


def test_image_compress_png_limitation_is_honest() -> None:
    """P2-6: the registry says plainly that PNG output ignores quality."""
    limitations = registry.get("image-compress").limitations
    assert "PNG" in limitations
    assert "quality" in limitations.lower()


def test_image_convert_rejects_decompression_bomb(tmp_path: Path) -> None:
    """P1-8: a PNG whose header declares >100 MP is refused without
    decoding it. The file is only a header (IHDR + IEND, no pixel
    data), so the test allocates nothing — Pillow raises on open."""
    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return (
            struct.pack(">I", len(data))
            + body
            + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
        )

    # 20000x20000 = 400 MP, far above the 100 MP hard limit.
    ihdr = struct.pack(">IIBBBBB", 20000, 20000, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IEND", b"")
    src = tmp_path / "bomb.png"
    src.write_bytes(png)
    out = tmp_path / "bomb.jpg"
    with pytest.raises(ConversionError, match="too large"):
        image_convert(src, out, {})
    assert not out.exists()
