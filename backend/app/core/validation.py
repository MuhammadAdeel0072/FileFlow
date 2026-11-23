"""Server-side upload validation (Stage 2).

Nothing here trusts the client: the extension is checked against the
conversion's allowlist, the file's *content* is sniffed from its header
bytes (never the client-supplied ``Content-Type``), the size is enforced
from config, and the original filename is rejected if it contains any
path separator, ``..``, or is absolute. A file that fails any check is
rejected before it is stored or converted.
"""

from __future__ import annotations

from app.core.config import settings

# Extensions the platform accepts at all (per-conversion subsets apply).
ALLOWED_EXTENSIONS: frozenset[str] = frozenset(
    {".pdf", ".txt", ".csv", ".xlsx", ".jpg", ".jpeg", ".png", ".webp"}
)


class ValidationError(ValueError):
    """User-safe validation failure (message is shown to the user)."""


def validate_original_filename(filename: str) -> str:
    """Reject traversal / absolute / empty filenames; return the name."""
    if not filename or not filename.strip():
        raise ValidationError("A file name is required.")
    if (
        "/" in filename
        or "\\" in filename
        or ".." in filename
        or filename.startswith(("/", "~"))
        or "\x00" in filename
    ):
        raise ValidationError(
            "That file name is not allowed. Please rename the file and try again."
        )
    return filename


def sniff_mime(header: bytes) -> str | None:
    """Detect a file type from its header bytes (magic numbers).

    Returns a canonical extension (``.pdf``, ``.png``, ``.jpg``, ``.webp``,
    ``.xlsx``, ``.txt``, ``.csv``) or ``None`` when unknown. Text formats
    have no magic number: they are accepted only when the bytes decode as
    UTF-8 (or ASCII) text.
    """
    if header.startswith(b"%PDF"):
        return ".pdf"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if header.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if header.startswith(b"RIFF") and len(header) >= 12 and header[8:12] == b"WEBP":
        return ".webp"
    if header.startswith(b"PK\x03\x04"):
        # ZIP container — in our allowlist that means .xlsx (Office Open XML).
        return ".xlsx"
    # Plain text (TXT/CSV): must decode as UTF-8 without NUL bytes.
    try:
        text = header.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if "\x00" in text:
        return None
    return ".txt"  # caller distinguishes .txt vs .csv by extension


def validate_file(
    filename: str,
    header: bytes,
    size_bytes: int,
    allowed_exts: set[str],
    max_size_bytes: int | None = None,
) -> str:
    """Validate one uploaded file; return its normalised extension.

    Raises ``ValidationError`` with a user-safe message on any failure:
    bad filename, disallowed extension, size over the limit, or content
    whose sniffed type does not match the claimed extension.
    """
    validate_original_filename(filename)
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    ext = f".{ext}" if ext else ""
    if ext == ".jpeg":
        ext = ".jpg"  # canonical form; sniffing also reports .jpg
    if ext not in ALLOWED_EXTENSIONS:
        raise ValidationError(
            f"Files ending in {ext or '(no extension)'} are not supported. "
            "Supported formats: PDF, TXT, CSV, XLSX, JPG, PNG, WebP."
        )
    if ext not in {e.lower() for e in allowed_exts}:
        raise ValidationError(
            f"This conversion needs a {', '.join(sorted(allowed_exts))} file, "
            f"but you uploaded a {ext} file."
        )
    limit = max_size_bytes if max_size_bytes is not None else (
        settings.max_file_size_free_mb * 1024 * 1024
    )
    if size_bytes > limit:
        raise ValidationError(
            f"This file is too large ({size_bytes / 1024 / 1024:.1f} MB). "
            f"The Free plan limit is {limit / 1024 / 1024:.0f} MB per file."
        )
    sniffed = sniff_mime(header)
    if sniffed is None:
        raise ValidationError(
            "This file could not be read — it may be corrupt or in an "
            "unsupported format. Please check the file and try again."
        )
    # .txt and .csv share the text sniff result; .xlsx is the ZIP sniff.
    compatible = {ext, ".txt"} if ext in (".txt", ".csv") else {ext}
    if sniffed == ".xlsx" and ext == ".xlsx":
        pass  # ZIP container matches an .xlsx claim.
    elif sniffed not in compatible:
        raise ValidationError(
            f"This file's contents do not match its {ext} extension. "
            "Please check the file and try again."
        )
    return ext
