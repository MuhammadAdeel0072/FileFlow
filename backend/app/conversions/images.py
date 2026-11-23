"""Image converters (Stage 2) — Pillow.

Handlers follow the registry contract and raise ``ConversionError`` with
user-safe messages. The output format is taken from ``output_path``'s
suffix (``.jpg`` / ``.png`` / ``.webp``), so one handler serves every
direction of a conversion.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image

from app.conversions.registry import ConversionError


def _open_image(input_path: Path) -> Image.Image:
    try:
        img = Image.open(input_path)
        img.load()
        return img
    except Exception:
        raise ConversionError(
            "This image could not be read — it may be corrupt or in an "
            "unsupported format."
        ) from None


def _ensure_output(output_path: Path) -> None:
    if not output_path.exists() or output_path.stat().st_size == 0:
        raise ConversionError(
            "The conversion did not produce a file. Please try again."
        )


def _save(img: Image.Image, output_path: Path, options: dict) -> None:
    fmt = output_path.suffix.lower()
    quality = options.get("quality")
    try:
        quality = int(quality) if quality is not None else None
    except (TypeError, ValueError):
        raise ConversionError("Image quality must be a number from 1 to 100.") from None
    if quality is not None and not 1 <= quality <= 100:
        raise ConversionError("Image quality must be between 1 and 100.")
    try:
        if fmt in (".jpg", ".jpeg"):
            img.convert("RGB").save(output_path, format="JPEG", quality=quality or 90)
        elif fmt == ".png":
            img.save(output_path, format="PNG", optimize=True)
        elif fmt == ".webp":
            img.save(output_path, format="WEBP", quality=quality or 90)
        else:
            raise ConversionError(f"Image format {fmt} is not supported.")
    except ConversionError:
        raise
    except Exception:
        raise ConversionError("The image could not be saved.") from None


def image_convert(input_path: Path, output_path: Path, options: dict) -> None:
    """Convert an image between JPG, PNG and WebP (output format = suffix)."""
    img = _open_image(input_path)
    _save(img, output_path, options)
    _ensure_output(output_path)


def image_resize(input_path: Path, output_path: Path, options: dict) -> None:
    """Resize an image to an exact size.

    ``options["width"]`` / ``options["height"]`` (pixels, at least one).
    When only one is given the other is scaled to preserve the aspect
    ratio. Output keeps the input format unless ``output_path`` says otherwise.
    """
    try:
        width = int(options["width"]) if options.get("width") else None
        height = int(options["height"]) if options.get("height") else None
    except (TypeError, ValueError):
        raise ConversionError("Width and height must be whole numbers.") from None
    if width is None and height is None:
        raise ConversionError("Enter a width, a height, or both to resize.")
    if (width is not None and width < 1) or (height is not None and height < 1):
        raise ConversionError("Width and height must be at least 1 pixel.")
    img = _open_image(input_path)
    orig_w, orig_h = img.size
    if width is None:
        width = max(1, round(orig_w * height / orig_h))
    if height is None:
        height = max(1, round(orig_h * width / orig_w))
    try:
        resized = img.resize((width, height), Image.LANCZOS)
    except Exception:
        raise ConversionError("The image could not be resized.") from None
    _save(resized, output_path, options)
    _ensure_output(output_path)


def image_compress(input_path: Path, output_path: Path, options: dict) -> None:
    """Re-encode an image at lower quality (same format as the output suffix).

    Default quality 70 for JPG/WebP; PNG is re-saved with optimisation.
    Limitation: already-compressed or tiny images may shrink only slightly.
    """
    opts = dict(options)
    if opts.get("quality") is None and output_path.suffix.lower() in (".jpg", ".jpeg", ".webp"):
        opts["quality"] = 70
    img = _open_image(input_path)
    _save(img, output_path, opts)
    _ensure_output(output_path)
